"""
Core data models for the Asterisk AI Voice Agent.

This module defines the typed data structures that replace the dict soup
in the original engine.py implementation.
"""

import uuid
from dataclasses import dataclass, field
from typing import Optional, Set, Dict, Any, List, TYPE_CHECKING
import time
import re
from datetime import datetime
from uuid import uuid4

from .stage_events import StageRecorder
from .transcript_log import TranscriptLog

if TYPE_CHECKING:
    from src.tools.caller_access import CallerAccess
    from .transport_orchestrator import TransportProfile as OrchestratorTransportProfile
    from .upstream_speech_evidence import UpstreamSpeechEvidence


def recovery_input_matches(session: Any, fence: Any) -> bool:
    if fence is None:
        return True
    keys = {"pipeline_speech_generation", "pipeline_transcript_generation", "barge_in_count"}
    return bool(
        session and isinstance(fence, dict) and set(fence) == keys
        and not getattr(session, "caller_stasis_ended", False)
        and all(type(fence[key]) is int and getattr(session, key, None) == fence[key] for key in keys)
    )


@dataclass
class LegacyTransportProfile:
    """Legacy transport characteristics (kept for backward compatibility)."""
    format: str = "ulaw"
    sample_rate: int = 8000
    channels: int = 1
    source: str = "config"  # config | dialplan | audiosocket | detected
    last_updated: float = field(default_factory=time.time)

    def update(self, *, format: Optional[str] = None, sample_rate: Optional[int] = None, channels: Optional[int] = None, source: Optional[str] = None) -> None:
        if format:
            self.format = format
        if sample_rate:
            self.sample_rate = sample_rate
        if channels:
            self.channels = channels
        if source:
            self.source = source
        self.last_updated = time.time()


@dataclass
class PlaybackRef:
    """Reference to an active audio playback."""
    playback_id: str
    call_id: str
    channel_id: str
    bridge_id: Optional[str]
    media_uri: str
    audio_file: str
    timestamp: float = field(default_factory=time.time)
    cancel_cleanup_pending: bool = False
    cancel_notify_no_input: bool = True
    stage_event: Optional[str] = None
    owner_record_id: Optional[str] = field(default=None, init=False, compare=False, repr=False)


@dataclass
class GreetingMediaState:
    """Ephemeral state owned by one live call, never by a provider turn."""

    inbound_token: Optional[tuple] = None
    inbound_at: Optional[float] = None  # monotonic; first validated frame for token
    claimed: bool = False
    output_token: Optional[tuple] = None
    phase: str = "new"  # new | waiting | silence | released | timeout | done | cancelled
    deadline: Optional[float] = None
    silence_samples: int = 0
    silence_until: float = 0.0
    fallback_started: bool = False


def topology_identifier(value):
    """Identifiers only: never send arbitrary config prose/addresses as labels."""
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value) else None


def canonical_agent_slug(value):
    """Agent-store identity grammar; words/digits in an identifier are not secrets."""
    return value if isinstance(value,str) and re.fullmatch(r"[a-z0-9_]{1,64}",value) else None


@dataclass(frozen=True)
class EffectiveRoute:
    """Call-local routing evidence, independent of playback labels/config edits."""
    kind: str = "unresolved"
    provider_instance: Optional[str] = None
    provider_kind: Optional[str] = None
    pipeline_name: Optional[str] = None
    components: tuple[tuple[str, str], ...] = ()
    mode: str = "unresolved"
    local_components: tuple[str, ...] = ()

    def public_fields(self):
        from src.config.provider_instances import FULL_AGENT_KINDS
        fields = {"kind": "unresolved", "provider_instance": None, "provider_kind": None,
                  "pipeline_name": None, "components": {}, "mode": "unresolved", "local_components": []}
        if self.kind == "provider" and topology_identifier(self.provider_instance) and self.provider_kind in FULL_AGENT_KINDS:
            fields.update(kind="provider", provider_instance=self.provider_instance,
                          provider_kind=self.provider_kind, mode="full_agent")
        elif self.kind == "pipeline" and topology_identifier(self.pipeline_name):
            components = dict(self.components)
            if set(components) == {"stt", "llm", "tts"} and all(topology_identifier(value) for value in components.values()):
                mode = self.mode if self.mode in {"pipeline", "hybrid", "fully_local"} else "unresolved"
                fields.update(kind="pipeline", pipeline_name=self.pipeline_name, components=components, mode=mode,
                              local_components=[role for role in ("stt", "llm", "tts") if role in self.local_components])
        return fields


@dataclass
class CallResamplers:
    """Streaming history belongs to one conversation, even when a channel ID returns."""

    provider_input: Dict[str, Any] = field(default_factory=dict)
    provider_output: Optional[tuple] = None
    pipeline_16k: Optional[tuple] = None
    vad_8k: Optional[tuple] = None
    websocket_input: Optional[tuple] = None


@dataclass
class CallSession:
    """Complete session state for a call."""
    # Core identifiers
    call_id: str              # canonical (caller_channel_id)
    caller_channel_id: str
    caller_name: Optional[str] = None     # CALLERID(name) for personalized greetings
    caller_number: Optional[str] = None   # CALLERID(num) for context
    called_number: Optional[str] = None   # DIALED_NUMBER or __FROM_DID - the number that was dialed
    local_channel_id: Optional[str] = None
    external_media_id: Optional[str] = None
    external_media_call_id: Optional[str] = None
    external_media_port: Optional[int] = None
    audiosocket_channel_id: Optional[str] = None
    audiosocket_conn_id: Optional[str] = None
    audiosocket_uuid: Optional[str] = None
    # Transport-neutral media identity.  The legacy RTP/AudioSocket fields above
    # remain as compatibility projections while all three transports migrate to
    # this common lifecycle.
    media_transport_kind: Optional[str] = None
    media_channel_id: Optional[str] = None
    media_channel_pending: bool = False
    media_connection_id: Optional[str] = None
    media_connection_state: str = "disconnected"
    negotiated_encoding: Optional[str] = None
    negotiated_sample_rate: Optional[int] = None
    media_packetization_ms: Optional[int] = None
    media_optimal_frame_size: Optional[int] = None
    media_output_segment: Optional[str] = None
    media_output_generation: int = 0
    media_pending_drain_id: Optional[str] = None
    media_pending_buffering_id: Optional[str] = None
    media_flow_writable: bool = True
    media_flow_transition_ts: float = 0.0
    media_last_error: Optional[str] = None
    websocket_input_rejections: Dict[str, int] = field(default_factory=dict)
    provider_session_active: bool = False
    bridge_id: Optional[str] = None
    
    # Provider and conversation state
    agent_slug: Optional[str] = None
    effective_route: EffectiveRoute = field(default_factory=EffectiveRoute)
    provider_name: str = "local"
    provider_kind: str = "local"
    pipeline_name: Optional[str] = None
    pipeline_components: Dict[str, str] = field(default_factory=dict)
    pipeline_resolution_error: Optional[str] = None
    context_resolution_error: Optional[str] = None
    provider_failure_action_started: bool = False
    context_name: Optional[str] = None  # AI_CONTEXT from dialplan (for pipeline greeting/prompt resolution)
    routing_method: Optional[str] = None  # how context was selected: 'ai_agent' | 'ai_context' | 'default' | None
    # Per-agent post-call email overrides (H5), threaded from ContextConfig at transport
    # setup. None means "unset" -> dispatch falls back to per-context map / global config.
    email_recipient: Optional[str] = None
    email_from: Optional[str] = None
    email_enabled: Optional[bool] = None  # tri-state: None inherits global enable, False skips
    # Per-call provider config overrides (do NOT mutate global provider templates).
    provider_overrides: Dict[str, Any] = field(default_factory=dict)
    conversation_state: str = "greeting"  # greeting | listening | processing
    conversation_state_at: float = field(default_factory=time.time)
    status: str = "initializing"
    last_transcript: Optional[str] = None
    pipeline_speech_generation: int = 0  # accepted caller speech, including before STT finalizes
    pipeline_transcript_generation: int = 0
    last_agent_response: Optional[str] = None
    # Resolved caller-inactivity policy and runtime details. The policy is
    # captured per call so a hot reload affects new calls without mutating an
    # already-running conversation.
    no_input_policy: Dict[str, Any] = field(default_factory=dict)
    no_input_state: Dict[str, Any] = field(default_factory=dict)
    # v7.4 tool runtime captured at call start. These are in-memory references;
    # active calls retain them when a newer generation is atomically applied.
    tool_runtime_generation: Any = None
    tool_runtime_registry: Any = None
    tool_runtime_config: Dict[str, Any] = field(default_factory=dict)
    tool_generation_id: Optional[int] = None
    tool_config_hash: Optional[str] = None
    tool_policy: Dict[str, Any] = field(default_factory=dict)
    hangup_marker_policy: Dict[str, Any] = field(default_factory=dict)
    
    # Conversation tracking for email tools
    conversation_history: List[Dict[str, Any]] = field(default_factory=list)
    # Bounded live transcript (caller/AVA text only), read by the live view.
    transcript: TranscriptLog = field(default_factory=TranscriptLog, repr=False, compare=False)
    start_time: Optional[datetime] = None
    
    # Audio capture and TTS gating
    audio_capture_enabled: bool = False
    tts_playing: bool = False
    tts_tokens: Set[str] = field(default_factory=set)
    tts_token_generation: int = 0
    tts_token_generations: Dict[str, int] = field(default_factory=dict)
    tts_active_count: int = 0
    # TTS timing for barge-in/protection windows
    tts_started_ts: float = 0.0
    tts_ended_ts: float = 0.0
    # Process-local clocks; never restore monotonic values across engine restarts.
    tts_ended_monotonic: float = 0.0
    google_playback_drained_monotonic: float = 0.0
    google_output_emission_end_monotonic: float = 0.0
    google_output_interrupted: bool = False
    google_drain_speech_response_id: int = 0
    # Call start on the same process-local clock, for windows that must not move
    # with wall-clock adjustments. Zero means unknown.
    start_monotonic: float = 0.0
    # Barge-in detection accumulators
    barge_in_candidate_ms: int = 0
    last_barge_in_ts: float = 0.0
    barge_start_ts: float = 0.0
    
    # VAD and audio processing state
    vad_state: Dict[str, Any] = field(default_factory=dict)
    # Runtime-only detector owned by this session; removed with the call. Never persisted.
    upstream_speech_evidence: Optional["UpstreamSpeechEvidence"] = field(default=None, repr=False, compare=False)
    fallback_state: Dict[str, Any] = field(default_factory=dict)
    enhanced_vad_enabled: Optional[bool] = None
    enhanced_vad_frames: int = 0
    enhanced_vad_speech_frames: int = 0
    last_provider_audio_ts: float = 0.0
    
    # Cleanup and lifecycle
    conversation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Never reconstruct this state from an ID or a saved call. None means retired.
    resamplers: Optional[CallResamplers] = field(
        default_factory=CallResamplers, init=False, compare=False, repr=False
    )
    history_call_id: Optional[str] = None
    completion_action: Dict[str, Any] = field(default_factory=dict)
    completion_reserved: Optional[bool] = None  # False releases failed intent, retaining audit evidence.
    handoff_action_id: Optional[str] = None
    cleanup_after_tts: bool = False
    cleanup_in_progress: bool = False
    cleanup_completed: bool = False
    # Runtime ownership evidence. A fax handoff is not confirmation of receipt.
    caller_stasis_ended: bool = False
    fax_handoff: bool = False
    call_outcome: str = ""  # caller_hangup | agent_hangup | transferred | no_input_timeout
    pending_local_channel_id: Optional[str] = None
    pending_external_media_id: Optional[str] = None
    ssrc: Optional[int] = None
    
    # Background music (AAVA-89)
    music_snoop_channel_id: Optional[str] = None  # Snoop channel for background music playback
    # Caller-only connection audio (GitHub #527). A tone URI keeps playing until
    # the first greeting audio is ready, without leaking into the AI media leg.
    connection_audio_playback_id: Optional[str] = None
    connection_audio_media_uri: Optional[str] = None
    connection_audio_started_ts: float = 0.0
    # Runtime-only resource owners. Each pre-call tool owns only its hold playback.
    pre_call_hold_audio: Set[Any] = field(default_factory=set, repr=False)
    voicemail_handoff_id: Optional[str] = None
    voicemail_handoff_outcome: Optional[str] = None  # pending | confirmed | indeterminate
    created_at: float = field(default_factory=time.time)
    agent_audio_buffer: bytearray = field(default_factory=bytearray)
    last_agent_audio_ts: float = 0.0
    # Latency instrumentation (all values in absolute unix seconds)
    last_user_speech_end_ts: float = 0.0
    last_transcription_ts: float = 0.0
    last_agent_response_ts: float = 0.0
    last_response_start_ts: float = 0.0
    # Cached latency readings for observability (seconds)
    last_turn_latency_s: float = 0.0
    last_transcription_latency_s: float = 0.0
    
    # Streaming state and observability
    streaming_ready: bool = False
    streaming_response: bool = False
    streaming_started: bool = False
    current_stream_id: Optional[str] = None
    # Media path confirmation (first inbound audio frame observed)
    media_rx_confirmed: bool = False
    first_media_rx_ts: float = 0.0
    greeting_media: GreetingMediaState = field(default_factory=GreetingMediaState)
    streaming_bytes_sent: int = 0
    streaming_fallback_count: int = 0
    streaming_jitter_buffer_depth: int = 0
    streaming_keepalive_sent: int = 0
    streaming_keepalive_timeouts: int = 0
    last_streaming_error: Optional[str] = None
    caller_audio_format: str = "ulaw"
    caller_sample_rate: int = 8000
    transport_profile: Any = field(default_factory=LegacyTransportProfile)  # OrchestratorTransportProfile compatible
    codec_alignment_ok: bool = True
    codec_alignment_message: Optional[str] = None
    audio_diagnostics: Dict[str, Any] = field(default_factory=dict)
    # Immutable, secret-free settings captured after Agent/provider/pipeline and
    # Audio Profile resolution.  The support-package workflow persists this
    # snapshot so later config reloads cannot rewrite the evidence for a call.
    diagnostics_snapshot: Dict[str, Any] = field(default_factory=dict)
    
    # Agent action tracking (transfers, hangup, etc.)
    pending_actions: list = field(default_factory=list)  # Queue of pending actions
    current_action: Optional[Dict[str, Any]] = None      # Currently executing action
    transfer_context: Optional[Dict[str, Any]] = None    # Context to pass to transfer target
    pending_deferred_transfer: Optional[Dict[str, Any]] = None  # Transfer action waiting for TTS/audio completion
    
    # Call history tracking (Milestone 21)
    # Append-only terminal in-call tool-result stream. v7.5.3 adds call_id,
    # stable tool_call_id, action, normalized status, and target_id while
    # retaining the original fields for API/UI compatibility.
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    turn_latencies_ms: List[float] = field(default_factory=list)    # Per-turn latency tracking
    barge_in_count: int = 0                                          # Total barge-in attempts
    error_message: Optional[str] = None                              # Error if call failed
    transfer_destination: Optional[str] = None                       # Transfer target if transferred
    
    # Volatile caller-confirmed note; never copied to diagnostics or tool results.
    human_request: Optional[Dict[str, Any]] = field(default=None, repr=False)
    human_invocations: Dict[str, str] = field(default_factory=dict, repr=False)
    human_availability: Dict[str, Any] = field(default_factory=dict, repr=False)
    callback_request: Optional[Dict[str, Any]] = field(default=None, repr=False)
    callback_invocations: Dict[str, str] = field(default_factory=dict, repr=False)

    notification_state: Any = None  # bounded, in-memory Pushover event ownership

    # Pre-call tool results (Milestone 24) - CRM lookup data injected into prompts
    pre_call_results: Dict[str, str] = field(default_factory=dict)  # {variable_name: value}

    # Opt-in, bounded enrichment fields. These never control caller identity,
    # routing, consent, transfer, disposition, or external-dialer state.
    call_metadata: Dict[str, str] = field(default_factory=dict)
    call_metadata_policy: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Audit contains field/source/timestamp only; values remain in the bounded
    # final metadata object and are not duplicated into tool diagnostics.
    call_metadata_updates: List[Dict[str, Any]] = field(default_factory=list)

    # Pre-call tool execution metadata for the call history UI.
    # Same per-entry shape as the post_call_tool_calls JSON column on CallRecord.
    pre_call_tool_calls: List[Dict[str, Any]] = field(default_factory=list)

    # Outbound campaign dialer (Milestone 22)
    is_outbound: bool = False
    outbound_campaign_id: Optional[str] = None
    outbound_lead_id: Optional[str] = None
    outbound_attempt_id: Optional[str] = None
    outbound_custom_vars: Dict[str, Any] = field(default_factory=dict)
    oneshot_attempt_id: Optional[str] = None
    oneshot_tools: Optional[List[str]] = None
    oneshot_tool_configs: Optional[Dict[str, Any]] = None
    oneshot_hangup_policy: Optional[Dict[str, Any]] = None

    # External dialer ownership (VICIdial Remote Agent integration).
    # These are call-local snapshots so an operator edit cannot change the
    # behavior or authorization boundaries of a call already in progress.
    external_platform: Optional[str] = None
    external_call_id: Optional[str] = None
    external_direction: Optional[str] = None
    external_session: Dict[str, Any] = field(default_factory=dict)
    external_mapping: Dict[str, Any] = field(default_factory=dict)
    external_connection: Dict[str, Any] = field(default_factory=dict)
    external_mapping_revision: Optional[str] = None
    external_events: List[Dict[str, Any]] = field(default_factory=list)
    external_requested_disposition: Optional[str] = None
    external_disposition: Optional[str] = None
    external_disposition_label: Optional[str] = None
    external_disposition_payload: Dict[str, Any] = field(default_factory=dict)
    external_finalizing: bool = False
    external_finalized: bool = False

    # Stable across teardown retries, including a delayed ARI event after cleanup.
    history_record_id: str = field(default_factory=lambda: str(uuid4()), init=False, compare=False, repr=False)
    stage_events: StageRecorder = field(default_factory=StageRecorder, repr=False, compare=False)

    caller_access: Optional["CallerAccess"] = field(default=None, init=False, repr=False, compare=False)

    def revoke_caller_access(self) -> None:
        """A reversible reservation invalidates proof but may return to this owner."""
        if self.caller_access is not None:
            self.caller_access.verification.revoke()

    def retire_caller_access(self) -> None:
        if self.caller_access is not None:
            self.caller_access.close()

    def retire_resamplers(self) -> None:
        """Drop all streaming history, including when callbacks retain this session."""
        self.resamplers = None

    def __post_init__(self):
        """Initialize default VAD and fallback state."""
        if not self.vad_state:
            self.vad_state = {
                "state": "listening",
                "speaking": False,
                "speech_real_start_fired": False,
                "pre_roll_buffer": b"",
                "utterance_buffer": b"",
                "utterance_id": 0,
                "last_utterance_end_ms": 0,
                "webrtc_speech_frames": 0,
                "webrtc_silence_frames": 0,
                "webrtc_last_decision": False,
                "audio_buffer": b"",
                "frame_buffer": b"",  # ARCHITECT FIX: Add frame_buffer for 20ms frame buffering
                "frame_count": 0,     # ARCHITECT FIX: Add frame_count for VAD processing
                "last_voice_ms": 0,
                "tts_playing": False,
                "consecutive_silence_frames": 0,
            }
        
        if not self.fallback_state:
            self.fallback_state = {
                "audio_buffer": b"",
                "last_vad_speech_time": time.time(),
                "buffer_start_time": None,
                "frame_count": 0
            }


@dataclass
class ProviderSession:
    """Session state for a provider connection."""
    call_id: str
    provider_name: str
    websocket_connected: bool = False
    input_mode: str = "pcm16_16k"  # pcm16_16k | pcm16_8k
    created_at: float = field(default_factory=time.time)


@dataclass
class TransportConfig:
    """Configuration for ExternalMedia transport settings."""
    transport_type: str = "externalmedia"  # Only ExternalMedia supported
    rtp_host: str = "0.0.0.0"
    rtp_port: int = 18080
    codec: str = "ulaw"
    direction: str = "both"
    # Note: jitter_buffer_ms removed - not used by RTP server
