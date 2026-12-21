"""
Google Gemini Live API provider implementation.

This module integrates Google's Gemini Live API (bidirectional streaming) into the
Asterisk AI Voice Agent. Audio from AudioSocket is resampled to PCM16 @ 16 kHz,
streamed to Gemini Live API, and PCM16 output is resampled to the configured
downstream AudioSocket format (µ-law or PCM16 8 kHz).

Key features:
- Real-time bidirectional voice streaming
- Native audio processing (no separate STT/TTS)
- Built-in Voice Activity Detection (VAD)
- Barge-in support
- Function calling / tool use
- Session management for long conversations
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import json
import math
import os
import time
import struct
import audioop
import re
import uuid
from typing import AbstractSet, Any, Awaitable, Callable, Dict, Optional, List, Tuple
from collections import deque

import websockets
from .connection_recovery import connect_with_recovery, is_transient_connect_error
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosedError, ConnectionClosedOK

try:
    import google.auth
    import google.auth.transport.requests
    _GOOGLE_AUTH_AVAILABLE = True
except ImportError:
    _GOOGLE_AUTH_AVAILABLE = False

from structlog import get_logger
from prometheus_client import Gauge, Counter

from .realtime_stage import NativeAudioTurn
from .base import AIProviderInterface, ProviderCapabilities
from src.core.transcript_log import append_history
from ..utils.voice_catalog import known_voice_map
from ..utils.provider_catalog import GOOGLE_FAST_LIVE_MODELS, provider_default
from ..audio import (
    convert_pcm16le_to_target_format,
    mulaw_to_pcm16le,
    resample_audio,
    resolve_output_resampler_policy,
)
from ..config import GoogleProviderConfig
from src.tools.telephony.hangup_policy import normalize_hangup_policy, text_contains_marker_word
from src.tools.adapters.sanitize import sanitize_tool_result_for_json_string

# Tool calling support
from src.tools.registry import tool_registry
from src.tools.base import ToolExecutionBehavior, ToolResponseScheduling
from src.tools.adapters.google import GoogleToolAdapter
from src.tools.execution_history import record_in_call_tool_result

logger = get_logger(__name__)


def build_vertex_live_websocket_url(location: str) -> str:
    """Select Google's regional or jurisdictional multi-region Live host."""
    if location in ("us", "eu"):
        host = f"aiplatform.{location}.rep.googleapis.com"
    else:
        host = f"{location}-aiplatform.googleapis.com"
    return f"wss://{host}/ws/google.cloud.aiplatform.v1.LlmBidiService/BidiGenerateContent"


def _merge_transcription_fragment(buffer: str, fragment: str, last_fragment: str) -> Tuple[str, str]:
    """
    Merge a transcription fragment into an existing buffer.

    Some providers repeat the same fragment or send cumulative text. This helper keeps the
    resulting transcript stable (prevents duplicated phrases like "Goodbye!Goodbye!").
    """
    fragment = str(fragment or "")
    if not fragment:
        return buffer, last_fragment

    # Drop exact duplicate fragment repeats.
    if fragment == last_fragment:
        return buffer, last_fragment

    # If the provider sends cumulative text (new fragment contains the full buffer), replace.
    if buffer and fragment.startswith(buffer):
        return fragment, fragment

    # If we somehow receive a fragment that is already fully present as the suffix, ignore.
    if buffer and buffer.endswith(fragment):
        return buffer, fragment

    return f"{buffer}{fragment}", fragment

# Constants
_GEMINI_INPUT_RATE = 16000  # Gemini requires 16kHz input
_GEMINI_OUTPUT_RATE = 24000  # Gemini outputs 24kHz audio
_COMMIT_INTERVAL_SEC = 0.02  # 20ms chunks (320 bytes at 16kHz)
_KEEPALIVE_INTERVAL_SEC = 15.0

# VAD sensitivity values accepted by the Google Live API.
# Any other value (e.g. *_MEDIUM) causes a WebSocket close 1007 at setup.
VALID_EOS_SENSITIVITY = {"END_SENSITIVITY_HIGH", "END_SENSITIVITY_LOW", "END_SENSITIVITY_UNSPECIFIED"}
VALID_SOS_SENSITIVITY = {"START_SENSITIVITY_HIGH", "START_SENSITIVITY_LOW", "START_SENSITIVITY_UNSPECIFIED"}


def coerce_vad_sensitivity(value: Optional[str], valid: AbstractSet[str], default: str) -> str:
    """Return value if it is an API-accepted sensitivity, else the safe default.
    Google Live rejects unknown values (e.g. *_MEDIUM) with WS close 1007."""
    return value if value in valid else default


def resolve_google_voice(session_voice: Optional[str], configured: Optional[str]) -> str:
    """Resolve the prebuilt voice name for a session.

    Per-agent voice override wins over the configured ``tts_voice_name``;
    "Aoede" is the shipped fallback. Overrides are validated (case-insensitive,
    canonicalized) against the known prebuilt-voice catalog — Google rejects
    unknown names at session setup, so a stale free-text value from the
    pre-7.3.0 display-only agent field falls back to the configured voice
    instead of failing the call.
    """
    if isinstance(session_voice, str) and session_voice.strip():
        canonical = known_voice_map("google_live").get(session_voice.strip().lower())
        if canonical:
            return canonical
        logger.warning(
            "Agent voice is not a known Google Live prebuilt voice; using configured voice",
            requested_voice=session_voice.strip(),
        )
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return "Aoede"


# Metrics
_GOOGLE_LIVE_SESSIONS = Gauge(
    "ai_agent_google_live_active_sessions",
    "Number of active Google Live API sessions",
)
_GOOGLE_LIVE_AUDIO_SENT = Counter(
    "ai_agent_google_live_audio_bytes_sent",
    "Total audio bytes sent to Google Live API",
)
_GOOGLE_LIVE_AUDIO_RECEIVED = Counter(
    "ai_agent_google_live_audio_bytes_received",
    "Total audio bytes received from Google Live API",
)


class GoogleLiveProvider(AIProviderInterface):
    """
    Google Gemini Live API provider using bidirectional WebSocket streaming.

    Lifecycle:
    1. start_session(call_id) -> establishes WebSocket, sends setup message
    2. send_audio(bytes) -> converts AudioSocket frames to PCM16 16kHz, streams to Gemini
    3. Receive server responses: audio, text transcription, tool calls
    4. stop_session() -> closes WebSocket and cancels background tasks

    Audio flow:
    - Input: 8kHz µ-law → 16kHz PCM16 → Gemini Live API
    - Output: 24kHz PCM16 from Gemini → 8kHz µ-law/PCM16 → AudioSocket
    """
    transcript_capability = "finals_lagged"
    DEFAULT_LIVE_MODEL = provider_default("google_live", "llm_model")
    GEMINI_3_8_LIVE_MODEL = "gemini-3.8-live"
    GEMINI_3_8_THINKING_MODEL = "gemini-3.8-live-extended-thinking"
    FAST_LIVE_MODELS = frozenset(GOOGLE_FAST_LIVE_MODELS)
    # Explicit model IDs only. Translate and future variants have different protocols.
    DUPLEX_LIVE_MODELS = frozenset({GEMINI_3_8_LIVE_MODEL, GEMINI_3_8_THINKING_MODEL, *FAST_LIVE_MODELS})
    LIVE_NON_BLOCKING_TOOLS = frozenset({"check_extension_status"})
    TOOL_DRAIN_GRACE_SEC = 2.0
    LEGACY_LIVE_MODEL_MAP = {
        # Older preview aliases that are no longer preferred.
        "gemini-live-2.5-flash-preview": DEFAULT_LIVE_MODEL,
    }

    def uses_full_duplex_barge_in(self) -> bool:
        """Respect the original 3.8 rollback flag on every full-duplex Live model."""
        return bool(
            self._normalize_model_name(self.config.llm_model) in self.DUPLEX_LIVE_MODELS
            and getattr(self.config, "full_duplex_barge_in_3_8", True)
        )

    def _tool_policy(self, tool_name: str) -> tuple[ToolExecutionBehavior, ToolResponseScheduling]:
        """Resolve shared tool metadata, failing closed for unregistered tools."""
        registered = self._tool_adapter.registry.get(tool_name) if self._tool_adapter else None
        if registered is not None:
            definition = registered.definition
            try:
                behavior = ToolExecutionBehavior(definition.execution_behavior)
                scheduling = ToolResponseScheduling(definition.response_scheduling)
                return behavior, scheduling
            except (AttributeError, ValueError):
                return ToolExecutionBehavior.BLOCKING, ToolResponseScheduling.WHEN_IDLE
        # The built-in status lookup is safe before registry initialization.
        # Every other unresolved name stays BLOCKING.
        if tool_name in self.LIVE_NON_BLOCKING_TOOLS:
            return ToolExecutionBehavior.NON_BLOCKING, ToolResponseScheduling.WHEN_IDLE
        return ToolExecutionBehavior.BLOCKING, ToolResponseScheduling.WHEN_IDLE

    def __init__(
        self,
        config: GoogleProviderConfig,
        on_event,
        gating_manager=None,
        hangup_policy: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(on_event)
        self.set_provider_identity(provider_key="google_live", provider_kind="google_live")
        self.config = config
        self._hangup_policy = normalize_hangup_policy(hangup_policy or {})
        # Google Live only: allow disabling marker-based hangup heuristics to isolate provider disconnects.
        self._hangup_markers_enabled: bool = bool(getattr(config, "hangup_markers_enabled", True))
        self.websocket: Optional[ClientConnection] = None
        self._receive_task: Optional[asyncio.Task] = None
        self._keepalive_task: Optional[asyncio.Task] = None
        self._tool_call_tasks: Dict[str, asyncio.Task] = {}
        self._seen_tool_call_ids: set[str] = set()
        self._detached_tool_tasks: set[asyncio.Task] = set()
        self._active_tool_call_ids: set[str] = set()
        self._transfer_tool_responses: Dict[tuple[str, str], asyncio.Future] = {}
        self._tool_call_names: Dict[str, str] = {}
        self._tool_call_lock = asyncio.Lock()
        self._tool_teardown_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._recovery_task: Optional[asyncio.Task] = None
        self._recovering = False
        self._recovery_ready = asyncio.Event()
        self._recovery_ready.set()
        self._resume_handle: Optional[str] = None
        # A revoked handle may still appear in a subsequent close reason.
        # Keep it only for redaction, never as recovery input, until teardown.
        self._redaction_resume_handle: Optional[str] = None
        self._session_resumable = False
        self._setup_snapshot: Optional[Dict[str, Any]] = None
        self._recovery_audio = bytearray()
        self._recovery_audio_dropped = 0
        self._disconnect_emitted = False
        self._connection_started_at: Optional[float] = None
        self._go_away_deadline: Optional[float] = None
        self._last_close_code: Optional[int] = None
        self._last_close_reason = ""
        self._recovery_guard = None
        self._tool_response_cache: Dict[str, Dict[str, Any]] = {}
        self._gating_manager = gating_manager

        self._call_id: Optional[str] = None
        self._session_id: Optional[str] = None
        self._setup_complete: bool = False
        self._greeting_completed: bool = False
        self._stage_audio = NativeAudioTurn(hosted_greeting=False)
        self._in_audio_burst: bool = False
        self._audio_response_id = 0
        self._last_audio_turn_completed_id = 0
        self._generated_audio_turns = []
        self._locally_interrupted_response_id = 0
        self._long_audio_transport_failed = False
        # Engine-owned playback correlation lives on this per-call instance.
        self._playback_response_id = 0
        self._playback_completed_response_id = 0
        self._long_audio_failed = False
        self._setup_ack_event: Optional[asyncio.Event] = None  # ACK gate like Deepgram
        self._hangup_after_response: bool = False  # Flag to trigger hangup after next response
        self._farewell_in_progress: bool = False  # Track if farewell is being spoken
        self._hangup_fallback_armed: bool = False
        self._hangup_fallback_emitted: bool = False
        self._hangup_fallback_task: Optional[asyncio.Task] = None
        self._hangup_fallback_armed_at: Optional[float] = None
        self._hangup_fallback_audio_started: bool = False
        self._hangup_fallback_turn_complete_seen: bool = False
        self._hangup_fallback_wait_logged: bool = False
        self._last_audio_out_monotonic: Optional[float] = None
        self._user_end_intent: Optional[str] = None
        self._assistant_farewell_intent: Optional[str] = None
        self._turn_has_assistant_output: bool = False
        self._hangup_ready_emitted: bool = False
        # If the model calls hangup_call but does not produce any audio shortly after, prompt it
        # to speak the farewell message (keeps the goodbye in the model's voice, avoids engine-side canned audio).
        self._force_farewell_task: Optional[asyncio.Task] = None
        self._force_farewell_text: str = ""
        self._force_farewell_sent: bool = False
        self._post_hangup_output_detected: bool = False
        self._terminal_audio_cutoff_after_tool: bool = False
        
        # Initialize tool adapter early (before start_session) so engine can inject context
        # This ensures _session_store, _ari_client, etc. are available for tool execution
        from src.tools.registry import tool_registry
        self._tool_adapter = GoogleToolAdapter(tool_registry)
        self._allowed_tools: Optional[List[str]] = None
        
        # Transcription buffering - hold latest partial until turnComplete
        self._input_transcription_buffer: str = ""
        self._output_transcription_buffer: str = ""
        self._model_text_buffer: str = ""
        self._last_final_user_text: str = ""
        self._last_final_assistant_text: str = ""
        self._last_input_transcription_fragment: str = ""
        self._last_output_transcription_fragment: str = ""
        
        # Turn latency tracking (Milestone 21 - Call History)
        self._turn_start_time: Optional[float] = None
        self._turn_first_audio_received: bool = False
        
        # Golden Baseline: Simple input buffer for 20ms chunking
        self._input_buffer = bytearray()
        self._input_resample_state: Optional[tuple] = None
        self._input_resample_rates: Optional[tuple[int, int]] = None
        self._output_resample_state: Optional[tuple] = None
        self._output_prefill = []
        self._output_prefill_ms = 0.0
        self._output_prefill_ready = False
        self._output_prefill_epoch = 0
        self._output_prefill_lock = asyncio.Lock()
        self._output_resampler_environment_variable = "AAVA_GOOGLE_OUTPUT_RESAMPLER"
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
                "Invalid Google output resampler; using compatibility default",
                source=output_resampler_source,
                fallback="linear",
            )
        self._output_resampler_mode = configured_output_resampler
        self._output_resampler_source = output_resampler_source
        self._output_resampler_logged = False
        
        # Metrics tracking
        self._session_start_time: Optional[float] = None
        # Tool response sizing: keep Google toolResponse payloads small to avoid provider errors.
        self._tool_response_max_bytes: int = 8000
        self._session_gauge_incremented: bool = False
        self._ws_unavailable_logged: bool = False
        self._ws_send_close_logged: bool = False
        self._closing: bool = False
        self._closed: bool = False
        # Diagnostics: keep a small ring buffer of outbound message summaries
        # to help explain server-initiated closes (e.g., 1008 policy violations).
        self._outbound_summaries: deque[Dict[str, Any]] = deque(maxlen=12)
        # WebSocket keepalive telemetry (ping/pong frames are not part of the JSON protocol payload).
        # We track them explicitly so 1008/1011 closes can be correlated to keepalive timing.
        self._ws_ping_seq: int = 0
        self._ws_pong_seq: int = 0
        self._last_ws_ping_monotonic: Optional[float] = None
        self._last_ws_pong_monotonic: Optional[float] = None
        self._last_ws_ping_rtt_ms: Optional[float] = None
        self._last_ws_ping_error: Optional[str] = None
        # When `realtimeInput` is continuously streaming, WebSocket pings are redundant (and may trigger 1008
        # policy closes on some accounts). Track last `realtimeInput` send time so keepalive only fires on idle.
        self._last_realtime_input_sent_monotonic: Optional[float] = None

    def _summarize_outbound(self, message: Dict[str, Any]) -> Dict[str, Any]:
        """
        Create a compact, PII-safe summary of an outbound message.

        Never include raw text content or tool response payloads; only include
        message type, key presence, and basic sizing/shape.
        """
        try:
            top_keys = list(message.keys()) if isinstance(message, dict) else []
            msg_type = top_keys[0] if top_keys else "unknown"
            summary: Dict[str, Any] = {"type": msg_type, "keys": top_keys}

            if msg_type == "setup":
                setup = message.get("setup") or {}
                summary["setup_keys"] = list((setup or {}).keys())[:24]
                summary["model"] = (setup or {}).get("model")
                summary["has_tools"] = bool((setup or {}).get("tools"))
                summary["has_input_transcription"] = "inputAudioTranscription" in (setup or {})
                summary["has_output_transcription"] = "outputAudioTranscription" in (setup or {})
            elif msg_type == "realtimeInput":
                rt = message.get("realtimeInput") or {}
                audio = (rt or {}).get("audio") or {}
                # data is base64; include only length.
                summary["mimeType"] = audio.get("mimeType")
                data = audio.get("data")
                if isinstance(data, str):
                    summary["data_len"] = len(data)
            elif msg_type == "clientContent":
                cc = message.get("clientContent") or {}
                summary["turnComplete"] = bool(cc.get("turnComplete"))
                turns = cc.get("turns") or []
                if isinstance(turns, list) and turns:
                    first = turns[0] if isinstance(turns[0], dict) else {}
                    summary["role"] = first.get("role")
                    # Only include the number of parts; do not include text.
                    parts = first.get("parts") or []
                    if isinstance(parts, list):
                        summary["parts"] = len(parts)
            elif msg_type == "toolResponse":
                tr = message.get("toolResponse") or {}
                fr = tr.get("functionResponses") or []
                summary["functionResponses"] = len(fr) if isinstance(fr, list) else 0
                if isinstance(fr, list) and fr:
                    names = []
                    for item in fr[:4]:
                        if isinstance(item, dict) and item.get("name"):
                            names.append(str(item.get("name")))
                    if names:
                        summary["functions"] = names
            return summary
        except Exception:
            return {"type": "unknown"}

    def _ws_keepalive_telemetry(self) -> Dict[str, Any]:
        """Build a diagnostic dict for WebSocket keepalive state (DRY helper)."""
        now = time.monotonic()
        return {
            "ping_seq": self._ws_ping_seq,
            "pong_seq": self._ws_pong_seq,
            "last_ping_age_sec": (
                round(now - self._last_ws_ping_monotonic, 3)
                if self._last_ws_ping_monotonic is not None
                else None
            ),
            "last_pong_age_sec": (
                round(now - self._last_ws_pong_monotonic, 3)
                if self._last_ws_pong_monotonic is not None
                else None
            ),
            "last_ping_rtt_ms": (
                round(self._last_ws_ping_rtt_ms, 2) if self._last_ws_ping_rtt_ms else None
            ),
            "last_ping_error": self._last_ws_ping_error,
        }

    def _reset_input_audio(self) -> None:
        """Discard input audio/history when the provider connection changes."""
        self._input_buffer.clear()
        self._input_resample_state = None
        self._input_resample_rates = None

    def _mark_ws_disconnected(self) -> None:
        self._reset_input_audio()
        self._setup_complete = False
        self.websocket = None
        if self._session_gauge_incremented:
            try:
                _GOOGLE_LIVE_SESSIONS.dec()
            except Exception:
                pass
            self._session_gauge_incremented = False
        # Keepalive telemetry should not leak across sessions.
        self._ws_ping_seq = 0
        self._ws_pong_seq = 0
        self._last_ws_ping_monotonic = None
        self._last_ws_pong_monotonic = None
        self._last_ws_ping_rtt_ms = None
        self._last_ws_ping_error = None

    async def _emit_provider_disconnected(self, *, code: Optional[int], reason: str) -> None:
        # IMPORTANT: Tell the engine the provider is gone so we don't leave dead air.
        # The engine can hang up or route to a live agent fallback.
        if not self.on_event or not self._call_id:
            return
        await self.on_event(
            {
                "type": "ProviderDisconnected",
                "call_id": self._call_id,
                "provider": self.provider_event_name(),
                "code": code,
                "reason": reason,
            }
        )

    async def _flush_pending_transcriptions_on_disconnect(self, *, code: Optional[int], reason: str) -> None:
        """
        Best-effort: persist any pending transcription buffers when the websocket closes mid-turn.

        Google Live may close with 1008/1011 before emitting `turnComplete`, which means incremental
        fragments were logged but never committed to call history. This keeps the tail visible for RCA.
        """
        if not self._call_id:
            return
        # Prefer outputTranscription; fall back to modelTurn.text buffer if present.
        pending_user = (self._input_transcription_buffer or "").strip()
        pending_assistant = (self._output_transcription_buffer or self._model_text_buffer or "").strip()

        try:
            if pending_user and pending_user != (self._last_final_user_text or "").strip():
                await self._track_conversation_message("user", f"(partial) {pending_user}")
                self._last_final_user_text = pending_user
                logger.info(
                    "Google Live flushed pending user transcription on disconnect",
                    call_id=self._call_id,
                    code=code,
                    reason=(reason or "")[:120],
                    text=pending_user[:150],
                )
        except Exception:
            logger.debug("Failed flushing pending user transcription on disconnect", call_id=self._call_id, exc_info=True)

        try:
            if pending_assistant and pending_assistant != (self._last_final_assistant_text or "").strip():
                await self._track_conversation_message("assistant", f"(partial) {pending_assistant}")
                self._last_final_assistant_text = pending_assistant
                logger.info(
                    "Google Live flushed pending assistant transcription on disconnect",
                    call_id=self._call_id,
                    code=code,
                    reason=(reason or "")[:120],
                    text=pending_assistant[:150],
                )
        except Exception:
            logger.debug(
                "Failed flushing pending assistant transcription on disconnect", call_id=self._call_id, exc_info=True
            )

        # Clear buffers so any subsequent teardown doesn't double-log.
        self._input_transcription_buffer = ""
        self._last_input_transcription_fragment = ""
        self._output_transcription_buffer = ""
        self._last_output_transcription_fragment = ""
        self._output_resample_state = None
        self._output_resampler_logged = False
        self._model_text_buffer = ""

    @staticmethod
    def _norm_text(value: str) -> str:
        return re.sub(r"\s+", " ", (value or "").strip().lower())

    def _detect_user_end_intent(self, text: str) -> Optional[str]:
        if not self._hangup_markers_enabled:
            return None
        t = self._norm_text(text)
        if not t:
            return None
        markers = (self._hangup_policy.get("markers") or {}).get("end_call", [])
        for m in markers:
            if text_contains_marker_word(t, [m]):
                return m
        return None

    def _detect_assistant_farewell(self, text: str) -> Optional[str]:
        if not self._hangup_markers_enabled:
            return None
        t = self._norm_text(text)
        if not t:
            return None
        markers = (self._hangup_policy.get("markers") or {}).get("assistant_farewell", [])
        for m in markers:
            if text_contains_marker_word(t, [m]):
                return m
        return None

    def release_terminal_output_protection(self) -> None:
        """Discard a hangup superseded by transfer, allowing later farewells."""
        task = self._hangup_fallback_task
        self._hangup_fallback_task = None
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self._hangup_after_response = False
        self._hangup_fallback_armed = False
        self._hangup_fallback_emitted = False
        self._hangup_fallback_armed_at = None
        self._hangup_fallback_audio_started = False
        self._hangup_fallback_turn_complete_seen = False
        self._hangup_fallback_wait_logged = False
        self._hangup_ready_emitted = False
        self._assistant_farewell_intent = None
        self._user_end_intent = None
        self._force_farewell_text = ""
        self._force_farewell_sent = False
        self._post_hangup_output_detected = False
        self._terminal_audio_cutoff_after_tool = False

    def _should_wait_for_turn_complete_before_fallback(self, now: float, armed_at: float) -> bool:
        if self._hangup_fallback_turn_complete_seen:
            return False
        try:
            timeout_sec = float(getattr(self.config, "hangup_fallback_turn_complete_timeout_sec", 2.5) or 0.0)
        except Exception:
            timeout_sec = 0.0
        if timeout_sec <= 0.0:
            return False
        return (now - armed_at) < timeout_sec

    async def _flush_pending_user_transcription(self, *, reason: str) -> bool:
        pending = (self._input_transcription_buffer or "").strip()
        if not pending:
            return False
        if pending == (self._last_final_user_text or "").strip():
            self._input_transcription_buffer = ""
            self._last_input_transcription_fragment = ""
            return False
        await self._track_conversation_message("user", pending)
        self._last_final_user_text = pending
        self._input_transcription_buffer = ""
        self._last_input_transcription_fragment = ""
        logger.info(
            "Google Live flushed pending user transcription before fallback hangup",
            call_id=self._call_id,
            reason=reason,
            text=pending[:150],
        )
        return True

    async def _ensure_hangup_fallback_watchdog(self) -> None:
        if self._hangup_fallback_task and not self._hangup_fallback_task.done():
            return
        if not self._call_id:
            return
        self._hangup_fallback_task = asyncio.create_task(
            self._hangup_fallback_watchdog_loop(),
            name=f"google-live-hangup-fallback-{self._call_id}",
        )

    async def _hangup_fallback_watchdog_loop(self) -> None:
        """
        If Gemini speaks a farewell but never emits a toolCall, or if turnComplete never arrives,
        the engine may not see AgentAudioDone(streaming_done=True) and won't check cleanup_after_tts.

        This watchdog observes output audio idle time and, when appropriate, emits AgentAudioDone
        and HangupReady to reliably tear down the call.
        """
        call_id = self._call_id
        # Keep conservative defaults; the engine drains caller-facing audio before hangup.
        idle_sec = float(getattr(self.config, "hangup_fallback_audio_idle_sec", 1.25) or 1.25)
        min_armed_sec = float(getattr(self.config, "hangup_fallback_min_armed_sec", 0.8) or 0.8)
        turn_complete_timeout_sec = float(
            getattr(self.config, "hangup_fallback_turn_complete_timeout_sec", 2.5) or 2.5
        )
        # If the model called hangup_call but never produced any farewell audio, we still must end the call.
        # This commonly happens when the model emits toolCalls but does not follow up with an assistant turn.
        no_audio_timeout_sec = float(getattr(self.config, "hangup_fallback_no_audio_timeout_sec", 4.0) or 4.0)

        try:
            while self._call_id == call_id and not self._hangup_fallback_emitted:
                if not self._hangup_fallback_armed:
                    await asyncio.sleep(0.2)
                    continue
                if self._hangup_ready_emitted:
                    self._hangup_fallback_emitted = True
                    return

                now = time.monotonic()
                last_audio = self._last_audio_out_monotonic
                armed_at = self._hangup_fallback_armed_at or now
                waiting_for_turn_complete = self._should_wait_for_turn_complete_before_fallback(now, armed_at)
                if (now - armed_at) < min_armed_sec:
                    await asyncio.sleep(0.2)
                    continue
                if not self._hangup_fallback_audio_started and (now - armed_at) >= no_audio_timeout_sec:
                    if waiting_for_turn_complete:
                        if not self._hangup_fallback_wait_logged:
                            logger.info(
                                "Hangup fallback waiting for turnComplete before no-audio fallback",
                                call_id=call_id,
                                wait_timeout_sec=turn_complete_timeout_sec,
                                elapsed_sec=round((now - armed_at), 3),
                            )
                            self._hangup_fallback_wait_logged = True
                        await asyncio.sleep(0.2)
                        continue
                    await self._flush_pending_user_transcription(reason="fallback_no_audio")
                    if self.on_event:
                        await self.on_event(
                            {
                                "type": "HangupReady",
                                "call_id": call_id,
                                "reason": "fallback_no_audio",
                                "had_audio": False,
                                "turn_complete_seen": bool(self._hangup_fallback_turn_complete_seen),
                            }
                        )
                    self._hangup_ready_emitted = True
                    self._hangup_fallback_emitted = True
                    logger.info(
                        "🔚 Hangup fallback watchdog emitted HangupReady (no assistant audio)",
                        call_id=call_id,
                        no_audio_timeout_sec=no_audio_timeout_sec,
                        user_end_intent=self._user_end_intent,
                        assistant_farewell_intent=self._assistant_farewell_intent,
                    )
                    return
                if not self._hangup_fallback_audio_started or last_audio is None:
                    await asyncio.sleep(0.2)
                    continue
                if (now - last_audio) < idle_sec:
                    await asyncio.sleep(0.2)
                    continue

                if waiting_for_turn_complete:
                    if not self._hangup_fallback_wait_logged:
                        logger.info(
                            "Hangup fallback waiting for turnComplete before audio-idle fallback",
                            call_id=call_id,
                            wait_timeout_sec=turn_complete_timeout_sec,
                            elapsed_sec=round((now - armed_at), 3),
                        )
                        self._hangup_fallback_wait_logged = True
                    await asyncio.sleep(0.2)
                    continue

                # Audio has been idle long enough; treat as end-of-response.
                if self._hangup_after_response and self._normalize_model_name(self.config.llm_model) in self.FAST_LIVE_MODELS:
                    self._terminal_audio_cutoff_after_tool = True
                had_audio = bool(self._hangup_fallback_audio_started)
                if self._in_audio_burst:
                    if self.long_audio_playback_enabled:
                        await self._handle_audio_generation_complete()
                    else:
                        await self._flush_output_prefill()
                        self._in_audio_burst = False
                    if self.on_event and not self.long_audio_playback_enabled:
                        await self.on_event(
                            {
                                "type": "AgentAudioDone",
                                "call_id": call_id,
                                "streaming_done": True, "_handoff_complete": False,
                            }
                        )

                await self._flush_pending_user_transcription(reason="fallback_audio_idle")
                if self.on_event:
                    await self.on_event(
                        {
                            "type": "HangupReady",
                            "call_id": call_id,
                            "reason": "fallback_audio_idle",
                            "had_audio": had_audio,
                            "turn_complete_seen": bool(self._hangup_fallback_turn_complete_seen),
                        }
                    )

                self._hangup_ready_emitted = True
                self._hangup_fallback_emitted = True
                logger.info(
                    "🔚 Hangup fallback watchdog emitted HangupReady",
                    call_id=call_id,
                    idle_sec=idle_sec,
                    user_end_intent=self._user_end_intent,
                    assistant_farewell_intent=self._assistant_farewell_intent,
                )
                return
        except asyncio.CancelledError:
            return
        except Exception as e:
            logger.debug(
                "Hangup fallback watchdog failed",
                call_id=call_id,
                error=str(e),
                exc_info=True,
            )

    @staticmethod
    def _normalize_response_modalities(value: Any) -> List[str]:
        """
        Live API expects `generationConfig.responseModalities` as a list of modality strings.

        Our config historically stores this as a string ("audio", "text", "audio_text").
        Normalize to the documented list form, using the canonical "AUDIO"/"TEXT" tokens.
        """
        if value is None:
            return ["AUDIO"]

        def normalize_token(token: str) -> Optional[str]:
            token_norm = (token or "").strip().upper()
            if not token_norm:
                return None
            if token_norm in ("AUDIO", "AUDIO_ONLY"):
                return "AUDIO"
            if token_norm in ("TEXT", "TEXT_ONLY"):
                return "TEXT"
            if token_norm in ("AUDIO_TEXT", "TEXT_AUDIO", "AUDIO+TEXT", "TEXT+AUDIO", "AUDIO,TEXT", "TEXT,AUDIO"):
                # Caller will expand this at the top-level.
                return token_norm
            return token_norm

        tokens: List[str] = []
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    t = normalize_token(item)
                    if t:
                        tokens.append(t)
        elif isinstance(value, str):
            # Support compact forms: "audio_text", "audio,text", "audio+text".
            raw = value.strip()
            if any(sep in raw for sep in (",", "+", " ")):
                parts = [p for p in re.split(r"[,+\\s]+", raw) if p]
                for p in parts:
                    t = normalize_token(p)
                    if t:
                        tokens.append(t)
            else:
                t = normalize_token(raw)
                if t:
                    tokens.append(t)
        else:
            tokens = [str(value).strip().upper()]

        modalities: List[str] = []
        for t in tokens:
            if t in ("AUDIO_TEXT", "TEXT_AUDIO", "AUDIO+TEXT", "TEXT+AUDIO", "AUDIO,TEXT", "TEXT,AUDIO"):
                for expanded in ("AUDIO", "TEXT"):
                    if expanded not in modalities:
                        modalities.append(expanded)
                continue
            if t in ("AUDIO", "TEXT") and t not in modalities:
                modalities.append(t)

        return modalities or ["AUDIO"]

    def _ws_is_open(self) -> bool:
        ws = self.websocket
        if not ws:
            return False
        try:
            state = getattr(ws, "state", None)
            if state is not None and getattr(state, "name", None) is not None:
                return state.name == "OPEN"
        except Exception:
            pass
        return bool(getattr(ws, "open", False))

    @staticmethod
    def get_capabilities() -> Optional[ProviderCapabilities]:
        """Return capabilities of Google Live provider for transport orchestration."""
        return ProviderCapabilities(
            # Audio format capabilities
            input_encodings=["pcm16"],
            input_sample_rates_hz=[16000],  # Gemini's native input boundary
            output_encodings=["pcm16"],
            output_sample_rates_hz=[24000],  # Gemini Live output is fixed at 24 kHz
            preferred_chunk_ms=20,  # 20ms chunks for smooth streaming
            can_negotiate=True,  # Can adapt to different formats
            # Provider type and audio processing capabilities
            is_full_agent=True,  # Full bidirectional agent (not pipeline component)
            has_native_vad=True,  # Gemini Live has built-in Voice Activity Detection
            has_native_barge_in=True,  # Handles interruptions automatically
            requires_continuous_audio=True,  # Needs continuous audio stream for VAD
            wideband_input_encoding="pcm16",
            wideband_input_sample_rate_hz=16000,
            wideband_output_encoding="pcm16",
            wideband_output_sample_rate_hz=24000,
        )
    
    @property
    def supported_codecs(self) -> List[str]:
        """Return list of supported audio codecs (μ-law for telephony)."""
        return ["ulaw"]

    def is_ready(self) -> bool:
        """Check if provider is properly configured with required credentials."""
        # Vertex AI mode requires project ID, Developer API mode requires API key
        if getattr(self.config, "use_vertex_ai", False):
            return bool((getattr(self.config, "vertex_project", "") or "").strip())
        api_key = getattr(self.config, "api_key", None) or ""
        return bool(api_key and str(api_key).strip())

    async def start_session(
        self,
        call_id: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Start a Google Gemini Live API session.

        Args:
            call_id: Unique identifier for the call
            context: Optional context including system prompt, tools, etc.
        """
        self._reset_input_audio()
        self._release_transfer_tool_responses()
        self._resume_handle = None
        self._redaction_resume_handle = None
        self._session_resumable = False
        self._setup_snapshot = None
        self._recovery_audio.clear()
        self._recovery_audio_dropped = 0
        self._disconnect_emitted = False
        self._go_away_deadline = None
        self._tool_response_cache.clear()
        self._handoff_evidence.reset(call_id)
        self._stage_audio = NativeAudioTurn(hosted_greeting=False)
        self._call_id = call_id
        self._closing = False
        self._closed = False
        self._discard_output_prefill()
        self._seen_tool_call_ids.clear()
        self._session_start_time = time.time()
        self._setup_complete = False
        self._greeting_completed = False
        self._ws_unavailable_logged = False
        self._ws_send_close_logged = False
        self._hangup_ready_emitted = False
        self._terminal_audio_cutoff_after_tool = False
        self._input_transcription_buffer = ""
        self._output_transcription_buffer = ""
        self._model_text_buffer = ""
        self._last_final_user_text = ""
        self._last_final_assistant_text = ""
        self._last_input_transcription_fragment = ""
        self._last_output_transcription_fragment = ""
        # Per-call tool allowlist (contexts are the source of truth).
        # Missing/None is treated as [] for safety.
        if context and "tools" in context:
            self._allowed_tools = list(context.get("tools") or [])
        else:
            self._allowed_tools = []

        effective_model = self._normalize_model_name(self.config.llm_model)
        self._validate_live_mode(self._allowed_tools)
        logger.info(
            "Starting Google Live session",
            call_id=call_id,
            configured_model=self.config.llm_model,
            effective_model=effective_model,
        )
        if not self._hangup_markers_enabled:
            logger.warning(
                "Google Live marker-based hangup heuristics are disabled",
                call_id=call_id,
            )

        try:
            await self._connect_session(context)
        except BaseException:
            await self.stop_session()
            raise

    async def _connect_session(self, context: Optional[Dict[str, Any]] = None) -> None:
        """Replace only the transport; call-owned state survives resumption."""
        effective_model = self._normalize_model_name(self.config.llm_model)
        call_id = self._call_id
        connection_loop = asyncio.get_running_loop()
        connection_started = connection_loop.time()
        connection_budget = (
            self.config.session_recovery_timeout_sec if self._recovering
            else self.config.connect_total_timeout_sec
        )

        # Build WebSocket URL and headers — Vertex AI vs Developer API (AAVA-191)
        use_vertex = self._vertex_active if self._recovering else self.config.use_vertex_ai
        ws_url: str
        ws_extra_headers: dict = {}

        if use_vertex:
            # --- Vertex AI Live API ---
            # Uses OAuth2/ADC bearer token; no API key in URL.
            if not _GOOGLE_AUTH_AVAILABLE:
                raise RuntimeError(
                    "google-auth package is required for Vertex AI mode. "
                    "Add google-auth>=2.0.0 to requirements.txt and rebuild the container."
                )
            vertex_location = (getattr(self.config, 'vertex_location', None) or "us-central1").strip()
            vertex_project = (getattr(self.config, 'vertex_project', None) or "").strip()
            if not vertex_project:
                raise ValueError(
                    "vertex_project is required for Vertex AI mode. "
                    "Set GOOGLE_CLOUD_PROJECT in .env or vertex_project in ai-agent.yaml."
                )

            # Obtain OAuth2 bearer token via provider-scoped service account file
            # when configured, otherwise fall back to legacy ADC.
            def _get_vertex_token() -> str:
                scopes = ["https://www.googleapis.com/auth/cloud-platform"]
                credentials_path = (getattr(self.config, "credentials_path", None) or "").strip()
                if credentials_path:
                    from google.oauth2 import service_account

                    credentials = service_account.Credentials.from_service_account_file(
                        credentials_path,
                        scopes=scopes,
                    )
                else:
                    credentials, _ = google.auth.default(scopes=scopes)
                auth_req = google.auth.transport.requests.Request()
                if connection_budget is not None:
                    from functools import partial
                    # The worker must use the same clock/epoch as the outer
                    # connection deadline, including on alternative event loops.
                    remaining = connection_budget - (connection_loop.time() - connection_started)
                    if remaining <= 0:
                        raise TimeoutError("Provider connection budget exhausted")
                    auth_req = partial(auth_req, timeout=remaining)
                credentials.refresh(auth_req)
                return credentials.token

            try:
                token_future = connection_loop.run_in_executor(None, _get_vertex_token)
                if connection_budget is None:
                    bearer_token = await token_future
                else:
                    remaining = connection_budget - (connection_loop.time() - connection_started)
                    bearer_token = await asyncio.wait_for(token_future, timeout=max(0, remaining))
            except Exception as vertex_err:
                # ADC failed — fall back to Developer API if an API key exists
                _fallback_key = (getattr(self.config, 'api_key', None) or "").strip()
                if _fallback_key and not self._recovering:
                    logger.warning(
                        "Vertex AI ADC failed; falling back to Developer API (api_key)",
                        call_id=call_id,
                        error=str(vertex_err),
                    )
                    use_vertex = False  # flip flag so downstream code uses API-key path
                    self._vertex_active = False  # persist for downstream methods
                else:
                    raise  # no fallback available — propagate original error

            if use_vertex:
                self._vertex_active = True  # persist for downstream methods
                ws_extra_headers = {"Authorization": f"Bearer {bearer_token}"}

                vertex_endpoint = build_vertex_live_websocket_url(vertex_location)
                ws_url = vertex_endpoint

                logger.info(
                    "Connecting to Google Vertex AI Live API",
                    call_id=call_id,
                    endpoint=vertex_endpoint,
                    vertex_project=vertex_project,
                    vertex_location=vertex_location,
                )

        if not use_vertex:
            self._vertex_active = False
            # --- Developer API (default) ---
            api_key = self.config.api_key or ""
            if not api_key:
                logger.error(
                    "GOOGLE_API_KEY not found! Cannot connect to Google Live API.",
                    call_id=call_id,
                )
                raise ValueError("GOOGLE_API_KEY is required for Google Live provider")

            endpoint = (self.config.websocket_endpoint or "").strip()
            if not endpoint:
                endpoint = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"

            if effective_model == self.GEMINI_3_8_THINKING_MODEL:
                endpoint = endpoint.replace(".v1beta.", ".v1alpha.")

            logger.debug(
                "Connecting to Google Live API",
                call_id=call_id,
                endpoint=endpoint,
            )
            ws_url = f"{endpoint}?key={api_key}"

        try:
            # Establish WebSocket connection
            self.websocket = await connect_with_recovery(
                lambda timeout: websockets.connect(
                    ws_url,
                    open_timeout=timeout,
                    additional_headers=ws_extra_headers,
                    subprotocols=["gemini-live"],
                    max_size=10 * 1024 * 1024,  # 10MB max message size
                    # Disable library-level ping frames. We implement our own keepalive behavior
                    # in `_keepalive_loop()` and have seen 1008 closes correlated with ping activity.
                    ping_interval=None,
                    ping_timeout=None,
                ),
                self.config.model_copy(update={"connect_max_retries": 0}) if self._recovering else self.config,
                provider=self.provider_event_name(), call_id=call_id,
                started_at=connection_started,
            )

            self._connection_started_at = time.monotonic()
            self._last_close_code = None
            self._last_close_reason = ""
            _GOOGLE_LIVE_SESSIONS.inc()
            self._session_gauge_incremented = True

            logger.info(
                "Google Live WebSocket connected",
                call_id=call_id,
            )

            # Create ACK event BEFORE sending setup (like Deepgram pattern)
            self._setup_ack_event = asyncio.Event()

            # Start receive loop FIRST (so it can catch setupComplete)
            self._receive_task = asyncio.create_task(
                self._receive_loop(),
                name=f"google-live-receive-{call_id}",
            )

            # Send setup message to configure session
            await self._send_setup(context)

            # Wait for setup acknowledgment
            logger.debug("Waiting for Google Live setupComplete...", call_id=self._call_id)
            await asyncio.wait_for(self._setup_ack_event.wait(), timeout=5.0)
            if not self._setup_complete or not self._ws_is_open():
                raise ConnectionError("Google Live closed before setup acknowledgment")
            logger.info("Google Live setup complete (ACK received)", call_id=self._call_id)

            # Note: Greeting is sent by _handle_setup_complete() to avoid race condition
            # Do NOT send greeting here as it would duplicate the greeting

            self._keepalive_task = asyncio.create_task(
                self._keepalive_loop(),
                name=f"google-live-keepalive-{call_id}",
            )

            logger.info(
                "Google Live session started",
                call_id=call_id,
            )

        except Exception as e:
            logger.error(
                "Failed to start Google Live session",
                call_id=call_id,
                error_type=type(e).__name__,
            )
            raise

    @staticmethod
    def _normalize_model_name(model: Optional[str]) -> str:
        """
        Strip the ``models/`` prefix and apply legacy alias remapping.

        Google Live requires a Live-capable native-audio model. If a non-live
        model name is provided, fall back to the provider default so calls
        don't fail due to a UI/wizard mismatch.
        """
        m = (model or "").strip()
        if m.startswith("models/"):
            m = m[7:]

        if not m:
            logger.warning(
                "No Google Live model configured; using default",
                fallback_model=GoogleLiveProvider.DEFAULT_LIVE_MODEL,
            )
            return GoogleLiveProvider.DEFAULT_LIVE_MODEL

        if m in GoogleLiveProvider.LEGACY_LIVE_MODEL_MAP:
            replacement = GoogleLiveProvider.LEGACY_LIVE_MODEL_MAP[m]
            logger.warning(
                "Google Live model alias/deprecated value configured; remapping",
                configured_model=m,
                replacement_model=replacement,
            )
            return replacement

        m_l = m.lower()
        if ("native-audio" not in m_l) and ("live" not in m_l):
            logger.warning(
                "Google Live model name does not look like a Live native-audio model; using default",
                configured_model=m,
                fallback_model=GoogleLiveProvider.DEFAULT_LIVE_MODEL,
            )
            return GoogleLiveProvider.DEFAULT_LIVE_MODEL
        return m

    def _validate_live_mode(self, tool_names) -> None:
        model = self._normalize_model_name(self.config.llm_model)
        if model in self.FAST_LIVE_MODELS:
            # Recheck mutable settings immediately before opening or sending setup.
            self.config.validate_google_live_mode()
        if model != self.GEMINI_3_8_THINKING_MODEL:
            return
        if self.config.use_vertex_ai:
            raise ValueError("Gemini Live Extended Thinking is qualified only for the Developer API")
        blocking = [name for name in tool_names if self._tool_policy(name)[0] != ToolExecutionBehavior.NON_BLOCKING]
        if blocking:
            raise ValueError("Gemini Live Extended Thinking requires non-blocking tools; remove blocking tools: " + ", ".join(blocking))

    async def _send_setup(self, context: Optional[Dict[str, Any]]) -> None:
        """Send session setup message to Gemini Live API."""
        if self._recovering:
            if not self._setup_snapshot or not self._safe_checkpoint():
                raise ValueError("Google Live resumption requires a safe checkpoint")
            setup_msg = copy.deepcopy(self._setup_snapshot)
            setup_msg["setup"]["sessionResumption"] = {"handle": self._resume_handle}
            if not await self._send_message(setup_msg):
                raise ConnectionError("Google Live resumed setup send failed")
            return
        # Use instructions from config (like OpenAI Realtime pattern)
        system_prompt = self.config.instructions
        self._validate_live_mode((context or {}).get("tools") or [])

        response_modalities = self._normalize_response_modalities(self.config.response_modalities)
        model_name = self._normalize_model_name(self.config.llm_model)
        duplex_protocol = model_name in self.DUPLEX_LIVE_MODELS
        if duplex_protocol and response_modalities != ["AUDIO"]:
            logger.warning("Overriding Live response modalities to AUDIO only", model=model_name, call_id=self._call_id)
            response_modalities = ["AUDIO"]

        # Build generation config from configurable parameters
        # https://gist.github.com/quartzjer/9636066e96b4f904162df706210770e4
        generation_config = {
            "responseModalities": response_modalities,
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": resolve_google_voice(
                            (context or {}).get("voice"), self.config.tts_voice_name
                        )
                    }
                }
            },
            # LLM generation parameters (all configurable via YAML)
            "temperature": self.config.llm_temperature,
            "maxOutputTokens": self.config.llm_max_output_tokens,
            "topP": self.config.llm_top_p,
            "topK": self.config.llm_top_k,
        }

        if model_name == self.GEMINI_3_8_THINKING_MODEL:
            generation_config["thinkingConfig"] = {"thinkingLevel": (self.config.thinking_level or "low").upper()}

        # Detailed debug logging for speech configuration
        speech_cfg = generation_config.get("speechConfig", {})
        voice_cfg = speech_cfg.get("voiceConfig", {}).get("prebuiltVoiceConfig", {})
        logger.debug(
            "Google Live speech configuration",
            call_id=self._call_id,
            voice_name=voice_cfg.get("voiceName"),
            response_modalities=response_modalities,
        )

        # Build tools config using context tool list (filtered by engine)
        # CRITICAL: Use context['tools'] to respect per-context tool configuration
        # Don't call get_tools_config() which returns ALL tools - use context filtering
        tools = []
        tool_names = context.get('tools', []) if context else []
        if tool_names and self._tool_adapter:
            try:
                # Use format_tools() with filtered tool list from context
                tools = self._tool_adapter.format_tools(tool_names)
                if duplex_protocol:
                    # Shared tool metadata is fail-closed to BLOCKING. Currently
                    # only read-only extension status explicitly opts in.
                    for tool in tools:
                        for declaration in tool.get("functionDeclarations", []):
                            behavior, _ = self._tool_policy(declaration.get("name") or "")
                            declaration["behavior"] = behavior.value
                if tools:
                    tool_count = len(tools[0].get("functionDeclarations", [])) if tools else 0
                    logger.debug(
                        "Google Live tools configured from context",
                        call_id=self._call_id,
                        tool_count=tool_count,
                        tool_names=tool_names
                    )
            except Exception as e:
                logger.warning(f"Failed to configure tools: {e}", call_id=self._call_id, exc_info=True)

        # Setup message
        # Strip any accidental "models/" prefix from config to avoid models/models/...
        if model_name.startswith("models/"):
            model_name = model_name[7:]  # Remove "models/" prefix

        # Vertex AI uses a different model path format (AAVA-191)
        # Full resource path: projects/{project}/locations/{location}/publishers/google/models/{model}
        use_vertex = getattr(self, '_vertex_active', getattr(self.config, 'use_vertex_ai', False))
        if use_vertex:
            vertex_project = (getattr(self.config, 'vertex_project', None) or "").strip()
            vertex_location = (getattr(self.config, 'vertex_location', None) or "us-central1").strip()
            model_path = f"projects/{vertex_project}/locations/{vertex_location}/publishers/google/models/{model_name}"
        else:
            model_path = f"models/{model_name}"

        setup_msg = {
            "setup": {
                "model": model_path,
                # Live API expects camelCase field names.
                "generationConfig": generation_config,
            }
        }

        if system_prompt:
            # Live API expects `systemInstruction` (Content).
            setup_msg["setup"]["systemInstruction"] = {
                "parts": [{"text": system_prompt}]
            }

        if tools:
            setup_msg["setup"]["tools"] = tools
            # NOTE: toolConfig/functionCallingConfig is NOT supported by Live API
            # (causes 1007 "Unknown name toolConfig" error)
            # Tool calling mode must be controlled via system prompt instead
        
        # Enable transcriptions for conversation history tracking (configurable)
        # This allows us to populate email summaries and transcripts
        # Note: Using camelCase per Google Live API format
        # Use empty object {} to enable with default settings (no "model" field - API doesn't support it)
        # CRITICAL: languageCode is NOT supported by transcription config (API rejects it with code 1007)
        # Language must be controlled via system prompt instead
        if self.config.enable_input_transcription:
            setup_msg["setup"]["inputAudioTranscription"] = {}
        
        if self.config.enable_output_transcription:
            setup_msg["setup"]["outputAudioTranscription"] = {}

        # Configure server-side VAD for turn detection (realtimeInputConfig)
        # Higher startOfSpeechSensitivity = catches shorter utterances
        # Lower silenceDurationMs = faster response after user stops talking
        # Configurable via YAML: providers.google_live.vad_*
        raw_eos = getattr(self.config, "vad_end_of_speech_sensitivity", "END_SENSITIVITY_HIGH")
        raw_sos = getattr(self.config, "vad_start_of_speech_sensitivity", "START_SENSITIVITY_HIGH")
        vad_eos = coerce_vad_sensitivity(raw_eos, VALID_EOS_SENSITIVITY, "END_SENSITIVITY_HIGH")
        vad_sos = coerce_vad_sensitivity(raw_sos, VALID_SOS_SENSITIVITY, "START_SENSITIVITY_HIGH")
        vad_prefix_ms = int(getattr(self.config, "vad_prefix_padding_ms", 20))
        vad_silence_ms = int(getattr(self.config, "vad_silence_duration_ms", 500))
        if vad_eos != raw_eos:
            logger.warning("Coerced invalid vad_end_of_speech_sensitivity to END_SENSITIVITY_HIGH", call_id=self._call_id, value=raw_eos, valid=list(VALID_EOS_SENSITIVITY))
        if vad_sos != raw_sos:
            logger.warning("Coerced invalid vad_start_of_speech_sensitivity to START_SENSITIVITY_HIGH", call_id=self._call_id, value=raw_sos, valid=list(VALID_SOS_SENSITIVITY))
        logger.info("Google Live VAD config", call_id=self._call_id, eos=vad_eos, sos=vad_sos, prefix_ms=vad_prefix_ms, silence_ms=vad_silence_ms)
        setup_msg["setup"]["realtimeInputConfig"] = {
            "automaticActivityDetection": {
                "disabled": False,
                "startOfSpeechSensitivity": vad_sos,
                "endOfSpeechSensitivity": vad_eos,
                "prefixPaddingMs": vad_prefix_ms,
                "silenceDurationMs": vad_silence_ms,
            }
        }

        if self.config.session_resumption_enabled:
            setup_msg["setup"]["sessionResumption"] = {}
        if self.config.context_window_compression_enabled:
            setup_msg["setup"]["contextWindowCompression"] = {"slidingWindow": {}}
        self._setup_snapshot = copy.deepcopy(setup_msg)

        # Debug: Log setup message structure
        logger.debug(
            "Sending Google Live setup message",
            call_id=self._call_id,
            setup_keys=list(setup_msg.get("setup", {}).keys()),
            model=setup_msg.get("setup", {}).get("model"),
            has_system_instruction=bool(system_prompt),
            tools_count=len(tools),
            generation_config=generation_config,
        )

        await self._send_message(setup_msg)
        
        logger.info(
            "Sent Google Live setup",
            call_id=self._call_id,
            has_system_prompt=bool(system_prompt),
            tools_count=len(tools),
        )

    async def _send_message(
        self, message: Dict[str, Any], *, stage_purpose: str = "announcement", send_guard: Optional[Callable[[], Awaitable[bool]]] = None
    ) -> bool:
        """Send a message to Google Live API and report confirmed websocket acceptance."""
        summary = self._summarize_outbound(message)
        try:
            summary_with_ts = dict(summary)
            summary_with_ts["ts_monotonic"] = round(time.monotonic(), 3)
            self._outbound_summaries.append(summary_with_ts)
            # Track continuous audio traffic to avoid unnecessary WS pings.
            if summary_with_ts.get("type") == "realtimeInput":
                self._last_realtime_input_sent_monotonic = float(summary_with_ts["ts_monotonic"])
        except Exception:
            pass

        if not self._ws_is_open():
            if not self._ws_unavailable_logged:
                logger.warning(
                    "Google Live websocket not open; dropping outbound message",
                    call_id=self._call_id,
                    message_type=summary.get("type"),
                    message_keys=summary.get("keys"),
                )
                self._ws_unavailable_logged = True
            return False

        async with self._send_lock:
            # Recovery ownership can change while another message holds this
            # lock. Revalidate at the actual send boundary, not before waiting.
            if send_guard is not None and not await send_guard():
                return False
            try:
                if "clientContent" in message or "toolResponse" in message:
                    self._stage_audio.requested(stage_purpose)
                await self.websocket.send(json.dumps(message, ensure_ascii=False))
                for response in (message.get("toolResponse") or {}).get("functionResponses", []):
                    if response.get("id"):
                        self._tool_response_cache[response["id"]] = copy.deepcopy(response)
                self._ws_unavailable_logged = False
                return True
            except Exception as e:
                if isinstance(e, (ConnectionClosedError, ConnectionClosedOK)):
                    close_reason = self._redact_close_reason(getattr(e, "reason", None) or "")
                    close_code = getattr(e, "code", None)
                    if not self._ws_send_close_logged:
                        logger.warning(
                            "Google Live WebSocket closed during send",
                            call_id=self._call_id,
                            code=close_code,
                            reason=close_reason,
                            last_outbound=summary,
                        )
                        self._ws_send_close_logged = True
                    return False
                logger.error(
                    "Failed to send message to Google Live",
                    call_id=self._call_id,
                    error=str(e),
                    last_outbound=summary,
                )
                return False

    def _build_tool_response_payload(self, tool_name: str, result: Any) -> Dict[str, Any]:
        """
        Google Live can return 1011 internal errors if toolResponse payloads are too large or contain
        unexpected shapes. Keep responses minimal, JSON-serializable, and capped in size.
        
        For Vertex AI + hangup_call: include explicit instruction to speak the farewell,
        since Vertex AI models may not automatically generate audio after tool responses.
        """
        if isinstance(result, dict) and result.get("internal_notification"):
            # History retains delivery details; the live model needs only a bounded
            # outcome and explicit silent continuation, never recipient diagnostics.
            status = result.get("status")
            return {
                "status": status if status in ("success", "error", "timeout", "cancelled", "skipped") else "error",
                "instruction": (
                    "Continue the conversation and any remaining tools using the business instructions. "
                    "Treat the latest tool result as internal notification data. Do not read acknowledgements, "
                    "delivery diagnostics or technical errors aloud. Never claim a write succeeded without "
                    "a successful result. Continue the caller's request naturally."
                ),
            }
        keep_keys = ("status", "message", "will_hangup", "transferred", "transfer_mode", "extension", "destination")
        if isinstance(result, dict) and result.get("http_tool") and result.get("phase") == "in_call":
            keep_keys += ("data",)
        payload = sanitize_tool_result_for_json_string(
            result,
            max_bytes=self._tool_response_max_bytes,
            keep_keys=keep_keys,
            tool_name=tool_name,
        )

        # Ensure a clear status phrase is always present for extension checks.
        if (
            tool_name == "check_extension_status"
            and not str(payload.get("message") or "").strip()
            and isinstance(result, dict)
        ):
            extension = str(result.get("extension") or result.get("target") or "").strip() or "extension"
            avail = result.get("available")
            device_state = str(result.get("device_state") or result.get("state") or "").strip()
            if isinstance(avail, bool):
                availability_text = "available" if avail else "in use"
                suffix = f" ({device_state})" if device_state else ""
                payload["message"] = f"Extension {extension} is {availability_text}{suffix}."

        # For hangup_call on Vertex AI: add explicit instruction to speak farewell
        use_vertex = getattr(self, "_vertex_active", getattr(self.config, "use_vertex_ai", False))
        if (
            use_vertex
            and tool_name == "hangup_call"
            and isinstance(result, dict)
            and result.get("will_hangup")
        ):
            farewell = result.get("message", "")
            if farewell:
                payload["instruction"] = f"Please say this farewell to the caller now: {farewell}"

        # Do NOT include raw MCP result blobs - they are commonly large/nested and cause
        # Google Live to stutter when generating audio. The `message` field already contains
        # the speech text extracted via speech_field/speech_template.
        return payload

    def _release_transfer_tool_responses(self) -> None:
        for response in self._transfer_tool_responses.values():
            if not response.done():
                response.set_result(False)
        self._transfer_tool_responses.clear()

    async def notify_transfer_failed(
        self, *, call_id: str, attempt: Dict[str, Any], caller_prompt: str = ""
    ) -> bool:
        """Deliver an engine outcome after the original tool was acknowledged.

        clientContent is a history-bearing event, not a second toolResponse.
        turnComplete requests the caller-facing recovery response immediately.
        """
        if self._call_id != call_id or self._closing or self._closed or not self._ws_is_open():
            return False

        origin = attempt.get("_tool_history_origin") or {}
        response = self._transfer_tool_responses.get((call_id, str(origin.get("tool_call_id") or "")))
        # The engine bounds this wait. Shield the shared future from cancellation
        # so a timed-out recovery cannot cancel the originating tool response.
        if response is not None and not await asyncio.shield(response):
            return False

        async def still_owns_attempt() -> bool:
            """Validate the same live attempt after acquiring the send lock."""
            store = getattr(self, "_session_store", None)
            if not store:
                return False
            session = await store.get_by_call_id(call_id)
            return bool(
                self._call_id == call_id
                and not self._closing and not self._closed and self._ws_is_open()
                and session and not session.cleanup_in_progress
                and session.current_action is attempt
                and attempt.get("type") == "attended_transfer"
                and attempt.get("recovery_started")
            )

        return await self._send_message({
            "clientContent": {
                "turns": [{"role": "user", "parts": [{"text": (
                    "System event: the attended transfer attempt failed and has ended. "
                    "No transfer is in progress. Tell the caller briefly in their language "
                    "that the connection could not be completed, then follow the configured "
                    "fallback instructions. Do not claim you are still connecting them or "
                    "that all operators are busy. Do not retry a transfer automatically."
                    + (f" Use this configured failure response: {caller_prompt}" if caller_prompt else "")
                )}]}],
                "turnComplete": True,
            }
        }, send_guard=still_owns_attempt)

    async def _send_greeting(self) -> None:
        """Send greeting by asking Gemini to speak it (validated pattern from Golden Baseline)."""
        greeting = (self.config.greeting or "").strip()
        if not greeting:
            return
        
        logger.info("Sending greeting request to Google Live", call_id=self._call_id)
        logger.debug(
            "Greeting preview", call_id=self._call_id,
            greeting_preview=greeting[:50],
        )
        
        # Per Golden Baseline (docs/case-studies/Google-Live-Golden-Baseline.md):
        # Validated approach for ExternalMedia RTP - send user turn requesting greeting
        # This worked successfully in production testing (Nov 14, 2025 - Call 1763092342.5132)
        # 
        # NOTE: This is the VALIDATED pattern, but current AudioSocket implementation
        # is experiencing greeting repetition issue that ExternalMedia RTP did not have.
        # Need to investigate AudioSocket-specific difference.
        greeting_msg = {
            "clientContent": {
                "turns": [
                    {
                        "role": "user",
                        "parts": [{"text": f"Please greet the caller with the following message: {greeting}"}]
                    }
                ],
                "turnComplete": True
            }
        }
        await self._send_message(greeting_msg, stage_purpose="greeting")
        
        logger.info(
            "✅ Greeting request sent to Gemini (Golden Baseline pattern)",
            call_id=self._call_id,
        )

    async def speak_text(self, text: str) -> bool:
        """Ask Gemini Live to speak an engine announcement in the session voice."""
        if not text or not self._call_id or not self._ws_is_open():
            return False
        message = {
            "clientContent": {
                "turns": [
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": (
                                    "System event: speak exactly the sentence between <message> tags. "
                                    "Do not add, remove, or paraphrase words and do not call tools. "
                                    f"<message>{text}</message>"
                                )
                            }
                        ],
                    }
                ],
                "turnComplete": True,
            }
        }
        try:
            if not await self._send_message(message):
                return False
            logger.info(
                "Sent no-input announcement request to Google Live",
                call_id=self._call_id,
            )
            logger.debug(
                "Text preview", call_id=self._call_id,
                text_preview=text[:80],
            )
            return True
        except Exception:
            logger.warning("Failed to send no-input announcement to Google Live", call_id=self._call_id, exc_info=True)
            return False

    async def send_audio(self, audio_chunk: bytes, sample_rate: int = 8000, encoding: str = "ulaw") -> None:
        """
        Send audio chunk to Gemini Live API.

        Args:
            audio_chunk: Raw audio bytes (µ-law or PCM16)
            sample_rate: Sample rate of input audio (default from config)
            encoding: Audio encoding (ulaw/linear16/pcm16)
        """
        if self._closing or self._closed or not audio_chunk:
            return
        if not self._recovering and (not self.websocket or not self._setup_complete):
            return

        try:
            # Infer format from chunk size if not specified
            if encoding == "ulaw" or (sample_rate == 8000 and len(audio_chunk) == 160):
                # μ-law to PCM16
                pcm16_src = mulaw_to_pcm16le(audio_chunk)
                src_rate = sample_rate
            else:
                # Already PCM16
                pcm16_src = audio_chunk
                src_rate = sample_rate

            # Resample to provider's input rate (16kHz for Gemini Live)
            provider_rate = self.config.provider_input_sample_rate_hz
            rates = (src_rate, provider_rate)
            if rates != self._input_resample_rates:
                # History belongs to one input/output rate pair. Already-converted
                # buffered audio is reusable only while the provider rate matches.
                if self._input_resample_rates and self._input_resample_rates[1] != provider_rate:
                    self._input_buffer.clear()
                self._input_resample_state = None
                self._input_resample_rates = rates
            if src_rate != provider_rate:
                pcm16_provider, self._input_resample_state = resample_audio(
                    pcm16_src,
                    source_rate=src_rate,
                    target_rate=provider_rate,
                    state=self._input_resample_state,
                )
            else:
                pcm16_provider = pcm16_src

            if self._recovering:
                limit = int(provider_rate * 2 * self.config.session_recovery_audio_buffer_ms / 1000)
                self._recovery_audio.extend(pcm16_provider)
                excess = max(0, len(self._recovery_audio) - limit)
                if excess:
                    del self._recovery_audio[:excess]
                    self._recovery_audio_dropped += excess
                return

            # GOLDEN BASELINE APPROACH: Buffer and send in 20ms chunks
            # This matches the validated implementation from Nov 14, 2025
            # Add to buffer
            self._input_buffer.extend(pcm16_provider)
            
            # Send in chunks (20ms at provider rate)
            chunk_size = int(provider_rate * 2 * _COMMIT_INTERVAL_SEC)  # 2 bytes per sample
            
            while len(self._input_buffer) >= chunk_size:
                chunk_to_send = bytes(self._input_buffer[:chunk_size])
                self._input_buffer = self._input_buffer[chunk_size:]
                
                # Encode as base64
                audio_b64 = base64.b64encode(chunk_to_send).decode("utf-8")
                
                # Send realtime input (using camelCase keys per actual API)
                message = {
                    "realtimeInput": {  # camelCase not snake_case
                        # `mediaChunks` is deprecated in the Live API schema; prefer `audio`.
                        "audio": {
                            "mimeType": f"audio/pcm;rate={provider_rate}",
                            "data": audio_b64,
                        },
                    }
                }
                
                await self._send_message(message)
                _GOOGLE_LIVE_AUDIO_SENT.inc(len(chunk_to_send))

        except Exception as e:
            logger.error(
                "Error sending audio to Google Live",
                call_id=self._call_id,
                error=str(e),
                exc_info=True,
            )

    async def _receive_loop(self) -> None:
        """Read one connection; its replacement is owned by the recovery task."""
        websocket = self.websocket
        if websocket is None:
            return
        code, reason = None, ""
        try:
            async for message in websocket:
                if websocket is not self.websocket or self._closing:
                    break
                try:
                    await self._handle_server_message(json.loads(message))
                except (json.JSONDecodeError, TypeError):
                    logger.warning("Invalid Google Live message", call_id=self._call_id)
                except Exception:
                    logger.error("Error handling Google Live message", call_id=self._call_id, exc_info=True)
        except (ConnectionClosedError, ConnectionClosedOK) as exc:
            code, reason = exc.code, exc.reason
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            code, reason = 1006, type(exc).__name__
        finally:
            if websocket is self.websocket and not self._closing and not self._closed:
                code = code if code is not None else getattr(websocket, "close_code", None)
                reason = self._redact_close_reason(reason or getattr(websocket, "close_reason", "") or "receive loop ended")
                self._last_close_code, self._last_close_reason = code, reason
                logger.warning(
                    "Google Live WebSocket closed", call_id=self._call_id,
                    code=code, reason=reason,
                    connection_age_sec=round(time.monotonic() - (self._connection_started_at or time.monotonic()), 3),
                )
                self._mark_ws_disconnected()
                # Wake an opening/recovery attempt immediately on setup rejection.
                if self._setup_ack_event:
                    self._setup_ack_event.set()
                if not self._recovering:
                    if not self._request_recovery(code=code, reason=reason):
                        await self._finish_disconnect(code=code, reason=reason)

    async def _finish_disconnect(self, *, code: Optional[int], reason: str) -> None:
        """Only exhausted/unrecoverable connections reach engine teardown."""
        if self._disconnect_emitted or self._closing or self._closed:
            return
        if self._hangup_ready_emitted or self._terminal_audio_cutoff_after_tool:
            return
        self._disconnect_emitted = True
        await self._flush_pending_transcriptions_on_disconnect(code=code, reason=reason)
        if self.long_audio_playback_enabled:
            self._long_audio_transport_failed = True
            await self._handle_audio_generation_complete()
        elif self._hangup_after_response:
            return  # Buffered farewell still belongs to the engine's drain.
        await self._drain_tool_calls(reason="websocket_closed")
        await self._emit_provider_disconnected(code=code, reason=reason)

    def _redact_close_reason(self, reason: str) -> str:
        for secret in (self._resume_handle, self._redaction_resume_handle, self.config.api_key):
            if secret:
                reason = reason.replace(secret, "<redacted>")
        return reason

    @staticmethod
    def _interaction_status(data: Dict[str, Any]) -> Optional[str]:
        content = data.get("serverContent") or {}
        return (
            content.get("interactionStatus") or content.get("interaction_status")
            or data.get("interactionStatus") or data.get("interaction_status")
        )

    async def _handle_server_message(self, data: Dict[str, Any]) -> None:
        """Handle incoming message from Gemini Live API."""
        content = data.get("serverContent") or {}
        if content.get("modelTurn") or content.get("outputTranscription"):
            # An earlier checkpoint does not cover a newly generating turn.
            # Wait for a subsequent positive server update before turnover.
            self._session_resumable = False
        update = data.get("sessionResumptionUpdate")
        if isinstance(update, dict):
            handle = update.get("newHandle")
            self._session_resumable = update.get("resumable") is True and isinstance(handle, str) and bool(handle)
            if self._session_resumable:
                self._resume_handle = handle
                self._redaction_resume_handle = handle
            else:
                self._resume_handle = None
        message_type = None
        thinking = self._normalize_model_name(self.config.llm_model) == self.GEMINI_3_8_THINKING_MODEL
        interaction_status = self._interaction_status(data)
        if thinking and interaction_status == "IDLE" and "serverContent" not in data:
            # Keep any tool/control event intact; completion is processed after it.
            if not any(key in data for key in ("toolCall", "toolCallCancellation", "setupComplete", "goAway")):
                data = {**data, "serverContent": {}}

        # Determine message type
        if "setupComplete" in data:
            message_type = "setupComplete"
        elif "serverContent" in data:
            message_type = "serverContent"
        elif "toolCall" in data:
            message_type = "toolCall"
        elif "toolCallCancellation" in data:
            message_type = "toolCallCancellation"
        elif "inputTranscription" in data:
            message_type = "inputTranscription"
        elif "outputTranscription" in data:
            message_type = "outputTranscription"
        elif "goAway" in data:
            message_type = "goAway"

        logger.debug(
            "Received Google Live message",
            call_id=self._call_id,
            message_type=message_type,
        )

        # Handle by type
        if message_type == "setupComplete":
            await self._handle_setup_complete(data)
        elif message_type == "serverContent":
            await self._handle_server_content(data)
        elif message_type == "toolCall":
            # Setup ACK and recovery admission must finish before a new socket
            # may cause external effects (including legacy serial tool calls).
            self._session_resumable = False
            await self._recovery_ready.wait()
            calls = []
            for call in (data.get("toolCall") or {}).get("functionCalls", []):
                cached = self._tool_response_cache.get(call.get("id"))
                if cached is not None:
                    await self._send_message({"toolResponse": {"functionResponses": [copy.deepcopy(cached)]}})
                else:
                    calls.append(call)
            data = {"toolCall": {"functionCalls": calls}}
            function_calls = (data.get("toolCall") or {}).get("functionCalls", [])
            has_non_blocking = any(
                self._tool_policy(call.get("name") or "")[0]
                == ToolExecutionBehavior.NON_BLOCKING
                for call in function_calls
            )
            if (
                self._normalize_model_name(self.config.llm_model)
                in self.DUPLEX_LIVE_MODELS
                or has_non_blocking
            ):
                self._schedule_tool_calls(data)
            elif self.config.session_resumption_enabled:
                await self._run_resumable_serial_tools(data)
            else:
                await self._handle_tool_call(data)
        elif message_type == "toolCallCancellation":
            await self._handle_tool_call_cancellation(data)
        elif message_type == "goAway":
            await self._handle_go_away(data)
        if thinking and interaction_status == "IDLE" and message_type != "serverContent":
            await self._handle_server_content({"serverContent": {}, "interactionStatus": "IDLE"})
        # Note: inputTranscription and outputTranscription are NOT separate message types
        # They are fields within serverContent and are handled in _handle_server_content()

    async def _handle_setup_complete(self, data: Dict[str, Any]) -> None:
        """Handle setupComplete message."""
        self._setup_complete = True
        
        # Unblock audio streaming (ACK pattern like Deepgram)
        if self._setup_ack_event:
            self._setup_ack_event.set()
        
        logger.info(
            "Google Live setup complete",
            call_id=self._call_id,
        )

        # Play greeting if configured (skip on reconnect — caller already heard it)
        if not self._recovering and self.config.greeting and not self._greeting_completed:
            self._greeting_completed = True
            await self._send_greeting()

    @property
    def long_audio_playback_enabled(self) -> bool:
        return bool(
            self.config.long_audio_playback_enabled
            and not getattr(self, "_vertex_active", self.config.use_vertex_ai)
        )

    def _reset_interrupted_farewell_watchdog(self):
        if self.long_audio_playback_enabled and self._hangup_fallback_armed:
            self._hangup_fallback_audio_started = False
            self._hangup_fallback_turn_complete_seen = False
            self._hangup_fallback_armed_at = time.monotonic()
            self._last_audio_out_monotonic = None
            self._hangup_fallback_wait_logged = False

    def claim_buffered_interruption(self, response_id: int) -> bool:
        """Accept caller speech once, for the generated response still draining."""
        if (not self.long_audio_playback_enabled or not self.uses_full_duplex_barge_in()
                or self._closing or self._closed or self._long_audio_failed
                or self._in_audio_burst or self._hangup_after_response
                or self._terminal_audio_cutoff_after_tool
                or not response_id or response_id == self._locally_interrupted_response_id
                or not (response_id == self._audio_response_id == self._playback_response_id
                        == self._playback_completed_response_id)):
            return False
        self._mark_local_interruption()
        return True

    async def handle_local_barge_in(self):
        if not self.long_audio_playback_enabled or self.uses_full_duplex_barge_in():
            return
        self._mark_local_interruption()

    def _mark_local_interruption(self):
        # Acknowledgment can arrive after the local flush. An old protocol
        # boundary must not commit terminal intent during that interval.
        self._locally_interrupted_response_id = self._audio_response_id
        self._discard_output_prefill()
        for completed in self._generated_audio_turns:
            if completed["response_id"] == self._audio_response_id:
                completed["interrupted"] = True
        self._reset_interrupted_farewell_watchdog()

    async def _finalize_generated_audio_text(self):
        """Persist generation text without advancing terminal tool actions."""
        user_text = self._input_transcription_buffer
        assistant_text = (self._output_transcription_buffer or self._model_text_buffer or "").strip()
        if user_text:
            self._last_final_user_text = user_text
            await self._track_conversation_message("user", user_text, final_user=True)
            self._input_transcription_buffer = ""
            self._last_input_transcription_fragment = ""
        if assistant_text:
            self._last_final_assistant_text = assistant_text
            await self.handoff_transcript(self._call_id, assistant_text, self._audio_response_id if self.long_audio_playback_enabled else None)
            await self._track_conversation_message("assistant", assistant_text)
            self._output_transcription_buffer = ""
            self._last_output_transcription_fragment = ""
            self._model_text_buffer = ""
        return (user_text or self._last_final_user_text, assistant_text)

    async def _handle_audio_generation_complete(self):
        await self._flush_output_prefill()
        if not self._in_audio_burst:
            return  # Duplicate generationComplete or a tool-only turn.
        if len(self._generated_audio_turns) >= 8:
            # Revoke tool admission before the disconnect callback can yield.
            self._long_audio_transport_failed = True
            await self._emit_provider_disconnected(code=1011, reason="audio turn completion backlog exceeded")
            return
        user_text, assistant_text = await self._finalize_generated_audio_text()
        self._generated_audio_turns.append({
            "response_id": self._audio_response_id,
            "assistant": self._turn_has_assistant_output,
            "interrupted": self._locally_interrupted_response_id == self._audio_response_id,
            "user_text": user_text,
            "assistant_text": assistant_text,
        })
        self._in_audio_burst = False
        self._turn_has_assistant_output = False
        self._turn_start_time = None
        self._turn_first_audio_received = False
        self._output_resample_state = None
        self._output_resampler_logged = False
        if self.on_event:
            await self.on_event({
                "type": "GoogleAudioGenerationComplete",
                "call_id": self._call_id,
                "audio_response_id": self._audio_response_id,
            })

    async def _handle_server_content(self, data: Dict[str, Any]) -> None:
        """Handle serverContent message (audio, text, etc.)."""
        content = data.get("serverContent", {})

        logger.debug(
            "Google Live serverContent envelope",
            call_id=self._call_id,
            keys=list(content.keys()),
            has_input=bool(content.get("inputTranscription")),
            has_output=bool(content.get("outputTranscription")),
            has_turn_complete=bool(content.get("turnComplete")),
            has_model_turn=bool(content.get("modelTurn")),
            interrupted=bool(content.get("interrupted")),
        )

        # Official Google barge-in signal: serverContent.interrupted = true
        # Per docs: "When VAD detects an interruption, the ongoing generation is
        # canceled and discarded. The server sends a BidiGenerateContentServerContent
        # message to report the interruption."
        # NOTE: In telephony (no client-side AEC), gating sends silence during TTS
        # so this rarely fires. Local VAD fallback is the primary barge-in mechanism.
        # When it does fire, emit ProviderBargeIn so the engine flushes playback.
        if content.get("interrupted") is True:
            self._discard_output_prefill()
            if self.long_audio_playback_enabled:
                for completed in self._generated_audio_turns:
                    if completed["response_id"] == self._audio_response_id:
                        completed["interrupted"] = True
            logger.info(
                "Google Live server-side interruption detected",
                call_id=self._call_id,
                in_audio_burst=self._in_audio_burst,
            )
            if self._in_audio_burst:
                self._in_audio_burst = False
            self._reset_interrupted_farewell_watchdog()
            # The next provider audio belongs to a new response. Never carry
            # FIR history across the discarded response boundary.
            self._output_resample_state = None
            self._output_resampler_logged = False
            try:
                if self.on_event:
                    await self.on_event(
                        {
                            "type": "ProviderBargeIn",
                            "call_id": self._call_id,
                            "provider": self.provider_event_name(),
                            "event": "interrupted",
                        }
                    )
            except Exception:
                logger.debug("Failed to emit ProviderBargeIn on interrupted", call_id=self._call_id, exc_info=True)

        # Handle input transcription (user speech) - per official API docs
        # CONFIRMED BY TESTING: API sends INCREMENTAL fragments, not cumulative updates
        # Despite documentation suggesting cumulative behavior, actual API sends:
        # " What" -> " is" -> " the" -> " la" -> "ten" -> "cy" -> " for" -> " this project."
        # We must CONCATENATE all fragments until turnComplete
        input_transcription = content.get("inputTranscription")
        if input_transcription:
            text = input_transcription.get("text", "")
            if text:
                try:
                    if self.on_event:
                        activity = {
                            "type": "CallerSpeechStarted",
                            "call_id": self._call_id,
                            "provider": self.provider_event_name(),
                        }
                        # Google may finish generating before local playback ends.
                        # Bind speech evidence to this response before yielding.
                        if (self.long_audio_playback_enabled and self.uses_full_duplex_barge_in()
                                and not self._in_audio_burst and not content.get("interrupted")
                                and any(ch.isalnum() for ch in text)):
                            activity["google_drain_response_id"] = self._audio_response_id
                        await self.on_event(activity)
                except Exception:
                    logger.debug("Failed to emit caller speech activity", call_id=self._call_id, exc_info=True)
                # If we armed a heuristic cleanup_after_tts fallback (no toolCall), cancel it when the
                # user continues speaking. This prevents premature hangups during transcript/email
                # capture where the model may say "thank you for calling" before the user is done.
                await self._maybe_disarm_cleanup_after_tts_fallback_on_user_speech()
                if not self._input_transcription_buffer:
                    self._stage_audio.requested("model_reply")
                # Track turn start time on EVERY user input fragment (Milestone 21)
                # This captures the LAST speech fragment time before AI responds
                # Measures: last user speech → first AI audio response
                self._turn_start_time = time.time()
                self._turn_first_audio_received = False
                # A new user turn invalidates any farewell the assistant spoke in an earlier
                # turn. Without this, a greeting like "thank you for calling" latches
                # _assistant_farewell_intent for the whole call and every later weak user
                # end marker (e.g. "goodbye") arms cleanup_after_tts, ending real calls.
                self._assistant_farewell_intent = None
                self._input_transcription_buffer, self._last_input_transcription_fragment = _merge_transcription_fragment(
                    self._input_transcription_buffer, text, self._last_input_transcription_fragment
                )
                logger.debug(
                    "Google Live input transcription fragment",
                    call_id=self._call_id,
                    fragment=text,
                    buffer_length=len(self._input_transcription_buffer),
                )
                intent = self._detect_user_end_intent(self._input_transcription_buffer)
                if intent and not self._user_end_intent:
                    self._user_end_intent = intent
                    logger.info(
                        "Google Live detected user end-of-call intent",
                        call_id=self._call_id,
                        intent=intent,
                    )
                    logger.debug(
                        "Buffer preview", call_id=self._call_id,
                        buffer_preview=self._input_transcription_buffer[:120],
                    )

        # Handle output transcription (AI speech) - per official API docs
        # Like inputTranscription, API sends incremental fragments that must be concatenated
        output_transcription = content.get("outputTranscription")
        if output_transcription and not self._terminal_audio_cutoff_after_tool:
            text = output_transcription.get("text", "")
            if text:
                self._turn_has_assistant_output = True
                if (self.long_audio_playback_enabled and self._hangup_fallback_armed
                        and not self._hangup_fallback_audio_started):
                    # Text can lead the replacement audio. Do not expire the
                    # no-audio watchdog while that farewell is being generated.
                    self._hangup_fallback_armed_at = time.monotonic()
                if self._hangup_after_response and not self._force_farewell_sent:
                    self._post_hangup_output_detected = True
                self._output_transcription_buffer, self._last_output_transcription_fragment = _merge_transcription_fragment(
                    self._output_transcription_buffer, text, self._last_output_transcription_fragment
                )
                logger.debug(
                    "Google Live output transcription fragment",
                    call_id=self._call_id,
                    fragment=text,
                    buffer_length=len(self._output_transcription_buffer),
                )
                farewell = self._detect_assistant_farewell(self._output_transcription_buffer)
                if farewell and not self._assistant_farewell_intent:
                    self._assistant_farewell_intent = farewell
                    logger.info(
                        "Google Live detected assistant farewell intent",
                        call_id=self._call_id,
                        intent=farewell,
                    )
                    logger.debug(
                        "Buffer preview", call_id=self._call_id,
                        buffer_preview=self._output_transcription_buffer[:120],
                    )
        
        # Check if model turn is complete - THIS is when we save the final transcription
        turn_complete = content.get("turnComplete", False)
        if self._normalize_model_name(self.config.llm_model) == self.GEMINI_3_8_THINKING_MODEL:
            # Intermediate filler utterances also emit turnComplete. Only IDLE
            # closes the interaction / arms terminal cleanup / emits TTSEnd.
            turn_complete = self._interaction_status(data) == "IDLE"

        # Save final transcriptions when turn completes (per API recommendation)
        if turn_complete and not self.long_audio_playback_enabled:
            self._hangup_fallback_turn_complete_seen = True
            # Save user speech if buffered
            if self._input_transcription_buffer:
                self._last_final_user_text = self._input_transcription_buffer
                logger.info(
                    "Google Live final user transcription (turnComplete)",
                    call_id=self._call_id,
                    text=self._input_transcription_buffer[:150],
                )
                await self._track_conversation_message("user", self._input_transcription_buffer, final_user=True)
                self._input_transcription_buffer = ""
                self._last_input_transcription_fragment = ""

            # Save AI speech if buffered (prefer outputTranscription, fall back to modelTurn.text)
            assistant_final_text = (self._output_transcription_buffer or self._model_text_buffer or "").strip()
            if assistant_final_text:
                self._last_final_assistant_text = assistant_final_text
                logger.info(
                    "Google Live final AI transcription (turnComplete)",
                    call_id=self._call_id,
                    text=assistant_final_text[:150],
                )
                await self.handoff_transcript(self._call_id, assistant_final_text)
                await self._track_conversation_message("assistant", assistant_final_text)
                # Fallback: if the model speaks a clear farewell but doesn't emit a hangup_call toolCall,
                # arm engine-level hangup after TTS completion.
                await self._maybe_arm_cleanup_after_tts(
                    user_text=self._last_final_user_text,
                    assistant_text=self._last_final_assistant_text,
                )
                self._output_transcription_buffer = ""
                self._last_output_transcription_fragment = ""
                self._model_text_buffer = ""
            
            # Reset turn tracking for next turn (Milestone 21)
            self._turn_start_time = None
            self._turn_first_audio_received = False
        
        # Extract parts (using camelCase keys from actual API)
        model_turn = content.get("modelTurn", {})
        model_parts = model_turn.get("parts", []) if isinstance(model_turn, dict) else []
        if model_parts:
            self._turn_has_assistant_output = True
        for part in model_parts:
            if part.get("thought"):
                continue  # Reasoning is neither caller speech nor transcript.
            # Handle audio output
            if "inlineData" in part:
                inline_data = part["inlineData"]
                mime_type = inline_data.get("mimeType", "") or ""
                if mime_type.startswith("audio/pcm"):
                    await self._handle_audio_output(inline_data["data"], mime_type=mime_type)
            
            # Handle text output (for debugging/logging only)
            # Note: We now get cleaner AI transcriptions from outputTranscription field
            if "text" in part and not self._terminal_audio_cutoff_after_tool:
                text = part["text"]
                logger.debug(
                    "Google Live text response from modelTurn (not saved - using outputTranscription instead)",
                    call_id=self._call_id,
                    text_preview=text[:100],
                )
                # IMPORTANT:
                # `modelTurn.text` is not guaranteed to be spoken text and may include non-audio
                # reasoning/metadata. Do NOT use it for end-of-call detection or cleanup arming,
                # otherwise we can hang up mid-conversation (e.g., during transcript email capture).
                self._model_text_buffer += text

        # Audio in a multi-part envelope must be admitted before its boundary.
        if self.long_audio_playback_enabled and content.get("generationComplete"):
            await self._handle_audio_generation_complete()

        # Handle turn completion
        if turn_complete:
            await self._handle_turn_complete()

    async def _maybe_arm_cleanup_after_tts(self, *, user_text: str, assistant_text: str) -> None:
        """
        Gemini Live tool calling is model-driven (AUTO) and may not emit a `toolCall` even when it
        speaks a farewell. To keep call teardown reliable, detect obvious end-of-call turns and set
        `cleanup_after_tts=True` so the engine hangs up after audio playback completes.
        """
        # Marker-driven heuristic; keep tool-driven hangups working even when markers are disabled.
        if not self._hangup_markers_enabled:
            return
        if not self._call_id:
            return
        session_store = getattr(self, "_session_store", None)
        if not session_store:
            return

        if self._hangup_fallback_armed:
            return

        user_reason = self._detect_user_end_intent(user_text)
        if not user_reason:
            return
        assistant_reason = self._detect_assistant_farewell(assistant_text)

        # "No transcript" and explicit hangup intents are strong indicators that the call is ending,
        # even if output transcription is missing or the model doesn't include a canonical farewell.
        #
        # IMPORTANT: Do NOT treat a simple user "goodbye"/"bye" as a strong marker here.
        # Many contexts (including our golden baselines) use a "goodbye → offer transcript" flow.
        # Arming cleanup on the user's goodbye causes the engine to hang up right after the agent's
        # transcript offer, cutting off the caller's ability to respond.
        strong_user_markers = {
            "no transcript",
            "no transcript needed",
            "don't send a transcript",
            "do not send a transcript",
            "no need for a transcript",
            "hang up",
            "hangup",
            "end the call",
            "end call",
        }
        if user_reason not in strong_user_markers and not assistant_reason:
            return

        try:
            session = await session_store.get_by_call_id(self._call_id)
            if not session:
                return
            if isinstance(getattr(session, "pending_deferred_transfer", None), dict):
                return
            if getattr(session, "cleanup_after_tts", False):
                return
            session.cleanup_after_tts = True
            await session_store.upsert_call(session)
            self._hangup_fallback_armed = True
            self._hangup_fallback_armed_at = time.monotonic()
            self._hangup_fallback_audio_started = False
            self._hangup_fallback_turn_complete_seen = False
            self._hangup_fallback_wait_logged = False
            await self._ensure_hangup_fallback_watchdog()
            logger.info(
                "🔚 Armed cleanup_after_tts fallback (no toolCall required)",
                call_id=self._call_id,
                user_reason=user_reason,
                assistant_reason=assistant_reason,
                user_hint=(user_text or "")[:120],
                assistant_hint=(assistant_text or "")[:120],
            )
        except Exception as e:
            logger.debug(
                "Failed to arm cleanup_after_tts fallback",
                call_id=self._call_id,
                error=str(e),
                exc_info=True,
            )

    async def _maybe_disarm_cleanup_after_tts_fallback_on_user_speech(self) -> None:
        """
        Cancel heuristic cleanup_after_tts fallback when the user continues speaking.

        This is Google-Live-specific: the Live API can emit "farewell-ish" outputTranscription
        fragments (e.g. "thank you for calling") before the user finishes confirming an email
        address for transcript delivery. If we set cleanup_after_tts too early, the engine may
        hang up as soon as the assistant audio completes, cutting off the caller.

        We do NOT cancel explicit hangups requested via the hangup_call tool (those set
        `_hangup_after_response=True`).
        """
        if not self._call_id:
            return
        if not self._hangup_fallback_armed:
            return
        # If HangupReady was already emitted, disarming is too late — engine already received signal.
        if self._hangup_fallback_emitted:
            return
        # If hangup_call tool was invoked, keep the hangup flow intact.
        if self._hangup_after_response:
            return

        session_store = getattr(self, "_session_store", None)
        if not session_store:
            return
        try:
            session = await session_store.get_by_call_id(self._call_id)
            if not session:
                return
            if not getattr(session, "cleanup_after_tts", False):
                return
            session.cleanup_after_tts = False
            await session_store.upsert_call(session)
            self._hangup_fallback_armed = False
            self._hangup_fallback_armed_at = None
            self._hangup_fallback_audio_started = False
            self._hangup_fallback_turn_complete_seen = False
            self._hangup_fallback_wait_logged = False
            logger.info(
                "🛑 Disarmed cleanup_after_tts fallback due to continued user speech",
                call_id=self._call_id,
            )
        except Exception:
            logger.debug(
                "Failed to disarm cleanup_after_tts fallback on user speech",
                call_id=self._call_id,
                exc_info=True,
            )

    @staticmethod
    def _extract_pcm_rate_from_mime_type(mime_type: str) -> Optional[int]:
        """
        Parse an inlineData mimeType like:
          - "audio/pcm;rate=24000"
          - "audio/pcm; rate=24000"
        """
        if not mime_type:
            return None
        m = re.search(r"(?:^|;)\s*rate\s*=\s*(\d+)\s*(?:;|$)", mime_type, flags=re.IGNORECASE)
        if not m:
            return None
        try:
            return int(m.group(1))
        except Exception:
            return None

    async def _handle_audio_output(self, audio_b64: str, *, mime_type: str = "") -> None:
        """
        Handle audio output from Gemini.

        Args:
            audio_b64: Base64-encoded PCM16 audio
            mime_type: inlineData mimeType (may include `rate=...`)
        """
        epoch = self._output_prefill_epoch
        response_id = self._audio_response_id
        try:
            # A terminal tool call after Gemini Live's spoken farewell can
            # produce an additional model continuation. Keep already queued
            # farewell audio, but never enqueue that post-hangup speech.
            if self._terminal_audio_cutoff_after_tool or self._closing or self._closed:
                return
            if (self.long_audio_playback_enabled and self._in_audio_burst
                    and self._locally_interrupted_response_id == self._audio_response_id):
                return  # Late chunks of the locally interrupted generation.
            self._last_audio_out_monotonic = time.monotonic()
            if self._hangup_fallback_armed:
                self._hangup_fallback_audio_started = True
            # Decode base64
            pcm16_provider = base64.b64decode(audio_b64)
            
            # Track turn latency on first audio output (Milestone 21 - Call History)
            if self._turn_start_time is not None and not self._turn_first_audio_received:
                self._turn_first_audio_received = True
                turn_latency_ms = (time.time() - self._turn_start_time) * 1000
                # Save to session for call history
                if self._session_store:
                    try:
                        session = await self._session_store.get_by_call_id(self._call_id)
                        if session:
                            session.turn_latencies_ms.append(turn_latency_ms)
                            await self._session_store.upsert_call(session)
                    except Exception:
                        pass
                logger.debug(
                    "Turn latency recorded",
                    call_id=self._call_id,
                    latency_ms=round(turn_latency_ms, 1),
                )

            # Session-store latency tracking can yield across an interruption
            # or a newer response. Never bless an old chunk with new markers.
            if (epoch != self._output_prefill_epoch or response_id != self._audio_response_id
                    or self._closing or self._closed):
                return
            
            _GOOGLE_LIVE_AUDIO_RECEIVED.inc(len(pcm16_provider))

            # Resample from provider output rate to target wire rate (from config)
            configured_output_rate = int(getattr(self.config, "output_sample_rate_hz", 0) or 0)
            provider_reported_output_rate = int(self._extract_pcm_rate_from_mime_type(mime_type) or 0)
            provider_output_rate = provider_reported_output_rate or configured_output_rate
            target_rate = self.config.target_sample_rate_hz

            # Log output rate negotiation once per call for RCA/debug (INFO-level).
            try:
                if not getattr(self, "_logged_output_rate_mismatch", False):
                    self._logged_output_rate_mismatch = True
                    if provider_reported_output_rate and configured_output_rate and provider_reported_output_rate != configured_output_rate:
                        logger.warning(
                            "Google Live output PCM rate differs from configured output_sample_rate_hz; using provider rate",
                            call_id=self._call_id,
                            provider=self.provider_event_name(),
                            configured_output_sample_rate_hz=configured_output_rate,
                            provider_reported_output_sample_rate_hz=provider_reported_output_rate,
                            used_output_sample_rate_hz=provider_output_rate,
                        )
                    else:
                        logger.info(
                            "Google Live output PCM rate",
                            call_id=self._call_id,
                            provider=self.provider_event_name(),
                            configured_output_sample_rate_hz=configured_output_rate,
                            provider_reported_output_sample_rate_hz=(provider_reported_output_rate or None),
                            used_output_sample_rate_hz=provider_output_rate,
                        )
            except Exception:
                logger.debug("Failed to emit Google Live output PCM rate log", call_id=self._call_id, exc_info=True)
            
            if provider_output_rate != target_rate:
                pcm16_target, self._output_resample_state = resample_audio(
                    pcm16_provider,
                    source_rate=provider_output_rate,
                    target_rate=target_rate,
                    state=self._output_resample_state,
                    mode=self._output_resampler_mode,
                )
                if not self._output_resampler_logged:
                    alias_safe = bool(
                        self._output_resampler_mode == "bandlimited"
                        and provider_output_rate > target_rate
                        and provider_output_rate % target_rate == 0
                    )
                    logger.info(
                        "Google output resampler selected",
                        call_id=self._call_id,
                        configured_mode=self._output_resampler_mode,
                        active_mode=("bandlimited" if alias_safe else "linear"),
                        source_rate_hz=provider_output_rate,
                        target_rate_hz=target_rate,
                        alias_safe=alias_safe,
                    )
                    self._output_resampler_logged = True
            else:
                pcm16_target = pcm16_provider

            # Convert to target format (from config: ulaw/linear16/pcm16)
            target_encoding = self.config.target_encoding.lower()
            if target_encoding in ("ulaw", "mulaw", "g711_ulaw"):
                output_audio = convert_pcm16le_to_target_format(pcm16_target, "mulaw")
            else:
                # PCM16/linear16 - no conversion needed
                output_audio = pcm16_target

            # Emit audio event (matching OpenAI Realtime pattern)
            if not self._in_audio_burst:
                self._stage_audio.start_audio()
                self._in_audio_burst = True
                self._output_prefill_ready = not self.config.playback_prefill_ms
                if (self.long_audio_playback_enabled
                        or self._normalize_model_name(self.config.llm_model) in self.FAST_LIVE_MODELS):
                    self._audio_response_id += 1
                response_id = self._audio_response_id
            
            event = {
                "type": "AgentAudio", "data": output_audio, "call_id": self._call_id,
                "stage_purpose": self._stage_audio.active,
                "encoding": target_encoding, "sample_rate": target_rate,
                **({"audio_response_id": self._audio_response_id} if self.long_audio_playback_enabled else {}),
            }
            async with self._output_prefill_lock:
                # Immediate audio must wait behind reserve delivery too. An
                # interruption/close can invalidate a chunk while it waits.
                if (epoch != self._output_prefill_epoch or response_id != self._audio_response_id
                        or self._closing or self._closed):
                    return
                if not self._output_prefill_ready:
                    self._output_prefill.append(event)
                    width = 1 if target_encoding in ("ulaw", "mulaw", "g711_ulaw") else 2
                    self._output_prefill_ms += len(output_audio) * 1000 / (target_rate * width)
                    if self._output_prefill_ms >= self.config.playback_prefill_ms or len(self._output_prefill) >= 512:
                        await self._release_output_prefill()
                elif self.on_event:
                    await self.on_event(event)

        except Exception as e:
            logger.error(
                "Error handling Google Live audio output",
                call_id=self._call_id,
                error=str(e),
                exc_info=True,
            )

    def _discard_output_prefill(self):
        self._output_prefill_epoch += 1
        self._output_prefill.clear()
        self._output_prefill_ms = 0.0
        self._output_prefill_ready = False

    async def _flush_output_prefill(self):
        # A watchdog/turn boundary must not report completion while another
        # flush is still handing its reserve to the engine.
        async with self._output_prefill_lock:
            await self._release_output_prefill()

    async def _release_output_prefill(self):
        pending, self._output_prefill = self._output_prefill, []
        buffered_ms = self._output_prefill_ms
        epoch = self._output_prefill_epoch
        self._output_prefill_ms = 0.0
        self._output_prefill_ready = True
        if pending:
            logger.info("Google audio prefill released", call_id=self._call_id,
                        buffered_ms=round(buffered_ms), chunks=len(pending))
        for event in pending:
            if self._closing or self._closed or epoch != self._output_prefill_epoch:
                break
            if self.on_event:
                await self.on_event(event)

    async def _handle_turn_complete(self) -> None:
        """Handle turn completion."""
        had_audio = self._in_audio_burst
        turn_was_assistant = self._turn_has_assistant_output
        response_id = self._audio_response_id
        generation_already_complete = False
        if self.long_audio_playback_enabled:
            thinking = self._normalize_model_name(self.config.llm_model) == self.GEMINI_3_8_THINKING_MODEL
            if thinking:
                # IDLE closes the whole interaction. Earlier filler responses
                # must finish their own media without acting on the current turn.
                queued = self._generated_audio_turns
                while queued and queued[0]["response_id"] != response_id:
                    completed = queued.pop(0)
                    self._last_audio_turn_completed_id = completed["response_id"]
                    if self.on_event and not completed.get("interrupted", False):
                        await self.on_event({
                            "type": "AgentAudioDone", "call_id": self._call_id,
                            "streaming_done": True, "audio_response_id": completed["response_id"],
                            "media_already_complete": True,
                        })
                    if self._closing or self._closed or self._audio_response_id != response_id:
                        return
            elif (
                not self._generated_audio_turns and self._in_audio_burst
                and self._last_audio_turn_completed_id > 0
                and self._audio_response_id > self._last_audio_turn_completed_id
            ):
                # A normal audio turn must have generationComplete before
                # turnComplete. Ignore a repeated old boundary during new audio.
                return
        if not self.long_audio_playback_enabled or not self._generated_audio_turns:
            await self._flush_output_prefill()
        if self.long_audio_playback_enabled:
            # Google sends ordered turn boundaries. Keep locally assigned IDs so
            # a delayed boundary for A cannot finish the engine's playback of B.
            if self._generated_audio_turns:
                completed = self._generated_audio_turns.pop(0)
                response_id = completed["response_id"]
                had_audio = not completed.get("interrupted", False)
                turn_was_assistant = completed["assistant"]
                generation_already_complete = True
                user_text, assistant_text = completed["user_text"], completed["assistant_text"]
                self._last_audio_turn_completed_id = response_id
                if response_id != self._audio_response_id:
                    if self.on_event and had_audio:
                        await self.on_event({
                            "type": "AgentAudioDone", "call_id": self._call_id,
                            "streaming_done": True, "audio_response_id": response_id,
                        })
                    return  # Old terminal intent must not act on a newer turn.
            else:
                user_text, assistant_text = await self._finalize_generated_audio_text()
                if had_audio:
                    self._last_audio_turn_completed_id = response_id
            if assistant_text and had_audio:
                await self._maybe_arm_cleanup_after_tts(user_text=user_text, assistant_text=assistant_text)
        if response_id == self._audio_response_id:
            self._turn_has_assistant_output = False

        # Note: Transcription is now saved in _handle_server_content when turnComplete=true
        # No need to flush here - it's already been handled

        if had_audio:
            if response_id == self._audio_response_id:
                if (turn_was_assistant and self._hangup_after_response
                        and self._normalize_model_name(self.config.llm_model) in self.FAST_LIVE_MODELS):
                    # Either the idle watchdog or this boundary owns completion.
                    # Claim it before AgentAudioDone awaits the transport drain.
                    if self._terminal_audio_cutoff_after_tool:
                        return
                    self._terminal_audio_cutoff_after_tool = True
                    self._hangup_fallback_emitted = True
                self._in_audio_burst = False
            if self.on_event:
                await self.on_event(
                    {
                        "type": "AgentAudioDone",
                        "call_id": self._call_id,
                        "streaming_done": True,
                        **({"audio_response_id": response_id, "media_already_complete": generation_already_complete} if self.long_audio_playback_enabled else {}),
                    }
                )
            # If we armed cleanup_after_tts, the engine will handle hangup on AgentAudioDone.
            # Prevent the watchdog from emitting duplicate HangupReady events.
            if self._hangup_fallback_armed:
                self._hangup_fallback_emitted = True

        if had_audio and response_id == self._audio_response_id:
            self._output_resample_state = None
            self._output_resampler_logged = False

        # Mark greeting as complete after first turn
        if not self._greeting_completed:
            self._greeting_completed = True
            logger.info(
                "Google Live greeting completed",
                call_id=self._call_id,
            )
        
        # Handle hangup if requested after this turn
        if self._hangup_after_response:
            # IMPORTANT: Live API emits turnComplete for both user turns and assistant turns.
            # Only hang up after the assistant's farewell turn completes; otherwise we can
            # drop the call right when the user answers the transcript question.
            if not turn_was_assistant:
                logger.info(
                    "🔚 Hangup pending; ignoring non-assistant turnComplete",
                    call_id=self._call_id,
                )
                return
            if self._hangup_ready_emitted:
                self._hangup_after_response = False
                return
            # If this turnComplete had no audio, it's the tool-response ack turn
            # (fires ~200ms after hangup_call), NOT the farewell audio turn.
            # Wait for a turn that actually carries farewell audio.
            if not had_audio:
                logger.info(
                    "🔚 Hangup pending; ignoring no-audio assistant turnComplete "
                    "(tool-ack, not farewell)",
                    call_id=self._call_id,
                )
                return
            logger.info(
                "🔚 Farewell response completed - triggering hangup",
                call_id=self._call_id,
            )
            
            # Emit HangupReady event to trigger hangup in engine
            try:
                if self.on_event:
                    await self.on_event({
                        "type": "HangupReady",
                        "call_id": self._call_id,
                        "reason": "farewell_completed",
                        "had_audio": had_audio
                    })
                self._hangup_ready_emitted = True
            except Exception as e:
                logger.error(
                    "Failed to emit HangupReady event",
                    call_id=self._call_id,
                    error=str(e)
                )
            
            # Reset hangup flag
            self._hangup_after_response = False
            # Stop the watchdog from double-firing.
            self._hangup_fallback_emitted = True

    def _audio_origin(self) -> Tuple[int, int, bool]:
        # Local and server interruptions invalidate prefill even when a
        # subsequent turnComplete has already consumed the queued generation.
        return self._audio_response_id, self._output_prefill_epoch, self._in_audio_burst

    async def _handle_tool_call(
        self, data: Dict[str, Any], *, audio_origin: Optional[Tuple[int, int, bool]] = None, _tracking_id: Optional[str] = None,
    ) -> None:
        """Handle toolCall message."""
        owner_call_id = self._call_id
        if self._closing or self._closed or self._disconnect_emitted or self._long_audio_transport_failed or not owner_call_id:
            return
        tool_call = data.get("toolCall", {})
        # Tool execution and result recording yield to the receive loop.
        # Match any retained generation by its original response, never by
        # the mere presence of earlier audio in the queue.
        origin_response_id, origin_epoch, origin_had_audio = audio_origin or self._audio_origin()
        func_name = None
        func_args: Dict[str, Any] = {}
        call_id = None
        tool_started_at = time.time()
        tool_result_recorded = False
        transfer_responses = []
        response_sent = None
        
        if not self._tool_adapter:
            logger.warning(
                "Received tool call but no tool adapter configured",
                call_id=self._call_id,
            )
            return

        try:
            # Extract function call details (camelCase per official API)
            function_calls = tool_call.get("functionCalls", [])
            
            for func_call in function_calls:
                func_name = func_call.get("name")
                func_args = func_call.get("args", {})
                call_id = func_call.get("id")
                response_sent = None
                if func_name == "attended_transfer":
                    response_sent = asyncio.get_running_loop().create_future()
                    self._transfer_tool_responses[(owner_call_id, str(call_id or ""))] = response_sent
                    transfer_responses.append(response_sent)
                handoff_origin = self._handoff_evidence.turn(owner_call_id, self._audio_response_id if self.long_audio_playback_enabled and self._in_audio_burst else None)["id"]
                tool_started_at = time.time()
                tool_result_recorded = False

                # Guard: skip duplicate hangup_call if already pending
                if func_name == "hangup_call" and self._hangup_after_response:
                    logger.debug(
                        "Skipping duplicate hangup_call - already pending",
                        call_id=self._call_id,
                    )
                    continue

                logger.info(
                    "Google Live tool call",
                    call_id=self._call_id,
                    function=func_name,
                    tool_call_id=call_id,
                )

                # Build tool execution context
                from src.tools.context import ToolExecutionContext
                tool_context = ToolExecutionContext(
                    call_id=owner_call_id,
                    expected_session=getattr(self, "_tool_owner_session", None),
                    caller_channel_id=getattr(self, '_caller_channel_id', None),
                    bridge_id=getattr(self, '_bridge_id', None),
                    caller_number=getattr(self, '_caller_number', None),
                    caller_name=getattr(self, '_caller_name', None),
                    called_number=getattr(self, '_called_number', None),
                    context_name=getattr(self, '_context_name', None),
                    session_store=getattr(self, '_session_store', None),
                    ari_client=getattr(self, '_ari_client', None),
                    config=getattr(self, '_full_config', None),
                    tool_registry=self._tool_adapter.registry,
                    provider_name=self.provider_event_name(),
                    tool_call_id=call_id,
                    user_input=self._input_transcription_buffer,
                )

                block_result = await tool_context.get_tool_block_response(func_name)
                if block_result:
                    result = block_result
                elif not self._allowed_tools or not self._tool_adapter.registry.is_tool_allowed(func_name, self._allowed_tools):
                    result = {
                        "status": "error",
                        "message": f"Tool '{func_name}' not allowed for this call",
                    }
                else:
                    if self._closing or self._closed or self._disconnect_emitted or self._long_audio_transport_failed or self._call_id != owner_call_id:
                        return
                    # Protect only a tool that has entered actual execution.
                    # A task still checking allowlists is safe to cancel during
                    # teardown; it must not begin a transfer after shutdown.
                    active_id = _tracking_id or call_id
                    if active_id is not None:
                        self._active_tool_call_ids.add(active_id)
                    result = await self._tool_adapter.execute_tool(
                        func_name,
                        func_args,
                        tool_context,
                    )

                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=owner_call_id,
                    tool_call_id=call_id,
                    tool_name=func_name,
                    canonical_name=tool_registry.canonicalize_tool_name(func_name),
                    parameters=func_args,
                    result=result,
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )
                tool_result_recorded = True

                # An active call-state action may finish after WebSocket teardown.
                # Keep its result in call history, but never reply into a stale session.
                if self._closing or self._closed or self._disconnect_emitted or self._long_audio_transport_failed or self._call_id != owner_call_id:
                    return

                # Check for hangup intent (like OpenAI Realtime pattern)
                if func_name == "hangup_call" and result:
                    if result.get("will_hangup"):
                        self._hangup_after_response = True
                        self._force_farewell_text = str(result.get("message") or "").strip()
                        self._force_farewell_sent = False
                        # Also arm the provider-side watchdog as a safety net if turnComplete never arrives.
                        if not self._hangup_fallback_armed:
                            self._hangup_fallback_armed = True
                            self._hangup_fallback_armed_at = time.monotonic()
                            self._hangup_fallback_audio_started = False
                            self._hangup_fallback_turn_complete_seen = False
                            self._hangup_fallback_wait_logged = False
                            await self._ensure_hangup_fallback_watchdog()
                        logger.info(
                            "🔚 Hangup tool executed - next response will trigger hangup",
                            call_id=self._call_id
                        )

                # Send tool response (camelCase per official API)
                # Older Vertex models reject id (AAVA-191), but duplex Live requires
                # matching the server's function-call id on both API surfaces.
                safe_result = self._build_tool_response_payload(func_name, result)
                use_vertex = getattr(self, '_vertex_active', getattr(self.config, 'use_vertex_ai', False))
                model = self._normalize_model_name(self.config.llm_model)
                duplex_protocol = model in self.DUPLEX_LIVE_MODELS
                spoken_farewell = self._in_audio_burst
                if func_name == "hangup_call" and model in self.FAST_LIVE_MODELS:
                    # A later burst may belong to the caller's replacement turn.
                    # Only retain the initiating burst while its epoch survives.
                    spoken_farewell = (
                        origin_epoch == self._output_prefill_epoch
                        and origin_response_id == self._audio_response_id
                        and (origin_had_audio or any(
                            turn["response_id"] == origin_response_id and not turn["interrupted"]
                            for turn in self._generated_audio_turns
                        ))
                    )
                terminal_after_spoken_farewell = bool(
                    func_name == "hangup_call"
                    and result.get("will_hangup")
                    and duplex_protocol
                    and spoken_farewell
                )
                if duplex_protocol:
                    if not safe_result:
                        safe_result = {"status": "error", "message": "Tool returned no result; do not retry automatically."}
                    else:
                        safe_result.setdefault("status", "success")
                        safe_result.setdefault("message", "Tool completed.")
                    safe_result.setdefault("retryable", False)
                    behavior, scheduling = self._tool_policy(func_name or "")
                    if behavior == ToolExecutionBehavior.NON_BLOCKING:
                        safe_result["scheduling"] = scheduling.value
                drain_farewell = terminal_after_spoken_farewell and model in self.FAST_LIVE_MODELS
                if drain_farewell:
                    # Fast Live models can call hangup_call while the first words are
                    # still streaming. Keep this turn open through turnComplete
                    # and count the audio already received for the idle fallback.
                    self._hangup_fallback_audio_started = True
                    self._last_audio_out_monotonic = self._last_audio_out_monotonic or time.monotonic()
                    safe_result.pop("instruction", None)
                    safe_result["message"] = "Finish the current farewell only. Do not start another reply."
                elif terminal_after_spoken_farewell:
                    # Mark the caller-facing boundary before awaiting the tool
                    # response send: Gemini may emit its continuation as soon
                    # as that send completes.
                    self._terminal_audio_cutoff_after_tool = True
                    safe_result.pop("instruction", None)
                    safe_result["message"] = "Farewell already spoken; do not speak again."
                if use_vertex and not duplex_protocol:
                    func_response = {
                        "name": func_name,
                        "response": safe_result,
                    }
                else:
                    func_response = {
                        "id": call_id,
                        "name": func_name,
                        "response": safe_result,
                    }
                tool_response = {
                    "toolResponse": {
                        "functionResponses": [func_response]
                    }
                }
                await self.prepare_handoff_result(result, owner_call_id, handoff_origin)
                handoff_send_ok = await self._send_message(tool_response)
                if response_sent is not None and not response_sent.done():
                    response_sent.set_result(bool(handoff_send_ok))
                await self.handoff_result_sent(result, owner_call_id, success=bool(handoff_send_ok))
                if not handoff_send_ok and not terminal_after_spoken_farewell:
                    logger.warning(
                        "Google Live tool response not sent after session closed",
                        call_id=owner_call_id,
                        function=func_name,
                    )
                    return

                logger.info(
                    "Sent Google Live tool response",
                    call_id=self._call_id,
                    function=func_name,
                )

                if drain_farewell:
                    # A second clientContent prompt would interrupt the farewell.
                    continue
                if func_name == "hangup_call" and self._force_farewell_text:
                    if terminal_after_spoken_farewell:
                        # The model has already spoken the farewell before
                        # calling this blocking terminal tool. A new prompt
                        # interrupts it; even the tool response alone can make
                        # Gemini speak a redundant "call disconnected" continuation.
                        # The response was acknowledged above. End this output
                        # locally and drain only the audio already enqueued.
                        await self._flush_output_prefill()
                        had_active_audio = self._in_audio_burst
                        self._in_audio_burst = False
                        self._hangup_after_response = False
                        self._hangup_fallback_emitted = True
                        if self._output_transcription_buffer:
                            spoken = self._output_transcription_buffer.strip()
                            self._last_final_assistant_text = spoken
                            with contextlib.suppress(Exception):
                                await self._track_conversation_message("assistant", spoken)
                            self._output_transcription_buffer = ""
                            self._last_output_transcription_fragment = ""
                            self._model_text_buffer = ""
                        logger.info(
                            "Completing Gemini Live spoken farewell at hangup tool boundary",
                            call_id=self._call_id,
                        )
                        if self.on_event and had_active_audio:
                            await self.on_event({
                                "type": "AgentAudioDone",
                                "call_id": self._call_id,
                                "streaming_done": True, "_handoff_complete": False,
                            })
                        if self.on_event and not self._hangup_ready_emitted:
                            await self.on_event({
                                "type": "HangupReady",
                                "call_id": self._call_id,
                                "reason": "farewell_tool_boundary",
                                "had_audio": True,
                            })
                            self._hangup_ready_emitted = True
                        continue
                    self._post_hangup_output_detected = False
                    # Send farewell prompt immediately after tool response for both API modes.
                    # The delayed approach (3s wait) was unreliable - WebSocket or call can close
                    # before the farewell is sent. Immediate prompt works for both Developer API
                    # and Vertex AI.
                    farewell = self._force_farewell_text
                    farewell_msg = {
                        "clientContent": {
                            "turns": [
                                {
                                    "role": "user",
                                    "parts": [{"text": f"[SYSTEM: The hangup_call tool was executed. Please speak this farewell message to the caller verbatim, then stop speaking: \"{farewell}\"]"}],
                                }
                            ],
                            "turnComplete": True,
                        }
                    }
                    await self._send_message(farewell_msg)
                    self._force_farewell_sent = True
                    logger.info(
                        "📢 Sent immediate farewell prompt after hangup_call",
                        call_id=self._call_id,
                    )
                    logger.debug(
                        "Farewell preview", call_id=self._call_id,
                        farewell_preview=farewell[:60],
                    )
                
        except asyncio.CancelledError:
            if func_name and not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=owner_call_id,
                    tool_call_id=call_id,
                    tool_name=func_name,
                    canonical_name=tool_registry.canonicalize_tool_name(func_name),
                    parameters=func_args,
                    result={"status": "cancelled", "message": "Tool execution cancelled"},
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )
            raise
        except Exception as e:
            logger.error(
                "Error handling Google Live tool call",
                call_id=self._call_id,
                error=str(e),
                exc_info=True,
            )
            if func_name and not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=owner_call_id,
                    tool_call_id=call_id,
                    tool_name=func_name,
                    canonical_name=tool_registry.canonicalize_tool_name(func_name),
                    parameters=func_args,
                    result={"status": "error", "message": str(e)},
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )

        finally:
            for response in transfer_responses:
                if not response.done():
                    response.set_result(False)

    async def _handle_tool_call_cancellation(self, data: Dict[str, Any]) -> None:
        """Handle toolCallCancellation message (server canceled one or more pending tool calls)."""
        cancellation = data.get("toolCallCancellation") or {}
        ids = (
            cancellation.get("ids")
            or cancellation.get("functionCallIds")
            or cancellation.get("toolCallIds")
            or cancellation.get("callIds")
        )
        logger.warning(
            "Google Live tool call cancellation",
            call_id=self._call_id,
            ids=ids,
            cancellation_keys=list(cancellation.keys()) if isinstance(cancellation, dict) else None,
        )
        for tool_call_id in ids or []:
            task = self._tool_call_tasks.get(tool_call_id)
            if task and not task.done():
                tool_name = self._tool_call_names.get(tool_call_id)
                behavior, _ = self._tool_policy(tool_name or "")
                if tool_call_id in self._active_tool_call_ids and behavior == ToolExecutionBehavior.BLOCKING:
                    # A transfer/disposition may already have changed external
                    # state. Let its own guarded lifecycle finish; cancelling the
                    # coroutine here could strand a channel or partial write.
                    logger.warning("Ignoring cancellation of active call-state tool", call_id=self._call_id, tool_call_id=tool_call_id, function=tool_name)
                elif not task.cancelling():
                    task.cancel()

    def _schedule_tool_calls(self, data: Dict[str, Any]) -> None:
        """Keep the receive loop responsive to cancellation and audio frames."""
        if self._closing or self._closed:
            return
        for function_call in (data.get("toolCall") or {}).get("functionCalls", []):
            tool_call_id = function_call.get("id")
            if not tool_call_id:
                logger.error("Gemini tool call has no id; refusing execution", call_id=self._call_id)
                continue
            if tool_call_id in self._seen_tool_call_ids:
                logger.warning("Duplicate Gemini tool call id ignored", call_id=self._call_id, tool_call_id=tool_call_id)
                continue
            self._seen_tool_call_ids.add(tool_call_id)

            async def run_tool(call: Dict[str, Any], origin=self._audio_origin()) -> None:
                behavior, _ = self._tool_policy(call.get("name") or "")
                if behavior == ToolExecutionBehavior.NON_BLOCKING:
                    if self._closing or self._closed:
                        return
                    await self._handle_tool_call({"toolCall": {"functionCalls": [call]}})
                else:
                    async with self._tool_call_lock:
                        if self._closing or self._closed:
                            return
                        message = {"toolCall": {"functionCalls": [call]}}
                        if call.get("name") == "hangup_call":
                            await self._handle_tool_call(message, audio_origin=origin)
                        else:
                            await self._handle_tool_call(message)

            task = asyncio.create_task(run_tool(function_call))
            self._tool_call_tasks[tool_call_id] = task
            self._tool_call_names[tool_call_id] = function_call.get("name") or ""

            owner_call_id = self._call_id

            def finish_tool(
                done: asyncio.Task,
                call_id: str = tool_call_id,
                owner_call_id: str = owner_call_id,
            ) -> None:
                if self._tool_call_tasks.get(call_id) is done:
                    self._tool_call_tasks.pop(call_id, None)
                    self._active_tool_call_ids.discard(call_id)
                    self._tool_call_names.pop(call_id, None)
                self._detached_tool_tasks.discard(done)
                if not done.cancelled() and done.exception():
                    logger.error("Gemini tool task failed", call_id=owner_call_id, tool_call_id=call_id, error=str(done.exception()))

            task.add_done_callback(finish_tool)

    async def _run_resumable_serial_tools(self, data: Dict[str, Any]) -> None:
        """Keep legacy ordering, shielding entered writes from reader cancellation."""
        for call in (data.get("toolCall") or {}).get("functionCalls", []):
            tool_id = call.get("id")
            if tool_id and tool_id in self._seen_tool_call_ids:
                continue
            tracking_kwargs = {}
            if tool_id:
                self._seen_tool_call_ids.add(tool_id)
            else:
                # Legacy Vertex calls may omit ids. Keep the wire payload and
                # recorder id unchanged while protecting entered writes locally.
                tool_id = f"anonymous-{uuid.uuid4().hex}"
                tracking_kwargs["_tracking_id"] = tool_id
            task = asyncio.create_task(self._handle_tool_call(
                {"toolCall": {"functionCalls": [call]}}, **tracking_kwargs,
            ))
            self._tool_call_tasks[tool_id] = task
            self._tool_call_names[tool_id] = call.get("name") or ""

            def finish(done: asyncio.Task, key: str = tool_id) -> None:
                if self._tool_call_tasks.get(key) is done:
                    self._tool_call_tasks.pop(key, None)
                    self._tool_call_names.pop(key, None)
                    self._active_tool_call_ids.discard(key)
                self._detached_tool_tasks.discard(done)
                if not done.cancelled() and done.exception():
                    logger.error("Google Live serial tool failed", call_id=self._call_id,
                                 error_type=type(done.exception()).__name__)

            task.add_done_callback(finish)
            await asyncio.shield(task)

    def _schedule_forced_farewell_if_needed(self) -> None:
        if self._force_farewell_sent:
            return
        if self._force_farewell_task and not self._force_farewell_task.done():
            return
        self._force_farewell_task = asyncio.create_task(self._maybe_force_farewell_after_hangup())

    async def _maybe_force_farewell_after_hangup(self) -> None:
        try:
            # Grace window: if the model starts speaking, don't send a duplicate farewell request.
            # Google Live models typically need 2-2.5s to produce first audio after a tool response;
            # 3.0s avoids firing before the model naturally begins its farewell.
            await asyncio.sleep(3.0)
            if not self._call_id or not self._setup_complete or not self._ws_is_open():
                return
            if not self._hangup_after_response:
                return
            if self._force_farewell_sent:
                return
            if self._hangup_fallback_audio_started:
                logger.debug(
                    "Skipping forced farewell - model already streaming post-hangup audio",
                    call_id=self._call_id,
                )
                return

            farewell = (self._force_farewell_text or "").strip()
            if not farewell:
                return

            msg = {
                "clientContent": {
                    "turns": [
                        {
                            "role": "user",
                            "parts": [{"text": f"Please say exactly this farewell to the caller, then stop: {farewell}"}],
                        }
                    ],
                    "turnComplete": True,
                }
            }
            await self._send_message(msg)
            self._force_farewell_sent = True
            logger.info(
                "✅ Forced farewell prompt sent after hangup_call (no audio observed)",
                call_id=self._call_id,
            )
            logger.debug(
                "Farewell preview", call_id=self._call_id,
                farewell_preview=farewell[:80],
            )
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug(
                "Failed to send forced farewell prompt",
                call_id=self._call_id,
                exc_info=True,
            )

    async def _track_conversation_message(self, role: str, text: str, *, final_user: bool = False) -> None:
        """
        Track conversation message to session history for transcripts.
        
        Similar to OpenAI Realtime pattern - saves messages to session.conversation_history
        for email summary/transcript tools.
        
        Args:
            role: "user" or "assistant"
            text: Message content
        """
        if not text or not text.strip():
            return
        
        # Get session_store from provider context (injected by engine)
        session_store = getattr(self, '_session_store', None)
        if not session_store:
            logger.debug(
                "No session_store available for conversation tracking",
                call_id=self._call_id,
                role=role
            )
            return
        
        try:
            session = await session_store.get_by_call_id(self._call_id)
            if session:
                if final_user:
                    session.stage_events.mark("user_transcript_first_final", source="provider")
                elif role == "assistant" and self._stage_audio.text_purpose(self._in_audio_burst) == "model_reply":
                    session.stage_events.mark("model_output_first", source="provider")
                # Add to conversation history
                append_history(session, role, text)
                # Update session
                await session_store.upsert_call(session)
                logger.debug(
                    "✅ Tracked conversation message",
                    call_id=self._call_id,
                    role=role,
                    text_preview=text[:50] + "..." if len(text) > 50 else text
                )
        except Exception as e:
            logger.warning(
                f"Failed to track conversation message: {e}",
                call_id=self._call_id,
                role=role,
                exc_info=True
            )

    def _safe_checkpoint(self) -> bool:
        return bool(
            self._session_resumable and self._resume_handle
            and not any(not task.done() for task in self._tool_call_tasks.values())
        )

    async def _recovery_allowed(self) -> bool:
        if (not self._call_id or self._closing or self._closed or self._hangup_after_response
                or self._hangup_ready_emitted or self._terminal_audio_cutoff_after_tool):
            return False
        if self._recovery_guard is not None:
            return bool(await self._recovery_guard())
        return True

    def _retryable_close(self, code: Optional[int], reason: str) -> bool:
        # 1008 is overloaded: only the explicit GoAway lifetime case is recoverable.
        if code == 1008:
            return "goaway" in reason.lower()
        if code == 1011:
            return not any(term in reason.lower() for term in ("quota", "exhaust", "permission", "credential", "unauthoriz"))
        return code in {None, 1000, 1001, 1006, 1012, 1013}

    def _request_recovery(self, *, code: Optional[int], reason: str, planned: bool = False) -> bool:
        if self._recovery_task and not self._recovery_task.done():
            return True
        if (not self.config.session_resumption_enabled or not self._setup_snapshot
                or self._closing or self._closed or self._hangup_after_response
                or self._hangup_ready_emitted or self._terminal_audio_cutoff_after_tool):
            return False
        if not planned and (not self._safe_checkpoint() or not self._retryable_close(code, reason)):
            return False
        self._recovery_task = asyncio.create_task(
            self._recover_session(planned=planned), name=f"google-live-recover-{self._call_id}",
        )
        return True

    async def _discard_connection(self) -> None:
        """Detach before awaiting: an old reader/send must never clear its replacement."""
        websocket = self.websocket
        self._mark_ws_disconnected()
        current = asyncio.current_task()
        tasks = [task for task in (self._receive_task, self._keepalive_task)
                 if task and task is not current and not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if websocket is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(websocket.close(), timeout=1.0)

    async def _resume_transport(self) -> None:
        for attempt in range(1, self.config.session_recovery_max_attempts + 1):
            if not await self._recovery_allowed() or not self._safe_checkpoint():
                raise RuntimeError("Call no longer has a safe Google checkpoint")
            try:
                self._last_close_code, self._last_close_reason = None, ""
                await self._connect_session()
                if not await self._recovery_allowed():
                    raise RuntimeError("Call ended during Google recovery")
                return
            except Exception as exc:
                code, reason = self._last_close_code, self._last_close_reason
                await self._discard_connection()
                retry = self._retryable_close(code, reason) if code is not None else is_transient_connect_error(exc)
                logger.warning("Google Live resumption attempt failed", call_id=self._call_id,
                               attempt=attempt, error_type=type(exc).__name__, retrying=retry)
                if not retry or attempt == self.config.session_recovery_max_attempts:
                    raise
                await asyncio.sleep(0.25 * attempt)

    async def _recover_session(self, *, planned: bool) -> None:
        started = time.monotonic()
        recovered = False
        notified = False
        try:
            if planned:
                while not self._safe_checkpoint():
                    if (not await self._recovery_allowed() or not self._ws_is_open()
                            or time.monotonic() >= (self._go_away_deadline or started)):
                        raise RuntimeError("No safe Google checkpoint before GoAway deadline")
                    await asyncio.sleep(0.05)
            if not await self._recovery_allowed() or not self._safe_checkpoint():
                raise RuntimeError("Google recovery is no longer safe")
            if not self._ws_is_open() and not self._retryable_close(self._last_close_code, self._last_close_reason):
                raise RuntimeError("Google closed with a non-retryable error")
            self._recovering = True
            self._recovery_ready.clear()
            async with asyncio.timeout(self.config.session_recovery_timeout_sec):
                if self.on_event:
                    notified = True
                    await self.on_event({"type": "ProviderSessionRecovery", "call_id": self._call_id, "active": True})
                # The old reader remains live during the engine notification.
                # Generation, tool requests, or revocation can invalidate the
                # checkpoint while that callback yields.
                if not self._safe_checkpoint():
                    raise RuntimeError("Google checkpoint invalidated during recovery admission")
                await self._discard_connection()
                # Partial pre-close input is not replayed into a checkpoint.
                self._input_buffer.clear()
                await self._resume_transport()
                rate = self.config.provider_input_sample_rate_hz
                chunk_size = int(rate * 2 * _COMMIT_INTERVAL_SEC)
                while len(self._recovery_audio) >= chunk_size:
                    chunk = bytes(self._recovery_audio[:chunk_size])
                    del self._recovery_audio[:chunk_size]
                    if not await self._send_message({"realtimeInput": {"audio": {
                        "mimeType": f"audio/pcm;rate={rate}", "data": base64.b64encode(chunk).decode(),
                    }}}):
                        raise ConnectionError("Google Live recovery audio send failed")
                self._input_buffer.extend(self._recovery_audio)
                self._recovery_audio.clear()
                if not self._ws_is_open():
                    raise ConnectionError("Google Live closed during resumption")
                recovered = True
                logger.info("Google Live session resumed", call_id=self._call_id,
                            elapsed_sec=round(time.monotonic() - started, 3),
                            dropped_input_bytes=self._recovery_audio_dropped)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Google Live session recovery failed", call_id=self._call_id,
                           error_type=type(exc).__name__, elapsed_sec=round(time.monotonic() - started, 3),
                           checkpoint_available=bool(self._resume_handle), resumable=self._session_resumable,
                           active_tools=sum(not task.done() for task in self._tool_call_tasks.values()))
        finally:
            self._go_away_deadline = None
            recovered = recovered and self._ws_is_open() and not self._closing and not self._closed
            if not recovered:
                await self._discard_connection()
            self._recovering = False
            self._recovery_audio.clear()
            if notified and self.on_event:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.on_event({
                        "type": "ProviderSessionRecovery", "call_id": self._call_id, "active": False,
                    }), timeout=1.0)
            recovered = recovered and self._ws_is_open() and not self._closing and not self._closed
            self._recovery_task = None
            if not recovered:
                await self._discard_connection()
            self._recovery_ready.set()
            if not recovered and not self._closing and not self._closed:
                await self._finish_disconnect(code=self._last_close_code, reason="session_recovery_failed")

    async def _handle_go_away(self, data: Dict[str, Any]) -> None:
        """Schedule one turnover at a resumable boundary before Google's deadline."""
        time_left = (data.get("goAway") or {}).get("timeLeft")
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(time_left))
        remaining = float(match.group(1)) if match else 0.0
        deadline = time.monotonic() + max(0, remaining - 0.25)
        self._go_away_deadline = min(self._go_away_deadline or deadline, deadline)
        logger.warning("Google Live server sending goAway", call_id=self._call_id,
                       time_left=time_left, connection_age_sec=round(time.monotonic() - (self._connection_started_at or time.monotonic()), 3))
        self._request_recovery(code=None, reason="goAway", planned=True)

    async def _keepalive_loop(self) -> None:
        """Send periodic keepalive messages."""
        try:
            interval_sec = float(
                getattr(self.config, "ws_keepalive_interval_sec", _KEEPALIVE_INTERVAL_SEC) or _KEEPALIVE_INTERVAL_SEC
            )
        except (TypeError, ValueError):
            interval_sec = float(_KEEPALIVE_INTERVAL_SEC)
        try:
            idle_sec = float(getattr(self.config, "ws_keepalive_idle_sec", 5.0) or 5.0)
        except (TypeError, ValueError):
            idle_sec = 5.0
        enabled = bool(getattr(self.config, "ws_keepalive_enabled", False))

        if not enabled:
            return

        # Guard against bad config values that could cause a tight loop.
        if (not math.isfinite(interval_sec)) or interval_sec < 1.0:
            interval_sec = float(_KEEPALIVE_INTERVAL_SEC) if float(_KEEPALIVE_INTERVAL_SEC) >= 1.0 else 1.0
        if (not math.isfinite(idle_sec)) or idle_sec < 0.0:
            idle_sec = 0.0

        while self._ws_is_open():
            try:
                await asyncio.sleep(interval_sec)
                # Use WebSocket ping frames (protocol-level) rather than undocumented API messages.
                # The Live API docs require `realtimeInput` messages to have a valid payload; sending
                # `{ "realtimeInput": {} }` can be treated as an unsupported operation (observed as
                # 1008 close + 501 NotImplemented in dashboards).
                if self._setup_complete and self.websocket:
                    # If we're actively streaming audio, don't send pings. Some accounts appear to
                    # close connections (1008) after repeated ping frames even when audio is flowing.
                    last_audio = getattr(self, "_last_realtime_input_sent_monotonic", None)
                    if isinstance(last_audio, (int, float)) and (time.monotonic() - float(last_audio)) < idle_sec:
                        continue
                    ping = getattr(self.websocket, "ping", None)
                    if callable(ping):
                        t0 = time.monotonic()
                        self._ws_ping_seq += 1
                        self._last_ws_ping_monotonic = t0
                        self._last_ws_ping_error = None
                        try:
                            # Add to outbound tail so close diagnostics show ping timing too.
                            self._outbound_summaries.append(
                                {
                                    "type": "ws_ping",
                                    "seq": self._ws_ping_seq,
                                    "ts_monotonic": round(t0, 3),
                                }
                            )
                        except (AttributeError, TypeError, ValueError):
                            pass
                        pong_waiter = ping()
                        if asyncio.iscoroutine(pong_waiter):
                            pong_waiter = await pong_waiter
                        if pong_waiter is not None:
                            await asyncio.wait_for(pong_waiter, timeout=5.0)
                        t1 = time.monotonic()
                        self._ws_pong_seq += 1
                        self._last_ws_pong_monotonic = t1
                        self._last_ws_ping_rtt_ms = (t1 - t0) * 1000.0
            except asyncio.CancelledError:
                break
            except Exception as e:
                self._last_ws_ping_error = str(e)
                logger.error(
                    "Keepalive error",
                    call_id=self._call_id,
                    error=str(e),
                )

    async def cancel_response(self) -> None:
        """
        Cancel the current response (barge-in).
        
        Note: Gemini Live API supports interruption natively via VAD.
        When user starts speaking, the model automatically stops generating.
        """
        # Gemini handles this automatically, but we can log it
        logger.info(
            "Barge-in detected (handled by Gemini VAD)",
            call_id=self._call_id,
        )

    async def _drain_tool_calls(self, *, reason: str) -> None:
        """Cancel safe/queued work; let active call-state actions finish safely."""
        async with self._tool_teardown_lock:
            current = asyncio.current_task()
            entries = [(call_id, task) for call_id, task in self._tool_call_tasks.items()
                       if task is not current and not task.done()]
            if not entries:
                return
            protected = []
            for call_id, task in entries:
                behavior, _ = self._tool_policy(self._tool_call_names.get(call_id, ""))
                if call_id in self._active_tool_call_ids and behavior == ToolExecutionBehavior.BLOCKING:
                    protected.append((call_id, task))
                elif not task.cancelling():
                    task.cancel()

            pending = {task for _, task in entries}
            _, pending = await asyncio.wait(pending, timeout=self.TOOL_DRAIN_GRACE_SEC)
            for call_id, task in entries:
                if self._tool_call_tasks.get(call_id) is task:
                    self._tool_call_tasks.pop(call_id, None)
                self._active_tool_call_ids.discard(call_id)
                self._tool_call_names.pop(call_id, None)
                if task in pending:
                    self._detached_tool_tasks.add(task)
                    task.add_done_callback(self._detached_tool_tasks.discard)
            if pending:
                logger.warning(
                    "Google Live tool tasks outlived teardown grace",
                    call_id=self._call_id,
                    reason=reason,
                    pending=len(pending),
                    protected=sum(task in pending for _, task in protected),
                )

    async def stop_session(self) -> None:
        """Stop the Google Live session and cleanup resources."""
        self._discard_output_prefill()
        if self._closing or self._closed:
            return
        if not self._call_id:
            return

        self._closing = True
        self._release_transfer_tool_responses()
        try:
            logger.info(
                "Stopping Google Live session",
                call_id=self._call_id,
            )

            # Emit final AgentAudioDone if we were mid-burst (RED-4)
            if self._in_audio_burst and self.on_event:
                self._in_audio_burst = False
                try:
                    await self.on_event({
                        "type": "AgentAudioDone",
                        "call_id": self._call_id,
                        "streaming_done": True, "reason": "stop_session",
                    })
                except Exception:
                    logger.debug("Failed to emit AgentAudioDone during stop_session",
                                 call_id=self._call_id, exc_info=True)

            # Recovery must stop before any call-owned resources are cleared.
            recovery = self._recovery_task
            if recovery and recovery is not asyncio.current_task() and not recovery.done():
                recovery.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await recovery
            self._resume_handle = None
            self._setup_snapshot = None
            self._session_resumable = False
            self._recovery_audio.clear()
            self._tool_response_cache.clear()
            # Cancel background tasks
            await self._drain_tool_calls(reason="stop_session")
            if self._receive_task and not self._receive_task.done():
                self._receive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._receive_task

            if self._keepalive_task and not self._keepalive_task.done():
                self._keepalive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._keepalive_task

            if self._hangup_fallback_task and not self._hangup_fallback_task.done():
                self._hangup_fallback_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._hangup_fallback_task

            if self._force_farewell_task and not self._force_farewell_task.done():
                self._force_farewell_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._force_farewell_task

            # Close WebSocket
            if self._ws_is_open():
                await self.websocket.close()
            self._mark_ws_disconnected()
        finally:
            # Clear evidence after background callbacks have stopped.
            self._resume_handle = None
            self._redaction_resume_handle = None
            self._setup_snapshot = None
            self._tool_response_cache.clear()
            self._session_resumable = False
            self._recovery_audio.clear()
            self._handoff_evidence.reset(self._call_id)
            # Clear state
            self._call_id = None
            self._session_id = None
            self._reset_input_audio()
            self._output_resample_state = None
            self._output_resampler_logged = False
            self._hangup_after_response = False
            self._hangup_fallback_armed = False
            self._hangup_fallback_emitted = False
            self._hangup_fallback_armed_at = None
            self._hangup_fallback_audio_started = False
            self._hangup_fallback_turn_complete_seen = False
            self._hangup_fallback_wait_logged = False
            self._force_farewell_text = ""
            self._force_farewell_sent = False
            self._post_hangup_output_detected = False
            self._terminal_audio_cutoff_after_tool = False
            self._last_audio_out_monotonic = None
            self._user_end_intent = None
            self._assistant_farewell_intent = None
            self._model_text_buffer = ""
            self._input_transcription_buffer = ""
            self._output_transcription_buffer = ""
            self._closing = False
            self._closed = True

            if self._session_start_time:
                duration = time.time() - self._session_start_time
                logger.info(
                    "Google Live session ended",
                    duration_seconds=round(duration, 2),
                )

            logger.info("Google Live session stopped")
