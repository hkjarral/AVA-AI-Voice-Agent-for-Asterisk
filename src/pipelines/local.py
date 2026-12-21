"""
# Milestone7: Local pipeline adapters for the local AI server.

These adapters implement the STT/LLM/TTS interfaces defined in `base.py` by
talking directly to the local AI server WebSocket (default ws://127.0.0.1:8765).
Each adapter maintains its own connection lifecycle so pipelines can mix and
match local components without sharing provider state.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
import audioop
from weakref import WeakValueDictionary
from ..audio.resampler import resample_audio
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, Optional, Tuple

import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed, ConnectionClosedError

from ..config import AppConfig, LocalProviderConfig

# Reconnection constants
_MAX_RECONNECT_ATTEMPTS = 3
_RECONNECT_DELAY_BASE_SEC = 0.5
from ..logging_config import get_logger
from .base import (
    LLMComponent,
    LLMResponse,
    STREAMING_STT_FORMAT_ALIASES,
    STTComponent,
    TTSComponent,
)

logger = get_logger(__name__)

_DEFAULT_WS_URL = "ws://127.0.0.1:8765"


def _merge_dicts(base: Dict[str, Any], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    merged = dict(base or {})
    if override:
        for key, value in override.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = _merge_dicts(merged[key], value)
            elif value is not None:
                merged[key] = value
    return merged


def _tts_output_contract(options: Dict[str, Any]) -> Tuple[str, int]:
    format_options = options.get("format") if isinstance(options.get("format"), dict) else {}
    encoding = str(
        format_options.get("encoding")
        or options.get("target_encoding")
        or "mulaw"
    ).strip().lower()
    if encoding in {"linear16", "pcm16", "slin16", "slin"}:
        encoding = "linear16"
        default_rate = 16000
    else:
        encoding = "mulaw"
        default_rate = 8000
    try:
        sample_rate = int(
            format_options.get("sample_rate")
            or format_options.get("sample_rate_hz")
            or options.get("target_sample_rate_hz")
            or default_rate
        )
    except (TypeError, ValueError):
        sample_rate = default_rate
    return encoding, sample_rate


def _convert_tts_output(
    data: bytes,
    source_encoding: str,
    source_rate: int,
    target_encoding: str,
    target_rate: int,
) -> bytes:
    """Keep the adapter's declared output truthful if an older server falls back."""
    source_encoding = "linear16" if source_encoding in {"linear16", "pcm16", "slin16", "slin"} else "mulaw"
    if source_encoding == target_encoding and source_rate == target_rate:
        return data
    pcm = audioop.ulaw2lin(data, 2) if source_encoding == "mulaw" else data
    if source_rate != target_rate:
        pcm, _ = resample_audio(pcm, source_rate, target_rate, state=None)
    return audioop.lin2ulaw(pcm, 2) if target_encoding == "mulaw" else pcm


@dataclass
class _LocalSessionState:
    websocket: ClientConnection
    options: Dict[str, Any]
    mode: str
    call_id: str
    handshake_complete: bool = False
    result_queue: Optional[asyncio.Queue] = None
    receiver_task: Optional[asyncio.Task] = None
    send_lock: Optional[asyncio.Lock] = None
    stopping: bool = False
    receiver_restart_count: int = 0
    last_final_result_ts: float = 0.0


class _LocalAdapterBase:
    """Shared helpers for local pipeline adapters."""

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: LocalProviderConfig,
        pipeline_defaults: Optional[Dict[str, Any]],
        *,
        default_mode: str,
    ):
        self.component_key = component_key
        self._app_config = app_config
        self._provider_config = provider_config
        self._provider_defaults = provider_config.model_dump()
        self._pipeline_defaults = pipeline_defaults or {}
        self._default_mode = default_mode
        self._sessions: Dict[str, _LocalSessionState] = {}
        self._closed = False
        self._reconnect_locks: Dict[str, asyncio.Lock] = {}

    async def start(self) -> None:
        # Log backend info from provider config
        stt_backend = getattr(self._provider_config, 'stt_backend', 'vosk')
        tts_backend = getattr(self._provider_config, 'tts_backend', 'piper')
        
        logger.debug(
            "Local adapter initialized",
            component=self.component_key,
            default_mode=self._default_mode,
            stt_backend=stt_backend,
            tts_backend=tts_backend,
        )

    async def stop(self) -> None:
        self._closed = True
        for call_id in list(self._sessions.keys()):
            await self.close_call(call_id)
        logger.debug("Local adapter stopped", component=self.component_key)

    # validate_connectivity removed - uses smart generic base class implementation

    async def open_call(self, call_id: str, options: Dict[str, Any]) -> None:
        if self._closed:
            raise RuntimeError(f"Adapter {self.component_key} has been stopped")

        merged = self._compose_options(options)
        existing = self._sessions.get(call_id)
        if existing:
            if existing.websocket.state.name != "OPEN":
                self._sessions.pop(call_id, None)
            else:
                # Reuse any open websocket session regardless of handshake status
                logger.debug(
                    "Reusing existing local adapter session",
                    component=self.component_key,
                    call_id=call_id,
                )
                return

        ws_url = merged.get("ws_url") or _DEFAULT_WS_URL
        connect_timeout = float(merged.get("connect_timeout_sec", 5.0))
        mode = merged.get("mode", self._default_mode)

        logger.info(
            "Opening local adapter session",
            component=self.component_key,
            call_id=call_id,
            url=ws_url,
            mode=mode,
        )

        try:
            websocket = await asyncio.wait_for(
                websockets.connect(
                    ws_url,
                    ping_interval=None,
                    ping_timeout=None,
                    max_size=128 * 1024 if getattr(self, "_typed_test", False) else None,
                ),
                timeout=connect_timeout,
            )
        except Exception as exc:
            logger.error(
                "Failed to connect to local AI server",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            raise

        try:
            # Optional auth handshake for local-ai-server.
            auth_token = (merged.get("auth_token") or "").strip()
            if auth_token:
                try:
                    await websocket.send(
                        json.dumps(
                            {
                                "type": "auth",
                                "auth_token": auth_token,
                                "call_id": call_id,
                            }
                        )
                    )
                    raw = await asyncio.wait_for(websocket.recv(), timeout=connect_timeout)
                    if isinstance(raw, (bytes, bytearray)):
                        raise RuntimeError("Unexpected binary auth response")
                    resp = json.loads(raw)
                    if resp.get("type") != "auth_response" or resp.get("status") != "ok":
                        raise RuntimeError("Local adapter authentication rejected")
                    logger.info(
                        "Local adapter authenticated",
                        component=self.component_key,
                        call_id=call_id,
                    )
                except Exception as exc:
                    logger.error(
                        "Local adapter auth failed",
                        component=self.component_key,
                        call_id=call_id,
                        error=str(exc),
                    )
                    raise

            session = _LocalSessionState(
                websocket=websocket,
                options=merged,
                mode=mode,
                call_id=call_id,
                handshake_complete=False,
            )
            call_lock = getattr(self, "_transcribe_locks", {}).get(call_id)
            if self._closed or (call_lock is not None and getattr(call_lock, "_call_closed", False)):
                raise RuntimeError("Local adapter call closed during connection setup")
            self._sessions[call_id] = session

            set_mode_payload: Dict[str, Any] = {
                "type": "set_mode",
                "mode": mode,
                "call_id": call_id,
            }
            if mode == "stt":
                for key in ("segment_energy_threshold", "segment_silence_ms"):
                    if merged.get(key) is not None:
                        set_mode_payload[key] = merged[key]
            elif mode == "tts":
                output_encoding, output_rate = _tts_output_contract(merged)
                set_mode_payload["output_encoding"] = output_encoding
                set_mode_payload["output_sample_rate_hz"] = output_rate
            await self._send_json(session, set_mode_payload)
            try:
                logger.info(
                    "Local adapter set_mode sent",
                    component=self.component_key,
                    call_id=call_id,
                    mode=mode,
                )
            except Exception:
                pass
            try:
                # Best-effort handshake; proceed without failing if ack not received
                await self._await_mode_ready(session, merged)
            except Exception:
                logger.warning(
                    "Local adapter handshake not confirmed; proceeding without mode_ready",
                    component=self.component_key,
                    call_id=call_id,
                    exc_info=True,
                )
            try:
                # Diagnostic: confirm session index and mode after set_mode send
                logger.info(
                    "Local adapter session opened",
                    component=self.component_key,
                    call_id=call_id,
                    mode=mode,
                    session_keys=list(self._sessions.keys()),
                    url=ws_url,
                )
            except Exception:
                logger.debug("Local adapter session open logging failed", exc_info=True)
        except (Exception, asyncio.CancelledError):
            owned = self._sessions.get(call_id)
            if owned is not None and owned.websocket is websocket:
                self._sessions.pop(call_id, None)
            await self._retire_websocket(websocket)
            raise

    async def _retire_websocket(self, websocket) -> None:
        # Keep cleanup running if the caller is cancelled a second time.
        task = asyncio.create_task(asyncio.wait_for(websocket.close(), timeout=2.0))
        tasks = getattr(self, "_retiring_websockets", None)
        if tasks is None:
            tasks = self._retiring_websockets = set()
        tasks.add(task)
        def finished(done):
            tasks.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        try:
            await asyncio.shield(task)
        except (Exception, asyncio.CancelledError):
            pass

    async def close_call(self, call_id: str) -> None:
        session = self._sessions.pop(call_id, None)
        if not session:
            return

        try:
            await session.websocket.close()
        except Exception as exc:
            logger.warning(
                "Error closing local adapter session",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
        finally:
            logger.info(
                "Local adapter session closed",
                component=self.component_key,
                call_id=call_id,
            )

    def _compose_options(self, runtime_options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = _merge_dicts(dict(self._provider_defaults or {}), self._pipeline_defaults)
        merged = _merge_dicts(merged, runtime_options)
        merged["ws_url"] = merged.get("ws_url") or _DEFAULT_WS_URL
        merged.setdefault("connect_timeout_sec", merged.get("connect_timeout_sec", 5.0))
        merged.setdefault("response_timeout_sec", merged.get("response_timeout_sec", 5.0))
        merged.setdefault("mode", merged.get("mode", self._default_mode))
        merged.setdefault("locale", merged.get("locale") or merged.get("language") or "en-US")
        merged.setdefault("chunk_ms", merged.get("chunk_ms", 200))
        return merged

    async def _send_json(self, session: _LocalSessionState, payload: Dict[str, Any]) -> None:
        try:
            await session.websocket.send(json.dumps(payload))
        except Exception as exc:
            logger.error(
                "Failed to send JSON payload to local AI server",
                component=self.component_key,
                call_id=session.call_id,
                payload_type=payload.get("type"),
                error=str(exc),
            )
            raise

    async def _send_json_with_retry(
        self,
        call_id: str,
        payload: Dict[str, Any],
        options: Dict[str, Any],
        *,
        max_attempts: int = _MAX_RECONNECT_ATTEMPTS,
    ) -> None:
        """Send JSON payload with automatic reconnection on failure."""
        last_error: Optional[Exception] = None
        
        for attempt in range(1, max_attempts + 1):
            session = self._sessions.get(call_id)
            
            # Check if session exists and is open
            if not session or session.websocket.state.name != "OPEN":
                logger.debug(
                    "Session not available, attempting reconnection",
                    component=self.component_key,
                    call_id=call_id,
                    attempt=attempt,
                    max_attempts=max_attempts,
                )
                try:
                    session = await self._reconnect_session(call_id, options)
                except Exception as exc:
                    last_error = exc
                    logger.debug(
                        "Reconnection failed",
                        component=self.component_key,
                        call_id=call_id,
                        attempt=attempt,
                        error=str(exc),
                    )
                    if attempt < max_attempts:
                        delay = _RECONNECT_DELAY_BASE_SEC * (2 ** (attempt - 1))
                        await asyncio.sleep(delay)
                    continue
            
            try:
                await self._send_json(session, payload)
                return  # Success
            except (ConnectionClosed, ConnectionClosedError) as exc:
                last_error = exc
                logger.debug(
                    "Connection closed during send, will retry",
                    component=self.component_key,
                    call_id=call_id,
                    attempt=attempt,
                    error=str(exc),
                )
                # Keep the stale session indexed until _reconnect_session()
                # transfers its streaming queue/lock to the new WebSocket.
                if attempt < max_attempts:
                    delay = _RECONNECT_DELAY_BASE_SEC * (2 ** (attempt - 1))
                    await asyncio.sleep(delay)
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "Send failed with unexpected error",
                    component=self.component_key,
                    call_id=call_id,
                    attempt=attempt,
                    error=str(exc),
                )
                if attempt < max_attempts:
                    delay = _RECONNECT_DELAY_BASE_SEC * (2 ** (attempt - 1))
                    await asyncio.sleep(delay)
        
        # All attempts exhausted
        logger.error(
            "All send attempts failed after reconnection retries",
            component=self.component_key,
            call_id=call_id,
            max_attempts=max_attempts,
            last_error=str(last_error) if last_error else "unknown",
        )
        if last_error:
            raise last_error
        raise RuntimeError(f"Failed to send payload after {max_attempts} attempts")

    async def _reconnect_session(
        self,
        call_id: str,
        options: Dict[str, Any],
    ) -> _LocalSessionState:
        """Reconnect a session with proper locking to avoid races."""
        # Get or create lock for this call_id
        if call_id not in self._reconnect_locks:
            self._reconnect_locks[call_id] = asyncio.Lock()
        
        async with self._reconnect_locks[call_id]:
            # Check again under lock - another task may have reconnected
            existing = self._sessions.get(call_id)
            if existing and existing.websocket.state.name == "OPEN":
                logger.debug(
                    "Session already reconnected by another task",
                    component=self.component_key,
                    call_id=call_id,
                )
                return existing
            
            # Preserve streaming state across the new WebSocket. iter_results()
            # waits on the original queue for the lifetime of the dialog worker,
            # so replacing it here would silently orphan all post-reconnect STT
            # finals.
            result_queue = existing.result_queue if existing else None
            send_lock = existing.send_lock if existing else None
            stopping = existing.stopping if existing else False
            receiver_restart_count = existing.receiver_restart_count if existing else 0
            last_final_result_ts = existing.last_final_result_ts if existing else 0.0

            # Clean up stale session
            if existing:
                self._sessions.pop(call_id, None)
                if existing.receiver_task and not existing.receiver_task.done():
                    existing.receiver_task.cancel()
                    try:
                        await existing.receiver_task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.debug(
                            "Local adapter receiver cleanup failed during reconnect",
                            component=self.component_key,
                            call_id=call_id,
                            exc_info=True,
                        )
                try:
                    await existing.websocket.close()
                except Exception:
                    pass
            
            logger.info(
                "Reconnecting local adapter session",
                component=self.component_key,
                call_id=call_id,
            )
            
            # Reopen the session
            await self.open_call(call_id, options)
            
            session = self._sessions.get(call_id)
            if not session or session.websocket.state.name != "OPEN":
                raise RuntimeError(f"Failed to reconnect session for call {call_id}")

            if result_queue is not None:
                session.result_queue = result_queue
                session.send_lock = send_lock
                session.stopping = stopping
                session.receiver_restart_count = receiver_restart_count
                session.last_final_result_ts = last_final_result_ts
            
            logger.info(
                "Local adapter session reconnected successfully",
                component=self.component_key,
                call_id=call_id,
            )
            return session

    async def _await_mode_ready(self, session: _LocalSessionState, options: Dict[str, Any]) -> None:
        handshake_timeout = float(
            options.get(
                "handshake_timeout_sec",
                max(float(options.get("connect_timeout_sec", 5.0)), 5.0),
            )
        )
        deadline = time.perf_counter() + handshake_timeout
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise asyncio.TimeoutError("Local adapter handshake timed out")
            kind, message = await self._recv_any(session, remaining)
            if kind != "json":
                logger.debug(
                    "Ignoring non-JSON message during handshake",
                    component=self.component_key,
                    call_id=session.call_id,
                    message_type=kind,
                )
                continue
            msg_type = message.get("type")
            if msg_type != "mode_ready":
                logger.debug(
                    "Unexpected JSON payload during handshake",
                    component=self.component_key,
                    call_id=session.call_id,
                    payload_type=msg_type,
                )
                continue
            ack_mode = message.get("mode")
            if ack_mode:
                session.mode = ack_mode
            ack_call_id = message.get("call_id")
            if ack_call_id:
                session.call_id = ack_call_id
            session.handshake_complete = True
            logger.info(
                "Local adapter handshake complete",
                component=self.component_key,
                call_id=session.call_id,
                mode=session.mode,
            )
            return

    async def _recv_any(
        self,
        session: _LocalSessionState,
        timeout: Optional[float],
    ) -> Tuple[str, Any]:
        try:
            if timeout is None:
                message = await session.websocket.recv()
            else:
                message = await asyncio.wait_for(session.websocket.recv(), timeout=timeout)
        except ConnectionClosed as exc:
            logger.warning(
                "Local AI server connection closed",
                component=self.component_key,
                call_id=session.call_id,
                code=getattr(exc, "code", None),
                reason=getattr(exc, "reason", None),
            )
            raise
        except asyncio.TimeoutError as exc:
            raise exc

        if isinstance(message, bytes):
            return "binary", message

        if isinstance(message, str):
            try:
                payload = json.loads(message)
                return "json", payload
            except json.JSONDecodeError:
                logger.debug(
                    "Discarding non-JSON text message from local server",
                    component=self.component_key,
                    call_id=session.call_id,
                    preview=message[:64],
                )
                return "text", message

        logger.debug(
            "Received unsupported message type from local server",
            component=self.component_key,
            call_id=session.call_id,
            message_type=type(message).__name__,
        )
        return "unknown", message

    async def _ensure_session(self, call_id: str, options: Dict[str, Any]) -> _LocalSessionState:
        session = self._sessions.get(call_id)
        if session and session.websocket.state.name == "OPEN":
            return session

        if session and session.websocket.state.name != "OPEN":
            self._sessions.pop(call_id, None)

        await self.open_call(call_id, options)
        session = self._sessions.get(call_id)
        if session and session.websocket.state.name == "OPEN":
            return session

        raise RuntimeError(f"Local adapter session not available for call {call_id}")


class LocalSTTAdapter(_LocalAdapterBase, STTComponent):
    """# Milestone7: STT adapter backed by the local AI server."""

    supports_streaming = True

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: LocalProviderConfig,
        options: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            component_key,
            app_config,
            provider_config,
            options,
            default_mode="stt",
        )
        self._resample_states: Dict[str, Optional[tuple]] = {}
        self._transcribe_locks = WeakValueDictionary()

    async def start_stream(
        self,
        call_id: str,
        options: Optional[Dict[str, Any]] = None,
        *,
        sample_rate_hz: int,
        fmt: str,
    ) -> None:
        normalized_fmt = str(fmt or "").strip().lower()
        if normalized_fmt not in STREAMING_STT_FORMAT_ALIASES:
            raise ValueError(f"Unsupported Local streaming STT format: {fmt!r}")
        if int(sample_rate_hz) != 16000:
            raise ValueError(
                "Local streaming STT requires the canonical 16000 Hz pipeline bus "
                f"(received {sample_rate_hz})"
            )
        runtime_options = options or {}
        session = await self._ensure_session(call_id, runtime_options)
        session.stopping = False
        if session.send_lock is None:
            session.send_lock = asyncio.Lock()
        if session.result_queue is None:
            maxsize = int(runtime_options.get("stream_queue_maxsize", 16))
            session.result_queue = asyncio.Queue(max(maxsize, 1))
        self._ensure_stream_receiver(session, runtime_options, reason="stream_start")
        logger.debug(
            "Local STT streaming started",
            component=self.component_key,
            call_id=call_id,
            stream_format=normalized_fmt,
            sample_rate_hz=sample_rate_hz,
        )

    async def send_audio(
        self,
        call_id: str,
        audio: bytes,
        *,
        fmt: str = "pcm16_16k",
    ) -> None:
        if not audio:
            logger.debug(
                "send_audio called with empty audio",
                component=self.component_key,
                call_id=call_id,
            )
            return
        
        logger.debug(
            "🎤 STT send_audio called",
            component=self.component_key,
            call_id=call_id,
            input_bytes=len(audio),
            format=fmt,
        )
        
        session = self._sessions.get(call_id)
        if not session or session.send_lock is None:
            # Try to recover by checking if we can get a valid session
            logger.debug(
                "STT session not found or no send_lock, attempting recovery",
                component=self.component_key,
                call_id=call_id,
            )
            return  # Skip this audio frame rather than crash the call

        # A transient receive-loop failure must not permanently end the dialog
        # while the send side continues feeding audio. Restart it on the same
        # healthy WebSocket before sending the next chunk.
        self._ensure_stream_receiver(session, session.options, reason="audio_send")
        
        pcm16 = self._to_pcm16_16k(audio, fmt, call_id=call_id)
        if not pcm16:
            logger.warning(
                "send_audio: conversion to PCM16 16kHz produced empty result",
                component=self.component_key,
                call_id=call_id,
                input_bytes=len(audio),
            )
            return
        
        # Chunk-correlated RMS at engine egress (int16 scale, width=2)
        try:
            egress_rms = audioop.rms(pcm16, 2)
        except (audioop.error, ValueError, TypeError):
            egress_rms = -1
        
        logger.debug(
            "🎤 STT audio converted and sending to server",
            component=self.component_key,
            call_id=call_id,
            pcm16_bytes=len(pcm16),
            egress_rms_int16=egress_rms,
            base64_size=len(base64.b64encode(pcm16).decode("ascii")),
        )
        
        payload = {
            "type": "audio",
            "mode": "stt",
            "call_id": call_id,
            "rate": 16000,
            "format": "pcm16le",
            "data": base64.b64encode(pcm16).decode("ascii"),
        }
        
        try:
            async with session.send_lock:
                await self._send_json_with_retry(call_id, payload, session.options)

            # Reconnection replaces the session object but deliberately keeps
            # the queue consumed by iter_results(). Bind a receiver to the new
            # WebSocket before the next STT result arrives.
            active_session = self._sessions.get(call_id)
            if active_session is not None:
                self._ensure_stream_receiver(
                    active_session,
                    active_session.options,
                    reason="session_reconnect",
                )
        except (ConnectionClosed, ConnectionClosedError) as exc:
            logger.warning(
                "STT send_audio connection closed, will retry on next audio",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return  # Don't crash - skip this frame
        except Exception as exc:
            logger.warning(
                "STT send_audio failed unexpectedly",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return  # Don't crash the call
        
        logger.debug(
            "🎤 STT audio sent to local-ai-server",
            component=self.component_key,
            call_id=call_id,
            pcm16_bytes=len(pcm16),
        )

    async def iter_results(self, call_id: str) -> AsyncIterator[str]:
        session = self._sessions.get(call_id)
        if not session or session.result_queue is None:
            raise RuntimeError(
                f"Streaming session not started for call {call_id}; call start_stream first"
            )
        while True:
            result = await session.result_queue.get()
            if result is None:
                break
            yield result

    async def stop_stream(self, call_id: str) -> None:
        session = self._sessions.get(call_id)
        if not session:
            return
        session.stopping = True
        if session.receiver_task:
            session.receiver_task.cancel()
            try:
                await session.receiver_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug(
                    "Local STT receive loop error during shutdown",
                    component=self.component_key,
                    call_id=call_id,
                    exc_info=True,
                )
        if session.result_queue:
            try:
                session.result_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        session.receiver_task = None
        session.result_queue = None
        session.send_lock = None

    def _ensure_stream_receiver(
        self,
        session: _LocalSessionState,
        options: Dict[str, Any],
        *,
        reason: str,
    ) -> None:
        """Start or recover the per-call STT result receiver."""
        if session.stopping or session.result_queue is None:
            return
        task = session.receiver_task
        if task and not task.done():
            return
        if task is not None:
            session.receiver_restart_count += 1
            logger.warning(
                "Restarting local STT result receiver after unexpected exit",
                component=self.component_key,
                call_id=session.call_id,
                reason=reason,
                restart_count=session.receiver_restart_count,
            )
        session.receiver_task = asyncio.create_task(
            self._stream_receive_loop(session, options)
        )

    async def close_call(self, call_id: str) -> None:
        lock = self._transcribe_locks.get(call_id)
        if lock is not None:
            lock._call_closed = True
        await self.stop_stream(call_id)
        self._resample_states.pop(call_id, None)
        await super().close_call(call_id)

    async def _stream_receive_loop(
        self,
        session: _LocalSessionState,
        options: Dict[str, Any],
    ) -> None:
        queue = session.result_queue
        if queue is None:
            return
        timeout = options.get("streaming_result_timeout_sec")
        timeout_val = float(timeout) if timeout is not None else None
        exit_reason = "unknown"
        try:
            while True:
                try:
                    kind, message = await self._recv_any(session, timeout_val)
                except asyncio.TimeoutError:
                    continue
                if kind != "json":
                    continue
                if message.get("type") != "stt_result":
                    continue
                if message.get("is_partial", False):
                    logger.debug(
                        "Local STT partial received",
                        component=self.component_key,
                        call_id=session.call_id,
                        transcript_preview=(message.get("text") or "")[:80],
                    )
                    continue
                text = (message.get("text") or "")
                session.last_final_result_ts = time.time()
                logger.info(
                    "Local STT final received by adapter",
                    component=self.component_key,
                    call_id=session.call_id,
                    transcript_length=len(text),
                    receiver_restart_count=session.receiver_restart_count,
                )
                logger.debug(
                    "Caller transcript preview", call_id=session.call_id,
                    transcript_preview=text[:80],
                )
                try:
                    queue.put_nowait(text)
                except asyncio.QueueFull:
                    await queue.put(text)
        except asyncio.CancelledError:
            exit_reason = "cancelled"
        except ConnectionClosed as exc:
            exit_reason = f"connection_closed:{getattr(exc, 'code', None)}"
        except Exception as exc:
            exit_reason = f"error:{type(exc).__name__}"
            logger.warning(
                "Local STT streaming receive loop exited unexpectedly",
                component=self.component_key,
                call_id=session.call_id,
                error=str(exc),
                exc_info=True,
            )
        finally:
            # Only an intentional stop owns the end-of-stream sentinel. An
            # unexpected receiver exit is recoverable and must not terminate the
            # engine's dialog worker while audio sending remains active.
            if session.stopping:
                try:
                    queue.put_nowait(None)
                except asyncio.QueueFull:
                    pass
            else:
                logger.warning(
                    "Local STT result receiver stopped without stream shutdown",
                    component=self.component_key,
                    call_id=session.call_id,
                    reason=exit_reason,
                    restart_on_next_audio=True,
                )

    def _to_pcm16_16k(self, audio: bytes, fmt: str, call_id: str = "") -> bytes:
        if not audio:
            return audio
        fmt = fmt.lower()
        if fmt in STREAMING_STT_FORMAT_ALIASES:
            return audio
        if fmt in {"pcm16_8k", "pcm16-8k"}:
            state = self._resample_states.get(call_id)
            converted, state = resample_audio(audio, 8000, 16000, state=state)
            self._resample_states[call_id] = state
            return converted
        if fmt in {"mulaw8k", "ulaw8k"}:
            linear = audioop.ulaw2lin(audio, 2)
            state = self._resample_states.get(call_id)
            converted, state = resample_audio(linear, 8000, 16000, state=state)
            self._resample_states[call_id] = state
            return converted
        raise ValueError(f"Unsupported audio format '{fmt}' for local STT streaming")

    async def transcribe(
        self,
        call_id: str,
        audio_pcm16: bytes,
        sample_rate_hz: int,
        options: Dict[str, Any],
    ) -> str:
        # One-shot messages carry no request IDs: serialize the whole exchange,
        # not just sends, and acquire the session only after admission.
        lock = self._transcribe_locks.setdefault(call_id, asyncio.Lock())
        async with lock:
            if self._closed or getattr(lock, "_call_closed", False):
                raise RuntimeError("Local STT call closed before transcription admission")
            runtime_options = options or {}
            session = await self._ensure_session(call_id, runtime_options)
            try:
                if self._closed or getattr(lock, "_call_closed", False):
                    raise RuntimeError("Local STT call closed during session acquisition")
                return await self._transcribe_owned(session, call_id, audio_pcm16, sample_rate_hz, runtime_options)
            except (Exception, asyncio.CancelledError):
                # Detach before yielding; never retire a replacement connection.
                if self._sessions.get(call_id) is session:
                    self._sessions.pop(call_id, None)
                await self._retire_websocket(session.websocket)
                raise

    async def _transcribe_owned(self, session, call_id, audio_pcm16, sample_rate_hz, runtime_options) -> str:
        merged = self._compose_options(runtime_options)
        logger.debug(
            "Sending STT audio chunk",
            component=self.component_key,
            call_id=call_id,
            bytes=len(audio_pcm16),
            rate=sample_rate_hz,
        )
        payload = {
            "type": "audio",
            "mode": "stt",
            "call_id": call_id,
            "rate": sample_rate_hz,
            "data": base64.b64encode(audio_pcm16).decode("ascii"),
        }

        await self._send_json(session, payload)
        # STT should use its own response timeout
        timeout = float(merged.get("response_timeout_sec", 5.0))
        started_at = time.perf_counter()
        deadline = started_at + timeout
        partial_text = ""

        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise asyncio.TimeoutError("Local STT adapter timed out waiting for transcript")

            kind, message = await self._recv_any(session, remaining)
            if kind != "json":
                continue
            if message.get("type") != "stt_result":
                continue

            is_final = bool(message.get("is_final", not message.get("is_partial", False)))
            is_partial = bool(message.get("is_partial", not is_final))
            text = (message.get("text") or "").strip()

            if is_partial:
                if text:
                    partial_text = text
                deadline = time.perf_counter() + timeout
                logger.debug(
                    "Local STT partial received",
                    component=self.component_key,
                    call_id=call_id,
                    transcript_preview=text[:80],
                )
                continue

            transcript = text or partial_text
            latency_ms = (time.perf_counter() - started_at) * 1000.0
            logger.info(
                "Local STT transcript received",
                component=self.component_key,
                call_id=call_id,
                latency_ms=round(latency_ms, 2),
                transcript_length=len(transcript),
            )
            logger.debug(
                "Caller transcript preview", call_id=call_id,
                transcript_preview=transcript[:80],
            )
            return transcript


class LocalLLMAdapter(_LocalAdapterBase, LLMComponent):
    """# Milestone7: LLM adapter backed by the local AI server."""

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: LocalProviderConfig,
        options: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            component_key,
            app_config,
            provider_config,
            options,
            default_mode="llm",
        )

    async def generate(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> LLMResponse:
        runtime_options = options or {}
        
        try:
            session = await self._ensure_session(call_id, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to establish LLM session",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return LLMResponse(text="")  # Return empty response rather than crash

        merged = self._compose_options(runtime_options)
        logger.debug(
            "Sending LLM request",
            component=self.component_key,
            call_id=call_id,
            transcript_preview=(transcript or "")[:80],
        )
        payload = {
            "type": "llm_request",
            "call_id": call_id,
            "mode": "llm",
            "text": transcript,
            "context": context.get("messages") or context,
        }

        # Use retry logic for LLM send
        try:
            await self._send_json_with_retry(call_id, payload, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to send LLM request after retries",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return LLMResponse(text="")  # Return empty response rather than crash
        
        # Re-fetch session after potential reconnection
        session = self._sessions.get(call_id)
        if not session:
            logger.error(
                "LLM session lost after send",
                component=self.component_key,
                call_id=call_id,
            )
            return LLMResponse(text="")

        # Prefer a dedicated LLM timeout when provided (pipeline or provider level)
        timeout = float(merged.get("llm_response_timeout_sec", merged.get("response_timeout_sec", 5.0)))
        started_at = time.perf_counter()

        try:
            while True:
                try:
                    kind, message = await self._recv_any(session, timeout)
                except (ConnectionClosed, ConnectionClosedError) as exc:
                    logger.warning(
                        "LLM connection closed while waiting for response",
                        component=self.component_key,
                        call_id=call_id,
                        error=str(exc),
                    )
                    self._sessions.pop(call_id, None)
                    return LLMResponse(text="")
                except asyncio.TimeoutError:
                    logger.warning(
                        "LLM response timed out",
                        component=self.component_key,
                        call_id=call_id,
                        timeout_sec=timeout,
                    )
                    return LLMResponse(text="")
                    
                if kind != "json":
                    continue
                if message.get("type") != "llm_response":
                    continue

                response = message.get("text", "").strip()
                latency_ms = (time.perf_counter() - started_at) * 1000.0
                logger.info(
                    "Local LLM response received",
                    component=self.component_key,
                    call_id=call_id,
                    latency_ms=round(latency_ms, 2),
                    response_length=len(response),
                )
                logger.debug("Local LLM response preview", component=self.component_key, call_id=call_id, response_preview=response[:80])
                return LLMResponse(text=response)
        except Exception as exc:
            logger.error(
                "LLM receive loop failed unexpectedly",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
                exc_info=True,
            )
            return LLMResponse(text="")

    async def generate_stream(
        self,
        call_id: str,
        transcript: str,
        context: Dict[str, Any],
        options: Dict[str, Any],
    ) -> AsyncIterator[str]:
        """Stream LLM tokens from the local AI server.

        Sends an ``llm_request`` with ``stream: true`` and yields tokens as
        they arrive via ``llm_token`` messages.  Falls back to the non-streaming
        ``generate()`` path if the server doesn't support streaming.
        """
        runtime_options = options or {}

        try:
            session = await self._ensure_session(call_id, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to establish LLM streaming session",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return

        payload = {
            "type": "llm_request",
            "call_id": call_id,
            "mode": "llm",
            "text": transcript,
            "context": context.get("messages") or context,
            "stream": True,
        }

        try:
            await self._send_json_with_retry(call_id, payload, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to send LLM streaming request",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return

        session = self._sessions.get(call_id)
        if not session:
            return

        merged = self._compose_options(runtime_options)
        timeout = float(merged.get("llm_response_timeout_sec", merged.get("response_timeout_sec", 30.0)))
        started_at = time.perf_counter()

        try:
            while True:
                try:
                    kind, message = await self._recv_any(session, timeout)
                except (ConnectionClosed, ConnectionClosedError):
                    self._sessions.pop(call_id, None)
                    return
                except asyncio.TimeoutError:
                    logger.warning(
                        "LLM streaming timed out",
                        component=self.component_key,
                        call_id=call_id,
                    )
                    return

                if kind != "json":
                    continue

                msg_type = message.get("type", "")

                # Token-level streaming messages
                if msg_type == "llm_token":
                    token = message.get("token", "")
                    if token:
                        yield token
                    continue

                # Full response (end of stream or non-streaming fallback)
                if msg_type == "llm_response":
                    text = message.get("text", "").strip()
                    latency_ms = (time.perf_counter() - started_at) * 1000.0
                    logger.info(
                        "Local LLM streaming complete",
                        component=self.component_key,
                        call_id=call_id,
                        latency_ms=round(latency_ms, 2),
                    )
                    # If this is a non-streaming fallback, yield the full text
                    if text:
                        yield text
                    return

        except Exception as exc:
            logger.error(
                "LLM streaming receive failed",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
                exc_info=True,
            )


class LocalTTSAdapter(_LocalAdapterBase, TTSComponent):
    """# Milestone7: TTS adapter backed by the local AI server."""

    wideband_output_format = {
        "encoding": "linear16",
        "sample_rate": 16000,
    }

    def __init__(
        self,
        component_key: str,
        app_config: AppConfig,
        provider_config: LocalProviderConfig,
        options: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            component_key,
            app_config,
            provider_config,
            options,
            default_mode="tts",
        )

    async def synthesize(
        self,
        call_id: str,
        text: str,
        options: Dict[str, Any],
    ) -> AsyncIterator[bytes]:
        if not text:
            return  # Exit early - yields nothing (async generator)
            yield  # Unreachable but makes this an async generator
        runtime_options = options or {}
        
        # Use retry-aware session acquisition
        try:
            session = await self._ensure_session(call_id, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to establish TTS session",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return
            yield  # Unreachable but makes this an async generator

        merged = self._compose_options(runtime_options)
        output_encoding, output_rate = _tts_output_contract(merged)
        logger.debug(
            "Sending TTS request",
            component=self.component_key,
            call_id=call_id,
            text_preview=(text or "")[:80],
        )
        payload = {
            "type": "tts_request",
            "call_id": call_id,
            "mode": "tts",
            "text": text,
            "output_encoding": output_encoding,
            "output_sample_rate_hz": output_rate,
        }

        # Use retry logic for TTS send
        try:
            await self._send_json_with_retry(call_id, payload, runtime_options)
        except Exception as exc:
            logger.error(
                "Failed to send TTS request after retries",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
            )
            return
            yield  # Unreachable but makes this an async generator
        
        # Re-fetch session after potential reconnection
        session = self._sessions.get(call_id)
        if not session:
            logger.error(
                "TTS session lost after send",
                component=self.component_key,
                call_id=call_id,
            )
            return
            yield  # Unreachable

        timeout = float(merged.get("response_timeout_sec", 8.0))
        started_at = time.perf_counter()
        yielded_audio = False
        response_meta: Dict[str, Any] = {}

        try:
            while True:
                try:
                    kind, message = await self._recv_any(session, timeout)
                except (ConnectionClosed, ConnectionClosedError) as exc:
                    logger.warning(
                        "TTS connection closed while waiting for response",
                        component=self.component_key,
                        call_id=call_id,
                        error=str(exc),
                    )
                    # Remove stale session
                    self._sessions.pop(call_id, None)
                    break
                except asyncio.TimeoutError:
                    logger.warning(
                        "TTS response timed out",
                        component=self.component_key,
                        call_id=call_id,
                        timeout_sec=timeout,
                    )
                    break
                    
                if kind == "json":
                    msg_type = message.get("type")
                    if msg_type == "tts_response" and message.get("audio_data"):
                        decoded = base64.b64decode(message["audio_data"])
                        source_encoding = str(message.get("encoding") or "mulaw").strip().lower()
                        source_rate = int(message.get("sample_rate_hz") or 8000)
                        if source_encoding != output_encoding or source_rate != output_rate:
                            logger.warning(
                                "Local TTS server output did not match requested contract; converting in adapter",
                                component=self.component_key,
                                call_id=call_id,
                                source_encoding=source_encoding,
                                source_rate=source_rate,
                                target_encoding=output_encoding,
                                target_rate=output_rate,
                            )
                            decoded = _convert_tts_output(
                                decoded,
                                source_encoding,
                                source_rate,
                                output_encoding,
                                output_rate,
                            )
                        latency_ms = (time.perf_counter() - started_at) * 1000.0
                        logger.info(
                            "Local TTS response (base64) received",
                            component=self.component_key,
                            call_id=call_id,
                            latency_ms=round(latency_ms, 2),
                            bytes=len(decoded),
                        )
                        yielded_audio = True
                        yield decoded
                        break
                    if msg_type == "tts_audio":
                        response_meta = dict(message)
                        logger.debug(
                            "Local TTS metadata received",
                            component=self.component_key,
                            call_id=call_id,
                            meta=message,
                        )
                        continue
                    continue

                if kind == "binary":
                    source_encoding = str(response_meta.get("encoding") or "mulaw").strip().lower()
                    source_rate = int(response_meta.get("sample_rate_hz") or 8000)
                    if source_encoding != output_encoding or source_rate != output_rate:
                        message = _convert_tts_output(
                            message,
                            source_encoding,
                            source_rate,
                            output_encoding,
                            output_rate,
                        )
                    latency_ms = (time.perf_counter() - started_at) * 1000.0
                    logger.info(
                        "Local TTS audio chunk received",
                        component=self.component_key,
                        call_id=call_id,
                        latency_ms=round(latency_ms, 2),
                        chunk_bytes=len(message),
                    )
                    yielded_audio = True
                    yield message
                    # Assume the local server sends a single binary payload per request.
                    break
        except Exception as exc:
            logger.error(
                "TTS receive loop failed unexpectedly",
                component=self.component_key,
                call_id=call_id,
                error=str(exc),
                exc_info=True,
            )

        if not yielded_audio:
            logger.warning(
                "Local TTS returned no audio data",
                component=self.component_key,
                call_id=call_id,
            )


__all__ = [
    "LocalSTTAdapter",
    "LocalLLMAdapter",
    "LocalTTSAdapter",
]
