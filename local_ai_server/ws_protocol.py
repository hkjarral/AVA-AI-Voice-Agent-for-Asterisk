from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace

from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

from constants import DEFAULT_MODE, PROTOCOL_VERSION, SUPPORTED_MODES
from session import SessionContext


class WebSocketProtocol:
    def __init__(self, server):
        self._server = server

    async def handle_json_message(self, websocket, session: SessionContext, message: str) -> None:
        try:
            data = await asyncio.to_thread(json.loads, message) if len(message) > 64 * 1024 else json.loads(message)
        except json.JSONDecodeError:
            logging.warning("❓ Invalid JSON message received (length=%d)", len(message))
            return
        if not isinstance(data, dict):
            logging.warning("❓ JSON message must be an object")
            return

        # Protocol-version handshake: messages that declare a protocol_version are
        # validated against PROTOCOL_VERSION (single source of truth in constants).
        # On mismatch we warn loudly (once per session) but keep processing, so a
        # version skew during a rolling upgrade degrades rather than drops calls.
        raw_version = data.get("protocol_version")
        if raw_version is not None and not session.protocol_version_warned:
            try:
                client_version = int(raw_version)
            except (TypeError, ValueError):
                client_version = None
            if client_version != PROTOCOL_VERSION:
                session.protocol_version_warned = True
                logging.warning(
                    "⚠️ PROTOCOL MISMATCH - client protocol_version=%r server=%d call_id=%s; "
                    "proceeding best-effort. Upgrade both engine and local-ai-server.",
                    raw_version,
                    PROTOCOL_VERSION,
                    session.call_id,
                )

        msg_type_raw = data.get("type")
        if msg_type_raw is None:
            logging.warning("JSON payload missing 'type' (keys=%s)", sorted(data.keys()))
            return
        msg_type = (
            str(msg_type_raw)
            .replace("\x00", "")
            .strip()
            .lower()
            .replace("-", "_")
        )
        if not msg_type:
            logging.warning(
                "JSON payload has invalid 'type' (raw=%r, raw_type=%s, payload_keys=%s)",
                msg_type_raw,
                type(msg_type_raw).__name__,
                sorted(data.keys()),
            )
            return

        if msg_type == "auth":
            token = (data.get("auth_token") or data.get("token") or "").strip()
            call_id = data.get("call_id")
            if call_id:
                session.call_id = call_id
            if not self._server.ws_auth_token or token == self._server.ws_auth_token:
                session.authenticated = True
                if call_id:
                    self._server._mark_live_session(session)
                await self._server._send_json(websocket, {"type": "auth_response", "status": "ok"})
                logging.info("🔐 WS AUTH - Authenticated session call_id=%s", session.call_id)
            else:
                await self._server._send_json(
                    websocket,
                    {
                        "type": "auth_response",
                        "status": "error",
                        "message": "invalid_auth_token",
                    },
                )
                logging.warning("🔐 WS AUTH - Invalid token call_id=%s", session.call_id)
            return

        if self._server.ws_auth_token and not session.authenticated:
            await self._server._send_json(
                websocket,
                {
                    "type": "auth_response",
                    "status": "error",
                    "message": "authentication_required",
                },
            )
            logging.warning(
                "🔐 WS AUTH - Message rejected before auth type=%s call_id=%s",
                msg_type,
                session.call_id,
            )
            return

        # Full LocalProvider starts with call-scoped prompt/tool setup and a
        # greeting, without set_mode or an auth call_id. Protect that work before
        # the first caller audio frame; idle auth/status probes remain unmarked.
        call_scoped_setup = msg_type in {
            "tool_context", "tts_request", "llm_request", "llm_tool_request", "tool_result"
        } or (
            msg_type == "switch_model"
            and str(data.get("scope") or "").strip().lower() == "session"
        )
        call_id = data.get("call_id")
        if msg_type == "tool_result" and (
            session.call_stopped or (call_id and session.call_id not in ("", "unknown", call_id))
        ):
            # Late results carry their originating call ID. They cannot claim
            # a reusable connection or cancel the current caller's response.
            return
        if call_scoped_setup and isinstance(call_id, str) and call_id.strip():
            session.call_stopped = False
            self._server._mark_live_session(session)
            if msg_type in {"tts_request", "llm_request", "tool_result"}:
                # Bind synchronously so an immediately following stop targets
                # this pending output even before its coroutine first runs.
                session.call_id = call_id

        if msg_type == "set_mode":
            session.call_stopped = False
            self._server._mark_live_session(session)
            requested = data.get("mode", DEFAULT_MODE)
            if requested in SUPPORTED_MODES:
                session.mode = requested
                logging.info("Session mode updated to %s", session.mode)
            else:
                logging.warning("Unsupported mode requested: %s", requested)
            call_id = data.get("call_id")
            if call_id:
                session.call_id = call_id
            self._server._apply_tts_output_preferences(
                session,
                data,
                reset_if_missing=True,
            )
            for key, minimum, maximum in (
                ("segment_energy_threshold", 0, 32767),
                ("segment_silence_ms", 100, 5000),
            ):
                raw_value = data.get(key)
                if raw_value is None:
                    # A repeated set_mode message without an override restores
                    # the documented server-default behavior for this session.
                    setattr(session, f"stt_{key}", None)
                    continue
                if type(raw_value) is not int or not minimum <= raw_value <= maximum:
                    logging.warning(
                        "Ignoring invalid Local STT session option %s=%r call_id=%s",
                        key,
                        raw_value,
                        session.call_id,
                    )
                    setattr(session, f"stt_{key}", None)
                    continue
                setattr(session, f"stt_{key}", raw_value)
            await self._server._send_json(
                websocket,
                {
                    "type": "mode_ready",
                    "mode": session.mode,
                    "call_id": session.call_id,
                    "segment_energy_threshold": session.stt_segment_energy_threshold,
                    "segment_silence_ms": session.stt_segment_silence_ms,
                    "output_encoding": session.tts_output_encoding,
                    "output_sample_rate_hz": session.tts_output_sample_rate_hz,
                },
            )
            return

        if msg_type == "audio":
            self._server._mark_live_session(session)
            self._server._apply_tts_output_preferences(session, data)
            await self._server._handle_audio_payload(websocket, session, data)
            return

        if msg_type == "transcribe_request":
            await self._server._handle_transcribe_request(websocket, data)
            return

        if msg_type == "barge_in":
            call_id = data.get("call_id")
            previous_call_id = session.call_id
            stop_session = str(data.get("reason") or "").strip().lower() == "stop_session"
            if call_id and previous_call_id not in ("", "unknown", call_id):
                # A delayed control must never tear down a replacement call.
                await self._server._send_json(websocket, {
                    "type": "barge_in_ack", "status": "ok", "call_id": call_id,
                    "request_id": data.get("request_id"),
                })
                return
            if call_id:
                session.call_id = call_id
            cancel_reason = "stop_session" if stop_session else "barge_in"
            suppression_reason = "engine_stop_session" if stop_session else "engine_barge_in"
            self._server._cancel_session_response_tasks(session, reason=cancel_reason)
            if not stop_session:
                session.stt_barge_generation += 1
            if not stop_session and bool(data.get("rollback_assistant", False)):
                self._server._rollback_interrupted_exchange(session)
            self._server._clear_whisper_stt_suppression(
                session, reason=suppression_reason
            )
            if stop_session:
                session.call_stopped = True
                # This socket may be used again, even with the same call ID.
                if session.stt_audio_owner is not None:
                    self._server._reset_stt_session(session)
                self._server._release_live_session(session)
            await self._server._send_json(
                websocket,
                {
                    "type": "barge_in_ack",
                    "status": "ok",
                    "call_id": session.call_id,
                    "request_id": data.get("request_id"),
                },
            )
            return

        if msg_type == "tts_request":
            self._server._apply_tts_output_preferences(session, data)
            self._server._start_session_response_task(
                session,
                self._server._handle_tts_request(websocket, session, data),
                reason="tts-request",
            )
            return

        if msg_type == "llm_request":
            self._server._start_session_response_task(
                session,
                self._server._handle_llm_request(websocket, session, data),
                reason="llm-request",
            )
            return

        if msg_type == "llm_tool_request":
            await self._server._handle_llm_tool_request(websocket, session, data)
            return

        if msg_type == "tool_context":
            await self._server._handle_tool_context(websocket, session, data)
            return

        if msg_type == "tool_result":
            self._server._apply_tts_output_preferences(session, data)
            self._server._start_session_response_task(
                session,
                self._server._handle_tool_result(websocket, session, data),
                reason="tool-result",
            )
            return

        if msg_type == "reload_models":
            logging.info("🔄 RELOAD REQUEST - Hot reloading all models...")
            await self._server.reload_models()
            await self._server._send_json(
                websocket,
                {
                    "type": "reload_response",
                    "status": "success",
                    "message": "All models reloaded successfully",
                },
            )
            return

        if msg_type == "reload_llm":
            logging.info("🔄 LLM RELOAD REQUEST - Hot reloading LLM with optimizations...")
            requested_path = data.get("llm_model_path") or data.get("model_path")
            if requested_path:
                self._server.config = replace(self._server.config, llm_model_path=requested_path)
                self._server._apply_config(self._server.config)
            await self._server.reload_llm_only()
            await self._server._send_json(
                websocket,
                {
                    "type": "reload_response",
                    "status": "success",
                    "message": (
                        "LLM model reloaded with optimizations (ctx="
                        f"{self._server.llm_context}, batch={self._server.llm_batch}, temp={self._server.llm_temperature}, "
                        f"max_tokens={self._server.llm_max_tokens})"
                    ),
                },
            )
            return

        if msg_type == "switch_model":
            logging.info("🔄 MODEL SWITCH REQUEST - Switching model configuration...")
            if str(data.get("scope") or "").strip().lower() == "session":
                call_id = str(data.get("call_id") or session.call_id or "unknown").strip()
                request_id = data.get("request_id")
                llm_config = data.get("llm_config") if isinstance(data.get("llm_config"), dict) else {}
                if "system_prompt" not in llm_config:
                    response = {
                        "type": "switch_response",
                        "status": "error",
                        "message": "session-scoped switch requires llm_config.system_prompt",
                        "scope": "session",
                        "call_id": call_id,
                        "request_id": request_id,
                    }
                else:
                    if session.prompt_context_call_id != call_id:
                        session.llm_messages.clear()
                        session.llm_user_turns.clear()
                    session.call_id = call_id
                    session.system_prompt = str(llm_config.get("system_prompt") or "").strip()
                    session.prompt_context_call_id = call_id
                    response = {
                        "type": "switch_response",
                        "status": "success",
                        "message": "Session system prompt synchronized",
                        "scope": "session",
                        "call_id": call_id,
                        "request_id": request_id,
                        "changed": ["system_prompt"],
                    }
                    logging.info(
                        "🧠 SESSION PROMPT - synchronized call_id=%s chars=%d",
                        call_id,
                        len(session.system_prompt),
                    )
                await self._server._send_json(websocket, response)
                return
            try:
                response = await self._server.model_manager.switch_model(data)
            except Exception as exc:
                logging.error("❌ Model switch failed: %s", exc)
                response = {"type": "switch_response", "status": "error", "message": str(exc)}
            if isinstance(response, dict):
                response.setdefault("request_id", data.get("request_id"))
            await self._server._send_json(websocket, response)
            return

        if msg_type == "status":
            await self._server._send_json(websocket, self._server.model_manager.status())
            return

        if msg_type == "capabilities":
            await self._server._send_json(
                websocket,
                {
                    "type": "capabilities_response",
                    "capabilities": self._server.model_manager.capabilities(),
                },
            )
            return

        if msg_type == "backends":
            from backends import load_builtin_backends
            from backends.registry import STT_REGISTRY, TTS_REGISTRY, LLM_REGISTRY
            load_builtin_backends()
            await self._server._send_json(
                websocket,
                {
                    "type": "backends_response",
                    "stt": STT_REGISTRY.info(),
                    "tts": TTS_REGISTRY.info(),
                    "llm": LLM_REGISTRY.info(),
                },
            )
            return

        if msg_type == "backend_schema":
            backend_type = data.get("backend_type", "").strip().lower()
            backend_name = data.get("backend_name", "").strip().lower()
            from backends import load_builtin_backends
            from backends.registry import STT_REGISTRY, TTS_REGISTRY, LLM_REGISTRY
            load_builtin_backends()
            registry_map = {"stt": STT_REGISTRY, "tts": TTS_REGISTRY, "llm": LLM_REGISTRY}
            registry = registry_map.get(backend_type)
            if not registry:
                await self._server._send_json(
                    websocket,
                    {"type": "backend_schema_response", "error": f"Unknown backend type: {backend_type}"},
                )
                return
            cls = registry.get(backend_name)
            if not cls:
                await self._server._send_json(
                    websocket,
                    {"type": "backend_schema_response", "error": f"Unknown backend: {backend_name}"},
                )
                return
            try:
                schema = cls.config_schema()
                available = cls.is_available()
            except Exception as e:
                schema = {}
                available = False
            await self._server._send_json(
                websocket,
                {
                    "type": "backend_schema_response",
                    "backend_type": backend_type,
                    "backend_name": backend_name,
                    "schema": schema,
                    "available": available,
                },
            )
            return

        logging.warning("❓ Unknown message type: raw=%r normalized=%s", msg_type_raw, msg_type)

    async def handle_binary_message(self, websocket, session: SessionContext, message: bytes) -> None:
        if self._server.ws_auth_token and not session.authenticated:
            await self._server._send_json(
                websocket,
                {
                    "type": "auth_response",
                    "status": "error",
                    "message": "authentication_required",
                },
            )
            logging.warning(
                "🔐 WS AUTH - Dropping binary audio before auth call_id=%s bytes=%d",
                session.call_id,
                len(message),
            )
            return
        logging.info("🎵 AUDIO INPUT - Received binary audio: %s bytes", len(message))
        self._server._mark_live_session(session)
        await self._server._handle_audio_payload(
            websocket,
            session,
            data={"mode": session.mode},
            incoming_bytes=message,
        )

    async def handler(self, websocket):
        logging.info("🔌 Client connected: %s", websocket.remote_address)

        bind_host = self._server.config.ws_host
        is_remote_bind = bind_host not in ("127.0.0.1", "localhost", "::1")
        if is_remote_bind and not self._server.ws_auth_token:
            logging.error(
                "🚨 SECURITY: Rejecting connection - server bound to %s but LOCAL_WS_AUTH_TOKEN not set",
                bind_host,
            )
            await websocket.close(
                1008, "Server misconfigured: auth token required for remote access"
            )
            return

        session = SessionContext()
        try:
            async for message in websocket:
                if isinstance(message, bytes):
                    await self.handle_binary_message(websocket, session, message)
                else:
                    await self.handle_json_message(websocket, session, message)
        except ConnectionClosedError:
            logging.debug("🔌 Client disconnected (no close frame)")
        except ConnectionClosedOK:
            logging.debug("🔌 Client disconnected normally")
        except Exception as exc:
            logging.error("❌ WebSocket handler error: %s", exc, exc_info=True)
        finally:
            session.closed = True
            self._server._release_live_session(session)
            self._server._cancel_session_response_tasks(session, reason="connection_closed")
            try:
                await self._server._flush_sherpa_offline_trailing(websocket, session)
            except Exception:
                logging.debug("Failed sherpa trailing flush", exc_info=True)
            try:
                await self._server._flush_tone_trailing(websocket, session)
            except Exception:
                logging.debug("Failed tone trailing flush", exc_info=True)
            finally:
                self._server._reset_stt_session(session)
                logging.debug("🔌 Connection closed: %s", websocket.remote_address)
