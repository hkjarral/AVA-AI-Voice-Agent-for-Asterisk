"""
xAI Grok Voice Agent realtime provider implementation.

The default telephony path forwards 8 kHz μ-law caller audio to xAI and
requests 24 kHz PCM16 assistant audio for conversion to the Asterisk target.
Grok uses nested audio formats in session.update and emits text-delta aliases.

# SYNC-WITH-OPENAI-REALTIME: This module is a structural sibling of
# src/providers/openai_realtime.py. Bug fixes to shared logic (barge-in, audio
# gating, reconnect, tool roundtrip) should be considered for both files.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import time
import uuid
import audioop
from functools import partial
from typing import Any, Dict, Optional, List, Literal

import websockets
from .connection_recovery import connect_with_recovery
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

from structlog import get_logger
from prometheus_client import Gauge, Info

from .realtime_stage import RealtimeStageTurn
from .base import AIProviderInterface, ProviderCapabilities
from src.core.transcript_log import append_history
from ..audio import (
    convert_pcm16le_to_target_format,
    mulaw_to_pcm16le,
    resample_audio,
    resolve_output_resampler_policy,
)
from ..config import GrokProviderConfig
from ..utils.voice_catalog import GROK_BUILTIN_IDS

# Tool calling support
from src.tools.registry import tool_registry
from src.tools.adapters.grok import GrokToolAdapter
from src.tools.execution_history import record_in_call_tool_result
from src.tools.telephony.hangup_policy import text_contains_marker_word

logger = get_logger(__name__)


# Names used by the current nested session format and older realtime sessions.
_GROK_AUDIO_CODECS = {
    "audio/pcm": "pcm16", "pcm16": "pcm16", "linear16": "pcm16", "slin": "pcm16", "slin16": "pcm16",
    "audio/pcmu": "g711_ulaw", "g711_ulaw": "g711_ulaw", "ulaw": "g711_ulaw", "mulaw": "g711_ulaw", "mu-law": "g711_ulaw",
    "audio/pcma": "g711_alaw", "g711_alaw": "g711_alaw", "alaw": "g711_alaw",
}


def _log_provider_task_exception(task: asyncio.Task) -> None:
    """Done-callback: log exceptions from fire-and-forget provider tasks."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        logger.error("Provider background task failed", task_name=task.get_name(), error=str(exc), exc_info=exc)


_COMMIT_INTERVAL_SEC = 0.2
_KEEPALIVE_INTERVAL_SEC = 15.0

_GROK_ASSUMED_OUTPUT_RATE = Gauge(
    "ai_agent_grok_assumed_output_sample_rate_hz",
    "Configured Grok Voice Agent output sample rate per call",
)
_GROK_PROVIDER_OUTPUT_RATE = Gauge(
    "ai_agent_grok_provider_output_sample_rate_hz",
    "Provider-advertised Grok Voice Agent output sample rate per call",
)
_GROK_MEASURED_OUTPUT_RATE = Gauge(
    "ai_agent_grok_measured_output_sample_rate_hz",
    "Measured Grok Voice Agent output sample rate per call",
)
_GROK_SESSION_AUDIO_INFO = Info(
    "ai_agent_grok_session_audio",
    "Grok Voice Agent session audio format assumptions and provider acknowledgements",
)


class GrokProvider(AIProviderInterface):
    """
    Grok Voice Agent provider using server-side WebSocket transport.

    Lifecycle:
    1. start_session(call_id) -> establishes WebSocket session.
    2. send_audio(bytes) -> converts inbound AudioSocket frames to PCM16 24 kHz,
       base64-encodes, and streams via input_audio_buffer.
    3. Provider output deltas are decoded, resampled to AudioSocket format, and
       emitted as AgentAudio / AgentAudioDone events.
    4. stop_session() -> closes the WebSocket and cancels background tasks.
    """
    transcript_capability = "finals"

    _GREETING_QUIET_SECONDS = 1.0
    _GREETING_RECOVERY_SECONDS = 6.0

    def __init__(
        self,
        config: GrokProviderConfig,
        on_event,
        gating_manager=None,
        provider_key: str = "grok",
    ):
        super().__init__(on_event)
        self.set_provider_identity(provider_key=provider_key, provider_kind="grok")
        self.provider_key: str = provider_key
        self.config = config
        self._session_started_ts: float = 0.0  # for the long-session warning
        self._session_warned_long_session: bool = False
        self.websocket: Optional[ClientConnection] = None
        self._receive_task: Optional[asyncio.Task] = None
        self._keepalive_task: Optional[asyncio.Task] = None
        self._send_lock = asyncio.Lock()

        self._call_id: Optional[str] = None
        self._session_voice: Optional[str] = None  # Per-call voice override from agent/context
        self._pending_response: bool = False
        self._stage_buffer_purpose = None
        self._stage_turn = RealtimeStageTurn()
        self._current_response_id: Optional[str] = None  # Track active response for cancellation
        # xAI can finish generating audio well before telephony playback drains.  Retain
        # the latest assistant audio item after response.done so a later caller
        # interruption can truncate conversation history at the point actually played.
        self._assistant_audio_item_id: Optional[str] = None
        self._assistant_audio_content_index: int = 0
        self._assistant_audio_response_id: Optional[str] = None
        # Local telephony VAD can detect a caller before xAI server VAD does.  Once
        # that happens, quarantine remaining deltas from the interrupted response
        # until xAI creates the replacement response.
        self._drop_output_until_next_response: bool = False
        self._greeting_response_id: Optional[str] = None  # Track greeting to protect from barge-in
        self._greeting_completed = True  # False only while an explicit greeting is outstanding.
        self._greeting_retry_task: Optional[asyncio.Task] = None  # One attempt per call.
        self._caller_speaking = False
        self._last_created_response_id = None
        self._last_greeting_vad_edge = 0.0
        # Debounce engine-level barge-in signals (prevents flush storms).
        self._last_barge_in_emit_ts: float = 0.0
        self._farewell_response_id: Optional[str] = None  # Track farewell response for hangup
        self._hangup_after_response: bool = False  # Flag to trigger hangup after next response
        self._farewell_timeout_task: Optional[asyncio.Task] = None  # Timeout fallback for hangup
        self._greeting_vad_task: Optional[asyncio.Task] = None
        # End-of-call fallback: track last user transcript so we can detect
        # "user said goodbye + assistant said goodbye but didn't invoke hangup_call"
        # and arm session.cleanup_after_tts to hangup once audio finishes.
        self._last_final_user_text: str = ""
        self._hangup_fallback_armed: bool = False
        self._background_tasks: set[asyncio.Task] = set()
        self._in_audio_burst: bool = False
        # Track whether ANY audio was emitted during a given response (response_id -> bool).
        # _in_audio_burst is only "currently emitting", and is often false by response.done.
        self._audio_seen_response_ids: set[str] = set()
        # Per-response "done" events. A function_call handler must wait for its parent response's
        # response.done before submitting function_call_output, otherwise Grok may reject the
        # output with invalid_tool_call_id ("Tool call ID ... not found in conversation") — which
        # in turn causes the LLM to retry and duplicate side-effectful tool calls (e.g. creating
        # multiple calendar events). See _handle_function_call() for the wait logic.
        self._response_done_events: dict[str, asyncio.Event] = {}
        # Recently-observed function_call IDs (call_id -> monotonic timestamp). Used by the
        # top-level error handler to decide whether an "invalid_tool_call_id" from the server
        # refers to a known-benign race we just waited through (downgrade to warning) or to
        # a call_id we don't recognize — which would indicate something actually went wrong
        # (missed sentinel, reconnect-dropped output, timeout fallback) and must stay at
        # ERROR level so it's visible in logs/metrics.
        self._recent_tool_call_ids: dict[str, float] = {}
        self._recent_tool_call_id_ttl_s: float = 30.0
        # For farewells, wait for output_audio.done before emitting HangupReady to avoid cutting off speech.
        self._farewell_waiting_for_audio_done: bool = False
        self._response_audio_start_time: Optional[float] = None  # Track when audio started for interruption cooldown
        self._min_response_time_before_interrupt: float = 2.5  # Minimum seconds of audio before allowing interruption (increased for farewells)
        self._first_output_chunk_logged: bool = False
        self._closing: bool = False
        self._closed: bool = False

        self._input_resample_state: Optional[tuple] = None
        self._output_resample_state: Optional[tuple] = None
        self._output_resampler_environment_variable = "AAVA_GROK_OUTPUT_RESAMPLER"
        configured_output_resampler, output_resampler_source = (
            resolve_output_resampler_policy(
                profile_mode="linear",
                provider_mode=getattr(config, "output_resampler", "inherit"),
                environment_mode=os.getenv(
                    self._output_resampler_environment_variable
                ),
            )
        )
        if output_resampler_source.endswith("invalid-fallback"):
            logger.warning(
                "Invalid Grok output resampler; using compatibility default",
                source=output_resampler_source,
                fallback="linear",
            )
        self._output_resampler_mode = configured_output_resampler
        self._output_resampler_source = output_resampler_source
        self._output_resampler_logged = False
        self._assistant_transcript_buffers: Dict[str, str] = {}
        self._input_info_logged: bool = False
        self._allowed_tools: Optional[List[str]] = None
        
        # Turn latency tracking (Milestone 21 - Call History)
        self._turn_start_time: Optional[float] = None
        self._turn_first_audio_received: bool = False
        self._session_store = None  # Set via engine for latency tracking
        # Aggregate provider-rate PCM16 bytes (24 kHz default) and commit in >=100ms chunks
        self._pending_audio_provider_rate: bytearray = bytearray()
        
        # Audio gating for echo prevention
        self._gating_manager = gating_manager
        if self._gating_manager:
            logger.info("🎛️ Audio gating enabled for Grok Voice Agent (echo prevention)")
        else:
            logger.debug("Audio gating not available for Grok Voice Agent")
        self._last_commit_ts: float = 0.0
        # Serialize append/commit to avoid empty commits from races
        self._audio_lock: asyncio.Lock = asyncio.Lock()
        self._provider_output_format = _GROK_AUDIO_CODECS.get((config.output_encoding or "").lower(), "pcm16")
        self._provider_reported_output_rate: Optional[int] = None
        self._output_meter_start_ts: float = 0.0
        self._output_meter_last_log_ts: float = 0.0
        self._output_meter_bytes: int = 0
        self._output_rate_warned: bool = False
        self._active_output_sample_rate_hz: Optional[float] = (
            float(self.config.output_sample_rate_hz) if getattr(self.config, "output_sample_rate_hz", None) else None
        )
        self._session_output_bytes_per_sample: int = 2
        # Output format acknowledgment flag: only enable μ-law pass-through after server ACK
        self._outfmt_acknowledged: bool = False
        # Heuristic inference state when provider does not ACK output format
        self._inference_logged: bool = False
        # Egress pacing and buffering (telephony cadence)
        self._egress_pacer_enabled: bool = bool(getattr(config, "egress_pacer_enabled", True))
        try:
            self._egress_pacer_warmup_ms: int = int(getattr(config, "egress_pacer_warmup_ms", 320))
        except Exception:
            self._egress_pacer_warmup_ms = 320
        self._outbuf: bytearray = bytearray()
        self._pacer_task: Optional[asyncio.Task] = None
        self._pacer_running: bool = False
        self._pacer_start_ts: float = 0.0
        self._pacer_underruns: int = 0
        self._pacer_lock: asyncio.Lock = asyncio.Lock()
        self._fallback_pcm24k_done: bool = False
        self._reconnect_task: Optional[asyncio.Task] = None

        # Tool calling support
        self.tool_adapter = GrokToolAdapter(tool_registry)
        logger.info("🛠️  Grok Voice Agent provider initialized with tool support")

        try:
            if self.config.input_encoding:
                self.config.input_encoding = self.config.input_encoding.strip()
        except Exception:
            pass

    def describe_alignment(
        self,
        *,
        audiosocket_format: str,
        streaming_encoding: str,
        streaming_sample_rate: int,
    ) -> List[str]:
        issues: List[str] = []
        inbound_enc = (self.config.input_encoding or "slin16").lower()
        inbound_rate = int(self.config.input_sample_rate_hz or 0)
        target_enc = (self.config.target_encoding or "ulaw").lower()
        target_rate = int(self.config.target_sample_rate_hz or 0)

        def _class(enc: str) -> str:
            e = (enc or "").lower()
            if e in ("ulaw", "mulaw", "g711_ulaw", "mu-law"):
                return "ulaw"
            if e in ("slin", "slin16", "linear16", "pcm16", "pcm"):
                return "pcm16"
            return e

        # Check inbound encoding vs AudioSocket
        # NOTE: Intentional transcoding (slin ↔ ulaw) is supported - system handles conversion
        if inbound_enc in ("slin16", "linear16", "pcm16") and _class(audiosocket_format) == "ulaw":
            issues.append(
                "Grok inbound encoding is PCM16 but AudioSocket format is μ-law; set audiosocket.format=slin16 "
                "or change grok.input_encoding to ulaw."
            )
        elif inbound_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law") and _class(audiosocket_format) == "ulaw":
            # Perfect alignment: both ulaw
            pass
        elif inbound_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law") and _class(audiosocket_format) in ("pcm16",):
            # Intentional transcoding: AudioSocket PCM → Provider μ-law (system handles this)
            pass
        elif inbound_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law") and _class(audiosocket_format) != "ulaw":
            # Only warn if it's not a supported transcoding path
            if audiosocket_format not in ("slin", "slin16", "linear16", "pcm16"):
                issues.append(
                    f"Grok inbound encoding {inbound_enc} does not match audiosocket.format={audiosocket_format}."
                )
        if inbound_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law") and inbound_rate and inbound_rate != 8000:
            issues.append(
                f"Grok inbound μ-law sample rate is {inbound_rate} Hz; μ-law transport should be 8000 Hz."
            )

        # Check target encoding vs streaming manager output
        # NOTE: Intentional transcoding is supported - streaming manager transcodes provider output to target
        if _class(target_enc) == _class(streaming_encoding):
            # Perfect alignment
            pass
        elif _class(target_enc) == "ulaw" and _class(streaming_encoding) == "pcm16":
            # Intentional transcoding: Provider outputs PCM → Streaming manager transcodes to μ-law
            pass
        elif _class(target_enc) == "pcm16" and _class(streaming_encoding) == "ulaw":
            # Intentional transcoding: Provider outputs μ-law → Streaming manager transcodes to PCM
            pass
        else:
            # Warn only for unexpected mismatches
            issues.append(
                f"Grok target_encoding={target_enc} but streaming manager emits {streaming_encoding}."
            )
        if target_rate and target_rate != streaming_sample_rate:
            issues.append(
                f"Grok target_sample_rate_hz={target_rate} but streaming sample rate is {streaming_sample_rate}."
            )

        provider_rate = int(self.config.provider_input_sample_rate_hz or 0)
        provider_enc = (getattr(self.config, "provider_input_encoding", None) or "linear16").lower()
        if provider_rate:
            if provider_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law", "alaw", "g711_alaw") and provider_rate != 8000:
                issues.append(
                    f"Grok provider_input_sample_rate_hz={provider_rate}; G.711 (μ-law/a-law) should be 8000 Hz."
                )
            elif provider_enc in ("slin16", "linear16", "pcm16"):
                # Telephony deployments commonly run an internal 16 kHz PCM pipeline; 24 kHz PCM is also supported.
                # Only warn when configured to an unusual PCM rate.
                if provider_rate not in (16000, 24000):
                    issues.append(
                        f"Grok provider_input_sample_rate_hz={provider_rate}; for PCM16 use 16000 Hz (telephony) or 24000 Hz (wideband)."
                    )

        return issues

    @property
    def supported_codecs(self):
        fmt = (self.config.target_encoding or "ulaw").lower()
        return [fmt]

    # P1: Static capability hints for Transport Orchestrator
    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            # Audio format capabilities
            input_encodings=["ulaw", "linear16"],
            input_sample_rates_hz=[8000, 16000, 24000],
            # Output depends on session.update and downstream target; we advertise both
            output_encodings=["mulaw", "pcm16"],
            output_sample_rates_hz=[8000, 16000, 24000],
            preferred_chunk_ms=20,
            can_negotiate=False,  # Uses static session.update config, not runtime ACK
            # Provider type and audio processing capabilities
            is_full_agent=True,  # Full bidirectional agent (not pipeline component)
            has_native_vad=True,  # Grok Voice Agent has server-side VAD (turn detection)
            has_native_barge_in=True,  # Handles interruptions via cancel_response
            has_native_aec=False,  # AEC only available on client-side WebRTC paths, not server-side WebSocket
            requires_continuous_audio=True,  # Needs continuous audio for server-side VAD
            wideband_input_encoding="linear16",
            wideband_input_sample_rate_hz=16000,
            wideband_output_encoding="pcm16",
            wideband_output_sample_rate_hz=16000,
        )
    
    def _ack_audio_format(self, session: Dict[str, Any], direction: str) -> tuple[Optional[str], Optional[int]]:
        audio = session.get("audio")
        channel = audio.get(direction) if isinstance(audio, dict) else None
        fmt = channel.get("format") if isinstance(channel, dict) else None
        if fmt is None:
            fmt = session.get(f"{direction}_audio_format")
        encoding = self._extract_encoding(fmt)
        rate = self._extract_sample_rate(fmt)
        if rate not in (8000, 16000, 22050, 24000, 32000, 44100, 48000):
            rate = None
        # Only PCM has a configurable sample rate in xAI's session schema.
        if encoding is None and rate is not None:
            encoding = "audio/pcm"
        return _GROK_AUDIO_CODECS.get(encoding), rate

    def _set_output_format(self, codec: str, rate: int, *, acknowledged: bool) -> None:
        if (codec, rate) != (self._provider_output_format, self._active_output_sample_rate_hz):
            self._output_resample_state = None
            self._output_resampler_logged = False
            self._provider_reported_output_rate = None
            self._reset_output_meter()
        self._provider_output_format = codec
        self._active_output_sample_rate_hz = rate
        self._session_output_bytes_per_sample = 2 if codec == "pcm16" else 1
        self._outfmt_acknowledged = acknowledged

    def _ack_output_rate(self, codec: str, reported_rate: Optional[int]) -> int:
        if codec in ("g711_ulaw", "g711_alaw"):
            return 8000
        if reported_rate:
            return reported_rate
        # Some legacy acknowledgements name PCM without a rate. Keep the
        # requested/negotiated PCM rate, including a mid-call format update.
        if codec == self._provider_output_format and self._active_output_sample_rate_hz:
            return int(self._active_output_sample_rate_hz)
        return 24000

    def parse_ack(self, event_data: Dict[str, Any]) -> Optional[ProviderCapabilities]:
        if event_data.get("type") != "session.updated":
            return None
        try:
            session = event_data.get("session") or {}
            input_codec, input_rate = self._ack_audio_format(session, "input")
            output_codec, output_rate = self._ack_audio_format(session, "output")
            names = {"pcm16": "linear16", "g711_ulaw": "mulaw", "g711_alaw": "alaw"}
            input_codec = input_codec or _GROK_AUDIO_CODECS.get(self.config.provider_input_encoding, "pcm16")
            input_enc = names[input_codec]
            output_codec = output_codec or self._provider_output_format
            output_enc = names[output_codec]
            input_rate = (input_rate or self.config.provider_input_sample_rate_hz) if input_codec == "pcm16" else 8000
            output_rate = self._ack_output_rate(output_codec, output_rate)
            return ProviderCapabilities(
                input_encodings=[input_enc],
                input_sample_rates_hz=[input_rate],
                output_encodings=[output_enc],
                output_sample_rates_hz=[output_rate],
                preferred_chunk_ms=20,
                can_negotiate=False,  # ACK confirmed static session configuration
            )
        except Exception as exc:
            logger.warning(
                "Failed to parse Grok session.updated event",
                call_id=self._call_id,
                error=str(exc),
            )
            return None

    async def start_session(self, call_id: str, context: Optional[Dict[str, Any]] = None):
        self._handoff_evidence.reset(call_id)
        if not self.config.api_key:
            raise ValueError("Grok Voice Agent provider requires XAI_API_KEY (or per-instance api_key_file)")

        await self.stop_session()
        self._call_id = call_id
        self._stage_buffer_purpose = None
        self._stage_turn = RealtimeStageTurn()
        self._greeting_completed = True
        self._greeting_response_id = None
        self._greeting_retry_task = None
        self._caller_speaking = False
        self._last_created_response_id = None
        self._last_greeting_vad_edge = 0.0
        self._last_final_user_text = ""
        self._current_response_id = None
        self._pending_response = False
        self._in_audio_burst = False
        self._first_output_chunk_logged = False
        self._input_resample_state = None
        self._output_resample_state = None
        self._output_resampler_logged = False
        self._assistant_transcript_buffers.clear()
        self._closing = False
        self._closed = False
        self._session_started_ts = time.monotonic()
        self._session_warned_long_session = False

        # Initialize session ACK mechanism (similar to Deepgram pattern)
        self._session_ack_event = asyncio.Event()
        self._outfmt_acknowledged = False
        # Per-call tool allowlist (contexts are the source of truth):
        # - [] => no tools
        # - ["hangup_call", ...] => allowlisted tools
        # Missing/None is treated as [] for safety.
        if context and "tools" in context:
            self._allowed_tools = list(context.get("tools") or [])
        else:
            self._allowed_tools = []

        self._set_session_voice_from_context(context)

        self._reset_output_meter()

        url = self._build_ws_url()
        headers = [
            ("Authorization", f"Bearer {self.config.api_key}"),
        ]

        logger.info("Connecting to Grok Voice Agent", url=url, call_id=call_id, provider_key=self.provider_key)
        try:
            self.websocket = await connect_with_recovery(
                lambda timeout: websockets.connect(url, additional_headers=headers, open_timeout=timeout),
                self.config, provider=self.provider_event_name(), call_id=call_id,
            )
        except Exception:
            logger.error("Failed to connect to Grok Voice Agent", call_id=call_id, provider_key=self.provider_key, exc_info=True)
            raise

        # CRITICAL FIX: Wait for session.created before configuring (per xAI docs)
        # "The server sends session.created as the first inbound message.
        # session.update sent before session.created is ignored."
        logger.debug("Waiting for session.created from Grok...", call_id=call_id)
        try:
            first_message = await asyncio.wait_for(
                self.websocket.recv(),
                timeout=5.0
            )
            first_event = json.loads(first_message)
            
            if first_event.get("type") == "session.created":
                session_data = first_event.get("session", {})
                logger.info(
                    "✅ Received session.created - session ready",
                    call_id=call_id,
                    session_id=session_data.get("id"),
                    model=session_data.get("model"),
                )
            else:
                logger.warning(
                    "Unexpected first event (expected session.created)",
                    call_id=call_id,
                    event_type=first_event.get("type")
                )
        except asyncio.TimeoutError:
            logger.error(
                "Timeout waiting for session.created",
                call_id=call_id
            )
            raise RuntimeError("Grok did not send session.created within 5s")
        except Exception as exc:
            logger.error(
                "Error receiving session.created",
                call_id=call_id,
                error=str(exc),
                exc_info=True
            )
            raise

        # NOW send session configuration (server is ready)
        await self._send_session_update()
        self._log_session_assumptions()
        
        # Start receive loop FIRST - this is required to receive ACK events!
        # Previous bug: We waited for ACK but the receive loop wasn't running yet,
        # so we always timed out. Now we start the loop first, then wait briefly.
        self._receive_task = asyncio.create_task(self._receive_loop())
        self._keepalive_task = asyncio.create_task(self._keepalive_loop())
        
        # Brief wait for session.updated ACK - now receive loop can process it
        # Per Grok Voice Agent docs, session config must be applied before response.create
        try:
            logger.debug("Waiting for Grok session.updated ACK before greeting...", call_id=call_id)
            await asyncio.wait_for(self._session_ack_event.wait(), timeout=2.0)  # Short timeout - ACK arrives fast now
            logger.info(
                "✅ Grok session.updated ACK received - session configured",
                call_id=call_id,
                acknowledged=self._outfmt_acknowledged,
                output_format=self._provider_output_format,
                sample_rate=self._active_output_sample_rate_hz,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "⚠️ Grok session.updated ACK timeout - proceeding anyway",
                call_id=call_id,
                note="Session may not be fully configured"
            )
        
        # NOW send greeting after session is configured
        try:
            if (self.config.greeting or "").strip():
                logger.info("Sending explicit greeting (after session ACK)", call_id=call_id)
                await self._send_explicit_greeting()
            else:
                await self._ensure_response_request()
        except Exception:
            logger.debug("Initial response.create request failed", call_id=call_id, exc_info=True)

        # Reset egress pacer state at session start
        try:
            async with self._pacer_lock:
                self._outbuf.clear()
            self._pacer_running = False
            self._pacer_start_ts = 0.0
            self._pacer_underruns = 0
            self._fallback_pcm24k_done = False
            if self._pacer_task and not self._pacer_task.done():
                self._pacer_task.cancel()
        except Exception:
            logger.debug("Failed to reset pacer state on session start", exc_info=True)

        logger.info("Grok Voice Agent session established", call_id=call_id)

    async def send_audio(self, audio_chunk: bytes, sample_rate: int = None, encoding: str = None):
        """Send audio to Grok Voice Agent API.
        
        Args:
            audio_chunk: Audio data bytes
            sample_rate: Source sample rate (if provided by engine)
            encoding: Source encoding format (if provided by engine)
        
        Engine provides explicit encoding/sample_rate when available.
        Falls back to config-based conversion for backward compatibility.
        """
        if not audio_chunk:
            return
        if not self.websocket or self.websocket.state.name != "OPEN":
            logger.debug("Dropping inbound audio: websocket not ready", call_id=self._call_id)
            return

        try:
            # Log input codec/config once for diagnosis
            if not self._input_info_logged:
                try:
                    logger.info(
                        "Grok input config",
                        call_id=self._call_id,
                        input_encoding=self.config.input_encoding,
                        input_sample_rate_hz=self.config.input_sample_rate_hz,
                        provider_input_sample_rate_hz=self.config.provider_input_sample_rate_hz,
                        engine_provided_encoding=encoding,
                        engine_provided_sample_rate=sample_rate,
                    )
                    self._input_info_logged = True
                except Exception:
                    pass

            # CRITICAL: Use engine-provided encoding/sample_rate if available
            # This avoids double conversion and respects the engine's format negotiation.
            #
            # Grok accepts audio/pcm (linear16) AND audio/pcmu (8 kHz mu-law) AND audio/pcma
            # natively in session.update — so when the engine hands us mu-law (telephony
            # passthrough configuration), forward bytes as-is. The session.update we sent
            # already declared the right input format to xAI; converting here would break
            # alignment with what xAI is decoding.
            provider_enc = (getattr(self.config, "provider_input_encoding", "") or "").lower().strip()
            if encoding and sample_rate:
                enc_norm = encoding.lower().strip()
                if enc_norm in ("linear16", "pcm16", "slin16", "slin"):
                    # PCM16: pass through (xAI configured for audio/pcm)
                    pcm16 = audio_chunk
                    provider_rate = sample_rate
                elif enc_norm in ("ulaw", "mulaw", "pcmu", "g711_ulaw") and provider_enc in ("ulaw", "mulaw", "pcmu"):
                    # mu-law passthrough: bytes match what session.update declared (audio/pcmu).
                    # The variable is still named pcm16 for downstream symmetry but holds raw mu-law.
                    pcm16 = audio_chunk
                    provider_rate = sample_rate
                elif enc_norm in ("alaw", "pcma", "g711_alaw") and provider_enc in ("alaw", "pcma"):
                    # A-law passthrough: bytes match session.update audio/pcma declaration.
                    pcm16 = audio_chunk
                    provider_rate = sample_rate
                else:
                    # Genuine mismatch (engine format != provider format) — convert.
                    logger.warning(
                        "Grok: engine/provider encoding mismatch, converting",
                        call_id=self._call_id,
                        engine_encoding=encoding,
                        engine_sample_rate=sample_rate,
                        provider_encoding=provider_enc,
                    )
                    pcm16 = self._convert_inbound_audio(audio_chunk)
                    provider_rate = int(getattr(self.config, "provider_input_sample_rate_hz", 0) or 24000)
            else:
                # Fallback: No parameters from engine - do own conversion (backward compat)
                pcm16 = self._convert_inbound_audio(audio_chunk)
                provider_rate = int(getattr(self.config, "provider_input_sample_rate_hz", 0) or 24000)
            
            if not pcm16:
                return
            
            # ECHO GATING for speakerphone support:
            # Gate input ONLY while we're outputting real audio from Grok.
            # The pacer keeps running and emitting silence, so we can't just check _outbuf.
            # Instead, check if pacer has real audio (underruns == 0 means real audio).
            # 
            # When _pacer_underruns > 0, we're just emitting silence - allow input.
            try:
                if self._in_audio_burst and self._pacer_underruns == 0:
                    # Agent is outputting REAL audio - gate input to prevent echo
                    return
            except Exception:
                pass  # If we can't check, allow input
            
            # Send audio to Grok for processing
            await self._send_audio_to_openai(pcm16)
            
        except ConnectionClosedError:
            logger.warning("Grok socket closed while sending audio", call_id=self._call_id)
            await self._reconnect_with_backoff()
        except Exception:
            logger.error("Failed to send audio to Grok", call_id=self._call_id, exc_info=True)

    async def speak_text(self, text: str) -> bool:
        """Speak an exact, interruptible platform message in the configured voice.

        xAI's ``force_message`` item is designed for deterministic announcements
        such as inactivity prompts.  It injects its own response lifecycle, so a
        follow-up ``response.create`` must not be sent.  A bare response request
        with per-response instructions can be ignored by server-VAD sessions when
        no new conversation item has been committed.
        """
        if not text or not self.websocket or self.websocket.state.name != "OPEN":
            return False
        try:
            await self._send_json(
                {
                    "type": "conversation.item.create",
                    "event_id": f"force-no-input-{uuid.uuid4()}",
                    "item": {
                        "type": "force_message",
                        "content": [{"type": "input_text", "text": text}],
                        "interruptible": True,
                    },
                }
            )
            self._pending_response = True
            logger.info(
                "Sent no-input force_message to Grok",
                call_id=self._call_id,
            )
            logger.debug(
                "Text preview", call_id=self._call_id,
                text_preview=text[:80],
            )
            return True
        except Exception:
            logger.warning("Failed to send no-input announcement to Grok", call_id=self._call_id, exc_info=True)
            return False

    async def cancel_response(self):
        """Cancel any in-progress response generation (for barge-in)."""
        if not self.websocket or self.websocket.state.name != "OPEN":
            return
        if not self._pending_response:
            logger.debug("No pending response to cancel", call_id=self._call_id)
            return
        
        try:
            cancel_payload = {
                "type": "response.cancel",
                "event_id": f"cancel-{uuid.uuid4()}",
            }
            await self._send_json(cancel_payload)
            logger.info("Sent response.cancel to Grok (barge-in)", call_id=self._call_id)
            self._pending_response = False
        except Exception:
            logger.error("Failed to send response.cancel", call_id=self._call_id, exc_info=True)

    def _record_recent_tool_call_id(self, call_id: str) -> None:
        """Record a function_call id we're about to submit output for, for
        later correlation with potential invalid_tool_call_id rejections."""
        try:
            now = time.monotonic()
            self._recent_tool_call_ids[call_id] = now
            # Opportunistically evict expired entries to keep the map bounded.
            cutoff = now - self._recent_tool_call_id_ttl_s
            stale = [k for k, ts in self._recent_tool_call_ids.items() if ts < cutoff]
            for k in stale:
                self._recent_tool_call_ids.pop(k, None)
        except Exception:
            logger.debug("Failed to record recent tool_call_id", exc_info=True)

    def _is_recent_tool_call_id(self, call_id: str) -> bool:
        """Return True if this call_id was observed (via response.output_item.done)
        within the TTL window. Used to downgrade the benign race warning."""
        if not call_id:
            return False
        ts = self._recent_tool_call_ids.get(call_id)
        if ts is None:
            return False
        return (time.monotonic() - ts) <= self._recent_tool_call_id_ttl_s

    async def _await_parent_response_done(
        self,
        event_data: Dict[str, Any],
        function_name: Optional[str] = None,
        timeout: float = 5.0,
    ) -> None:
        """
        Wait for the parent response.done before submitting function_call_output.

        Grok Voice Agent's API only commits function_call items to the conversation
        on response finalization; submitting either a success or an error
        function_call_output prematurely produces an invalid_tool_call_id rejection
        and, for non-idempotent tools, the LLM may retry with a fresh call_id and
        duplicate side effects. Both the success and error paths in
        _handle_function_call must go through this gate.

        Does NOT remove the sentinel after waiting — a single response can emit
        multiple function_call items, and each handler needs the same event to
        remain signalable by a single response.done fire. The sentinel is cleaned
        up centrally when response.{done,completed,cancelled,error} fires (and on
        session/reconnect teardown).
        """
        parent_resp_id = event_data.get("response_id")
        if not parent_resp_id:
            return
        done_evt = self._response_done_events.get(parent_resp_id)
        if done_evt is None:
            return
        try:
            await asyncio.wait_for(done_evt.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "response.done did not arrive within timeout; submitting function_call_output anyway",
                call_id=self._call_id,
                response_id=parent_resp_id,
                tool=function_name,
                timeout_s=timeout,
            )

    async def _handle_function_call(self, event_data: Dict[str, Any]):
        """
        Handle function call request from Grok Voice Agent API.

        Routes the function call to the appropriate tool via the tool adapter.
        """
        item = event_data.get("item", {})
        function_name = item.get("name")
        function_call_id = item.get("call_id")
        raw_parameters = item.get("arguments", {})
        try:
            parameters = json.loads(raw_parameters) if isinstance(raw_parameters, str) else raw_parameters
        except (TypeError, json.JSONDecodeError):
            parameters = {}
        if not isinstance(parameters, dict):
            parameters = {}
        tool_started_at = time.time()
        tool_result_recorded = False

        try:
            # Build context for tool execution
            # These will be injected by the engine when it sets up the provider
            context = {
                'call_id': self._call_id,
                'caller_channel_id': getattr(self, '_caller_channel_id', None),
                'bridge_id': getattr(self, '_bridge_id', None),
                'caller_number': getattr(self, '_caller_number', None),
                'caller_name': getattr(self, '_caller_name', None),
                'called_number': getattr(self, '_called_number', None),
                'context_name': getattr(self, '_context_name', None),
                'session_store': getattr(self, '_session_store', None),
                'expected_session': getattr(self, '_tool_owner_session', None),
                'ari_client': getattr(self, '_ari_client', None),
                'config': getattr(self, '_full_config', None),
                'allowed_tools': self._allowed_tools,
                'websocket': self.websocket,
                'is_ga': self._is_ga,  # Pass API version to adapter for correct response.create format
            }
            
            # Execute tool via adapter
            handoff_origin = self._handoff_evidence.turn(self._call_id, event_data.get("response_id") or getattr(self, "_current_response_id", None))["id"]
            result = await self.tool_adapter.handle_tool_call_event(event_data, context)

            # Check if this is a hangup_call tool that will trigger hangup
            if function_name == "hangup_call" and result:
                # Check if tool result indicates hangup will occur
                # Tool adapter returns result directly in top-level dict
                if result.get("will_hangup"):
                    self._hangup_after_response = True
                    logger.info(
                        "🔚 Hangup tool executed - next response will trigger hangup",
                        call_id=self._call_id,
                        function_name=function_name,
                        farewell=result.get("message")
                    )

            await record_in_call_tool_result(
                expected_session=getattr(self, "_tool_owner_session", None),
                session_store=getattr(self, "_session_store", None),
                call_id=self._call_id,
                tool_call_id=function_call_id,
                tool_name=function_name,
                canonical_name=tool_registry.canonicalize_tool_name(function_name),
                parameters=parameters,
                result=result,
                duration_ms=(time.time() - tool_started_at) * 1000,
            )
            tool_result_recorded = True

            # Wait for response.done before submitting function_call_output (see
            # _await_parent_response_done for the full rationale).
            await self.prepare_handoff_result(result, self._call_id, handoff_origin)
            context["handoff_result_sent"] = self.handoff_result_sent
            action = result.get("deferred_transfer")
            parent_id = event_data.get("response_id")
            if (
                parent_id and tool_registry.canonicalize_tool_name(function_name) == "blind_transfer"
                and result.get("status") == "success" and isinstance(action, dict)
                and action.get("source_tool") == "blind_transfer" and action.get("id")
                and result.get("message") and result.get("ai_should_speak", True)
            ):
                context["handoff_result_sent"] = partial(self.handoff_result_sent, origin_id=parent_id)

            await self._await_parent_response_done(event_data, function_name=function_name)

            # Send result back to Grok
            await self.tool_adapter.send_tool_result(result, context)

            # For hangup_call, create a dedicated farewell response with tools disabled so Grok
            # doesn't recurse into another tool call (which can lead to `farewell_no_audio` hangups).
            if function_name == "hangup_call" and result and result.get("will_hangup"):
                farewell_text = str(result.get("message") or "").strip()
                if farewell_text and self.websocket and self.websocket.state.name == "OPEN":
                    try:
                        # Disable tool calling for the farewell response to force spoken audio.
                        await self._send_json(
                            {
                                "type": "session.update",
                                "event_id": f"sess-tools-none-{uuid.uuid4()}",
                                "session": self._ga_session_type({"tool_choice": "none"}),
                            }
                        )
                    except Exception:
                        logger.debug(
                            "Failed to disable tool_choice for farewell response",
                            call_id=self._call_id,
                            exc_info=True,
                        )

                    try:
                        farewell_response: Dict[str, Any] = {
                            "instructions": (
                                "Say the following sentence to the user exactly, then stop. "
                                f"Do not call any tools: {farewell_text}"
                            ),
                        }
                        if not self._is_ga:
                            farewell_response["modalities"] = self._response_modalities
                            farewell_response["input"] = []
                        await self._send_json(
                            {
                                "type": "response.create",
                                "event_id": f"resp-farewell-{uuid.uuid4()}",
                                "response": farewell_response,
                            }
                        )
                        self._pending_response = True
                        logger.info(
                            "🎤 Farewell response.create sent (tools disabled)",
                            call_id=self._call_id,
                            modalities=farewell_response.get("modalities"),
                        )
                        logger.debug(
                            "Farewell preview", call_id=self._call_id,
                            farewell_preview=farewell_text[:80],
                        )
                    except Exception:
                        logger.debug("Failed to send farewell response.create", call_id=self._call_id, exc_info=True)
            
        except asyncio.CancelledError:
            if not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=self._call_id,
                    tool_call_id=function_call_id,
                    tool_name=function_name,
                    canonical_name=tool_registry.canonicalize_tool_name(function_name),
                    parameters=parameters,
                    result={"status": "cancelled", "message": "Tool execution cancelled"},
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )
            raise
        except Exception as e:
            logger.error(
                "Function call handling failed",
                call_id=self._call_id,
                error=str(e),
                exc_info=True
            )
            if not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=self._call_id,
                    tool_call_id=function_call_id,
                    tool_name=function_name,
                    canonical_name=tool_registry.canonicalize_tool_name(function_name),
                    parameters=parameters,
                    result={"status": "error", "message": str(e)},
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )
            # Send error response to Grok in correct format
            try:
                item = event_data.get("item", {})
                call_id_field = item.get("call_id")
                function_name_for_error = item.get("name")
                if call_id_field:
                    # Apply the same response.done gate on the error path. Without
                    # this, an exception during tool execution would submit the
                    # error function_call_output before the parent response has
                    # been committed, re-introducing the invalid_tool_call_id race
                    # and possibly the LLM-retry / duplicate-tool-call cascade.
                    await self._await_parent_response_done(
                        event_data, function_name=function_name_for_error
                    )
                    error_response = {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "function_call_output",
                            "call_id": call_id_field,
                            "output": json.dumps({
                                "status": "error",
                                "message": f"Tool execution failed: {str(e)}",
                                "error": str(e)
                            })
                        }
                    }
                    if self.websocket and self.websocket.state.name == "OPEN":
                        await self._send_json(error_response)
                        logger.info("Sent error response to Grok", call_id=call_id_field)
            except Exception as send_error:
                logger.error(f"Failed to send error response: {send_error}")

    async def stop_session(self):
        if self._closing or self._closed:
            return

        self._closing = True
        try:
            if self._receive_task:
                self._receive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._receive_task
            if self._keepalive_task:
                self._keepalive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._keepalive_task
            
            # Cancel farewell timeout if active
            self._cancel_farewell_timeout()

            if self._greeting_vad_task and not self._greeting_vad_task.done():
                self._greeting_vad_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._greeting_vad_task

            bg_tasks = list(self._background_tasks)
            for task in bg_tasks:
                if not task.done():
                    task.cancel()
            if bg_tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.gather(*bg_tasks, return_exceptions=True)

            if self.websocket and self.websocket.state.name == "OPEN":
                await self.websocket.close()

            await self._emit_audio_done()
        finally:
            # Cleanup pacer
            try:
                self._pacer_running = False
                if self._pacer_task:
                    self._pacer_task.cancel()
            except Exception:
                pass
            previous_call_id = self._call_id
            self._handoff_evidence.reset(previous_call_id)
            self._receive_task = None
            self._keepalive_task = None
            self._greeting_vad_task = None
            self._background_tasks.clear()
            # Unblock any pending function_call handlers and drop their sentinels so they
            # exit cleanly instead of waiting for a response.done that will never arrive.
            try:
                for _evt in self._response_done_events.values():
                    _evt.set()
                self._response_done_events.clear()
            except Exception:
                logger.debug("Failed to release response.done sentinels on stop_session", exc_info=True)
            self.websocket = None
            self._call_id = None
            self._session_voice = None
            self._closing = False
            self._closed = True
            self._pending_response = False
            self._in_audio_burst = False
            self._input_resample_state = None
            self._output_resample_state = None
            self._assistant_transcript_buffers.clear()
            logger.info("Grok session stopped")
            self._clear_metrics(previous_call_id)

    def get_provider_info(self) -> Dict[str, Any]:
        return {
            "name": "GrokProvider",
            "type": "cloud",
            "model": self.config.model,
            "voice": self._session_voice or self.config.voice,
            "supported_codecs": self.supported_codecs,
        }

    def _set_session_voice_from_context(self, context: Optional[Dict[str, Any]]) -> None:
        """Apply a per-agent/per-call voice override.

        No validation: xAI accepts custom cloned-voice IDs alongside the named
        voices, so an unrecognized value may be a legitimate clone ID.
        """
        self._session_voice = None
        raw = (context or {}).get("voice")
        if isinstance(raw, str) and raw.strip():
            self._session_voice = raw.strip()
            logger.info(
                "Using per-call Grok voice override",
                call_id=self._call_id,
                voice=self._session_voice,
            )

    def is_ready(self) -> bool:
        return bool(self.config.api_key)

    # ------------------------------------------------------------------ #
    # Internal helpers
    # ------------------------------------------------------------------ #

    @property
    def _is_ga(self) -> bool:
        """True when using the GA Realtime API (no beta header)."""
        return getattr(self.config, 'api_version', 'ga').lower() != 'beta'

    def _ga_session_type(self, session: Dict[str, Any]) -> Dict[str, Any]:
        """Inject session type for GA API if not already present."""
        if self._is_ga and "type" not in session:
            session["type"] = "realtime"
        return session

    @property
    def _modalities_key(self) -> str:
        """GA uses 'output_modalities'; Beta uses 'modalities'."""
        return "output_modalities" if self._is_ga else "modalities"

    @property
    def _response_modalities(self) -> list:
        """GA only accepts ['audio'] or ['text']; Beta accepts ['audio','text']."""
        if self._is_ga:
            return ["audio"]
        return [m for m in (self.config.response_modalities or []) if m in ("audio", "text")] or ["audio"]

    def _build_ws_url(self) -> str:
        base = (self.config.base_url or "").strip()
        # Fallback if unresolved placeholders exist or scheme isn't ws/wss
        if base.startswith("${") or not base.startswith(("ws://", "wss://")):
            logger.warning("Invalid Grok base_url in config; falling back to default", base_url=base)
            base = "wss://api.x.ai/v1/realtime"
        base = base.rstrip("/")
        return f"{base}?model={self.config.model}"

    def _audio_output_config(self, mime_type: str, rate: int) -> Dict[str, Any]:
        output: Dict[str, Any] = {"format": {"type": mime_type, "rate": rate}}
        if self.config.speed is not None:
            output["speed"] = self.config.speed
        return output

    async def _send_session_update(self):
        """Build and send the xAI Grok session.update payload.

        xAI shape (per https://docs.x.ai/developers/model-capabilities/audio/speech-to-speech):
          - voice, instructions, turn_detection at session level
          - audio.{input,output}.format with MIME type ("audio/pcm" / "audio/pcmu" /
            "audio/pcma") and rate
          - tools array (function tools + optional xAI-native extras)
        Optional transcription hints belong under audio.input.transcription.
        """
        output_enc = (self.config.output_encoding or "ulaw").lower()
        input_enc = (getattr(self.config, "provider_input_encoding", None) or "ulaw").lower()

        def _grok_audio_fmt(enc: str) -> tuple[str, int]:
            """Map encoding string → (xAI MIME type, sample rate)."""
            enc = enc.lower()
            if enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law"):
                return ("audio/pcmu", 8000)
            if enc in ("alaw", "g711_alaw"):
                return ("audio/pcma", 8000)
            # PCM16 — use configured rate, default 8000 for μ-law-direct deployments
            return ("audio/pcm", int(getattr(self.config, "provider_input_sample_rate_hz", 8000) or 8000))

        in_fmt_type, in_rate = _grok_audio_fmt(input_enc)
        out_fmt_type, out_rate = _grok_audio_fmt(output_enc)
        if out_fmt_type == "audio/pcm":
            # Output rate honors configured value for PCM; μ-law/A-law are fixed 8 kHz.
            out_rate = int(getattr(self.config, "output_sample_rate_hz", 8000) or 8000)

        session: Dict[str, Any] = {
            "voice": self._session_voice or self.config.voice,
            "audio": {
                "input":  {"format": {"type": in_fmt_type,  "rate": in_rate}},
                "output": self._audio_output_config(out_fmt_type, out_rate),
            },
        }

        transcription = self.config.model_dump(include={"keyterms", "language_hint"}, exclude_none=True)
        if transcription:
            session["audio"]["input"]["transcription"] = transcription
        if self.config.reasoning_effort is not None:
            session["reasoning"] = {"effort": self.config.reasoning_effort}
        if self.config.pronunciation_replacements is not None:
            session["replace"] = self.config.pronunciation_replacements

        # turn_detection at session level (xAI shape, NOT nested under audio.input)
        td_config: Dict[str, Any] = {
            "type": "server_vad",
            "threshold": 0.5,
            "silence_duration_ms": 600,
            "prefix_padding_ms": 300,
        }
        if getattr(self.config, "turn_detection", None):
            try:
                td = self.config.turn_detection
                td_config = {
                    "type": td.type,
                    "threshold": td.threshold,
                    "silence_duration_ms": td.silence_duration_ms,
                    "prefix_padding_ms": td.prefix_padding_ms,
                }
                logger.info(
                    "Using custom turn_detection config from YAML",
                    call_id=self._call_id,
                    threshold=td.threshold,
                    silence_ms=td.silence_duration_ms,
                    provider_key=self.provider_key,
                )
            except Exception:
                logger.debug("Failed to build turn_detection; using defaults", call_id=self._call_id, exc_info=True)
        session["turn_detection"] = td_config

        # Instructions with audio-forcing prefix (defensive — matches OpenAI pattern (Grok inherits this behavior))
        audio_forcing_prefix = (
            "IMPORTANT: You are a voice-based AI assistant. "
            "ALWAYS respond with AUDIO speech, never text-only. "
            "Every response MUST include spoken audio output. "
        )
        if self.config.instructions:
            session["instructions"] = audio_forcing_prefix + self.config.instructions
        else:
            session["instructions"] = audio_forcing_prefix

        # Tools: custom function tools from adapter, plus optional xAI-native extras
        # (web_search, x_search, file_search, mcp) from config.extra_tools (YAML-only).
        try:
            tools = self.tool_adapter.get_tools_config(list(self._allowed_tools or []))
        except Exception as e:
            logger.warning(
                f"Failed to build Grok function tools: {e}",
                call_id=self._call_id,
                exc_info=True,
                provider_key=self.provider_key,
            )
            tools = []
        if any(tool.get("name") == "hangup_call" for tool in tools):
            from src.tools.runtime_guidance import VOICE_HANGUP_GUIDANCE
            session["instructions"] += (
                "\n\nException to the audio requirement for the tool request. " + VOICE_HANGUP_GUIDANCE
            )
        extra_tools = list(getattr(self.config, "extra_tools", None) or [])
        if extra_tools:
            tools = tools + extra_tools
            logger.info(
                f"🧩 Grok session includes {len(extra_tools)} xAI-native extra tools",
                call_id=self._call_id,
                provider_key=self.provider_key,
            )
        if tools:
            session["tools"] = tools
            session["tool_choice"] = "auto"
            logger.info(
                f"🛠️  Grok session configured with {len(tools)} tools",
                call_id=self._call_id,
                provider_key=self.provider_key,
            )

        payload: Dict[str, Any] = {
            "type": "session.update",
            "event_id": f"sess-{uuid.uuid4()}",
            "session": session,
        }

        logger.info(
            "Grok session.update payload",
            call_id=self._call_id,
            provider_key=self.provider_key,
            input_format=in_fmt_type,
            input_rate=in_rate,
            output_format=out_fmt_type,
            output_rate=out_rate,
            requested_speed=self.config.speed,
            voice=session["voice"],
            tool_count=len(tools) if tools else 0,
        )

        self._reset_output_meter()
        self._output_resample_state = None
        self._output_resampler_logged = False
        self._inference_logged = False
        self._set_output_format(_GROK_AUDIO_CODECS[out_fmt_type], out_rate, acknowledged=False)
        self._provider_reported_output_rate = None
        await self._send_json(payload)

    async def _send_explicit_greeting(
        self, *, after_cancelled_id: Optional[str] = None, retry_deadline: Optional[float] = None
    ) -> Literal["sent", "wait_for_quiet", "suppressed"]:
        greeting = (self.config.greeting or "").strip()
        websocket = self.websocket
        if not greeting or not websocket or websocket.state.name != "OPEN":
            return "suppressed"

        # Per Grok Voice Agent docs: Disable turn_detection during greeting
        # to prevent user speech from interrupting the greeting
        logger.info(
            "🔇 Disabling turn_detection for greeting playback",
            call_id=self._call_id
        )
        
        # Disable VAD before greeting (Beta only - GA doesn't accept turn_detection)
        if not self._is_ga:
            disable_vad_payload: Dict[str, Any] = {
                "type": "session.update",
                "event_id": f"sess-disable-vad-{uuid.uuid4()}",
                "session": self._ga_session_type({
                    "turn_detection": None  # Disable automatic VAD
                })
            }
            await self._send_json(disable_vad_payload)
        
            # Give the beta VAD update time to apply before requesting audio.
            await asyncio.sleep(0.1)

        # Build response.create payload
        if self._is_ga:
            # GA: minimal response object — modalities set via session, not response
            response_payload: Dict[str, Any] = {
                "type": "response.create",
                "event_id": f"resp-{uuid.uuid4()}",
                "response": {
                    "instructions": f"Please greet the user with the following: {greeting}",
                },
            }
        else:
            # Beta: include modalities and input
            response_payload: Dict[str, Any] = {
                "type": "response.create",
                "event_id": f"resp-{uuid.uuid4()}",
                "response": {
                    "modalities": self._response_modalities,
                    "instructions": f"Please greet the user with the following: {greeting}",
                    "input": [],
                },
            }
        
        async with self._send_lock:
            # Input events continue while other writes hold the lock. Claim the
            # next response only when we can send on the same live connection.
            if websocket is not self.websocket or websocket.state.name != "OPEN" or self._closing or self._closed:
                return "suppressed"
            if self._is_ga and (
                self._last_created_response_id != after_cancelled_id or self._last_final_user_text
            ):
                return "suppressed"
            if retry_deadline is not None:
                now = asyncio.get_running_loop().time()
                if now >= retry_deadline or self._pending_response or self._current_response_id:
                    return "suppressed"
                if self._caller_speaking or now - self._last_greeting_vad_edge < self._GREETING_QUIET_SECONDS:
                    return "wait_for_quiet"
                logger.info("Retrying silent Grok greeting after pickup", call_id=self._call_id)

            logger.info(
                "🎤 Sending greeting response.create",
                call_id=self._call_id,
            )
            logger.debug(
                "Greeting preview", call_id=self._call_id,
                greeting_preview=greeting[:50] + "..." if len(greeting) > 50 else greeting,
            )
            self._greeting_response_id = None
            self._greeting_completed = False
            # This guarded sender bypasses _send_json; retain the same stage
            # correlation before the response can arrive on the receive loop.
            self._stage_turn.request("greeting")
            await websocket.send(json.dumps(response_payload))
            self._pending_response = True

        logger.info(
            "🛡️  Greeting sent - will re-enable VAD after completion",
            call_id=self._call_id
        )
        
        # FALLBACK: Re-enable VAD after timeout in case response.done doesn't fire correctly
        # This ensures two-way conversation can proceed even if greeting tracking fails
        if self._greeting_vad_task and not self._greeting_vad_task.done():
            self._greeting_vad_task.cancel()
        self._greeting_vad_task = asyncio.create_task(self._greeting_vad_fallback())
        self._greeting_vad_task.add_done_callback(_log_provider_task_exception)
        self._background_tasks.add(self._greeting_vad_task)
        self._greeting_vad_task.add_done_callback(self._background_tasks.discard)
        return "sent"

    def _cancel_greeting_retry(self):
        task = self._greeting_retry_task
        if task is not None and not task.done():
            task.cancel()

    async def _retry_silent_greeting(self):
        # A VAD start can be line noise or the caller's first words. Wait for a
        # stop and a full quiet interval; give up if the caller keeps talking.
        loop = asyncio.get_running_loop()
        start = loop.time()
        deadline = start + self._GREETING_RECOVERY_SECONDS
        while loop.time() < deadline:
            quiet_until = max(start, self._last_greeting_vad_edge) + self._GREETING_QUIET_SECONDS
            remaining = quiet_until - loop.time()
            if not self._caller_speaking and remaining <= 0:
                outcome = await self._send_explicit_greeting(
                    after_cancelled_id=self._greeting_response_id, retry_deadline=deadline
                )
                if outcome == "wait_for_quiet":
                    continue  # A VAD edge arrived while waiting for the send lock.
                return
            delay = self._GREETING_QUIET_SECONDS if self._caller_speaking else remaining
            await asyncio.sleep(min(delay, deadline - loop.time()))

    async def _greeting_vad_fallback(self):
        """Fallback to re-enable VAD if greeting completion detection fails."""
        try:
            # Wait for greeting to complete (typical greeting is 3-5 seconds)
            await asyncio.sleep(5.0)
            
            # If VAD wasn't re-enabled yet, do it now
            if not self._greeting_completed:
                logger.warning(
                    "⚠️ VAD fallback - greeting completion not detected, re-enabling VAD",
                    call_id=self._call_id
                )
                self._greeting_completed = True
                await self._re_enable_vad()
        except asyncio.CancelledError:
            pass  # Task cancelled on session stop
        except Exception:
            logger.debug("VAD fallback failed", call_id=self._call_id, exc_info=True)

    async def _re_enable_vad(self):
        """Re-enable turn_detection after greeting completes."""
        if not self.websocket or self.websocket.state.name != "OPEN":
            return
        
        # Build turn_detection config from YAML or use Grok defaults
        turn_detection_config = None
        if getattr(self.config, "turn_detection", None):
            try:
                td = self.config.turn_detection
                turn_detection_config = {
                    "type": td.type,
                    "silence_duration_ms": td.silence_duration_ms,
                    "threshold": td.threshold,
                    "prefix_padding_ms": td.prefix_padding_ms,
                }
            except Exception:
                logger.debug("Failed to build turn_detection config, using Grok defaults", 
                           call_id=self._call_id, exc_info=True)
        
        # GA API does not accept turn_detection in session.update; skip entirely
        if self._is_ga:
            logger.info(
                "🔊 GA mode: skipping turn_detection re-enable (server manages VAD)",
                call_id=self._call_id,
            )
        else:
            # If no config in YAML, let Grok use its defaults by not setting the field
            # This is better than hardcoding default values
            session_update = {}
            if turn_detection_config:
                session_update["turn_detection"] = turn_detection_config
            else:
                # Use Grok's default server_vad configuration
                session_update["turn_detection"] = {"type": "server_vad"}
            
            enable_vad_payload: Dict[str, Any] = {
                "type": "session.update",
                "event_id": f"sess-enable-vad-{uuid.uuid4()}",
                "session": self._ga_session_type(session_update)
            }
            
            await self._send_json(enable_vad_payload)
            logger.info(
                "🔊 Turn_detection re-enabled after greeting",
                call_id=self._call_id,
                config=turn_detection_config if turn_detection_config else "Grok defaults"
            )

    async def _ensure_response_request(self):
        if self._pending_response or not self.websocket or self.websocket.state.name != "OPEN":
            return

        resp_obj: Dict[str, Any] = {}
        if not self._is_ga:
            resp_obj[self._modalities_key] = self._response_modalities
        resp_obj["metadata"] = {"call_id": self._call_id}
        if self.config.instructions:
            resp_obj["instructions"] = self.config.instructions

        response_payload: Dict[str, Any] = {
            "type": "response.create",
            "event_id": f"resp-{uuid.uuid4()}",
            "response": resp_obj,
        }

        await self._send_json(response_payload)
        self._pending_response = True

    def _start_farewell_timeout(self):
        """Start a 5-second timeout to ensure hangup happens even if Grok doesn't generate audio."""
        # Cancel any existing timeout first
        self._cancel_farewell_timeout()
        
        # Create new timeout task
        self._farewell_timeout_task = asyncio.create_task(self._farewell_timeout_handler())
        logger.debug(
            "⏱️  Farewell timeout started (5s fallback)",
            call_id=self._call_id
        )
    
    def release_terminal_output_protection(self) -> None:
        """Discard a superseded farewell without ending the provider session."""
        self._cancel_farewell_timeout()
        self._farewell_response_id = None
        self._farewell_waiting_for_audio_done = False
        self._hangup_after_response = False
        self._hangup_fallback_armed = False
        self._last_final_user_text = ""

    def _cancel_farewell_timeout(self):
        """Cancel the farewell timeout if it's still running."""
        if self._farewell_timeout_task and not self._farewell_timeout_task.done():
            self._farewell_timeout_task.cancel()
            logger.debug(
                "⏱️  Farewell timeout cancelled",
                call_id=self._call_id
            )
            self._farewell_timeout_task = None
    
    async def _farewell_timeout_handler(self):
        """Wait 5 seconds, then trigger hangup if farewell audio wasn't generated."""
        try:
            await asyncio.sleep(5.0)
            
            # If we reach here, timeout expired without being cancelled
            logger.warning(
                "⏱️  Farewell timeout expired - Grok did not generate audio within 5s, triggering hangup anyway",
                call_id=self._call_id
            )
            
            # Emit HangupReady event to trigger hangup
            try:
                if self.on_event:
                    await self.on_event({
                        "type": "HangupReady",
                        "call_id": self._call_id,
                        "reason": "farewell_timeout",
                        "had_audio": False
                    })
            except Exception as e:
                logger.error(
                    "Failed to emit HangupReady event from timeout",
                    call_id=self._call_id,
                    error=str(e),
                    exc_info=True
                )
        except asyncio.CancelledError:
            # Normal cancellation when audio completes
            pass
        except Exception as e:
            logger.error(
                "Farewell timeout handler error",
                call_id=self._call_id,
                error=str(e),
                exc_info=True
            )

    async def _send_json(self, payload: Dict[str, Any]):
        if not self.websocket or self.websocket.state.name != "OPEN":
            return
        # Avoid logging base64 audio payloads; but log control message types
        try:
            ptype = payload.get("type")
            if ptype and not ptype.startswith("input_audio_buffer."):
                logger.debug("Grok send", call_id=self._call_id, type=ptype)
        except Exception:
            pass
        message = json.dumps(payload)
        async with self._send_lock:
            if payload.get("type") == "response.create":
                instructions = (payload.get("response") or {}).get("instructions") or ""
                self._stage_turn.request("greeting" if instructions.startswith("Please greet the user with the following:") else "announcement")
            await self.websocket.send(message)
    
    async def _cancel_response(self, response_id: str):
        """Cancel an in-progress response in manual/non-VAD mode."""
        self.interrupt_handoff(self._call_id)
        if not self.websocket or self.websocket.state.name != "OPEN":
            return

        try:
            await self._send_json(
                {
                    "type": "response.cancel",
                    "event_id": f"cancel-{uuid.uuid4()}",
                    "response_id": response_id,
                }
            )
            logger.debug("Sent response.cancel to Grok", call_id=self._call_id, response_id=response_id)
            try:
                await self._emit_audio_done()
            except Exception:
                logger.debug("Failed emitting AgentAudioDone during barge-in cancel", call_id=self._call_id, exc_info=True)
            try:
                async with self._pacer_lock:
                    self._outbuf.clear()
            except Exception:
                logger.debug("Failed clearing pacer buffer during barge-in cancel", call_id=self._call_id, exc_info=True)
            try:
                self._pacer_running = False
                if self._pacer_task and not self._pacer_task.done():
                    self._pacer_task.cancel()
            except Exception:
                logger.debug("Failed stopping pacer during barge-in cancel", call_id=self._call_id, exc_info=True)
        except Exception:
            logger.error(
                "Failed to cancel Grok response",
                call_id=self._call_id,
                response_id=response_id,
                exc_info=True,
            )

    def _server_vad_enabled(self) -> bool:
        """Return whether xAI owns turn detection for the active session."""
        td = getattr(self.config, "turn_detection", None)
        if td is None:
            return True
        return str(getattr(td, "type", "server_vad") or "").lower() == "server_vad"

    async def truncate_assistant_audio(self, audio_end_ms: int) -> bool:
        """Truncate the last assistant audio item to what reached the caller."""
        item_id = self._assistant_audio_item_id
        if not item_id or not self.websocket or self.websocket.state.name != "OPEN":
            return False
        try:
            end_ms = max(0, int(audio_end_ms))
            await self._send_json(
                {
                    "type": "conversation.item.truncate",
                    "event_id": f"truncate-{uuid.uuid4()}",
                    "item_id": item_id,
                    "content_index": int(self._assistant_audio_content_index or 0),
                    "audio_end_ms": end_ms,
                }
            )
            logger.info(
                "Sent conversation.item.truncate to Grok",
                call_id=self._call_id,
                item_id=item_id,
                content_index=int(self._assistant_audio_content_index or 0),
                audio_end_ms=end_ms,
            )
            return True
        except Exception:
            logger.warning(
                "Failed to truncate Grok assistant audio item",
                call_id=self._call_id,
                item_id=item_id,
                exc_info=True,
            )
            return False

    async def should_preserve_transfer_playback(self, session=None) -> bool:
        """Keep completed blind-transfer speech until its pending action retires.

        Provider generation can finish seconds before caller-facing playback.
        This protects that buffered tail only; an in-progress response retains
        xAI's normal server-VAD interruption semantics. Read the current session
        rather than latching a flag so cancellation and failure recovery release
        protection immediately, including when an action is replaced.
        """
        if self._current_response_id or not self._call_id:
            return False
        if session is None:
            if self._session_store is None:
                return False
            try:
                session = await self._session_store.get_by_call_id(self._call_id)
            except Exception:
                logger.debug("Failed reading Grok transfer playback owner", call_id=self._call_id, exc_info=True)
                return False
        action = getattr(session, "pending_deferred_transfer", None)
        return bool(
            not self._current_response_id
            and session is not None
            and session.call_id == self._call_id
            and not session.cleanup_in_progress
            and not session.cleanup_completed
            and isinstance(action, dict)
            and action.get("id")
            and action.get("kind") == "transfer"
            and action.get("source_tool") == "blind_transfer"
            and not action.get("_preparing")
        )

    async def handle_local_barge_in(self) -> int:
        """Flush provider-side egress after AVA's local VAD interrupts playback."""
        dropped = 0
        response_id = self._current_response_id or self._assistant_audio_response_id
        if response_id:
            self._handoff_evidence.turn(self._call_id, response_id)["interrupted"] = True
        self._drop_output_until_next_response = True
        try:
            async with self._pacer_lock:
                dropped = len(self._outbuf)
                self._outbuf.clear()
        except Exception:
            logger.debug("Failed clearing Grok provider buffer on local barge-in", call_id=self._call_id, exc_info=True)
        self._pacer_running = False
        try:
            if self._pacer_task and not self._pacer_task.done():
                self._pacer_task.cancel()
        except Exception:
            logger.debug("Failed stopping Grok provider pacer on local barge-in", call_id=self._call_id, exc_info=True)
        self._in_audio_burst = False
        self._output_resample_state = None
        self._output_resampler_logged = False
        logger.info(
            "Flushed Grok provider egress on local barge-in",
            call_id=self._call_id,
            dropped_bytes=dropped,
            response_id=self._current_response_id or self._assistant_audio_response_id,
        )
        return dropped

    async def _emit_provider_barge_in(self, *, event_type: str) -> None:
        """Notify the engine that provider-side VAD detected user interruption.

        Engine uses this to flush local playback immediately (Option 2),
        while Grok remains responsible for response cancellation/turn-taking.
        """
        try:
            now = time.time()
            if now - float(self._last_barge_in_emit_ts or 0.0) < 0.25:
                return
            self._last_barge_in_emit_ts = now
            await self.on_event(
                {
                    "type": "ProviderBargeIn",
                    "audio_response_id": self._current_response_id or self._assistant_audio_response_id,
                    "call_id": self._call_id,
                    "provider": self.provider_event_name(),
                    "event": event_type,
                }
            )
        except Exception:
            logger.debug("Failed to emit ProviderBargeIn", call_id=self._call_id, exc_info=True)
    
    async def _send_audio_to_openai(self, pcm16: bytes):
        """Helper method to send PCM16 audio to Grok (extracted for gating logic).
        
        This contains the actual audio sending logic that was previously inline in send_audio.
        It handles both VAD-enabled and manual commit modes.
        """
        # Turn start tracking moved to response.done event to count conversational turns correctly
        
        # If server VAD is enabled, just append frames; do not commit.
        # NOTE: _send_session_update always sends a default server_vad turn_detection
        # block (see line ~1011), so VAD is effectively enabled even when YAML omits it.
        # The previous check `config.turn_detection is not None` caused the manual
        # batching branch to run with default configs, which buffered sub-threshold
        # tail audio and clipped utterance endings. Treat VAD as enabled unless the
        # operator has explicitly disabled it via _vad_disabled_for_greeting or sets
        # turn_detection to a falsy value.
        td = getattr(self.config, "turn_detection", None)
        vad_explicitly_disabled = td is not None and getattr(td, "type", None) in (None, "none", "off", "disabled")
        vad_enabled = not vad_explicitly_disabled
        if vad_enabled:
            try:
                audio_b64 = base64.b64encode(pcm16).decode("ascii")
                await self._send_json({"type": "input_audio_buffer.append", "audio": audio_b64})
            except Exception:
                logger.error("Failed to append input audio buffer (VAD)", call_id=self._call_id, exc_info=True)
        else:
            # Serialize accumulation and commit to avoid empty commits due to races
            async with self._audio_lock:
                # Accumulate until we have >= 160ms to comfortably satisfy >=100ms minimum
                self._pending_audio_provider_rate.extend(pcm16)
                bytes_per_ms = int(self.config.provider_input_sample_rate_hz * 2 / 1000)
                commit_threshold_ms = 160
                commit_threshold_bytes = bytes_per_ms * commit_threshold_ms

                if len(self._pending_audio_provider_rate) >= commit_threshold_bytes:
                    chunk = bytes(self._pending_audio_provider_rate)
                    self._pending_audio_provider_rate.clear()
                    audio_b64 = base64.b64encode(chunk).decode("ascii")
                    try:
                        await self._send_json({"type": "input_audio_buffer.append", "audio": audio_b64})
                        # CRITICAL FIX #2: Do NOT manually commit input audio buffer
                        # Manual commits caused 310 "buffer too small" errors (40% failure rate)
                        # Grok automatically commits when speech_stopped is detected (per API design)
                        # Removes empty buffer errors and lets Grok handle turn-taking naturally
                        # await self._send_json({"type": "input_audio_buffer.commit"})
                        self._last_commit_ts = time.monotonic()
                        logger.info(
                            "Grok appended input audio (auto-commit on speech_stopped)",
                            call_id=self._call_id,
                            ms=len(chunk) // bytes_per_ms,
                            bytes=len(chunk),
                        )
                    except Exception:
                        logger.error("Failed to append input audio buffer", call_id=self._call_id, exc_info=True)
                    # CRITICAL FIX: Do NOT manually trigger response.create after every audio commit
                    # Grok's server_vad automatically generates responses when user stops speaking
                    # Calling _ensure_response_request() here caused 148 requests in 70s (spam!)
                    # Let Grok handle turn-taking naturally

    def _convert_inbound_audio(self, audio_chunk: bytes) -> Optional[bytes]:
        fmt_raw = getattr(self.config, "input_encoding", None) or "slin16"
        fmt = fmt_raw.strip().lower()
        # Persist sanitized value so future checks stay consistent
        try:
            self.config.input_encoding = fmt
        except Exception:
            pass

        valid_encodings = {
            "ulaw",
            "mulaw",
            "g711_ulaw",
            "mu-law",
            "slin16",
            "linear16",
            "pcm16",
        }
        if fmt not in valid_encodings:
            logger.warning("Unsupported input encoding for Grok", encoding=fmt_raw)
            fmt = "slin16"
            try:
                self.config.input_encoding = fmt
            except Exception:
                pass

        chunk_len = len(audio_chunk)
        # Infer actual transport format from canonical 20 ms frame sizes when possible
        #  - 160 B ≈ μ-law @ 8 kHz (20 ms)
        #  - 320 B ≈ PCM16 @ 8 kHz (20 ms)
        #  - 640 B ≈ PCM16 @ 16 kHz (20 ms)
        if chunk_len == 160:
            actual_format = "ulaw"
            inferred_rate = 8000
        elif chunk_len == 320:
            actual_format = "pcm16"
            inferred_rate = 8000
        elif chunk_len == 640:
            actual_format = "pcm16"
            inferred_rate = 16000
        else:
            actual_format = "pcm16" if fmt in ("slin16", "linear16", "pcm16") else "ulaw"
            inferred_rate = int(getattr(self.config, "input_sample_rate_hz", 0) or 0) or 8000

        # Select source_rate based on declared encoding and inference
        if actual_format == "ulaw":
            source_rate = 8000
        else:
            # PCM path: prefer declared input_sample_rate_hz if set, else inference
            declared_rate = int(getattr(self.config, "input_sample_rate_hz", 0) or 0)
            source_rate = declared_rate or inferred_rate or 8000
        if actual_format == "ulaw":
            pcm_src = mulaw_to_pcm16le(audio_chunk)
        else:
            pcm_src = audio_chunk

        # Diagnostics-only: probe PCM16 RMS native vs swapped once; do not mutate audio
        try:
            if actual_format == "pcm16" and not getattr(self, "_endianness_probe_done", False):
                import audioop  # local import to avoid top-level dependency for non-PCM paths
                rms_native = audioop.rms(pcm_src, 2) if pcm_src else 0
                try:
                    swapped = audioop.byteswap(pcm_src, 2) if pcm_src else b""
                    rms_swapped = audioop.rms(swapped, 2) if swapped else 0
                except Exception:
                    rms_swapped = 0
                try:
                    logger.info(
                        "Grok inbound PCM16 probe",
                        call_id=self._call_id,
                        rms_native=rms_native,
                        rms_swapped=rms_swapped,
                    )
                except Exception:
                    pass
                try:
                    self._endianness_probe_done = True
                except Exception:
                    pass
        except Exception:
            # Non-fatal; proceed without probe
            pass

        provider_rate = int(getattr(self.config, "provider_input_sample_rate_hz", 0) or 0)

        if provider_rate and provider_rate != source_rate:
            pcm_provider_rate, self._input_resample_state = resample_audio(
                pcm_src,
                source_rate,
                provider_rate,
                state=self._input_resample_state,
            )
            return pcm_provider_rate

        self._input_resample_state = None
        return pcm_src

    async def _receive_loop(self):
        assert self.websocket is not None
        try:
            async for message in self.websocket:
                if isinstance(message, bytes):
                    continue
                try:
                    event = json.loads(message)
                except json.JSONDecodeError:
                    logger.warning("Failed to decode Grok payload", payload_preview=message[:64])
                    continue
                await self._handle_event(event)
        except asyncio.CancelledError:
            pass
        except (ConnectionClosedError, ConnectionClosedOK):
            logger.info("Grok connection closed", call_id=self._call_id)
        except Exception:
            logger.error("Grok receive loop error", call_id=self._call_id, exc_info=True)
        finally:
            await self._emit_audio_done()
            self._pending_response = False
            try:
                if not self._closing and not self._closed and self._call_id:
                    if not self._reconnect_task or self._reconnect_task.done():
                        self._reconnect_task = asyncio.create_task(self._reconnect_with_backoff())
            except Exception:
                logger.debug("Failed to schedule Grok reconnect", call_id=self._call_id, exc_info=True)

    async def _handle_event(self, event: Dict[str, Any]):
        event_type = event.get("type")
        if event_type == "input_audio_buffer.committed" and event.get("item_id"):
            self._stage_turn.request("model_reply")

        # Log top-level error events with full payload to diagnose API contract issues
        if event_type == "error":
            error_info = event.get("error", {}) or {}
            error_code = error_info.get("code")
            error_message = error_info.get("message", "")

            # Handle expected errors gracefully
            if error_code == "response_cancel_not_active":
                # Not an error - response already completed before cancellation
                logger.debug(
                    "Response already completed (cannot cancel)",
                    call_id=self._call_id,
                    response_id=self._current_response_id
                )
                return

            # Known-benign race (inherited from OpenAI Realtime parent — see SYNC comment): after we submit
            # conversation.item.create(function_call_output), the server occasionally
            # reports "Tool call ID ... not found in conversation" because the
            # function_call item from the just-completed response hasn't finished
            # committing to the conversation state server-side. This does NOT affect
            # user experience — our follow-up response.create (with explicit
            # instructions to speak the tool's confirmation message) still generates
            # audio, the caller hears the confirmation, and the LLM does not retry
            # (which is what previously caused duplicate side-effectful tool calls,
            # fixed by waiting for response.done before submitting the output).
            # Only downgrade when the rejected call_id matches a function_call we
            # recently observed — otherwise something actually went wrong (missed
            # sentinel, reconnect-dropped submission, timeout fallback) and must
            # stay at ERROR level so it's visible in logs/metrics.
            if error_code == "invalid_tool_call_id":
                # Extract the rejected call_id from the message so we can correlate.
                # Server message format: "Tool call ID 'call_...' not found in conversation."
                import re as _re
                rejected_call_id = None
                try:
                    m = _re.search(r"'([^']+)'", error_message or "")
                    if m:
                        rejected_call_id = m.group(1)
                except Exception:
                    rejected_call_id = None
                if rejected_call_id and self._is_recent_tool_call_id(rejected_call_id):
                    logger.warning(
                        "Grok rejected tool_call_id linkage (benign race — audio response still succeeds)",
                        call_id=self._call_id,
                        error_code=error_code,
                        rejected_call_id=rejected_call_id,
                        error_message=error_message,
                    )
                    return
                # Unknown call_id — don't mask a real failure.
                logger.error(
                    "Grok rejected tool_call_id with NO recent matching submission",
                    call_id=self._call_id,
                    error_code=error_code,
                    rejected_call_id=rejected_call_id,
                    error_message=error_message,
                )
                return

            # Log other errors
            logger.error("Grok error event", call_id=self._call_id, error_event=event)
            return

        if event_type == "response.created":
            # Track response ID for potential cancellation on barge-in
            response = event.get("response", {})
            response_id = response.get("id")
            if response_id:
                self._last_created_response_id = response_id
                if self._greeting_response_id and self._greeting_response_id != response_id:
                    # A subsequent turn wins even if it finishes during the quiet interval.
                    self._cancel_greeting_retry()
                    self._greeting_completed = True
                if self._drop_output_until_next_response:
                    logger.info(
                        "Releasing Grok output quarantine for replacement response",
                        call_id=self._call_id,
                        response_id=response_id,
                    )
                    self._drop_output_until_next_response = False
                self._current_response_id = response_id
                self._stage_turn.created(response_id)
                # Reset per-response audio tracking.
                try:
                    self._audio_seen_response_ids.discard(response_id)
                except Exception:
                    pass
                
                # Protect only a response created after an explicit greeting request.
                if not self._greeting_completed and self._greeting_response_id is None:
                    self._greeting_response_id = response_id
                    logger.info(
                        "🛡️  Greeting response created - protected from barge-in",
                        call_id=self._call_id,
                        response_id=response_id
                    )
                # Mark response as farewell if hangup was requested
                elif self._hangup_after_response:
                    self._farewell_response_id = response_id
                    logger.info(
                        "🔚 Farewell response created - will trigger hangup on completion",
                        call_id=self._call_id,
                        response_id=response_id
                    )
                    # Start fallback timeout in case Grok doesn't generate audio
                    self._start_farewell_timeout()
                    # Wait for output_audio.done before emitting HangupReady so we don't cut off speech.
                    self._farewell_waiting_for_audio_done = True
                else:
                    logger.debug("Grok response created", call_id=self._call_id, response_id=response_id)
            return

        if event_type == "response.output_item.added":
            item = event.get("item") or {}
            if item.get("type") == "message" and item.get("role") == "assistant" and item.get("id"):
                self._assistant_audio_item_id = str(item["id"])
                self._assistant_audio_response_id = event.get("response_id") or self._current_response_id
                self._assistant_audio_content_index = 0
                logger.debug(
                    "Tracking Grok assistant response item",
                    call_id=self._call_id,
                    item_id=self._assistant_audio_item_id,
                    response_id=self._assistant_audio_response_id,
                )
            return

        if event_type == "response.content_part.added":
            part = event.get("part") or {}
            if part.get("type") in ("audio", "output_audio"):
                item_id = event.get("item_id")
                if item_id:
                    self._assistant_audio_item_id = str(item_id)
                try:
                    self._assistant_audio_content_index = int(event.get("content_index", 0) or 0)
                except (TypeError, ValueError):
                    self._assistant_audio_content_index = 0
            return

        if event_type == "conversation.item.truncated":
            logger.info(
                "Grok assistant audio item truncated",
                call_id=self._call_id,
                item_id=event.get("item_id"),
                audio_end_ms=event.get("audio_end_ms"),
            )
            return

        if event_type == "response.delta":
            delta = event.get("delta") or {}
            delta_type = delta.get("type")

            if delta_type == "output_audio.delta":
                audio_b64 = delta.get("audio")
                if audio_b64:
                    await self._handle_output_audio(audio_b64, response_id=event.get("response_id"))
            elif delta_type == "output_audio.done":
                await self._emit_audio_done()
            elif delta_type == "output_text.delta":
                text = delta.get("text")
                if text:
                    await self._emit_assistant_transcript(event, text, is_final=False)
            elif delta_type == "output_text.done":
                await self._emit_assistant_transcript(event, "", is_final=True)
            return

        # Modern event naming variants (top-level types)
        if event_type == "response.output_audio.delta":
            # GA: audio is in event["delta"] as a base64 string, or event["audio"]
            delta = event.get("delta")
            audio_b64 = (
                event.get("audio")
                or (delta if isinstance(delta, str) else (delta or {}).get("audio"))
            )
            if audio_b64:
                await self._handle_output_audio(audio_b64, response_id=event.get("response_id"))
            else:
                logger.debug("Missing audio in response.output_audio.delta", call_id=self._call_id)
            return

        if event_type == "response.output_audio.done":
            await self._emit_audio_done()
            return

        # Additional modern variant used by some previews
        if event_type == "response.audio.delta":
            audio_b64 = event.get("delta")
            if audio_b64:
                # Track audio burst for metrics, but don't use gating for server-side VAD
                if not self._in_audio_burst:
                    self._in_audio_burst = True
                    # SMOOTHNESS FIX: Record when audio started for interruption cooldown
                    self._response_audio_start_time = time.time()
                
                await self._handle_output_audio(audio_b64, response_id=event.get("response_id"))
            else:
                logger.debug("Missing audio in response.audio.delta", call_id=self._call_id)
            return

        if event_type == "response.audio.done":
            # Track end of audio burst for metrics
            if self._in_audio_burst:
                self._in_audio_burst = False
            # NOTE: Don't reset _response_audio_start_time here - response.audio.done fires per-segment
            # We keep the timer until the full response is done to prevent mid-sentence interruption
            
            # NOTE: response.audio.done fires after EACH audio segment, not at end of response
            # Do NOT re-enable VAD here - it will trigger too early!
            # VAD re-enable handled in response.done event
            
            await self._emit_audio_done()
            return

        if event_type == "response.audio_transcript.delta":
            delta = event.get("delta")
            text = event.get("text")
            if text is None:
                if isinstance(delta, dict):
                    text = delta.get("text")
                elif isinstance(delta, str):
                    text = delta
            if text:
                await self._emit_assistant_transcript(event, text, is_final=False)
            return

        if event_type == "response.audio_transcript.done":
            await self._emit_assistant_transcript(event, "", is_final=True)
            return

        if event_type in ("response.completed", "response.error", "response.cancelled", "response.done"):
            response = event.get("response") or {}
            response_status = response.get("status")
            done_resp_id = response.get("id") or event.get("response_id") or self._current_response_id
            retry_greeting = False
            origin = self._handoff_evidence.turn(self._call_id, done_resp_id)
            if event_type in {"response.error", "response.cancelled"} or response_status in {"cancelled", "failed", "incomplete"}:
                origin["interrupted"] = True

            # Track whether ANY audio was emitted during this response (not just "currently emitting").
            current_response_id = self._current_response_id
            had_audio_for_response = bool(
                current_response_id and current_response_id in self._audio_seen_response_ids
            )
            
            # Reset audio start time when response fully completes - allows interruption for next response
            self._response_audio_start_time = None
            
            # Note: Turn latency timer now starts on input_audio_buffer.speech_stopped
            # (moved from here for standardized measurement across providers)
            
            # Complete speech evidence before releasing the parent-result gate.
            # A tool can finish while the last paced bytes or transcript are being emitted.
            try:
                transfer_parent = bool(origin.get("blind_transfer_parent") and done_resp_id == current_response_id)
                if transfer_parent and origin["interrupted"]:
                    async with self._pacer_lock:
                        self._outbuf.clear()
                handoff_flushed = await self.flush_handoff_pacer(transfer_parent=transfer_parent)
                await self._emit_audio_done()
                if (had_audio_for_response and current_response_id == done_resp_id
                        and handoff_flushed and not self._outbuf):
                    await self.complete_handoff_audio(self._call_id, current_response_id)
                await self._emit_assistant_transcript(event, "", is_final=True)
            finally:
                done_evt = self._response_done_events.pop(done_resp_id, None)
                if done_evt:
                    done_evt.set()

            # Only emit additional audio_done if this response actually had audio output
            # This prevents premature hangup when tool responses complete (no audio yet)
            # The farewell response will emit audio_done when IT completes with audio
            if event_type in ("response.completed", "response.done") and not had_audio_for_response:
                # DEBUG: Log response details to understand why no audio
                response_data = event.get("response", {})
                output_items = response_data.get("output", [])
                status = response_data.get("status")
                status_details = response_data.get("status_details")
                logger.warning(
                    "⚠️ Response completed without audio output - investigating",
                    call_id=self._call_id,
                    event_type=event_type,
                    response_status=status,
                    status_details=status_details,
                    output_items_count=len(output_items),
                    output_types=[item.get("type") for item in output_items] if output_items else [],
                )
            
            if event_type == "response.error":
                logger.error("Grok response error", call_id=self._call_id, error=event.get("error"))
            elif event_type == "response.cancelled":
                logger.info("Grok response cancelled (barge-in)", call_id=self._call_id, response_id=self._current_response_id)
            
            # Re-enable VAD when greeting response completes
            # response.done fires when entire response is generated (not per-segment)
            # This is the correct event to wait for, not response.audio.done (which fires per-segment)
            if (
                self._greeting_response_id
                and done_resp_id == self._current_response_id == self._greeting_response_id
                and not self._greeting_completed
                and event_type in ("response.completed", "response.done", "response.cancelled")
            ):
                self._greeting_completed = True
                retry_greeting = (
                    self._is_ga and (response_status == "cancelled" or event_type == "response.cancelled")
                    and not had_audio_for_response and self._greeting_retry_task is None
                    and not self._last_final_user_text
                )
                logger.info(
                    "✅ Greeting response completed - re-enabling turn_detection",
                    call_id=self._call_id,
                    had_audio=had_audio_for_response
                )
                # Re-enable turn_detection now that greeting is fully generated
                await self._re_enable_vad()

                # Request early TTS gating clear so caller audio can flow after greeting
                try:
                    if self.on_event and self._call_id:
                        await self.on_event(
                            {
                                "type": "ClearTtsGating",
                                "call_id": self._call_id,
                                "reason": "greeting_completed",
                            }
                        )
                except Exception:
                    logger.debug(
                        "Failed to emit ClearTtsGating event",
                        call_id=self._call_id,
                        exc_info=True,
                    )
            
            # Check if this was the farewell response
            # CRITICAL: Check farewell_response_id is not None to prevent None == None false positive
            if (self._farewell_response_id is not None and 
                self._current_response_id == self._farewell_response_id and 
                event_type in ("response.completed", "response.done")):
                
                # Cancel timeout if it's still running
                self._cancel_farewell_timeout()
                
                # If farewell has audio, we hang up on output_audio.done (not response.done) so we don't
                # cut off the end of the spoken goodbye (provider can deliver audio faster than real-time).
                if had_audio_for_response:
                    logger.info(
                        "🔚 Farewell response completed with audio - waiting for output_audio.done",
                        call_id=self._call_id,
                        response_id=self._current_response_id
                    )
                else:
                    # No audio generated - trigger hangup immediately
                    logger.warning(
                        "⚠️  Farewell response completed WITHOUT audio - triggering immediate hangup",
                        call_id=self._call_id,
                        response_id=self._current_response_id
                    )
                    
                    # Emit HangupReady event immediately since there's no audio to wait for
                    try:
                        if self.on_event:
                            await self.on_event({
                                "type": "HangupReady",
                                "call_id": self._call_id,
                                "reason": "farewell_no_audio",
                                "had_audio": False
                            })
                    except Exception as e:
                        logger.error(
                            "Failed to emit HangupReady event for no-audio farewell",
                            call_id=self._call_id,
                            error=str(e),
                            exc_info=True,
                        )
                
                # Reset hangup marker; HangupReady will be emitted on output_audio.done if we had audio.
                if not had_audio_for_response:
                    self._farewell_waiting_for_audio_done = False
                    self._farewell_response_id = None
                self._hangup_after_response = False
            
            # Drop per-response audio tracking to avoid unbounded growth.
            try:
                if current_response_id:
                    self._audio_seen_response_ids.discard(current_response_id)
            except Exception:
                pass

            self._pending_response = False
            self._current_response_id = None  # Clear response ID after completion
            if retry_greeting:
                self._greeting_retry_task = asyncio.create_task(self._retry_silent_greeting())
                self._background_tasks.add(self._greeting_retry_task)
                self._greeting_retry_task.add_done_callback(self._background_tasks.discard)
                self._greeting_retry_task.add_done_callback(_log_provider_task_exception)
            return

        if event_type == "conversation.item.input_audio_transcription.completed":
            # User speech transcription completed - works with server_vad
            transcript = event.get("transcript", "")
            if transcript:
                self._cancel_greeting_retry()
                logger.info(
                    "📝 User transcript received",
                    call_id=self._call_id,
                    transcript_length=len(transcript),
                )
                logger.debug(
                    "Caller transcript preview", call_id=self._call_id,
                    transcript_preview=transcript[:100],
                )
                await self._emit_transcript(transcript, is_final=True, role="user")
                # Track user conversation for email tools and call history
                await self._track_conversation("user", transcript)
                # Remember most recent user turn for end-of-call fallback (see _track_conversation).
                self._last_final_user_text = transcript
            return
        
        if event_type == "conversation.item.input_audio_transcription.failed":
            if self.on_event:
                code = (event.get("error") or {}).get("code")
                kind = "authentication" if code in ("invalid_api_key", "authentication_error") else (
                    "timeout" if code in ("timeout", "request_timeout") else "provider_error"
                )
                await self.on_event({"type": "TranscriptionFailed", "call_id": self._call_id, "error_class": kind})
            # Transcription failed - log but don't crash
            error = event.get("error", {})
            logger.warning(
                "⚠️ User transcription failed",
                call_id=self._call_id,
                error_type=error.get("type"),
                error_message=error.get("message"),
            )
            return

        if event_type == "response.output_text.delta":
            delta = event.get("delta")
            text = delta.get("text") if isinstance(delta, dict) else delta
            if text:
                await self._emit_assistant_transcript(event, text, is_final=False)
            return

        if event_type == "response.output_text.done":
            await self._emit_assistant_transcript(event, "", is_final=True)
            return

        # xAI's native text-delta event name (vs OpenAI's response.output_text.delta).
        # Payload places ``text`` at the top level of the event, not inside ``delta``.
        if event_type == "response.text.delta":
            text = event.get("text") or (event.get("delta") or {}).get("text")
            if text:
                await self._emit_assistant_transcript(event, text, is_final=False)
            return

        # Optional acks/telemetry for audio buffer operations
        if event_type and event_type.startswith("input_audio_buffer"):
            if event_type in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"):
                self._caller_speaking = event_type.endswith("speech_started")
                self._last_greeting_vad_edge = asyncio.get_running_loop().time()
                # Both VAD edges, so the engine can hold a deferred transfer's
                # silent-reply timer while the caller is talking.
                await self.emit_caller_speech(
                    self._call_id, started=event_type.endswith("speech_started"),
                )
            # Track turn start time when user STOPS speaking (Milestone 21)
            # This measures: speech end → first AI audio response
            if event_type == "input_audio_buffer.speech_stopped":
                self._turn_start_time = time.time()
                self._turn_first_audio_received = False
                logger.debug("Turn latency timer started (speech_stopped)", call_id=self._call_id)
            # Handle barge-in: cancel ongoing response when user starts speaking
            elif event_type == "input_audio_buffer.speech_started" and self._current_response_id:
                # Protect greeting response from barge-in cancellation
                if self._current_response_id == self._greeting_response_id and not self._greeting_completed:
                    logger.info(
                        "🛡️  Barge-in blocked - protecting greeting response",
                        call_id=self._call_id,
                        response_id=self._current_response_id
                    )
                # xAI documents automatic interruption in server_vad mode.  Do not
                # send response.cancel there; it is the manual/non-VAD control and can
                # race the provider's automatic turn transition.
                elif self._server_vad_enabled():
                    logger.info(
                        "User interruption detected; xAI server VAD owns response cancellation",
                        call_id=self._call_id,
                        response_id=self._current_response_id,
                    )
                    await self._emit_provider_barge_in(event_type=event_type)
                    try:
                        async with self._pacer_lock:
                            self._outbuf.clear()
                        await self._emit_audio_done()
                    except Exception:
                        logger.debug("Failed clearing Grok local egress after VAD interruption", call_id=self._call_id, exc_info=True)
                # Manual turn detection: retain explicit cancellation behavior.
                elif self._response_audio_start_time:
                    elapsed = time.time() - self._response_audio_start_time
                    if elapsed < self._min_response_time_before_interrupt:
                        logger.info(
                            "🛡️  Barge-in blocked - response too young",
                            call_id=self._call_id,
                            response_id=self._current_response_id,
                            elapsed_seconds=round(elapsed, 2),
                            min_required=self._min_response_time_before_interrupt
                        )
                    else:
                        logger.info(
                            "🎤 User interruption detected, cancelling response",
                            call_id=self._call_id,
                            response_id=self._current_response_id,
                            elapsed_seconds=round(elapsed, 2)
                        )
                        await self._cancel_response(self._current_response_id)
                        await self._emit_provider_barge_in(event_type=event_type)
                else:
                    # No audio started yet, still cancel text-only responses
                    logger.info(
                        "🎤 User interruption detected (no audio), cancelling response",
                        call_id=self._call_id,
                        response_id=self._current_response_id
                    )
                    await self._cancel_response(self._current_response_id)
                    await self._emit_provider_barge_in(event_type=event_type)
            else:
                # IMPORTANT: even when there's no cancellable response (e.g., output buffered locally),
                # we still want the platform to flush local playback immediately on speech_started.
                # This mirrors openai_realtime.py's behavior exactly — battle-tested in production
                # across OpenAI Realtime, and Grok is wire-compatible with that. Earlier attempts
                # at softer barge-in (keep tail / drop only provider burst) felt sluggish on
                # speakerphone — caller couldn't get a word in. The full flush is the right
                # interaction model for telephony.
                if event_type == "input_audio_buffer.speech_started":
                    if await self.should_preserve_transfer_playback():
                        logger.info(
                            "Preserving buffered Grok transfer handoff during caller speech",
                            call_id=self._call_id,
                        )
                    # Never interrupt the greeting turn via platform flush.
                    elif self._greeting_response_id and not self._greeting_completed:
                        logger.info(
                            "🛡️  Barge-in blocked - protecting greeting response",
                            call_id=self._call_id,
                            response_id=self._greeting_response_id,
                        )
                    else:
                        # AudioSocket+streaming: a response can be "done" at the provider while
                        # we're still draining buffered audio locally (pacer/outbuf).
                        # If the caller starts speaking, we must stop emitting any remaining
                        # buffered audio immediately so the next turn can proceed normally.
                        try:
                            async with self._pacer_lock:
                                self._outbuf.clear()
                        except Exception:
                            logger.debug("Failed to clear Grok egress buffer on barge-in", call_id=self._call_id, exc_info=True)
                        logger.info(
                            "🎤 User speech started (no active response); requesting platform flush",
                            call_id=self._call_id,
                            event_type=event_type,
                        )
                        # Notify the engine before provider audio-done cleanup.  The
                        # cleanup path can await transport drain work; putting it first
                        # makes buffered-tail interruptions feel sluggish even though
                        # xAI detected caller speech promptly.
                        await self._emit_provider_barge_in(event_type=event_type)
                        try:
                            await self._emit_audio_done()
                        except Exception:
                            logger.debug("Failed to stop Grok egress pacer on barge-in", call_id=self._call_id, exc_info=True)
                else:
                    logger.info("Grok input_audio_buffer ack", call_id=self._call_id, event_type=event_type)
            return

        # Additional transcript variants per guide
        if event_type == "response.output_audio_transcript.delta":
            delta = event.get("delta")
            text = None
            if isinstance(delta, dict):
                text = delta.get("text")
            elif isinstance(delta, str):
                text = delta
            if text:
                await self._emit_assistant_transcript(event, text, is_final=False)
            return

        if event_type == "response.output_audio_transcript.done":
            await self._emit_assistant_transcript(event, "", is_final=True)
            return

        # CRITICAL FIX #1: Handle session.updated ACK (following Deepgram pattern)
        if event_type == "session.updated":
            try:
                session = event.get("session", {})
                output_codec, reported_rate = self._ack_audio_format(session, "output")
                
                confirmed_voice = session.get("voice")
                requested_voice = self._session_voice or self.config.voice
                if isinstance(confirmed_voice, str) and confirmed_voice:
                    if requested_voice.lower() in GROK_BUILTIN_IDS:
                        voice_matches = requested_voice.lower() == confirmed_voice.lower()
                    else:
                        voice_matches = requested_voice == confirmed_voice
                    if not voice_matches:
                        logger.warning(
                            "Grok confirmed a different voice",
                            call_id=self._call_id,
                            requested_voice=requested_voice,
                            confirmed_voice=confirmed_voice,
                        )

                if output_codec:
                    self._set_output_format(
                        output_codec, self._ack_output_rate(output_codec, reported_rate), acknowledged=True
                    )
                    if reported_rate:
                        self._provider_reported_output_rate = reported_rate
                        _GROK_PROVIDER_OUTPUT_RATE.set(reported_rate)

                logger.info(
                    "✅ Grok session.updated ACK received",
                    confirmed_voice=confirmed_voice,
                    call_id=self._call_id,
                    output_format=self._provider_output_format,
                    reported_output_rate_hz=reported_rate,
                    sample_rate=self._active_output_sample_rate_hz,
                    acknowledged=self._outfmt_acknowledged,
                )

                # Unblock audio streaming (similar to Deepgram's _ack_event.set())
                if hasattr(self, '_session_ack_event') and self._session_ack_event:
                    self._session_ack_event.set()
                
            except Exception as exc:
                logger.error(
                    "Failed to process session.updated event",
                    call_id=self._call_id,
                    error=str(exc),
                    exc_info=True
                )
            return

        # Handle function calls from response.output_item.done events
        # This is the correct event per Grok Voice Agent API spec
        if event_type == "response.output_item.done":
            item = event.get("item", {})
            if item.get("type") == "function_call":
                call_id_field = item.get("call_id")
                function_name = item.get("name")
                # AudioDone can drain a bilateral farewell and commit hangup
                # before the provider delivers its final tool event. Do not run
                # a second terminal action or invent a successful tool result.
                if function_name == "hangup_call" and self._hangup_fallback_armed:
                    owner = getattr(self, "_tool_owner_session", None)
                    engine = getattr(getattr(self, "_ari_client", None), "engine", None)
                    if owner is not None and (
                        owner.cleanup_in_progress or owner.cleanup_completed
                        or self._call_id in getattr(engine, "_terminal_hangup_started", set())
                    ):
                        logger.info("Ignored late Grok hangup after terminal fallback", call_id=self._call_id)
                        return
                # Register a response.done sentinel for this response BEFORE we dispatch
                # the tool handler. The handler will await this event before submitting
                # function_call_output, so the parent response has time to commit to the
                # conversation on the server side. Without this, fast tools race ahead of
                # response.done and Grok rejects the output with invalid_tool_call_id.
                resp_id = event.get("response_id") or self._current_response_id
                if resp_id and tool_registry.canonicalize_tool_name(function_name) == "blind_transfer":
                    self._handoff_evidence.turn(self._call_id, resp_id)["blind_transfer_parent"] = True
                if resp_id and resp_id not in self._response_done_events:
                    self._response_done_events[resp_id] = asyncio.Event()
                # Track the call_id so the error handler can correlate a later
                # "invalid_tool_call_id" rejection back to a known submission.
                if call_id_field:
                    self._record_recent_tool_call_id(call_id_field)
                logger.info(
                    "📞 Grok function call detected",
                    call_id=self._call_id,
                    function_call_id=call_id_field,
                    function_name=function_name,
                    response_id=resp_id,
                )
                # Handle function call via tool adapter
                task = asyncio.create_task(self._handle_function_call({**event, "response_id": resp_id}))
                task.add_done_callback(_log_provider_task_exception)
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
            return

        logger.debug("Unhandled Grok Voice Agent event", event_type=event_type)

    async def _handle_output_audio(self, audio_b64: str, *, response_id: Optional[str] = None):
        if self._drop_output_until_next_response:
            logger.debug(
                "Dropping Grok audio from locally interrupted response",
                call_id=self._call_id,
                response_id=self._current_response_id or self._assistant_audio_response_id,
            )
            return
        try:
            raw_bytes = base64.b64decode(audio_b64)
        except Exception:
            logger.warning("Invalid base64 audio payload from Grok", call_id=self._call_id)
            return

        if not raw_bytes:
            return

        # Mark audio observed for this response id (used for reliable hangup behavior).
        try:
            if self._current_response_id:
                self._audio_seen_response_ids.add(self._current_response_id)
        except Exception:
            pass

        # Track turn latency on first audio output (Milestone 21 - Call History)
        if self._turn_start_time is not None and not self._turn_first_audio_received:
            self._turn_first_audio_received = True
            turn_latency_ms = (time.time() - self._turn_start_time) * 1000
            # Save to session for call history
            if self._session_store and self._call_id:
                try:
                    call_id_copy = self._call_id
                    latency_copy = turn_latency_ms
                    async def save_latency():
                        try:
                            session = await self._session_store.get_by_call_id(call_id_copy)
                            if session:
                                session.turn_latencies_ms.append(latency_copy)
                                await self._session_store.upsert_call(session)
                                logger.debug("Turn latency saved to session", call_id=call_id_copy, latency_ms=round(latency_copy, 1))
                            else:
                                logger.debug("Session not found for latency tracking", call_id=call_id_copy)
                        except Exception as e:
                            logger.debug("Failed to save turn latency", call_id=call_id_copy, error=str(e))
                    task = asyncio.create_task(save_latency())
                    task.add_done_callback(_log_provider_task_exception)
                    self._background_tasks.add(task)
                    task.add_done_callback(self._background_tasks.discard)
                except Exception as e:
                    logger.debug("Failed to create latency save task", error=str(e))
            logger.info("Turn latency recorded", call_id=self._call_id, latency_ms=round(turn_latency_ms, 1))

        # Always update the output meter with provider-native bytes
        self._update_output_meter(len(raw_bytes))

        # Fast-path: only after server ACK, if provider emits μ-law and downstream target is μ-law@8k, pass through bytes
        target_enc = (self.config.target_encoding or "").lower()
        if (
            self._outfmt_acknowledged
            and self._provider_output_format in ("g711_ulaw", "ulaw", "mulaw", "g711", "mu-law")
            and target_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law")
            and int(self.config.target_sample_rate_hz or 0) == 8000
            and int(round(self._active_output_sample_rate_hz or 8000)) == 8000
        ):
            outbound = raw_bytes
        else:
            # Otherwise, normalize to PCM16 using either ACK'ed format or our declared format, then convert.
            effective_fmt = self._provider_output_format
            if not self._outfmt_acknowledged:
                if not self._inference_logged:
                    logger.info(
                        "Using requested Grok output format pending acknowledgement",
                        call_id=self._call_id, output_format=effective_fmt,
                        sample_rate=self._active_output_sample_rate_hz,
                    )
                    self._inference_logged = True

            # Decode to PCM16 according to effective format
            if effective_fmt in ("g711_ulaw", "ulaw", "mulaw", "g711", "mu-law"):
                try:
                    pcm_provider_output = mulaw_to_pcm16le(raw_bytes)
                except Exception:
                    logger.warning("Failed to convert μ-law provider output to PCM16", call_id=self._call_id, exc_info=True)
                    return
            elif effective_fmt == "g711_alaw":
                pcm_provider_output = audioop.alaw2lin(raw_bytes, 2)
            else:
                pcm_provider_output = raw_bytes

            target_rate = self.config.target_sample_rate_hz
            source_rate = int(self._active_output_sample_rate_hz or self.config.output_sample_rate_hz)
            pcm_target, self._output_resample_state = resample_audio(
                pcm_provider_output,
                source_rate,
                target_rate,
                state=self._output_resample_state,
                mode=self._output_resampler_mode,
            )
            if not self._output_resampler_logged:
                alias_safe = bool(
                    self._output_resampler_mode == "bandlimited"
                    and source_rate > target_rate
                    and source_rate % target_rate == 0
                )
                logger.info(
                    "Grok output resampler selected",
                    call_id=self._call_id,
                    configured_mode=self._output_resampler_mode,
                    active_mode=("bandlimited" if alias_safe else "linear"),
                    source_rate_hz=source_rate,
                    target_rate_hz=target_rate,
                    alias_safe=alias_safe,
                )
                self._output_resampler_logged = True

            outbound = convert_pcm16le_to_target_format(pcm_target, self.config.target_encoding)
            if not outbound:
                return

        # Retain bytes only when a provider pacer will consume them. The
        # immediate/transport-paced path must not accumulate a second copy.
        if self._egress_pacer_enabled:
            async with self._pacer_lock:
                if not self._outbuf:
                    self._stage_buffer_response_id = response_id
                    self._stage_buffer_purpose = self._stage_turn.active_purpose if response_id and response_id == self._stage_turn.response_id else None
                elif getattr(self, "_stage_buffer_response_id", None) != response_id:
                    self._stage_buffer_response_id = None
                    self._stage_buffer_purpose = None
                self._outbuf.extend(outbound)
            await self._ensure_pacer_started()
        else:
            # Fallback to immediate emit (legacy behavior)
            if self.on_event:
                if not self._first_output_chunk_logged:
                    logger.info(
                        "Grok first audio chunk",
                        call_id=self._call_id,
                        bytes=len(outbound),
                        target_encoding=self.config.target_encoding,
                    )
                    self._first_output_chunk_logged = True
                self._in_audio_burst = True
                try:
                    await self.on_event(
                        {
                            "type": "AgentAudio",
                            "stage_purpose": self._stage_turn.active_purpose if response_id and response_id == self._stage_turn.response_id else None,
                            "audio_item_id": self._assistant_audio_item_id,
                            "audio_content_index": self._assistant_audio_content_index,
                            "data": outbound,
                            "streaming_chunk": True,
                            "call_id": self._call_id,
                            "encoding": (self.config.target_encoding or "slin16"),
                            "sample_rate": self.config.target_sample_rate_hz,
                        }
                    )
                except Exception:
                    logger.error("Failed to emit AgentAudio event", call_id=self._call_id, exc_info=True)

    async def _emit_audio_done(self):
        if not self.on_event or not self._call_id:
            return
        try:
            if self._in_audio_burst:
                await self.on_event(
                    {
                        "type": "AgentAudioDone",
                        "streaming_done": True, "_handoff_complete": False,
                        "audio_response_id": self._current_response_id,
                        "call_id": self._call_id,
                    }
                )
        except Exception:
            logger.error("Failed to emit AgentAudioDone event", call_id=self._call_id, exc_info=True)
        finally:
            self._in_audio_burst = False
            # Pause pacer between bursts so we don't emit prolonged silence
            try:
                self._pacer_running = False
                if self._pacer_task and not self._pacer_task.done():
                    self._pacer_task.cancel()
            except Exception:
                logger.debug("Failed to pause pacer on AgentAudioDone", call_id=self._call_id, exc_info=True)
            self._output_resample_state = None
            self._output_resampler_logged = False
            self._first_output_chunk_logged = False

        # If a hangup was requested and we just finished emitting the farewell audio, trigger hangup now.
        if self._farewell_waiting_for_audio_done and self._farewell_response_id is not None:
            # CRITICAL: Cancel the farewell timeout BEFORE emitting HangupReady to prevent
            # race condition where both farewell_completed and farewell_timeout fire.
            self._cancel_farewell_timeout()
            
            self._farewell_waiting_for_audio_done = False
            self._farewell_response_id = None
            try:
                await self.on_event(
                    {
                        "type": "HangupReady",
                        "call_id": self._call_id,
                        "reason": "farewell_completed",
                        "had_audio": True,
                    }
                )
            except Exception:
                logger.error("Failed to emit HangupReady after output_audio.done", call_id=self._call_id, exc_info=True)

    async def _emit_transcript(self, text: str, *, is_final: bool, role: str = "assistant", response_id: Optional[str] = None):
        if not self.on_event or not self._call_id:
            return

        payload = {
            "type": "Transcript",
            "role": role,
            "stage_purpose": self._stage_turn.purpose(response_id) if response_id else None,
            "call_id": self._call_id,
            "text": text,
            "is_final": is_final,
        }
        try:
            await self.on_event(payload)
        except Exception:
            logger.error("Failed to emit transcript event", call_id=self._call_id, exc_info=True)


    def _assistant_transcript_key(self, event: Dict[str, Any]) -> str:
        response = event.get("response") or {}
        response_id = event.get("response_id") or response.get("id") or self._current_response_id
        item_id = event.get("item_id")
        response_key = response_id or "unscoped"
        if item_id:
            return f"{response_key}:{item_id}"
        return str(response_key)

    async def _emit_assistant_transcript(
        self,
        event: Dict[str, Any],
        text: str,
        *,
        is_final: bool,
    ) -> None:
        """Accumulate/finalize only the matching assistant response item."""
        key = self._assistant_transcript_key(event)
        if text:
            self._assistant_transcript_buffers[key] = (
                self._assistant_transcript_buffers.get(key, "") + text
            )
            if not is_final:
                await self._emit_transcript(text, is_final=False, response_id=event.get("response_id"))
                return

        if not is_final:
            return
        keys = [key]
        if not event.get("item_id"):
            prefix = f"{key}:"
            keys.extend(
                candidate
                for candidate in self._assistant_transcript_buffers
                if candidate.startswith(prefix)
            )
        parts = [
            self._assistant_transcript_buffers.pop(candidate, "")
            for candidate in dict.fromkeys(keys)
        ]
        parts = [part for part in parts if part]
        complete = ""
        for part in parts:
            if complete and not complete[-1].isspace() and not part[0].isspace():
                complete += " "
            complete += part
        if not complete:
            return
        await self.handoff_transcript(self._call_id, complete, event.get("response_id") or (event.get("response") or {}).get("id") or self._current_response_id)
        await self._track_conversation("assistant", complete)
        await self._emit_transcript(complete, is_final=True, response_id=event.get("response_id"))

    async def _track_conversation(self, role: str, text: str):
        """Track conversation turns for email tools (similar to Deepgram implementation)."""
        
        if not self._call_id or not text:
            return
        
        if not hasattr(self, '_session_store') or not self._session_store:
            logger.debug(
                "⚠️ Session store not available for conversation tracking",
                call_id=self._call_id,
                role=role
            )
            return
        
        try:
            session = await self._session_store.get_by_call_id(self._call_id)
            if session:
                # Add to conversation history
                append_history(session, role, text)
                # Update session
                await self._session_store.upsert_call(session)
                logger.debug(
                    "✅ Tracked conversation message",
                    call_id=self._call_id,
                    role=role,
                    text_preview=text[:50] + "..." if len(text) > 50 else text
                )
                
                # End-of-call fallback: if Grok speaks a clear farewell but never invokes the
                # hangup_call tool (observed pattern on call 1779495102.759: model said goodbye
                # three times in a row without ever calling the tool), arm cleanup_after_tts on
                # the session so the engine hangs up cleanly once the audio finishes playing.
                # Requires BOTH user AND assistant to signal end-of-call to avoid premature hangup
                # mid-conversation. Mirrors the pattern in google_live._maybe_arm_cleanup_after_tts.
                if (
                    role == "assistant"
                    and not self._hangup_after_response
                    and not self._hangup_fallback_armed
                    and not isinstance(getattr(session, "pending_deferred_transfer", None), dict)
                ):
                    assistant_lower = (text or "").lower()
                    user_lower = (self._last_final_user_text or "").lower()
                    assistant_farewell = text_contains_marker_word(
                        assistant_lower, (
                            "goodbye", "good bye", "have a great day", "have a good day",
                            "have a nice day", "take care", "talk to you later", "see you",
                            "the call will end", "i'll hang up", "ill hang up", "ending the call",
                        )
                    )
                    user_farewell = text_contains_marker_word(
                        user_lower, (
                            "goodbye", "good bye", "bye", "thank you. goodbye", "thanks goodbye",
                            "that's all", "thats all", "hang up", "end the call", "end call",
                            "no thank you", "no thanks",
                        )
                    )
                    if assistant_farewell and user_farewell:
                        try:
                            session.cleanup_after_tts = True
                            await self._session_store.upsert_call(session)
                            self._hangup_fallback_armed = True
                            logger.info(
                                "🔚 Armed cleanup_after_tts (assistant + user farewell, no hangup_call tool)",
                                call_id=self._call_id,
                            )
                            logger.debug(
                                "Farewell fallback evidence", call_id=self._call_id,
                                user_hint=self._last_final_user_text[:80],
                                assistant_hint=text[:80],
                            )
                        except Exception:
                            logger.debug(
                                "Failed to arm cleanup_after_tts fallback",
                                call_id=self._call_id,
                                exc_info=True,
                            )
                    elif assistant_farewell:
                        # Just log the mismatch; don't arm hangup if user didn't signal end.
                        logger.warning(
                            "⚠️  AI used farewell phrase without invoking hangup_call tool (user end-intent not detected)",
                            call_id=self._call_id,
                        )
                        logger.debug(
                            "Text preview", call_id=self._call_id,
                            text_preview=text[:100],
                            last_user=self._last_final_user_text[:80],
                        )
            else:
                logger.warning(
                    "⚠️ Session not found for conversation tracking",
                    call_id=self._call_id
                )
        except Exception as e:
            logger.error(
                "❌ Failed to track conversation",
                call_id=self._call_id,
                error=str(e),
                exc_info=True
            )

    async def _keepalive_loop(self):
        try:
            while self.websocket and self.websocket.state.name == "OPEN":
                await asyncio.sleep(_KEEPALIVE_INTERVAL_SEC)
                if not self.websocket or self.websocket.state.name != "OPEN":
                    break
                try:
                    # Use native WebSocket ping control frames instead of
                    # sending an application-level {"type":"ping"} event,
                    # which Realtime rejects with invalid_request_error.
                    async with self._send_lock:
                        if self.websocket and self.websocket.state.name == "OPEN":
                            await self.websocket.ping()
                except asyncio.CancelledError:
                    break
                except Exception:
                    logger.debug("Grok keepalive failed", call_id=self._call_id, exc_info=True)
                    break
                self._maybe_warn_long_session()
        except asyncio.CancelledError:
            pass

    def _maybe_warn_long_session(self) -> None:
        if self._session_warned_long_session or not self._session_started_ts:
            return
        threshold = float(getattr(self.config, "session_warn_after_seconds", 28 * 60) or 0)
        if threshold <= 0:
            return
        elapsed = time.monotonic() - self._session_started_ts
        if elapsed < threshold:
            return
        self._session_warned_long_session = True
        logger.warning(
            "Grok session reached the configured long-session warning threshold",
            call_id=self._call_id,
            provider_key=self.provider_key,
            elapsed_seconds=int(elapsed),
            threshold_seconds=int(threshold),
        )

    async def _reconnect_with_backoff(self):
        call_id = self._call_id
        if not call_id:
            return
        self._cancel_greeting_retry()
        self._greeting_completed = True
        # Any in-flight _handle_function_call tasks were waiting on response.done
        # sentinels for the OLD connection. Signal them now so they unblock and
        # exit cleanly instead of later trying to submit a stale
        # function_call_output on the NEW websocket — which would either raise
        # (ws closed) or produce another invalid_tool_call_id rejection. We can't
        # cancel them from here without risk (they may be mid-tool), so the best
        # we can do is release the gate and clear the map.
        try:
            for _evt in self._response_done_events.values():
                _evt.set()
            self._response_done_events.clear()
        except Exception:
            logger.debug("Failed to release response.done sentinels on reconnect", exc_info=True)
        backoff = 0.5
        for attempt in range(1, 6):
            if self._closing or self._closed:
                return
            try:
                url = self._build_ws_url()
                headers = [
                    ("Authorization", f"Bearer {self.config.api_key}"),
                ]
                logger.info("Reconnecting to Grok Voice Agent", call_id=call_id, attempt=attempt, provider_key=self.provider_key)
                self.websocket = await websockets.connect(url, additional_headers=headers)
                # Reset minor state
                self._pending_response = False
                self._in_audio_burst = False
                self._first_output_chunk_logged = False
                # Send session update again and restart loops
                await self._send_session_update()
                self._log_session_assumptions()
                self._receive_task = asyncio.create_task(self._receive_loop())
                self._keepalive_task = asyncio.create_task(self._keepalive_loop())
                logger.info("Grok Voice Agent reconnected", call_id=call_id, provider_key=self.provider_key)
                return
            except Exception:
                logger.warning("Grok Voice Agent reconnect failed", call_id=call_id, attempt=attempt, provider_key=self.provider_key, exc_info=True)
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    return
                backoff = min(6.0, backoff * 2)
        logger.error("Grok Voice Agent reconnection exhausted attempts", call_id=call_id, provider_key=self.provider_key)

    # ------------------------------------------------------------------ #
    # Metrics and session metadata helpers ------------------------------ #
    # ------------------------------------------------------------------ #

    def _reset_output_meter(self) -> None:
        self._output_meter_start_ts = 0.0
        self._output_meter_last_log_ts = 0.0
        self._output_meter_bytes = 0
        self._output_rate_warned = False

    def _log_session_assumptions(self) -> None:
        call_id = self._call_id
        if not call_id:
            return

        assumed_output = int(getattr(self.config, "output_sample_rate_hz", 0) or 0)
        try:
            _GROK_ASSUMED_OUTPUT_RATE.set(assumed_output)
        except Exception:
            pass

        info_payload = {
            "input_encoding": str(getattr(self.config, "input_encoding", "") or ""),
            "input_sample_rate_hz": str(getattr(self.config, "input_sample_rate_hz", "") or ""),
            "provider_input_encoding": str(getattr(self.config, "provider_input_encoding", "") or ""),
            "provider_input_sample_rate_hz": str(getattr(self.config, "provider_input_sample_rate_hz", "") or ""),
            "output_encoding": self._provider_output_format,
            "output_sample_rate_hz": str(int(self._active_output_sample_rate_hz or getattr(self.config, "output_sample_rate_hz", "") or 0)),
            "target_encoding": str(getattr(self.config, "target_encoding", "") or ""),
            "target_sample_rate_hz": str(getattr(self.config, "target_sample_rate_hz", "") or ""),
        }

        try:
            _GROK_SESSION_AUDIO_INFO.info(info_payload)
        except Exception:
            pass

        try:
            logger.info(
                "Grok session assumptions",
                call_id=call_id,
                input_encoding=info_payload["input_encoding"],
                input_sample_rate_hz=info_payload["input_sample_rate_hz"],
                provider_input_sample_rate_hz=info_payload["provider_input_sample_rate_hz"],
                output_sample_rate_hz=info_payload["output_sample_rate_hz"],
                target_encoding=info_payload["target_encoding"],
                target_sample_rate_hz=info_payload["target_sample_rate_hz"],
            )
        except Exception:
            logger.debug("Failed to log Grok session assumptions", exc_info=True)

    def _update_output_meter(self, chunk_bytes: int) -> None:
        if not chunk_bytes or not self._call_id:
            return

        now = time.monotonic()
        if not self._output_meter_start_ts:
            self._output_meter_start_ts = now
            self._output_meter_last_log_ts = now

        self._output_meter_bytes += chunk_bytes
        elapsed = max(1e-6, now - self._output_meter_start_ts)
        bytes_per_sample = max(1, self._session_output_bytes_per_sample)
        measured_rate = (self._output_meter_bytes / bytes_per_sample) / elapsed

        # Guardrails: when target is μ-law, avoid "learning" sub-8kHz rates unless PCM is confirmed
        try:
            target_is_ulaw = str(getattr(self.config, "target_encoding", "") or "").lower() in (
                "ulaw",
                "mulaw",
                "g711_ulaw",
                "mu-law",
            )
        except Exception:
            target_is_ulaw = False
        confirmed_pcm = bool(self._outfmt_acknowledged and self._provider_output_format == "pcm16")

        try:
            _GROK_MEASURED_OUTPUT_RATE.set(measured_rate)
        except Exception:
            pass

        # Early drift correction (within ~250ms) so we don't wait a full second
        # before aligning the active source rate. This minimizes initial warble.
        try:
            assumed_now = float(self._active_output_sample_rate_hz or getattr(self.config, "output_sample_rate_hz", 0) or 0)
        except Exception:
            assumed_now = float(getattr(self.config, "output_sample_rate_hz", 0) or 0)
        # CRITICAL FIX: Never adjust sample rate based on measured_rate for streaming audio
        # Grok sends audio at playback speed (real-time), not processing speed.
        # Measuring bytes/time gives playback rate (~1-3 kHz), NOT sample rate (24kHz).
        # Always keep the configured sample rate (24000 Hz) for accurate resampling.
        if elapsed >= 0.25 and assumed_now > 0:
            try:
                drift_now = abs(measured_rate - assumed_now) / assumed_now
            except Exception:
                drift_now = 0.0
            if drift_now > 0.10 and not self._output_rate_warned:
                self._output_rate_warned = True
                # Log the drift for diagnostics but DO NOT change _active_output_sample_rate_hz
                logger.debug(
                    "Grok output rate drift detected (expected for real-time streaming)",
                    call_id=self._call_id,
                    measured_rate_hz=round(measured_rate, 2),
                    configured_rate_hz=assumed_now,
                    note="Measured rate reflects playback speed, not sample rate. Ignoring.",
                )

        if now - self._output_meter_last_log_ts >= 1.0:
            self._output_meter_last_log_ts = now
            assumed = float(self._active_output_sample_rate_hz or getattr(self.config, "output_sample_rate_hz", 0) or 0)
            reported = self._provider_reported_output_rate
            log_payload = {
                "call_id": self._call_id,
                "assumed_output_sample_rate_hz": assumed or None,
                "provider_reported_sample_rate_hz": reported,
                "measured_output_sample_rate_hz": round(measured_rate, 2),
                "window_seconds": round(elapsed, 2),
                "bytes_window": self._output_meter_bytes,
            }
            try:
                logger.info(
                    "Grok output rate check",
                    **{k: v for k, v in log_payload.items() if v is not None},
                )
            except Exception:
                logger.debug("Failed to log Grok output rate check", exc_info=True)

            # CRITICAL FIX: Same as above - do not adjust rate based on measured_rate
            # Keep this section for logging only, never modify _active_output_sample_rate_hz
            if assumed > 0:
                drift = abs(measured_rate - assumed) / assumed
                # Log drift for diagnostics only - rate adjustment removed
                if drift > 0.10:
                    try:
                        logger.debug(
                            "Grok output rate drift info (streaming timing, not sample rate error)",
                            call_id=self._call_id,
                            measured_streaming_rate_hz=round(measured_rate, 2),
                            configured_sample_rate_hz=assumed,
                            provider_reported_rate_hz=reported,
                            drift_ratio=round(drift, 4),
                            note="This is expected for real-time streaming. Sample rate remains fixed.",
                        )
                    except Exception:
                        logger.debug("Failed to log Grok output rate info", exc_info=True)

            # Sparse bursts and caller silence cannot invalidate a negotiated format.
            try:
                if not self._fallback_pcm24k_done and not self._outfmt_acknowledged:
                    # Use pacer start when available, otherwise meter start as a conservative window
                    window_anchor = self._pacer_start_ts if self._pacer_start_ts > 0.0 else self._output_meter_start_ts
                    window = now - window_anchor if window_anchor > 0.0 else elapsed
                    if window >= 10.0 and measured_rate and measured_rate < 7600.0:
                        asyncio.create_task(self._switch_to_pcm24k_output())
                        self._fallback_pcm24k_done = True
            except Exception:
                logger.debug("PCM24k fallback evaluation error", exc_info=True)

    async def _ensure_pacer_started(self) -> None:
        if self._pacer_running:
            return
        if not self.on_event or not self._call_id:
            return
        self._pacer_running = True
        self._pacer_start_ts = time.monotonic()
        
        # With server_vad, xAI requires continuous input_audio_buffer.append.  Clearing
        # here can erase a caller's overlapping utterance exactly when local VAD has
        # stopped playback and the replacement turn is being captured.  Preserve the
        # legacy clear only for explicit manual/non-VAD sessions.
        if not self._server_vad_enabled():
            try:
                await self._send_json(
                    {
                        "type": "input_audio_buffer.clear",
                        "event_id": f"clear-echo-{uuid.uuid4()}",
                    }
                )
                logger.debug("🔇 Cleared Grok input buffer in manual turn mode", call_id=self._call_id)
            except Exception:
                logger.debug("Failed to clear input buffer", call_id=self._call_id, exc_info=True)
        
        try:
            if self._pacer_task and not self._pacer_task.done():
                self._pacer_task.cancel()
        except Exception:
            pass
        self._pacer_task = asyncio.create_task(self._pacer_loop())

    async def _pacer_loop(self) -> None:
        call_id = self._call_id
        if not call_id or not self.on_event:
            self._pacer_running = False
            return
        # Determine 20ms chunk sizing based on target encoding/sample-rate
        chunk_bytes, silence_factory = self._pacer_params()
        warmup_bytes = int(max(0, self._egress_pacer_warmup_ms) / 20) * chunk_bytes
        # Warm-up buffer
        try:
            while self.websocket and self.websocket.state.name == "OPEN" and self._pacer_running:
                async with self._pacer_lock:
                    buf_len = len(self._outbuf)
                if buf_len >= warmup_bytes or not self._egress_pacer_enabled:
                    break
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("Pacer warm-up error", call_id=call_id, exc_info=True)

        # Emit loop at 20 ms cadence
        try:
            while self.websocket and self.websocket.state.name == "OPEN" and self._pacer_running:
                chunk = b""
                async with self._pacer_lock:
                    stage_purpose = self._stage_buffer_purpose
                    if len(self._outbuf) >= chunk_bytes:
                        chunk = bytes(self._outbuf[:chunk_bytes])
                        del self._outbuf[:chunk_bytes]
                handoff_real_audio = bool(chunk)
                if not chunk:
                    # Underrun: emit silence to maintain cadence
                    self._pacer_underruns += 1
                    chunk = silence_factory(chunk_bytes)

                # Track whether we're emitting real audio (not silence) for echo gating
                # NOTE: We do NOT set _in_audio_burst=False during silence here!
                # The burst flag must remain True until response.audio.done fires,
                # otherwise AgentAudioDone won't be emitted and the stream queue
                # won't be cleared for the next response.
                has_buffered_audio = len(self._outbuf) > 0
                is_first_real_chunk = chunk and self._pacer_underruns == 0
                
                if has_buffered_audio or is_first_real_chunk:
                    self._in_audio_burst = True
                    if not self._first_output_chunk_logged:
                        try:
                            logger.info(
                                "Grok first paced audio chunk",
                                call_id=call_id,
                                bytes=len(chunk),
                                target_encoding=self.config.target_encoding,
                            )
                        except Exception:
                            pass
                        self._first_output_chunk_logged = True
                # Don't clear _in_audio_burst during silence - let response.audio.done handle it
                
                try:
                    await self.on_event(
                        {
                            "type": "AgentAudio", "_handoff_real_audio": handoff_real_audio,
                            "stage_purpose": stage_purpose if handoff_real_audio else None,
                            "data": chunk,
                            "streaming_chunk": True,
                            "call_id": call_id,
                            "encoding": (self.config.target_encoding or "slin16"),
                            "sample_rate": self.config.target_sample_rate_hz,
                        }
                    )
                except Exception:
                    logger.error("Failed to emit paced AgentAudio", call_id=call_id, exc_info=True)
                await asyncio.sleep(0.02)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.debug("Pacer loop error", call_id=call_id, exc_info=True)
        finally:
            self._pacer_running = False
            self._in_audio_burst = False  # Always clear when pacer stops

    def _pacer_params(self) -> (int, Any):
        # Compute chunk size for 20 ms frames and a silence factory matching target encoding
        enc = (self.config.target_encoding or "ulaw").lower()
        rate = int(self.config.target_sample_rate_hz or 8000)
        if enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law"):
            bytes_per_sample = 1
            chunk_bytes = int(rate / 50) * bytes_per_sample
            def silence(n: int) -> bytes:
                return bytes([0xFF]) * max(0, n)
            return chunk_bytes, silence
        # PCM16 path (e.g., slin16)
        bytes_per_sample = 2
        chunk_bytes = int(rate / 50) * bytes_per_sample
        def silence(n: int) -> bytes:
            return b"\x00" * max(0, n)
        return chunk_bytes, silence

    async def _switch_to_pcm24k_output(self) -> None:
        if not self.websocket or self.websocket.state.name != "OPEN":
            return
        call_id = self._call_id
        try:
            logger.warning(
                "Switching Grok output to PCM16@24k due to sustained low measured rate",
                call_id=call_id,
            )
        except Exception:
            pass
        if self._is_ga:
            pcm_session = {"audio": {"output": self._audio_output_config("audio/pcm", 24000)}}
        else:
            pcm_session = {"output_audio_format": "pcm16"}
        payload: Dict[str, Any] = {
            "type": "session.update",
            "event_id": f"sess-{uuid.uuid4()}",
            "session": self._ga_session_type(pcm_session),
        }
        try:
            await self._send_json(payload)
            self._set_output_format("pcm16", 24000, acknowledged=False)
            self._provider_reported_output_rate = None
        except Exception:
            logger.debug("Failed to switch Grok session to PCM16@24k", call_id=call_id, exc_info=True)

    @staticmethod
    def _extract_sample_rate(fmt: Any) -> Optional[int]:
        if isinstance(fmt, str):
            # Some previews may send "pcm16@24000"
            if "@" in fmt:
                try:
                    return int(fmt.split("@", 1)[1])
                except (IndexError, ValueError, OverflowError):
                    return None
            return None
        if not isinstance(fmt, dict):
            return None
        for key in ("sample_rate", "sample_rate_hz", "rate"):
            value = fmt.get(key)
            if value is None:
                continue
            try:
                rate = float(value)
                if rate.is_integer():
                    return int(rate)
            except (TypeError, ValueError, OverflowError):
                continue
        return None

    @staticmethod
    def _extract_encoding(fmt: Any) -> Optional[str]:
        if isinstance(fmt, str):
            if "@" in fmt:
                return fmt.split("@", 1)[0].strip().lower()
            return fmt.lower()
        if not isinstance(fmt, dict):
            return None
        for key in ("encoding", "format", "type"):
            value = fmt.get(key)
            if isinstance(value, str) and value.strip():
                return value.lower()
        return None

    def _clear_metrics(self, call_id: Optional[str]) -> None:
        self._reset_output_meter()
