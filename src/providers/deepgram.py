import asyncio
import contextlib
import json
import websockets
from .connection_recovery import connect_with_recovery
import time
import array
import re
import audioop
from typing import Callable, Optional, List, Dict, Any
import websockets.exceptions
from websockets.asyncio.client import ClientConnection

from structlog import get_logger
from prometheus_client import Gauge, Info
from src.core.transcript_log import append_history
from src.core.route_persona import deepgram_defaults
from ..utils.provider_catalog import provider_models
from ..utils.voice_catalog import known_voice_map
from ..audio.resampler import (
    mulaw_to_pcm16le,
    pcm16le_to_mulaw,
    resample_audio,
)
from ..config import LLMConfig
from .realtime_stage import NativeAudioTurn
from .base import AIProviderInterface, ProviderCapabilities

# Tool calling support
from src.tools.registry import tool_registry
from src.tools.adapters.deepgram import DeepgramToolAdapter
from src.tools.execution_history import record_in_call_tool_result
from src.tools.telephony.hangup_policy import (
    DEFAULT_HANGUP_MARKERS,
    normalize_hangup_policy,
    text_contains_end_call_intent,
    text_is_short_polite_closing,
)

logger = get_logger(__name__)


DEEPGRAM_AGENT_LANGUAGES = frozenset({"en", "es", "de", "fr", "it", "nl", "ja"})
DEEPGRAM_LEGACY_PHONECALL_MODEL = "nova-2-phonecall"
FLUX_STT_LANGUAGES = {
    model["id"]: frozenset(model["languages"])
    for model in provider_models("deepgram", "flux_stt")
    if "languages" in model
}


def normalize_agent_language(language: Optional[str]) -> str:
    """Return the base language used by AAVA's supported Aura catalog.

    Existing configurations may contain BCP-47 variants such as ``en-US`` or
    ``es-419``. Aura model identifiers encode the base language, so retaining
    the configured top-level value while comparing/projecting its base keeps
    those installations compatible without advertising an exhaustive locale
    matrix in the product UI.
    """
    value = str(language or "en").strip().lower().replace("_", "-")
    return value.split("-", 1)[0] or "en"


def deepgram_aura_language(model: Optional[str]) -> Optional[str]:
    """Extract the language encoded by a known Deepgram Aura model ID."""
    if not isinstance(model, str) or not model.strip():
        return None
    canonical = known_voice_map("deepgram").get(model.strip().lower())
    if not canonical:
        return None
    suffix = canonical.rsplit("-", 1)[-1].lower()
    return suffix if suffix in DEEPGRAM_AGENT_LANGUAGES else None


def validate_agent_language_configuration(
    *,
    listen_model: str,
    agent_language: Optional[str],
    speak_model: str,
    tts_version: str = "v1",
) -> str:
    """Validate the supported full-agent language contract before connect.

    The modular Deepgram pipeline does not use this helper. Unknown/legacy
    listen models remain pass-through for upgrade compatibility, but the
    language and Aura voice must still form an end-to-end combination AAVA
    intentionally supports. Invalid combinations fail closed rather than
    silently changing the customer's voice.
    """
    language = normalize_agent_language(agent_language)
    languages = DEEPGRAM_AGENT_LANGUAGES
    if tts_version == "v2":
        languages = frozenset(v.rsplit("-", 1)[-1] for v in known_voice_map("deepgram").values() if v.startswith("flux-"))
    supported = ", ".join(sorted(languages))
    if language not in languages:
        raise ValueError(
            f"Unsupported Deepgram Voice Agent language '{agent_language}'. "
            f"AAVA supports: {supported}. Select a supported agent_language "
            "and a matching Aura voice in Admin UI > Providers > Deepgram."
        )

    normalized_model = str(listen_model or "").strip().lower()
    if normalized_model in {"flux-general-en", DEEPGRAM_LEGACY_PHONECALL_MODEL} and language != "en":
        raise ValueError(
            f"Deepgram listen model '{listen_model}' is English-only, but "
            f"agent_language is '{agent_language}'. Select English or use "
            "flux-general-multi/nova-3."
        )

    listen_languages = FLUX_STT_LANGUAGES.get(normalized_model)
    if listen_languages is not None and language not in listen_languages:
        raise ValueError(
            f"Deepgram listen model '{listen_model}' does not support "
            f"agent_language '{agent_language}'. Supported listen languages: "
            f"{', '.join(sorted(listen_languages))}."
        )

    if str(speak_model).startswith("flux-") != (tts_version == "v2"):
        raise ValueError("Deepgram tts_version must match the selected Aura (v1) or Flux (v2) voice")
    voice_language = (
        speak_model.rsplit("-", 1)[-1] if tts_version == "v2" and speak_model in known_voice_map("deepgram").values()
        else deepgram_aura_language(speak_model)
    )
    if voice_language is None:
        raise ValueError(
            f"Unknown or unsupported Deepgram Aura voice '{speak_model}'. "
            "Select a voice from Admin UI > Providers > Deepgram."
        )
    if voice_language != language:
        raise ValueError(
            f"Deepgram Aura voice '{speak_model}' speaks '{voice_language}', "
            f"but agent_language is '{agent_language}'. Select a matching "
            "Aura voice; AAVA will not silently replace it."
        )
    return language



def build_speak_provider_block(*, model: str, version: str = "v1", speed=None, expressivity=None,
                               encoding: str = "mulaw", sample_rate: int = 8000) -> Dict[str, Any]:
    """Project the voice family once for primary Settings and fallback retry."""
    if version not in {"v1", "v2"} or model.startswith("flux-") != (version == "v2"):
        raise ValueError("Deepgram tts_version must match the selected Aura (v1) or Flux (v2) voice")
    block: Dict[str, Any] = {"type": "deepgram", "model": model}
    if version == "v2":
        block["version"] = "v2"
        rates = {8000, 16000, 24000, 32000, 44100, 48000} if encoding == "linear16" else {8000, 16000}
        if encoding not in {"linear16", "mulaw"} or int(sample_rate) not in rates:
            raise ValueError("Flux TTS requires raw linear16 or mulaw at a supported sample rate; A-law output is not supported")
    if speed is not None:
        value = float(speed)
        if not (0.5 if version == "v2" else 0.7) <= value <= 1.5:
            raise ValueError("Deepgram TTS speed is outside the selected model range")
        if version == "v2" and abs(value * 20 - round(value * 20)) > 1e-7:
            raise ValueError("Flux TTS speed must use 0.05 increments")
        block["speed"] = value
    if expressivity is not None:
        if version != "v2" or isinstance(expressivity, bool) or not isinstance(expressivity, int) or expressivity not in range(-2, 3):
            raise ValueError("Deepgram expressivity requires Flux TTS and an integer from -2 to 2")
        block["expressivity"] = expressivity
    return block


def build_think_provider_block(model: str, *, has_tools: bool = False) -> Dict[str, Any]:
    """Choose sampling and reasoning settings for the actual function set.

    Deepgram's managed OpenAI path uses Chat Completions. GPT-5 and newer
    reasoning families can reject custom temperature, including 0.7; omitting
    it leaves Deepgram/OpenAI to apply the model's supported default.
    """
    block: Dict[str, Any] = {"type": "open_ai", "model": model}
    # Managed Chat Completions accepts Settings but fails on the first tool
    # turn with the default reasoning effort for these two models.
    if has_tools and model in {"gpt-6-luna", "gpt-6.1-terra"}:
        block["reasoning_mode"] = "none"
    if not str(model).strip().lower().startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
        block["temperature"] = 0.7
    return block


def _log_provider_task_exception(task: asyncio.Task) -> None:
    """Done-callback: log exceptions from fire-and-forget provider tasks."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        logger.error("Provider background task failed", task_name=task.get_name(), error=str(exc), exc_info=exc)


def resolve_speak_model(session_voice: Optional[str], configured: Optional[str]) -> str:
    """Resolve the `agent.speak.provider.model` (aura voice) for a session.

    Per-agent voice override wins over the configured `tts_model`; the shipped
    default is the final fallback. Values are validated against the known Aura
    catalog because Deepgram rejects unknown speak models at Settings time.
    Invalid explicit values fail closed with an actionable message; silently
    changing a customer's configured voice is not acceptable. Module-level
    pure function so the behavior is
    unit-testable without a full provider (same pattern as
    ``build_listen_provider_block``). Both the primary Settings payload and the
    UNPARSABLE-retry minimal payload consume this via the single `speak_model`
    local in ``_configure_agent``.
    """
    if isinstance(session_voice, str) and session_voice.strip():
        canonical = known_voice_map("deepgram").get(session_voice.strip().lower())
        if canonical:
            return canonical
        raise ValueError(
            f"Unknown Deepgram per-agent Aura voice '{session_voice.strip()}'. "
            "Select a supported Deepgram voice on the Agents page."
        )
    if isinstance(configured, str) and configured.strip():
        canonical = known_voice_map("deepgram").get(configured.strip().lower())
        if canonical:
            return canonical
        raise ValueError(
            f"Unknown Deepgram configured Aura voice '{configured.strip()}'. "
            "Select a supported voice in Admin UI > Providers > Deepgram."
        )
    return "aura-asteria-en"


def build_listen_provider_block(
    *,
    model: str,
    eot_threshold: Optional[float] = 0.7,
    eager_eot_threshold: Optional[float] = None,
    keyterms: Optional[List[str]] = None,
    agent_language: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the `agent.listen.provider` block for the Deepgram Voice Agent
    Settings JSON.

    Pre-v6.5.0 the listen model was hardcoded to ``nova-3`` regardless of
    config. v6.5.0 makes the model honor config and additionally builds a
    Flux-aware payload when the configured model starts with ``flux``,
    matching Deepgram's published Voice Agent configuration:
    https://developers.deepgram.com/docs/configure-voice-agent

    Behavior:
      - ``nova-3`` (and the legacy ``nova-2-phonecall`` option): project the
        normalized conversation language to ``listen.provider.language``.
      - Unknown/legacy models: pass the model through without unverified
        provider-specific language fields.
      - Flux models (``flux-general-en``, ``flux-general-multi``): additionally
        emit ``version: "v2"`` (required) plus the Flux-specific tuning fields
        ``eot_threshold`` (default 0.7, valid range 0.5-0.9), optional
        ``eager_eot_threshold`` (default None, valid range 0.3-0.9), and
        optional ``keyterms`` (list of strings to bias recognition).
        ``flux-general-multi`` also receives one ``language_hints`` entry;
        ``flux-general-en`` must never receive that field.

    Centralized as a module-level pure function so the Settings-builder
    behavior can be unit-tested without spinning up a full
    ``DeepgramProvider`` (which requires WebSocket, asyncio loop, etc.).

    Args:
        model: The configured listen model. Required.
        eot_threshold: Flux end-of-turn confidence threshold. Ignored for Nova.
        eager_eot_threshold: Flux eager end-of-turn confidence threshold.
            Ignored for Nova; ``None`` disables the eager VAD on Flux.
        keyterms: Optional list of strings to bias Flux recognition. Ignored
            for Nova; empty/None values are dropped.
        agent_language: Optional validated Voice Agent language. Omitted only
            for compatibility callers/tests that request the pre-7.5.4 shape.

    Returns:
        dict suitable for use as the ``agent.listen.provider`` block.
    """
    block: Dict[str, Any] = {"type": "deepgram", "model": model}
    normalized_model = model.lower() if isinstance(model, str) else ""
    language = normalize_agent_language(agent_language) if agent_language is not None else None

    # Nova owns language on its listen-provider block. nova-2-phonecall is a
    # preserved telephony compatibility option pending live provider
    # validation; other custom/legacy model values retain the old pass-through
    # payload rather than receiving fields AAVA cannot verify for that model.
    if language is not None and normalized_model in {"nova-3", DEEPGRAM_LEGACY_PHONECALL_MODEL}:
        block["language"] = language

    if not normalized_model.startswith("flux"):
        return block

    # Flux-specific augmentations.
    block["version"] = "v2"
    if eot_threshold is not None:
        block["eot_threshold"] = float(eot_threshold)
    if eager_eot_threshold is not None:
        block["eager_eot_threshold"] = float(eager_eot_threshold)
    if isinstance(keyterms, list) and keyterms:
        cleaned = [str(k) for k in keyterms if str(k).strip()]
        if cleaned:
            block["keyterms"] = cleaned
    if normalized_model == "flux-general-multi" and language is not None:
        # Deepgram accepts language_hints only on flux-general-multi. AAVA's
        # Voice Agent surface selects one end-to-end conversation language.
        block["language_hints"] = [language]
    return block


_DEEPGRAM_INPUT_RATE = Gauge(
    "ai_agent_deepgram_input_sample_rate_hz",
    "Configured Deepgram input sample rate per call",
)
_DEEPGRAM_OUTPUT_RATE = Gauge(
    "ai_agent_deepgram_output_sample_rate_hz",
    "Configured Deepgram output sample rate per call",
)
_DEEPGRAM_SESSION_AUDIO_INFO = Info(
    "ai_agent_deepgram_session_audio",
    "Deepgram session audio encodings/sample rates",
)
_DEEPGRAM_SETTINGS_ACK_LATENCY_MS = Gauge(
    "ai_agent_deepgram_settings_ack_latency_ms",
    "Latency from Settings send to SettingsApplied ACK (ms)",
)

class DeepgramProvider(AIProviderInterface):
    transcript_capability = "finals"
    # Deepgram owns the initial agent greeting and supplies a safe default even
    # when AVA's provider greeting setting is blank.
    provider_owned_initial_greeting = True
    _FALLBACK_END_MARKERS = tuple(
        marker
        for marker in DEFAULT_HANGUP_MARKERS["end_call"]
        if marker not in {"thanks", "thank you", "no thanks", "no thank you"}
    )

    @classmethod
    def next_farewell_fallback_state(
        cls,
        state: Optional[Dict[str, Any]],
        *,
        role: str,
        text: str,
        end_markers: Optional[List[str]] = None,
        assistant_farewell_markers: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Advance missed-hangup state using ordered Deepgram lifecycle text."""
        current = dict(state or {})
        role = str(role or "").strip().lower()
        text = str(text or "").strip()
        if role not in ("user", "assistant") or not text:
            return current

        if role == "user":
            fallback_end_markers = [
                marker
                for marker in (end_markers or cls._FALLBACK_END_MARKERS)
                if marker not in {"thanks", "thank you", "no thanks", "no thank you"}
            ]
            has_end_intent = (
                text_contains_end_call_intent(text, fallback_end_markers)
                or text_is_short_polite_closing(text)
            )
            if not has_end_intent:
                return {}
            return {
                "pending": True,
                "farewell_seen": False,
                "user_text": text,
            }

        if current.get("pending") and text_contains_end_call_intent(
            text,
            assistant_farewell_markers
            or DEFAULT_HANGUP_MARKERS["assistant_farewell"],
        ):
            current["farewell_seen"] = True
            current["assistant_text"] = text
        return current

    def _track_farewell_fallback(self, *, role: str, text: str) -> None:
        markers = self._hangup_policy.get("markers") or {}
        normalized_role = str(role or "").strip().lower()
        if normalized_role == "user":
            self._farewell_fallback_audio_seen = False
        self._farewell_fallback_state = self.next_farewell_fallback_state(
            self._farewell_fallback_state,
            role=role,
            text=text,
            end_markers=markers.get("end_call"),
            assistant_farewell_markers=markers.get("assistant_farewell"),
        )
        if (
            normalized_role == "assistant"
            and self._farewell_fallback_state.get("pending")
            and self._farewell_fallback_state.get("farewell_seen")
        ):
            # Once the assistant has committed to the terminal farewell, do
            # not let line echo or residual end-intent audio cancel it.  The
            # fallback emits HangupReady at AgentAudioDone, so this state has a
            # bounded lifetime and does not alter normal conversational turns.
            self._terminal_turn_suppressed = True

    def _consume_farewell_fallback(self) -> bool:
        state = self._farewell_fallback_state
        should_hangup = bool(
            state.get("pending")
            and state.get("farewell_seen")
            and not self._hangup_pending
        )
        if should_hangup:
            self._farewell_fallback_state = {}
            self._farewell_fallback_audio_seen = False
        return should_hangup

    @property
    def terminal_output_protected(self) -> bool:
        return bool(self._terminal_turn_suppressed or self._hangup_pending)

    def release_terminal_output_protection(self) -> None:
        """Resume the conversation when terminal control was not confirmed."""
        self._cancel_hangup_audio_fallback()
        self._cancel_farewell_text_fallback()
        self._hangup_pending = False
        self._terminal_turn_suppressed = False
        self._hangup_audio_started = False
        self._farewell_message = None
        self._farewell_fallback_state = {}
        self._farewell_fallback_audio_seen = False

    async def _emit_farewell_fallback_if_needed(self, *, had_audio: bool = True) -> bool:
        if not self.on_event or not self._consume_farewell_fallback():
            return False
        self._terminal_turn_suppressed = True
        logger.warning(
            "Deepgram omitted hangup_call after farewell; emitting HangupReady fallback",
            call_id=self.call_id,
        )
        await self.on_event({
            'type': 'HangupReady',
            'call_id': self.call_id,
            'reason': 'farewell_without_tool',
            'had_audio': had_audio,
        })
        return True

    def _cancel_farewell_text_fallback(self) -> None:
        task = getattr(self, "_farewell_text_fallback_task", None)
        self._farewell_text_fallback_task = None
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _schedule_farewell_text_fallback(self, timeout_sec: float = 2.0) -> None:
        """End a missed-tool farewell if Deepgram never emits any audio."""
        self._cancel_farewell_text_fallback()

        async def _fallback() -> None:
            try:
                await asyncio.sleep(max(0.0, float(timeout_sec)))
                if self._in_audio_burst:
                    return
                await self._emit_farewell_fallback_if_needed(
                    had_audio=bool(
                        getattr(self, "_farewell_fallback_audio_seen", False)
                    )
                )
            except asyncio.CancelledError:
                return
            finally:
                if self._farewell_text_fallback_task is asyncio.current_task():
                    self._farewell_text_fallback_task = None

        self._farewell_text_fallback_task = asyncio.create_task(
            _fallback(),
            name=f"deepgram-farewell-text-fallback-{self.call_id}",
        )

    @staticmethod
    def _canonicalize_encoding(value: Optional[str]) -> str:
        t = (value or '').strip().lower()
        if t in ('mulaw', 'mu-law', 'g711_ulaw', 'g711ulaw', 'g711-ula', 'g711ulaw', 'ulaw'):
            return 'mulaw'
        if t in ('slin16', 'linear16', 'pcm16'):
            return 'linear16'
        return t or 'mulaw'

    def _get_config_value(self, key: str, default: Optional[Any] = None) -> Optional[Any]:
        try:
            if isinstance(self.config, dict):
                return self.config.get(key, default)
            return getattr(self.config, key, default)
        except Exception:
            return default

    def _extract_request_session_ids(self, payload: Any) -> tuple[Optional[str], Optional[str]]:
        rid: Optional[str] = None
        sid: Optional[str] = None
        try:
            if isinstance(payload, dict):
                v = payload.get("request_id")
                if isinstance(v, str) and not rid:
                    rid = v
                v = payload.get("session_id") or payload.get("sessionId")
                if isinstance(v, str) and not sid:
                    sid = v
                hdrs = payload.get("headers") or {}
                if isinstance(hdrs, dict) and not rid:
                    hv = hdrs.get("x-request-id") or hdrs.get("X-Request-Id")
                    if isinstance(hv, str):
                        rid = hv
                sess = payload.get("session") or {}
                if isinstance(sess, dict) and not sid:
                    sv = sess.get("id") or sess.get("session_id")
                    if isinstance(sv, str):
                        sid = sv
            def walk(obj: Any):
                nonlocal rid, sid
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        kl = str(k).lower()
                        if rid is None and "request" in kl and isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", v or ""):
                            rid = v
                        if sid is None and (kl == "session_id" or kl == "sessionid") and isinstance(v, str):
                            sid = v
                        if isinstance(v, (dict, list)):
                            walk(v)
                elif isinstance(obj, list):
                    for it in obj:
                        walk(it)
            if rid is None or sid is None:
                walk(payload)
        except Exception:
            pass
        return rid, sid

    def _update_output_format(self, encoding: Optional[str], sample_rate: Optional[Any], source: str = "runtime") -> None:
        try:
            if encoding:
                canon = self._canonicalize_encoding(encoding)
                if canon and canon != self._dg_output_encoding:
                    logger.info(
                        "Deepgram output format override",
                        call_id=self.call_id,
                        previous_encoding=self._dg_output_encoding,
                        new_encoding=canon,
                        source=source,
                    )
                    self._dg_output_encoding = canon
            if sample_rate:
                try:
                    rate_val = int(sample_rate)
                    if rate_val > 0 and rate_val != self._dg_output_rate:
                        logger.info(
                            "Deepgram output sample rate override",
                            call_id=self.call_id,
                            previous_rate=self._dg_output_rate,
                            new_rate=rate_val,
                            source=source,
                        )
                        self._dg_output_rate = rate_val
                except Exception:
                    logger.debug("Deepgram output sample rate parse failed", value=sample_rate, exc_info=True)
        except Exception:
            logger.debug("Deepgram output format update failed", encoding=encoding, sample_rate=sample_rate, source=source, exc_info=True)

    def __init__(
        self,
        config: Dict[str, Any],
        llm_config: LLMConfig,
        on_event: Callable[[Dict[str, Any]], None],
        *,
        hangup_policy: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(on_event)
        self.set_provider_identity(provider_key="deepgram", provider_kind="deepgram")
        self.config = config
        self.llm_config = llm_config
        self._hangup_policy = normalize_hangup_policy(hangup_policy)
        self.websocket: Optional[ClientConnection] = None
        self._keep_alive_task: Optional[asyncio.Task] = None
        self._receive_task: Optional[asyncio.Task] = None
        self._tool_call_tasks: set[asyncio.Task] = set()
        self._settings_failure_stop_task: Optional[asyncio.Task] = None
        self._is_audio_flowing = False
        self.request_id: Optional[str] = None
        self.session_id: Optional[str] = None
        self.call_id: Optional[str] = None
        
        # Tool calling support
        self.tool_adapter = DeepgramToolAdapter(tool_registry)
        logger.info("🛠️ Deepgram provider initialized with tool support")
        self._allowed_tools: Optional[List[str]] = None
        self._stage_audio = NativeAudioTurn(hosted_greeting=True)
        self._in_audio_burst: bool = False
        self._first_output_chunk_logged: bool = False
        self._closing: bool = False
        self._closed: bool = False
        # Maintain resample state for smoother conversion
        self._input_resample_state = None
        
        # Turn latency tracking (Milestone 21 - Call History)
        self._turn_start_time: Optional[float] = None
        self._turn_first_audio_received: bool = False
        self._session_store = None  # Will be set via set_session_store()
        # Settings/stream readiness
        self._settings_sent: bool = False
        # Only set to True on explicit SettingsApplied lifecycle event
        self._settings_acked: bool = False
        self._ready_to_stream: bool = False
        self._settings_ts: float = 0.0
        self._prestream_queue: list[bytes] = []  # small buffer for early frames
        self._pcm16_accum = bytearray()
        # Settings ACK gating
        self._ack_event: Optional[asyncio.Event] = None
        # Greeting injection guard
        self._greeting_injected: bool = False
        self._greeting_injections: int = 0
        # Upstream RMS tracking
        self._rms_ma: float = 0.0
        self._low_rms_streak: int = 0
        self._rms_log_started: bool = False
        # Per-call low RMS warning suppression (AAVA-15)
        self._low_rms_warnings_logged: Dict[str, int] = {}
        # User transcript counters
        self._user_txn_count: int = 0
        self._user_last_ts: float = 0.0
        # Hangup tracking (for farewell + HangupReady event)
        self._hangup_pending: bool = False
        self._terminal_turn_suppressed: bool = False
        self._hangup_audio_started: bool = False
        self._hangup_fallback_task: Optional[asyncio.Task] = None
        self._farewell_text_fallback_task: Optional[asyncio.Task] = None
        self._farewell_message: Optional[str] = None
        # Provider-local because shared media/VAD state is mutated throughout
        # a turn and is not a reliable lifecycle handoff boundary.
        self._farewell_fallback_state: Dict[str, Any] = {}
        self._farewell_fallback_audio_seen: bool = False
        # Cache declared Deepgram input settings
        try:
            self._dg_input_rate = int(self._get_config_value('input_sample_rate_hz', 8000) or 8000)
        except Exception:
            self._dg_input_rate = 8000
        # Cache provider output settings for downstream conversion/metadata
        self._original_output_encoding = self._get_config_value('output_encoding', None) or 'mulaw'
        self._original_output_rate = self._get_config_value('output_sample_rate_hz', 8000) or 8000
        self._dg_output_encoding = self._canonicalize_encoding(self._original_output_encoding)
        try:
            self._dg_output_rate = int(self._original_output_rate)
        except Exception:
            self._dg_output_rate = 8000
        # Allow optional runtime detection when explicitly enabled
        self.allow_output_autodetect = bool(self._get_config_value('allow_output_autodetect', False))
        self._dg_output_inferred = not self.allow_output_autodetect
        # Settings retry state
        self._settings_retry_attempted: bool = False
        self._last_settings_payload: Optional[dict] = None
        self._last_settings_minimal: Optional[dict] = None

    def set_session_store(self, session_store):
        """Set the session store for turn latency tracking (Milestone 21)."""
        self._session_store = session_store

    async def _handle_user_started_speaking(self) -> None:
        """Bridge Deepgram's native VAD signal into platform playback flush.

        Deepgram owns response cancellation and turn-taking.  The engine still
        owns AudioSocket/ARI playback buffers, so it needs an explicit
        ``ProviderBargeIn`` event to discard audio already queued locally.
        """
        logger.info(
            "🎤 Deepgram UserStartedSpeaking",
            call_id=self.call_id,
            request_id=getattr(self, "request_id", None),
        )
        if not self.on_event:
            return
        if self.terminal_output_protected:
            logger.info(
                "Deepgram provider barge-in suppressed during terminal farewell",
                call_id=self.call_id,
            )
            return
        try:
            await self.on_event(
                {
                    "type": "ProviderBargeIn",
                    "call_id": self.call_id,
                    "provider": self.provider_event_name(),
                    "event": "UserStartedSpeaking",
                }
            )
        except Exception:
            logger.debug(
                "Failed to emit Deepgram ProviderBargeIn",
                call_id=self.call_id,
                exc_info=True,
            )

    @property
    def supported_codecs(self) -> List[str]:
        return ["ulaw"]

    def is_ready(self) -> bool:
        """Check if provider is properly configured with required API key."""
        api_key = self._get_config_value('api_key', '')
        return bool(api_key and str(api_key).strip())

    # P1: Static capability hints for orchestrator
    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            # Audio format capabilities
            input_encodings=["mulaw", "linear16"],
            input_sample_rates_hz=[8000, 16000],
            output_encodings=["linear16", "mulaw"],
            output_sample_rates_hz=[16000, 24000, 8000],
            preferred_chunk_ms=20,
            can_negotiate=True,  # Uses SettingsApplied ACK for runtime negotiation
            # Provider type and audio processing capabilities
            is_full_agent=True,  # Full voice agent (STT + LLM + TTS integrated)
            has_native_vad=True,  # Deepgram Voice Agent has built-in VAD
            has_native_barge_in=True,  # Handles interruptions internally
            requires_continuous_audio=True,  # Needs continuous audio for VAD
            wideband_input_encoding="linear16",
            wideband_input_sample_rate_hz=16000,
            wideband_output_encoding="linear16",
            wideband_output_sample_rate_hz=16000,
        )
    
    def parse_ack(self, event_data: Dict[str, Any]) -> Optional[ProviderCapabilities]:
        """
        Parse SettingsApplied event from Deepgram to extract actual negotiated formats.
        
        Returns capabilities based on provider ACK, or None if not a SettingsApplied event.
        """
        event_type = event_data.get('type')
        if event_type != 'SettingsApplied':
            return None
        
        try:
            settings = event_data.get('settings', {})
            audio = settings.get('audio', {})
            input_audio = audio.get('input', {})
            output_audio = audio.get('output', {})
            
            input_enc = self._canonicalize_encoding(input_audio.get('encoding', 'mulaw'))
            output_enc = self._canonicalize_encoding(output_audio.get('encoding', 'mulaw'))
            input_rate = int(input_audio.get('sample_rate', 8000))
            output_rate = int(output_audio.get('sample_rate', 8000))
            
            logger.info(
                "Parsed Deepgram SettingsApplied ACK",
                call_id=self.call_id,
                input_encoding=input_enc,
                input_sample_rate=input_rate,
                output_encoding=output_enc,
                output_sample_rate=output_rate,
            )
            
            return ProviderCapabilities(
                input_encodings=[input_enc],
                input_sample_rates_hz=[input_rate],
                output_encodings=[output_enc],
                output_sample_rates_hz=[output_rate],
                preferred_chunk_ms=20,
                can_negotiate=True,  # ACK confirmed successful negotiation
            )
        except Exception as exc:
            logger.warning(
                "Failed to parse Deepgram SettingsApplied event",
                call_id=self.call_id,
                error=str(exc),
            )
            return None

    # ------------------------------------------------------------------ #
    # Metrics helpers
    # ------------------------------------------------------------------ #
    def _record_session_audio(
        self,
        *,
        input_encoding: str,
        input_sample_rate_hz: int,
        output_encoding: str,
        output_sample_rate_hz: int,
    ) -> None:
        call_id = self.call_id
        if not call_id:
            return
        try:
            _DEEPGRAM_INPUT_RATE.set(int(input_sample_rate_hz))
        except Exception:
            pass
        try:
            _DEEPGRAM_OUTPUT_RATE.set(int(output_sample_rate_hz))
        except Exception:
            pass
        info_payload = {
            "input_encoding": str(input_encoding or ""),
            "input_sample_rate_hz": str(input_sample_rate_hz),
            "output_encoding": str(output_encoding or ""),
            "output_sample_rate_hz": str(output_sample_rate_hz),
        }
        try:
            _DEEPGRAM_SESSION_AUDIO_INFO.info(info_payload)
        except Exception:
            pass

    def _clear_metrics(self, call_id: Optional[str]) -> None:
        return

    def _apply_dc_block(self, pcm_bytes: bytes, r: float = 0.995) -> bytes:
        """Apply first-order DC-block filter to PCM16 little-endian audio."""
        if not pcm_bytes:
            return pcm_bytes
        try:
            buf = array.array('h')
            buf.frombytes(pcm_bytes)
            prev_x = 0.0
            prev_y = 0.0
            for i, s in enumerate(buf):
                x = float(int(s))
                y = x - prev_x + r * prev_y
                prev_x, prev_y = x, y
                if y > 32767.0:
                    y = 32767.0
                elif y < -32768.0:
                    y = -32768.0
                buf[i] = int(y)
            return buf.tobytes()
        except Exception:
            return pcm_bytes

    async def start_session(self, call_id: str, context: Optional[Dict[str, Any]] = None):
        # Use configurable voice agent endpoint when available; fall back to default.
        self._handoff_evidence.reset(call_id)
        base_url = getattr(self.config, "voice_agent_base_url", None) or "wss://agent.deepgram.com/v1/agent/converse"
        ws_url = base_url
        headers = {'Authorization': f'Token {self.config.api_key}'}

        # Fail closed before opening a remote session. The engine's provider-
        # start failure lifecycle will announce and hang up; no WebSocket or
        # receiver task should exist for an invalid language/voice pairing.
        self._stage_audio = NativeAudioTurn(hosted_greeting=True)
        self.call_id = call_id
        raw_voice = (context or {}).get("voice")
        self._session_voice = raw_voice.strip() if isinstance(raw_voice, str) and raw_voice.strip() else None
        preflight_listen_model = (
            self._get_config_value('model', None)
            or getattr(self.llm_config, 'listen_model', None)
            or "nova-3"
        )
        preflight_speak_model = resolve_speak_model(
            self._session_voice,
            self._get_config_value('tts_model', None) or getattr(self.llm_config, 'tts_model', None),
        )
        preflight_language = str(
            self._get_config_value("agent_language", "en") or ""
        ).strip() or "en"
        validate_agent_language_configuration(
            listen_model=preflight_listen_model,
            agent_language=preflight_language,
            speak_model=preflight_speak_model,
            tts_version=self._get_config_value("tts_version", "v1"),
        )
        build_speak_provider_block(
            model=preflight_speak_model, version=self._get_config_value("tts_version", "v1"),
            speed=self._get_config_value("tts_speed", None), expressivity=self._get_config_value("tts_expressivity", None),
            encoding=self._canonicalize_encoding(self._get_config_value("output_encoding", "mulaw")),
            sample_rate=self._get_config_value("output_sample_rate_hz", 8000),
        )

        try:
            logger.info("Connecting to Deepgram Voice Agent...", url=ws_url)
            self.websocket = await connect_with_recovery(
                lambda timeout: websockets.connect(ws_url, additional_headers=list(headers.items()), open_timeout=timeout),
                self.config, provider=self.provider_event_name(), call_id=call_id,
            )
            logger.info("✅ Successfully connected to Deepgram Voice Agent.")

            # Persist call context for downstream events
            self._farewell_fallback_state = {}
            self._terminal_turn_suppressed = False
            # Per-call tool allowlist (contexts are the source of truth).
            # Missing/None is treated as [] for safety.
            if context and "tools" in context:
                self._allowed_tools = list(context.get("tools") or [])
            else:
                self._allowed_tools = []
            # Capture Deepgram request id if provided
            try:
                rid = None
                if hasattr(self.websocket, "response_headers") and self.websocket.response_headers:
                    rid = self.websocket.response_headers.get("x-request-id")
                if rid:
                    self.request_id = rid
                    logger.info("Deepgram request id", call_id=call_id, request_id=rid)
            except Exception:
                logger.debug("Failed to read Deepgram response headers", exc_info=True)

            # Prepare ACK gate and start receiver early to catch server responses
            self._ack_event = asyncio.Event()
            self._receive_task = asyncio.create_task(self._receive_loop())

            await self._configure_agent()
            self._keep_alive_task = asyncio.create_task(self._keep_alive())

        except Exception as e:
            logger.error("Failed to connect to Deepgram Voice Agent", exc_info=True)
            if self._keep_alive_task:
                self._keep_alive_task.cancel()
            raise

    async def _configure_agent(self):
        """Builds and sends the V1 Settings message to the Deepgram Voice Agent."""
        # Derive codec settings from config with safe defaults
        input_encoding = self._get_config_value('input_encoding', None) or 'ulaw'
        input_sample_rate = int(self._get_config_value('input_sample_rate_hz', 8000) or 8000)
        # Per-call transport overrides are applied after this provider instance
        # is constructed. Read the live config here instead of the constructor
        # snapshot so an Agent selecting wideband_pcm_16k actually requests
        # linear16/16 kHz from Deepgram. Keep the resolved values as the session
        # baseline for ACK/autodetect handling below.
        output_encoding = (
            self._get_config_value('output_encoding', self._original_output_encoding)
            or self._original_output_encoding
            or 'mulaw'
        )
        output_sample_rate = int(
            self._get_config_value('output_sample_rate_hz', self._original_output_rate)
            or self._original_output_rate
            or 8000
        )
        self._original_output_encoding = output_encoding
        self._original_output_rate = output_sample_rate
        self._dg_output_encoding = self._canonicalize_encoding(output_encoding)
        self._dg_output_rate = output_sample_rate
        self._dg_output_inferred = not self.allow_output_autodetect
        # Canonicalize Deepgram V1 audio.format values
        input_format = self._canonicalize_encoding(input_encoding)
        output_format = self._canonicalize_encoding(output_encoding)

        persona = deepgram_defaults(
            self._get_config_value("greeting"), self._get_config_value("instructions"),
            self._get_config_value("prompt"), self.llm_config, self.provider_event_name(),
        )
        greeting_val = persona.greeting

        # Final fallback aligned with DeepgramProviderConfig + shipped YAML defaults.
        # In normal config flow this fallback never fires (config provides "nova-3"),
        # but kept consistent so the unhappy-path doesn't downgrade behind users' backs.
        listen_model = self._get_config_value('model', None) or getattr(self.llm_config, 'listen_model', None) or "nova-3"
        speak_model = resolve_speak_model(
            getattr(self, "_session_voice", None),
            self._get_config_value('tts_model', None) or getattr(self.llm_config, 'tts_model', None),
        )
        if getattr(self, "_session_voice", None):
            logger.info(
                "Using per-call Deepgram speak-model override",
                call_id=self.call_id,
                speak_model=speak_model,
            )

        # Use configured output encoding/sample rate directly (no catalog fetch needed)
        self._dg_output_encoding = self._canonicalize_encoding(output_encoding)
        self._dg_output_rate = int(output_sample_rate)
        logger.info(
            "Deepgram audio profile configured",
            call_id=self.call_id,
            speak_model=speak_model,
            output_encoding=self._dg_output_encoding,
            output_sample_rate=self._dg_output_rate,
        )
        # Resolve once for primary Settings and minimal retry. Preserve an
        # explicit historical global model when no provider model was selected.
        configured_think_model = self._get_config_value("think_model", None)
        historical_think_model = getattr(self.llm_config, "model", None)
        explicit_fields = set(self.config) if isinstance(self.config, dict) else getattr(self.config, "model_fields_set", set())
        think_model = (
            configured_think_model if "think_model" in explicit_fields
            else historical_think_model or configured_think_model
        )
        if not think_model:
            from ..utils.provider_catalog import provider_default
            think_model = provider_default("deepgram", "think_model")
        think_prompt = persona.prompt

        # Log prompt source for debugging
        prompt_source = "hardcoded_default"
        if self._get_config_value('instructions', None):
            prompt_source = "context_injection"
        elif self._get_config_value('prompt', None):
            prompt_source = "provider_config"
        elif getattr(self.llm_config, 'prompt', None):
            prompt_source = "global_llm_config"
        
        logger.info(
            "Deepgram Think prompt resolved",
            call_id=self.call_id,
            prompt_source=prompt_source,
            prompt_length=len(think_prompt),
        )
        logger.debug(
            "Prompt preview", call_id=self.call_id,
            prompt_preview=think_prompt[:80] + "..." if len(think_prompt) > 80 else think_prompt,
        )

        # Get configured agent language (default: "en")
        agent_language = str(self._get_config_value("agent_language", "en") or "").strip() or "en"
        resolved_agent_language = validate_agent_language_configuration(
            listen_model=listen_model,
            agent_language=agent_language,
            speak_model=speak_model,
            tts_version=self._get_config_value("tts_version", "v1"),
        )
        speak_provider = build_speak_provider_block(
            model=speak_model, version=self._get_config_value("tts_version", "v1"),
            speed=self._get_config_value("tts_speed", None), expressivity=self._get_config_value("tts_expressivity", None),
            encoding=output_format, sample_rate=int(output_sample_rate),
        )
        logger.info(
            "Deepgram Voice Agent language configuration validated",
            call_id=self.call_id,
            listen_model=listen_model,
            agent_language=agent_language,
            resolved_agent_language=resolved_agent_language,
            speak_model=speak_model,
        )
        
        # Listen provider block. See `build_listen_provider_block` for the
        # full rationale (Nova vs Flux divergence, version=v2 requirement,
        # Flux-specific tuning fields).
        listen_provider = build_listen_provider_block(
            model=listen_model,
            eot_threshold=self._get_config_value("eot_threshold", 0.7),
            eager_eot_threshold=self._get_config_value("eager_eot_threshold", None),
            keyterms=self._get_config_value("keyterms", None),
            agent_language=resolved_agent_language,
        )
        is_flux_v2 = listen_provider.get("version") == "v2"
        if is_flux_v2:
            logger.info(
                "Deepgram Flux listen-provider configured",
                call_id=self.call_id,
                model=listen_model,
                version="v2",
                eot_threshold=listen_provider.get("eot_threshold"),
                eager_eot_threshold=listen_provider.get("eager_eot_threshold"),
                keyterms_count=len(listen_provider.get("keyterms") or []),
            )

        # Build settings with configured audio formats
        agent_settings = {
            "listen": {"provider": listen_provider},
            "think": {
                "prompt": think_prompt
            },
            "speak": {
                "provider": dict(speak_provider)
            },
            "greeting": greeting_val
        }
        # Deepgram V2 (Flux) rejects the deprecated top-level agent.language
        # field. V1/Nova keeps it for backward compatibility. Flux English
        # encodes language in the model name; Flux Multilingual additionally
        # uses listen.provider.language_hints.
        if not is_flux_v2:
            agent_settings["language"] = agent_language

        settings = {
            "type": "Settings",
            "audio": {
                "input": { "encoding": input_format, "sample_rate": int(input_sample_rate) },
                "output": { "encoding": output_format, "sample_rate": int(output_sample_rate), "container": "none" }
            },
            "agent": agent_settings,
        }
        
        # Add tools from context allowlist only.
        # Per Deepgram docs: functions go in agent.think.functions.
        tools_schemas: List[Dict[str, Any]] = []
        try:
            tools_schemas = self.tool_adapter.get_tools_config(list(self._allowed_tools or []))
            if tools_schemas:
                if any(tool.get("name") == "hangup_call" for tool in tools_schemas):
                    from src.tools.runtime_guidance import VOICE_HANGUP_GUIDANCE
                    think_prompt = f"{think_prompt}\n\n{VOICE_HANGUP_GUIDANCE}"
                    settings["agent"]["think"]["prompt"] = think_prompt
                settings["agent"]["think"]["functions"] = tools_schemas
                logger.info(
                    "✅ Deepgram functions configured",
                    call_id=self.call_id,
                    function_count=len(tools_schemas),
                    functions=[t["name"] for t in tools_schemas],
                )
        except Exception as e:
            logger.warning(f"Failed to configure tools: {e}", call_id=self.call_id, exc_info=True)
        # Resolve once after allowlist filtering, then reuse for minimal retry.
        think_provider = build_think_provider_block(think_model, has_tools=bool(tools_schemas))
        settings["agent"]["think"]["provider"] = dict(think_provider)

        # Build and store a minimal Settings payload for fallback retry on UNPARSABLE error.
        # The retry's listen-provider block must match the primary one's shape (same
        # call to `build_listen_provider_block`) so Flux models get `version: "v2"` plus
        # threshold fields on retry too — otherwise the retry would silently drop those
        # required fields and Deepgram would reject every retry. Per CodeRabbit review of
        # PR #384 comment 3214117420.
        try:
            # Consume the already validated primary block so retry cannot
            # drift on model-specific language projection.
            minimal_listen_provider = dict(listen_provider)
            minimal_agent_settings = {
                "greeting": greeting_val,
                "listen": { "provider": minimal_listen_provider },
                "think": { "provider": dict(think_provider), "prompt": think_prompt },
                "speak": { "provider": dict(speak_provider) }
            }
            if not is_flux_v2:
                minimal_agent_settings["language"] = agent_language
            self._last_settings_minimal = {
                "type": "Settings",
                "audio": {
                    "input": { "encoding": input_format, "sample_rate": int(input_sample_rate) },
                    "output": {
                        "encoding": self._dg_output_encoding,
                        "sample_rate": self._dg_output_rate,
                        "container": "none",
                    },
                },
                "agent": minimal_agent_settings,
            }
            if tools_schemas:
                self._last_settings_minimal["agent"]["think"]["functions"] = tools_schemas
        except Exception:
            self._last_settings_minimal = None
        self._last_settings_payload = settings
        # Log the exact Settings payload being sent to Deepgram
        logger.info(
            "Sending Settings to Deepgram Voice Agent",
            call_id=self.call_id,
            settings_payload=settings,
        )
        await self.websocket.send(json.dumps(settings))
        # Mark settings sent; readiness only upon server response (ACK) or timeout
        self._settings_sent = True
        try:
            import time as _t
            self._settings_ts = _t.monotonic()
        except Exception:
            self._settings_ts = 0.0
        # Start a fallback timer to avoid indefinite buffering if ACK never arrives
        # Disable pre-ACK fallback readiness to avoid sending binary before SettingsApplied
        # (prevents Deepgram error BINARY_MESSAGE_BEFORE_SETTINGS). We still keep a timestamp
        # to log if ACK is slow, but we will not open the binary gate without an explicit ACK.
        # async fallback task intentionally removed.

        # Immediately inject greeting once to try to kick off TTS
        async def _inject_greeting_immediate():
            try:
                if self.websocket and self.websocket.state.name == "OPEN" and greeting_val and self._greeting_injections < 1:
                    logger.info("Injecting greeting immediately after Settings", call_id=self.call_id)
                    self._greeting_injections += 1
                    try:
                        await self._inject_message_dual(greeting_val)
                    except Exception:
                        logger.debug("Immediate greeting injection failed", exc_info=True)
            except Exception:
                pass
        # Wait up to 1.0s for a server response to mark readiness
        try:
            if self._ack_event is not None:
                await asyncio.wait_for(self._ack_event.wait(), timeout=1.0)
            else:
                logger.debug("ACK gate not initialized; skipping wait")
        except asyncio.TimeoutError:
            logger.warning("Deepgram settings ACK not received within timeout; fallback readiness may be active")
        # If ready and we haven't seen any audio burst within ~1s, inject greeting once to kick off TTS
        async def _inject_greeting_if_quiet():
            try:
                await asyncio.sleep(1.5)
                if self.websocket and self.websocket.state.name == "OPEN" and not self._in_audio_burst and greeting_val and self._greeting_injections < 2:
                    logger.info("Injecting greeting via fallback as no AgentAudio detected", call_id=self.call_id)
                    try:
                        self._greeting_injections += 1
                        await self._inject_message_dual(greeting_val)
                    except Exception:
                        logger.debug("Greeting injection failed", exc_info=True)
            except Exception:
                pass
        # Disable fallback greeting injection; avoid extra messages pre-ack
        # asyncio.create_task(_inject_greeting_if_quiet())
        summary = {
            "input_encoding": str(input_encoding).lower(),
            "input_sample_rate_hz": int(input_sample_rate),
            "output_encoding": str(self._dg_output_encoding).lower(),
            "output_sample_rate_hz": int(self._dg_output_rate),
        }
        self._record_session_audio(**summary)
        logger.info(
            "Deepgram agent configured",
            call_id=self.call_id,
            **summary,
        )

    async def send_audio(self, audio_chunk: bytes, sample_rate: int = None, encoding: str = None):
        """Send caller audio to Deepgram in the declared input format.

        Args:
            audio_chunk: Audio data bytes
            sample_rate: Source sample rate (if provided by engine)
            encoding: Source encoding format (if provided by engine)
        
        Engine provides explicit encoding/sample_rate when available.
        Falls back to chunk size inference for backward compatibility.
        """
        if self._terminal_turn_suppressed or self._hangup_pending:
            return
        if self.websocket and audio_chunk:
            try:
                self._is_audio_flowing = True
                chunk_len = len(audio_chunk)
                input_encoding = (self._get_config_value("input_encoding", None) or "mulaw").strip().lower()
                target_rate = int(self._get_config_value("input_sample_rate_hz", 8000) or 8000)
                
                # Use explicit encoding/sample_rate from engine if provided
                if encoding and sample_rate:
                    actual_format = encoding.lower().strip()
                    if actual_format in ("slin16", "linear16", "pcm16"):
                        actual_format = "pcm16"
                    elif actual_format in ("ulaw", "mulaw", "g711_ulaw"):
                        actual_format = "ulaw"
                    src_rate = sample_rate
                else:
                    # Fallback: Infer from chunk size (backward compatibility)
                    # - 160 B ≈ μ-law @ 8 kHz (20 ms)
                    # - 320 B ≈ PCM16 @ 8 kHz (20 ms)
                    # - 640 B ≈ PCM16 @ 16 kHz (20 ms)
                    if chunk_len == 160:
                        actual_format = "ulaw"
                        src_rate = 8000
                    elif chunk_len == 320:
                        actual_format = "pcm16"
                        src_rate = 8000
                    elif chunk_len == 640:
                        actual_format = "pcm16"
                        src_rate = 16000
                    else:
                        actual_format = "pcm16" if input_encoding in ("slin16", "linear16", "pcm16") else "ulaw"
                        try:
                            src_rate = int(self._get_config_value("input_sample_rate_hz", 0) or 0) or (16000 if actual_format == "pcm16" else 8000)
                        except Exception:
                            src_rate = 8000

                try:
                    frame_bytes = 160 if actual_format == "ulaw" else int(max(1, src_rate) / 50) * 2
                except Exception:
                    frame_bytes = 0
                if frame_bytes and chunk_len % frame_bytes != 0:
                    logger.debug(
                        "Deepgram provider irregular chunk size",
                        bytes=chunk_len,
                        frame_bytes=frame_bytes,
                        actual_format=actual_format,
                        src_rate=src_rate,
                    )

                payload: bytes = audio_chunk
                pcm_for_rms: Optional[bytes] = None

                if input_encoding in ("ulaw", "mulaw", "g711_ulaw", "mu-law"):
                    if actual_format == "pcm16":
                        try:
                            payload = audioop.lin2ulaw(audio_chunk, 2)
                        except Exception:
                            logger.warning("Failed to convert PCM to μ-law for Deepgram", exc_info=True)
                            payload = audio_chunk
                    else:
                        payload = audio_chunk

                    pcm_for_rms = mulaw_to_pcm16le(payload)
                    if target_rate and target_rate != 8000:
                        pcm_resampled, self._input_resample_state = resample_audio(
                            pcm_for_rms,
                            8000,
                            target_rate,
                            state=self._input_resample_state,
                        )
                        try:
                            payload = audioop.lin2ulaw(pcm_resampled, 2)
                        except Exception:
                            logger.warning("Failed to convert resampled PCM back to μ-law", exc_info=True)
                            payload = audio_chunk
                        pcm_for_rms = pcm_resampled
                    else:
                        self._input_resample_state = None

                elif input_encoding in ("slin16", "linear16", "pcm16"):
                    # Normalize inbound to PCM16 and resample from detected source rate to target_rate
                    if actual_format == "ulaw":
                        pcm_src = mulaw_to_pcm16le(audio_chunk)
                        src_rate = 8000
                    else:
                        pcm_src = audio_chunk
                    pcm_for_rms = pcm_src
                    if target_rate and target_rate != src_rate:
                        pcm_dst, self._input_resample_state = resample_audio(
                            pcm_src,
                            src_rate,
                            target_rate,
                            state=self._input_resample_state,
                        )
                        payload = pcm_dst
                        # Use the resampled buffer for RMS diagnostics to avoid false low-energy alerts
                        pcm_for_rms = pcm_dst
                    else:
                        self._input_resample_state = None
                        payload = pcm_src
                else:
                    logger.warning(
                        "Unsupported Deepgram input_encoding",
                        input_encoding=input_encoding,
                    )
                    payload = audio_chunk
                    pcm_for_rms = None
                    self._input_resample_state = None

                if pcm_for_rms is not None:
                    try:
                        rms = audioop.rms(pcm_for_rms, 2)
                        alpha = 0.2
                        self._rms_ma = (alpha * float(rms)) + (1.0 - alpha) * float(self._rms_ma or 0.0)
                        protect_elapsed = 0.0
                        try:
                            if getattr(self, "_settings_ts", 0.0):
                                protect_elapsed = max(0.0, time.monotonic() - float(self._settings_ts or 0.0))
                        except Exception:
                            protect_elapsed = 0.0
                        gate = (protect_elapsed >= 0.3) and bool(self._ready_to_stream)
                        threshold = 250
                        if gate and rms < threshold:
                            self._low_rms_streak += 1
                            if self._low_rms_streak % 10 == 0:
                                # AAVA-15: Suppress low RMS warnings after first 3
                                call_id = self.call_id or "unknown"
                                warnings_count = self._low_rms_warnings_logged.get(call_id, 0)
                                
                                if warnings_count < 3:
                                    logger.warning(
                                        "Deepgram upstream low RMS sustained",
                                        rms=rms,
                                        rms_ma=int(self._rms_ma),
                                        streak=self._low_rms_streak,
                                        bytes=chunk_len,
                                        target_rate=target_rate,
                                        call_id=call_id,
                                    )
                                    self._low_rms_warnings_logged[call_id] = warnings_count + 1
                                elif warnings_count == 3:
                                    logger.info(
                                        "Deepgram low RMS warnings suppressed (silence is normal)",
                                        call_id=call_id,
                                        total_warnings=3,
                                        streak=self._low_rms_streak,
                                    )
                                    self._low_rms_warnings_logged[call_id] = warnings_count + 1
                                # Else: suppress (already logged 3 warnings + suppression notice)
                        else:
                            if gate and not self._rms_log_started and rms >= threshold:
                                logger.info(
                                    "Deepgram upstream RMS flow",
                                    rms=rms,
                                    rms_ma=int(self._rms_ma),
                                    bytes=chunk_len,
                                    target_rate=target_rate,
                                )
                                self._rms_log_started = True
                            self._low_rms_streak = 0
                        # Quick integrity check on PCM (zeros ratio)
                        # Note: High zero ratio during silence is normal in conversations
                        try:
                            if pcm_for_rms:
                                zc = pcm_for_rms.count(b"\x00")
                                zr = float(zc) / float(len(pcm_for_rms))
                                if gate and zr > 0.5:
                                    logger.debug(
                                        "Deepgram upstream PCM mostly silent",
                                        zero_ratio=round(zr, 3),
                                        bytes=len(pcm_for_rms),
                                    )
                        except Exception:
                            pass
                    except Exception:
                        logger.debug("Deepgram RMS check failed", exc_info=True)

                if input_encoding in ("slin16", "linear16", "pcm16"):
                    frame_bytes = (int(target_rate * 0.02) * 2) if target_rate else 640
                    if frame_bytes <= 0:
                        frame_bytes = 640
                    self._pcm16_accum.extend(payload)
                    frames_to_send: list[bytes] = []
                    while len(self._pcm16_accum) >= frame_bytes:
                        frames_to_send.append(bytes(self._pcm16_accum[:frame_bytes]))
                        del self._pcm16_accum[:frame_bytes]

                    if not self._settings_acked:
                        try:
                            for fr in frames_to_send:
                                self._prestream_queue.append(fr)
                                if len(self._prestream_queue) > 10:
                                    self._prestream_queue.pop(0)
                        except Exception:
                            pass
                        return

                    if self._prestream_queue and self._settings_acked:
                        try:
                            for q in self._prestream_queue:
                                await self.websocket.send(q)
                        except Exception:
                            logger.debug("Deepgram prestream flush failed", exc_info=True)
                        finally:
                            self._prestream_queue.clear()

                    for fr in frames_to_send:
                        await self.websocket.send(fr)
                else:
                    if not self._settings_acked:
                        try:
                            self._prestream_queue.append(payload)
                            if len(self._prestream_queue) > 10:
                                self._prestream_queue.pop(0)
                        except Exception:
                            pass
                        return

                    if self._prestream_queue:
                        try:
                            for q in self._prestream_queue:
                                await self.websocket.send(q)
                        except Exception:
                            logger.debug("Deepgram prestream flush failed", exc_info=True)
                        finally:
                            self._prestream_queue.clear()

                    await self.websocket.send(payload)
            except websockets.exceptions.ConnectionClosed as e:
                logger.debug("Could not send audio packet: Connection closed.", code=e.code, reason=e.reason)
            except Exception:
                logger.error("An unexpected error occurred while sending audio chunk", exc_info=True)
    
    async def _handle_function_call(self, event_data: Dict[str, Any]):
        """
        Handle function call request from Deepgram.
        
        Routes the function call to the appropriate tool via the tool adapter.
        """
        function_data = (event_data.get("functions") or [{}])[0]
        function_call_id = function_data.get("id")
        function_name = function_data.get("name")
        raw_parameters = function_data.get("arguments", {})
        try:
            parameters = json.loads(raw_parameters) if isinstance(raw_parameters, str) else raw_parameters
        except (TypeError, json.JSONDecodeError):
            parameters = {}
        if not isinstance(parameters, dict):
            parameters = {}
        invocation_call_id = self.call_id
        tool_started_at = time.time()
        tool_result_recorded = False

        try:
            # Build context for tool execution
            # These will be injected by the engine when it sets up the provider
            context = {
                'call_id': self.call_id,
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
                'websocket': self.websocket
            }
            
            # Execute tool via adapter
            handoff_origin = self._handoff_evidence.turn(self.call_id, getattr(self, "_current_response_id", None))["id"]
            result = await self.tool_adapter.handle_tool_call_event(event_data, context)
            
            # Check if this was a hangup request
            if result.get('function_name') == 'hangup_call' and result.get('status') == 'success':
                self._hangup_pending = True
                self._terminal_turn_suppressed = True
                self._hangup_audio_started = False
                self._farewell_message = result.get('farewell_message') or result.get('message', '')
                logger.info(
                    "🔚 Hangup tool executed - will trigger after farewell audio completes",
                    call_id=self.call_id,
                    farewell=self._farewell_message
                )
                self._schedule_hangup_audio_fallback()
            
            # Capture function name BEFORE send_tool_result (which pops it from result)
            func_name = result.get('function_name') or function_name

            await record_in_call_tool_result(
                expected_session=getattr(self, "_tool_owner_session", None),
                session_store=getattr(self, "_session_store", None),
                call_id=invocation_call_id,
                tool_call_id=function_call_id,
                tool_name=func_name,
                canonical_name=tool_registry.canonicalize_tool_name(func_name),
                parameters=parameters,
                result=result,
                duration_ms=(time.time() - tool_started_at) * 1000,
            )
            tool_result_recorded = True
            
            # Send result back to Deepgram
            await self.prepare_handoff_result(result, self.call_id, handoff_origin)
            context["handoff_result_sent"] = self.handoff_result_sent

            await self.tool_adapter.send_tool_result(result, context)
        except asyncio.CancelledError:
            if not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=invocation_call_id,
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
                call_id=self.call_id,
                function_name=event_data.get('function_name'),
                error=str(e),
                exc_info=True
            )
            if not tool_result_recorded:
                await record_in_call_tool_result(
                    expected_session=getattr(self, "_tool_owner_session", None),
                    session_store=getattr(self, "_session_store", None),
                    call_id=invocation_call_id,
                    tool_call_id=function_call_id,
                    tool_name=function_name,
                    canonical_name=tool_registry.canonicalize_tool_name(function_name),
                    parameters=parameters,
                    result={"status": "error", "message": str(e)},
                    duration_ms=(time.time() - tool_started_at) * 1000,
                )
            # Send error response to Deepgram in correct format
            try:
                if function_call_id:
                    error_content = {
                        "status": "error",
                        "message": f"Tool execution failed: {str(e)}",
                        "error": str(e),
                    }
                    error_response = {
                        "type": "FunctionCallResponse",
                        "id": function_call_id,
                        "name": function_name,
                        "content": json.dumps(error_content),
                    }
                    if self.websocket and self.websocket.state.name == "OPEN":
                        await self.websocket.send(json.dumps(error_response))
                        logger.info("Sent error response to Deepgram", function_call_id=function_call_id)
            except Exception as send_error:
                logger.error(f"Failed to send error response: {send_error}")

    def _schedule_settings_failure_stop(self) -> None:
        """Keep the fail-closed stop task alive until it completes."""
        current = self._settings_failure_stop_task
        if current and not current.done():
            return

        task = asyncio.create_task(
            self.stop_session(),
            name=f"deepgram-settings-failure-stop-{self.call_id}",
        )
        self._settings_failure_stop_task = task

        def _done(completed: asyncio.Task) -> None:
            if self._settings_failure_stop_task is completed:
                self._settings_failure_stop_task = None
            _log_provider_task_exception(completed)

        task.add_done_callback(_done)

    async def stop_session(self):
        # Prevent duplicate disconnect logs/ops
        if self._closed or self._closing:
            return
        self._closing = True
        self._cancel_hangup_audio_fallback()
        self._cancel_farewell_text_fallback()
        try:
            if self._keep_alive_task:
                self._keep_alive_task.cancel()
            if self._receive_task and not self._receive_task.done():
                self._receive_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._receive_task
            current_task = asyncio.current_task()
            tool_tasks = [task for task in self._tool_call_tasks if task is not current_task]
            for task in tool_tasks:
                if not task.done():
                    task.cancel()
            if tool_tasks:
                await asyncio.gather(*tool_tasks, return_exceptions=True)
            self._tool_call_tasks.clear()
            if self.websocket and self.websocket.state.name == "OPEN":
                await self.websocket.close()
            if not self._closed:
                logger.info("Disconnected from Deepgram Voice Agent.")
            self._closed = True
        finally:
            self._receive_task = None
            self._clear_metrics(self.call_id)
            self._handoff_evidence.reset(self.call_id)
            self.call_id = None
            self._farewell_fallback_state = {}
            self._closing = False

    async def _keep_alive(self):
        while True:
            try:
                await asyncio.sleep(10)
                if self.websocket and self.websocket.state.name == "OPEN":
                    if not self._is_audio_flowing:
                        await self.websocket.send(json.dumps({"type": "KeepAlive"}))
                    self._is_audio_flowing = False
                else:
                    break
            except asyncio.CancelledError:
                break
            except Exception:
                logger.error("Error in keep-alive task", exc_info=True)
                break

    def describe_alignment(
        self,
        *,
        audiosocket_format: str,
        streaming_encoding: str,
        streaming_sample_rate: int,
    ) -> List[str]:
        issues: List[str] = []
        cfg_enc = (self._get_config_value("input_encoding", None) or "").lower()
        try:
            cfg_rate = int(self._get_config_value("input_sample_rate_hz", 0) or 0)
        except Exception:
            cfg_rate = 0

        if cfg_enc in ("ulaw", "mulaw", "g711_ulaw", "mu-law"):
            if cfg_rate and cfg_rate != 8000:
                issues.append(
                    f"Deepgram configuration declares μ-law at {cfg_rate} Hz; μ-law transport must be 8000 Hz."
                )
        if cfg_enc in ("slin16", "linear16", "pcm16") and audiosocket_format != "slin16":
            issues.append(
                f"Deepgram expects PCM16 input but audiosocket.format is {audiosocket_format}. "
                "Set audiosocket.format=slin16 or change deepgram.input_encoding."
            )
        # Check streaming alignment with actual Deepgram output config (not hardcoded assumptions)
        dg_out_enc = self._canonicalize_encoding(self._dg_output_encoding or "mulaw")
        dg_out_rate = int(self._dg_output_rate or 8000)

        stream_enc_canon = self._canonicalize_encoding(streaming_encoding)
        # Treat raw 'slin' as PCM16 for alignment comparisons
        if stream_enc_canon == "slin":
            stream_enc_canon = "linear16"

        audiosocket_canon = self._canonicalize_encoding(audiosocket_format)
        bridge_handled = (
            stream_enc_canon in {"linear16", "slin16"}
            and dg_out_enc == "mulaw"
            and audiosocket_canon in {"slin", "slin16", "linear16"}
        )

        if not bridge_handled and stream_enc_canon != dg_out_enc:
            issues.append(
                f"Streaming manager emits {streaming_encoding} frames but Deepgram output_encoding is {dg_out_enc}. "
                f"Ensure downstream playback matches Deepgram output format."
            )
        if streaming_sample_rate != dg_out_rate:
            issues.append(
                f"Streaming sample rate is {streaming_sample_rate} Hz but Deepgram output_sample_rate is {dg_out_rate} Hz."
            )
        return issues

    async def _receive_loop(self):
        if not self.websocket:
            return
        try:
            async for message in self.websocket:
                if isinstance(message, str):
                    try:
                        event_data = json.loads(message)
                        et = event_data.get("type") if isinstance(event_data, dict) else None
                        try:
                            erid, esid = self._extract_request_session_ids(event_data)
                            if erid and not getattr(self, "request_id", None):
                                self.request_id = erid
                                try:
                                    logger.info("Deepgram request id (event)", call_id=self.call_id, request_id=erid)
                                except Exception:
                                    pass
                            if esid and not getattr(self, "session_id", None):
                                self.session_id = esid
                                try:
                                    logger.info("Deepgram session id (event)", call_id=self.call_id, session_id=esid)
                                except Exception:
                                    pass
                        except Exception:
                            pass
                        # Mark readiness only upon SettingsApplied to avoid pre-ACK races
                        if et == "SettingsApplied":
                            self._settings_acked = True
                            self._ready_to_stream = True
                            try:
                                if self._ack_event and not self._ack_event.is_set():
                                    self._ack_event.set()
                            except Exception:
                                pass
                            # Emit SettingsApplied ACK latency
                            try:
                                if self._settings_ts:
                                    latency_ms = max(0.0, (time.monotonic() - float(self._settings_ts)) * 1000.0)
                                    if self.call_id:
                                        _DEEPGRAM_SETTINGS_ACK_LATENCY_MS.set(latency_ms)
                                        logger.info("Deepgram settings ACK latency", call_id=self.call_id, latency_ms=round(latency_ms, 1))
                            except Exception:
                                logger.debug("Failed to record settings ACK latency", exc_info=True)
                        # One-time ACK settings log for effective audio configs (log full payload)
                        try:
                            if getattr(self, "_settings_sent", False) and not getattr(self, "_ack_logged", False):
                                audio_ack = {}
                                if isinstance(event_data, dict):
                                    audio_ack = event_data.get("audio") or {}
                                    # Capture request_id and session_id from ACK/Welcome if header was missing
                                    rid = event_data.get("request_id")
                                    sid = event_data.get("session_id")
                                    if rid and not getattr(self, "request_id", None):
                                        self.request_id = rid
                                        try:
                                            logger.info("Deepgram request id (ack)", call_id=self.call_id, request_id=rid)
                                        except Exception:
                                            pass
                                    if sid and not getattr(self, "session_id", None):
                                        self.session_id = sid
                                        try:
                                            logger.info("Deepgram session id (ack)", call_id=self.call_id, session_id=sid)
                                        except Exception:
                                            pass
                                # Enhanced ACK diagnostics
                                out_cfg = {}
                                in_cfg = {}
                                if isinstance(audio_ack, dict):
                                    out_cfg = audio_ack.get("output") or {}
                                    in_cfg = audio_ack.get("input") or {}
                                
                                ack_encoding = out_cfg.get("encoding")
                                ack_rate = out_cfg.get("sample_rate")
                                ack_container = out_cfg.get("container")
                                ack_bitrate = out_cfg.get("bitrate")
                                
                                in_encoding = in_cfg.get("encoding")
                                in_rate = in_cfg.get("sample_rate")
                                
                                # Determine if settings were accepted
                                requested_encoding = self._dg_output_encoding
                                requested_rate = self._dg_output_rate
                                
                                # Voice Agent API's SettingsApplied event doesn't include audio details
                                # The presence of the event itself means settings were accepted
                                settings_accepted = True  # SettingsApplied received = accepted
                                
                                # Check for explicit mismatch only if ACK has values
                                settings_match = True
                                if ack_encoding and ack_rate:
                                    settings_match = (ack_encoding == requested_encoding and ack_rate == requested_rate)
                                
                                logger.info(
                                    "🔧 DEEPGRAM ACK SETTINGS",
                                    call_id=self.call_id,
                                    request_id=getattr(self, "request_id", None),
                                    # What we requested
                                    requested_output_encoding=requested_encoding,
                                    requested_output_rate=requested_rate,
                                    # What Deepgram acknowledged
                                    ack_output_encoding=ack_encoding,
                                    ack_output_rate=ack_rate,
                                    ack_output_container=ack_container,
                                    ack_output_bitrate=ack_bitrate,
                                    ack_input_encoding=in_encoding,
                                    ack_input_rate=in_rate,
                                    # Validation
                                    settings_accepted=settings_accepted,
                                    settings_match=settings_match,
                                    ack_empty=not audio_ack,
                                    event_type=(event_data.get("type") if isinstance(event_data, dict) else None),
                                    full_ack=event_data,
                                )
                                
                                # Empty ACK is normal for Voice Agent API
                                if not audio_ack or (not ack_encoding and not ack_rate):
                                    logger.debug(
                                        "Deepgram SettingsApplied without audio details (normal for Voice Agent API)",
                                        call_id=self.call_id,
                                        requested_encoding=requested_encoding,
                                        requested_rate=requested_rate,
                                    )
                                elif not settings_match:
                                    logger.warning(
                                        "⚠️ DEEPGRAM CHANGED OUTPUT SETTINGS",
                                        call_id=self.call_id,
                                        requested_encoding=requested_encoding,
                                        requested_rate=requested_rate,
                                        actual_encoding=ack_encoding,
                                        actual_rate=ack_rate,
                                    )
                                
                                try:
                                    self._update_output_format(ack_encoding, ack_rate, source="ack")
                                except Exception:
                                    logger.debug("Deepgram ACK output parsing failed", exc_info=True)
                                try:
                                    self._ack_logged = True
                                except Exception:
                                    pass
                        except Exception:
                            logger.debug("Deepgram ACK logging failed", exc_info=True)
                        # Surface final provider output format to engine for early alignment
                        try:
                            if self.on_event:
                                await self.on_event({
                                    'type': 'ProviderAudioFormat',
                                    'call_id': self.call_id,
                                    'encoding': self._dg_output_encoding,
                                    'sample_rate': self._dg_output_rate,
                                })
                        except Exception:
                            logger.debug("ProviderAudioFormat event emission failed", exc_info=True)
                        # Always log control events with enhanced metadata
                        try:
                            et = event_data.get("type") if isinstance(event_data, dict) else None
                            # Log all lifecycle events with full context
                            logger.info(
                                "Deepgram lifecycle event",
                                call_id=self.call_id,
                                event_type=et,
                                request_id=getattr(self, "request_id", None),
                                session_id=getattr(self, "session_id", None),
                            )
                            
                            # Enhanced logging for specific event types
                            if et == "SettingsApplied":
                                logger.info(
                                    "✅ Deepgram SettingsApplied",
                                    call_id=self.call_id,
                                    request_id=getattr(self, "request_id", None),
                                    session_id=getattr(self, "session_id", None),
                                    settings=event_data,
                                )
                            elif et == "Welcome":
                                logger.info(
                                    "🔌 Deepgram Welcome",
                                    call_id=self.call_id,
                                    request_id=getattr(self, "request_id", None),
                                    session_id=getattr(self, "session_id", None),
                                )
                            elif et == "UserStartedSpeaking":
                                await self.emit_caller_speech(self.call_id, started=True)
                                await self._handle_user_started_speaking()
                            elif et == "UserStoppedSpeaking":
                                logger.info(
                                    "🔇 Deepgram UserStoppedSpeaking",
                                    call_id=self.call_id,
                                    request_id=getattr(self, "request_id", None),
                                )
                                # Track turn start time when user STOPS speaking (Milestone 21)
                                # This measures: speech end → first AI audio response
                                self._turn_start_time = time.time()
                                self._turn_first_audio_received = False
                            elif et == "FunctionCallRequest":
                                # Extract function details for logging (actual Deepgram format)
                                functions = event_data.get("functions", [])
                                func_id = functions[0].get("id") if functions else None
                                func_name = functions[0].get("name") if functions else None
                                logger.info(
                                    "📞 Deepgram FunctionCallRequest",
                                    call_id=self.call_id,
                                    function_call_id=func_id,
                                    function_name=func_name,
                                    function_count=len(functions),
                                    request_id=getattr(self, "request_id", None),
                                )
                                # Terminal calls are handled in receive order so
                                # audio boundaries cannot race ahead of terminal
                                # intent. Other tools remain concurrent.
                                if func_name == "hangup_call":
                                    await self._handle_function_call(event_data)
                                else:
                                    _t = asyncio.create_task(self._handle_function_call(event_data))
                                    self._tool_call_tasks.add(_t)

                                    def _tool_done(completed: asyncio.Task) -> None:
                                        self._tool_call_tasks.discard(completed)
                                        _log_provider_task_exception(completed)

                                    _t.add_done_callback(_tool_done)
                            elif et == "ConnectionClosed":
                                logger.info(
                                    "🔌 Deepgram ConnectionClosed",
                                    call_id=self.call_id,
                                    request_id=getattr(self, "request_id", None),
                                    code=event_data.get("code"),
                                    reason=event_data.get("reason"),
                                )
                            # Set ACK gate only on SettingsApplied (not Welcome)
                            if et == "SettingsApplied" and self._ack_event and not self._ack_event.is_set():
                                try:
                                    self._ack_event.set()
                                except Exception:
                                    pass
                            # Settings Error handling: retry once with minimal Settings, then stop
                            if et == "Error":
                                # Log payload details at error for RCA
                                try:
                                    logger.error("Deepgram error detail", call_id=self.call_id, payload=event_data)
                                except Exception:
                                    pass
                                # If not yet retried and we have a minimal payload, attempt resend once
                                if not self._settings_retry_attempted and self._last_settings_minimal and self.websocket and self.websocket.state.name == "OPEN":
                                    try:
                                        self._settings_retry_attempted = True
                                        logger.warning(
                                            "Deepgram Settings error; retrying with capability-preserving Settings",
                                            call_id=self.call_id,
                                            function_count=len(
                                                self._last_settings_minimal
                                                .get("agent", {})
                                                .get("think", {})
                                                .get("functions", [])
                                            ),
                                        )
                                        await self.websocket.send(json.dumps(self._last_settings_minimal))
                                        # Do not continue here; allow loop to process next server message
                                    except Exception:
                                        logger.error(
                                            "Failed to send Deepgram Settings retry; closing session",
                                            call_id=self.call_id,
                                            exc_info=True,
                                        )
                                        self._settings_acked = False
                                        self._ready_to_stream = False
                                        self._schedule_settings_failure_stop()
                                        return
                                else:
                                    if self._settings_retry_attempted:
                                        logger.error(
                                            "Deepgram Settings negotiation failed after retry; closing session",
                                            call_id=self.call_id,
                                        )
                                    else:
                                        logger.error(
                                            "Deepgram Settings negotiation failed; retry unavailable; closing session",
                                            call_id=self.call_id,
                                        )
                                    self._settings_acked = False
                                    self._ready_to_stream = False
                                    self._schedule_settings_failure_stop()
                                    return
                            if isinstance(event_data, dict) and et == "ConversationText":
                                try:
                                    role = event_data.get("role")
                                    text = event_data.get("text") or event_data.get("content")
                                    if (
                                        str(role or "").strip().lower() == "user"
                                        and self._terminal_turn_suppressed
                                    ):
                                        logger.debug(
                                            "Suppressing caller transcript after terminal turn",
                                            call_id=self.call_id,
                                            text=text,
                                        )
                                        continue
                                    self._track_farewell_fallback(role=role, text=text)
                                    if str(role or "").strip().lower() == "user":
                                        self._cancel_farewell_text_fallback()
                                    elif (
                                        self._farewell_fallback_state.get("pending")
                                        and self._farewell_fallback_state.get("farewell_seen")
                                        and not self._in_audio_burst
                                    ):
                                        # ConversationText can be terminal even
                                        # when Deepgram never sends a binary
                                        # audio burst or AgentAudioDone. Allow a
                                        # short window for late audio, then end
                                        # the missed-tool farewell explicitly.
                                        self._schedule_farewell_text_fallback()
                                    logger.debug(
                                        "Deepgram conversation text",
                                        call_id=self.call_id,
                                        role=role,
                                        text=text,
                                        segments=event_data.get("segments"),
                                    )
                                    
                                    # Track turn start time on user ConversationText (Milestone 21)
                                    # Deepgram Voice Agent doesn't send UserStoppedSpeaking,
                                    # so we use ConversationText with role="user" as speech end signal
                                    if role == "user" and text:
                                        self._stage_audio.requested("model_reply")
                                        self._turn_start_time = time.time()
                                        self._turn_first_audio_received = False
                                        # The same end edge for the engine's
                                        # deferred-transfer silent-reply timer.
                                        await self.emit_caller_speech(self.call_id, started=False)
                                    
                                    # Track conversation for email tools
                                    # Debug: Check conditions
                                    has_call_id = bool(self.call_id)
                                    has_text = bool(text)
                                    has_attr = hasattr(self, '_session_store')
                                    has_store = bool(getattr(self, '_session_store', None))
                                    
                                    logger.debug(
                                        "🔍 Conversation tracking check",
                                        call_id=self.call_id,
                                        has_call_id=has_call_id,
                                        has_text=has_text,
                                        has_attr=has_attr,
                                        has_store=has_store,
                                        role=role
                                    )
                                    
                                    if self.call_id and text and hasattr(self, '_session_store') and self._session_store:
                                        try:
                                            session = await self._session_store.get_by_call_id(self.call_id)
                                            if session:
                                                if role == "user":
                                                    session.stage_events.mark("user_transcript_first_final", source="provider")
                                                elif role == "assistant" and self._stage_audio.text_purpose(self._in_audio_burst) == "model_reply":
                                                    session.stage_events.mark("model_output_first", source="provider")
                                                # Add to conversation history
                                                append_history(session, role, text)
                                                # Update session
                                                await self._session_store.upsert_call(session)
                                                logger.debug(
                                                    "✅ Tracked conversation message",
                                                    call_id=self.call_id,
                                                    role=role,
                                                    text_preview=text[:50] + "..." if len(text) > 50 else text
                                                )
                                            else:
                                                logger.warning(
                                                    "⚠️ Session not found for conversation tracking",
                                                    call_id=self.call_id
                                                )
                                        except Exception as e:
                                            logger.error(
                                                "❌ Failed to track conversation",
                                                call_id=self.call_id,
                                                error=str(e),
                                                exc_info=True
                                            )
                                except Exception:
                                    logger.debug("Deepgram conversation text logging failed", exc_info=True)
                            if et in ("Error", "Warning"):
                                try:
                                    logger.warning(
                                        "Deepgram control detail",
                                        call_id=self.call_id,
                                        payload=event_data,
                                    )
                                except Exception:
                                    pass
                        except Exception:
                            pass
                        # Post-ACK injection when readiness events arrive and audio hasn't started
                        # DISABLED: Let Deepgram Voice Agent handle greeting via agent.greeting setting
                        # to avoid duplicate greeting (plays twice otherwise)
                        try:
                            et = event_data.get("type") if isinstance(event_data, dict) else None
                            if et == "SettingsApplied" and not self._in_audio_burst and self._greeting_injections < 2:
                                if self.websocket and self.websocket.state.name == "OPEN":
                                    logger.info("Skipping greeting injection - using Deepgram agent greeting", call_id=self.call_id, event_type=et)
                                    # Greeting injection disabled to prevent duplicate
                                    # self._greeting_injections += 1
                                    # try:
                                    #     await self._inject_message_dual((getattr(self.llm_config, 'initial_greeting', None) or self._get_config_value('greeting', None) or "Hello, how can I help you today?").strip())
                                    # except Exception:
                                    #     logger.debug("Post-ACK greeting injection failed", exc_info=True)
                        except Exception:
                            pass
                        # Only Deepgram's explicit AgentAudioDone event is an
                        # audio boundary. ConversationText and other JSON control
                        # frames can arrive while audio is still streaming.
                        if et == "AgentAudioDone" and self._in_audio_burst and self.on_event:
                            await self.on_event({
                                'type': 'AgentAudioDone',
                                'streaming_done': True,
                                'call_id': self.call_id
                            })
                            self._in_audio_burst = False

                            await self._emit_farewell_fallback_if_needed(had_audio=True)

                            # Check if farewell audio completed after hangup request
                            if self._hangup_pending and self._hangup_audio_started:
                                logger.info(
                                    "🔚 Farewell audio completed - emitting HangupReady",
                                    call_id=self.call_id,
                                    had_audio=True
                                )
                                try:
                                    await self.on_event({
                                        'type': 'HangupReady',
                                        'call_id': self.call_id,
                                        'reason': 'farewell_completed',
                                        'had_audio': True
                                    })
                                except Exception as e:
                                    logger.error("Failed to emit HangupReady event", call_id=self.call_id, error=str(e))
                                
                                # Reset hangup tracking
                                self._cancel_hangup_audio_fallback()
                                self._hangup_pending = False
                                self._hangup_audio_started = False
                                self._farewell_message = None

                        if self.on_event and et != "AgentAudioDone":
                            await self.on_event(event_data)
                    except json.JSONDecodeError:
                        logger.error("Failed to parse JSON message from Deepgram", message=message)
                elif isinstance(message, bytes):
                    self._ready_to_stream = True
                    
                    # Track turn latency on first audio output (Milestone 21 - Call History)
                    if self._turn_start_time is not None and not self._turn_first_audio_received:
                        self._turn_first_audio_received = True
                        turn_latency_ms = (time.time() - self._turn_start_time) * 1000
                        # Save to session for call history
                        if self._session_store and self.call_id:
                            try:
                                call_id_copy = self.call_id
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
                                _t = asyncio.create_task(save_latency())
                                _t.add_done_callback(_log_provider_task_exception)
                            except Exception as e:
                                logger.debug("Failed to create latency save task", error=str(e))
                        logger.info("Turn latency recorded", call_id=self.call_id, latency_ms=round(turn_latency_ms, 1))
                        # Reset for next turn
                        self._turn_start_time = None
                    
                    # One-time runtime probe: infer output encoding/rate from first bytes
                    can_autodetect = getattr(self, "allow_output_autodetect", False)
                    try:
                        # Run a one-time inference on the first binary payload to guard against
                        # server-side defaults that differ from our declared output.
                        if not getattr(self, "_dg_output_inferred", False):
                            l = len(message)
                            inferred: Optional[str] = None
                            inferred_rate: Optional[int] = None
                            # Quick structural hints
                            if l % 2 == 1:
                                inferred = "mulaw"
                            else:
                                # Compare RMS treating payload as PCM16 vs μ-law→PCM16
                                try:
                                    rms_pcm = audioop.rms(message[: min(960, l - (l % 2))], 2) if l >= 2 else 0
                                except Exception:
                                    rms_pcm = 0
                                try:
                                    pcm_from_ulaw = mulaw_to_pcm16le(message[: min(320, l)])
                                    rms_ulaw = audioop.rms(pcm_from_ulaw, 2) if pcm_from_ulaw else 0
                                except Exception:
                                    rms_ulaw = 0
                                if rms_ulaw > max(50, int(1.5 * (rms_pcm or 1))):
                                    inferred = "mulaw"
                                else:
                                    inferred = "linear16"
                            # Heuristic rate inference for PCM16: check 20ms multiples
                            if inferred == "linear16":
                                # 20ms frame sizes for PCM16: 320@8k, 640@16k, 960@24k
                                if l % 960 == 0:
                                    inferred_rate = 24000
                                elif l % 640 == 0:
                                    inferred_rate = 16000
                                elif l % 320 == 0:
                                    inferred_rate = 8000
                            if inferred and inferred != self._dg_output_encoding:
                                try:
                                    logger.info(
                                        "Deepgram output encoding inferred from runtime payload",
                                        call_id=self.call_id,
                                        previous_encoding=self._dg_output_encoding,
                                        new_encoding=inferred,
                                        bytes=l,
                                        inferred_rate=inferred_rate,
                                    )
                                except Exception:
                                    pass
                                self._dg_output_encoding = inferred
                                if inferred_rate:
                                    self._dg_output_rate = inferred_rate
                                try:
                                    self._dg_output_inferred = True
                                except Exception:
                                    pass
                        else:
                            # Already inferred or no need; mark as completed to avoid repeating
                            if not getattr(self, "_dg_output_inferred", False):
                                self._dg_output_inferred = True
                    except Exception:
                        logger.debug("Deepgram output inference failed", exc_info=True)

                    # Provider-side normalization
                    try:
                        enc = (self._dg_output_encoding or "mulaw").strip().lower()
                        rate = int(self._dg_output_rate or 8000)
                    except Exception:
                        enc = "mulaw"
                        rate = 8000

                    if enc in {"linear16", "pcm16"}:
                        pcm = message
                        if len(pcm) % 2:
                            pcm = pcm[:-1]
                        try:
                            pcm = self._apply_dc_block(pcm)
                        except Exception:
                            pass
                        audio_event = {
                            'type': 'AgentAudio',
                            'data': pcm,
                            'streaming_chunk': True,
                            'call_id': self.call_id,
                            'encoding': 'linear16',
                            'sample_rate': rate,
                        }
                    else:
                        payload_ulaw = message
                        audio_event = {
                            'type': 'AgentAudio',
                            'data': payload_ulaw,
                            'streaming_chunk': True,
                            'call_id': self.call_id,
                            'encoding': 'mulaw',
                            'sample_rate': rate,
                        }
                    if not self._in_audio_burst:
                        self._stage_audio.start_audio()
                    audio_event["stage_purpose"] = self._stage_audio.active
                    if not self._first_output_chunk_logged:
                        logger.info(
                            "Deepgram AgentAudio first chunk",
                            call_id=self.call_id,
                            bytes=len(audio_event['data']),
                            encoding=audio_event['encoding'],
                            sample_rate=audio_event['sample_rate'],
                        )
                        self._first_output_chunk_logged = True
                    self._in_audio_burst = True
                    if self._farewell_fallback_state.get("pending"):
                        self._farewell_fallback_audio_seen = True
                    self._cancel_farewell_text_fallback()
                    if self._hangup_pending:
                        self._hangup_audio_started = True
                    if self.on_event:
                        await self.on_event(audio_event)
        except websockets.exceptions.ConnectionClosed as e:
            # Only warn once; avoid info duplicate from stop_session
            if not self._closed:
                logger.warning("Deepgram Voice Agent connection closed", reason=str(e))
        except Exception:
            logger.error("Error receiving events from Deepgram Voice Agent", exc_info=True)
        finally:
            # If socket ends mid-burst, close the burst cleanly
            if self._in_audio_burst and self.on_event:
                try:
                    await self.on_event({
                        'type': 'AgentAudioDone',
                        'streaming_done': True, '_handoff_complete': False,
                        'call_id': self.call_id
                    })
                    await self._emit_farewell_fallback_if_needed(had_audio=True)
                    
                    # Check if farewell audio completed after hangup request (socket closing)
                    if self._hangup_pending and self._hangup_audio_started:
                        logger.info(
                            "🔚 Farewell audio completed (socket closing) - emitting HangupReady",
                            call_id=self.call_id,
                            had_audio=True
                        )
                        try:
                            await self.on_event({
                                'type': 'HangupReady',
                                'call_id': self.call_id,
                                'reason': 'farewell_completed',
                                'had_audio': True
                            })
                        except Exception as e:
                            logger.error("Failed to emit HangupReady event", call_id=self.call_id, error=str(e))
                        
                        # Reset hangup tracking
                        self._cancel_hangup_audio_fallback()
                        self._hangup_pending = False
                        self._hangup_audio_started = False
                        self._farewell_message = None
                except Exception:
                    pass
            self._in_audio_burst = False

    def _cancel_hangup_audio_fallback(self) -> None:
        task = self._hangup_fallback_task
        self._hangup_fallback_task = None
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _schedule_hangup_audio_fallback(self, timeout_sec: float = 12.0) -> None:
        """End a terminal tool flow if Deepgram never sends farewell audio."""
        self._cancel_hangup_audio_fallback()

        async def _fallback() -> None:
            try:
                await asyncio.sleep(max(1.0, float(timeout_sec)))
                if not self._hangup_pending or not self.on_event:
                    return
                logger.warning(
                    "Deepgram farewell audio timeout - emitting HangupReady",
                    call_id=self.call_id,
                    timeout_sec=timeout_sec,
                )
                await self.on_event({
                    'type': 'HangupReady',
                    'call_id': self.call_id,
                    'reason': 'farewell_timeout' if self._hangup_audio_started else 'farewell_no_audio',
                    'had_audio': self._hangup_audio_started,
                })
                self._hangup_pending = False
                self._hangup_audio_started = False
                self._farewell_message = None
            except asyncio.CancelledError:
                return
            finally:
                if self._hangup_fallback_task is asyncio.current_task():
                    self._hangup_fallback_task = None

        self._hangup_fallback_task = asyncio.create_task(
            _fallback(),
            name=f"deepgram-hangup-fallback-{self.call_id}",
        )

    async def speak_text(self, text: str) -> bool:
        if not text or not self.websocket:
            return False
        inject_message = {"type": "InjectAgentMessage", "content": text}
        try:
            if stage := getattr(self, "_stage_audio", None):
                stage.requested("announcement")
            await self.websocket.send(json.dumps(inject_message))
            return True
        except websockets.exceptions.ConnectionClosed as e:
            logger.error("Failed to send inject agent message: Connection is closed.", exc_info=True, code=e.code, reason=e.reason)
            return False

    async def speak(self, text: str):
        """Backward-compatible alias for the legacy provider API."""
        await self.speak_text(text)

    async def _inject_message_dual(self, text: str):
        if not text or not self.websocket:
            return
        try:
            await self.websocket.send(json.dumps({"type": "InjectAgentMessage", "content": text}))
        except Exception:
            logger.debug("InjectAgentMessage failed", exc_info=True)
    
    def get_provider_info(self) -> Dict[str, Any]:
        """Get information about the provider and its capabilities."""
        return {
            "name": "DeepgramProvider",
            "type": "cloud",
            "supported_codecs": self.supported_codecs,
            "model": self.config.model,
            "tts_model": self.config.tts_model
        }
    
    def is_ready(self) -> bool:
        """Check if the provider is ready to process audio."""
        # Configuration readiness: we consider the provider ready when it's properly
        # configured and wired to emit events. A live websocket is only established
        # after start_session(call_id) during an actual call.
        try:
            api_key_ok = bool(self._get_config_value('api_key', None))
        except Exception:
            api_key_ok = False
        return api_key_ok and (self.on_event is not None)
