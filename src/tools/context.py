"""
Tool execution context - provides access to system resources during tool execution.

Includes:
- ToolExecutionContext: For in-call tool execution (existing)
- PreCallContext: For pre-call tools (CRM lookup, enrichment)
- PostCallContext: For post-call tools (webhooks, CRM updates)
"""

from dataclasses import dataclass, field
from typing import Optional, Any, Callable, Dict, List
import logging

logger = logging.getLogger(__name__)


def resolve_scoped_tool_config(
    context: Any,
    tool_key: str,
    fallback: Callable[[], Dict[str, Any]],
) -> Dict[str, Any]:
    """Resolve a tool block without letting legacy overlays broaden Agent scope."""
    base: Dict[str, Any] = {}
    overlay: Dict[str, Any] = {}
    if context and getattr(context, "get_config_value", None):
        value = context.get_config_value(f"tools.{tool_key}", {}) or {}
        base = value if isinstance(value, dict) else {}
        context_name = getattr(context, "context_name", None)
        if context_name and not base.get("_agent_scope_resolved"):
            try:
                value = context.get_config_value(
                    f"contexts.{context_name}.tool_overrides.{tool_key}", {}
                ) or {}
                overlay = value if isinstance(value, dict) else {}
            except (KeyError, TypeError, AttributeError):
                overlay = {}
    merged = dict(base)
    merged.pop("_agent_scope_resolved", None)
    merged.update(overlay)
    if merged:
        return merged
    # A context config (including an intentionally empty dict) is the immutable
    # per-call snapshot. Never replace an empty resolved scope with current live
    # YAML, which could broaden access or leak a post-reload generation into an
    # active call. Only standalone/legacy callers without a snapshot may load it.
    if not context or getattr(context, "config", None) is None:
        return fallback()
    return {}


class StaleToolContextError(RuntimeError):
    """The captured conversation no longer owns this channel."""


@dataclass
class ToolExecutionContext:
    """
    Context provided to tools during execution.
    
    Contains all information and system access needed for a tool to execute,
    including call metadata, session state, and system clients (ARI, etc.).
    """
    
    # Call information
    call_id: str
    caller_channel_id: Optional[str] = None
    bridge_id: Optional[str] = None
    caller_number: Optional[str] = None   # CALLERID(num) - caller's phone number
    called_number: Optional[str] = None   # DIALED_NUMBER or __FROM_DID - the number that was dialed
    caller_name: Optional[str] = None     # CALLERID(name) for personalization
    context_name: Optional[str] = None    # AI_CONTEXT from dialplan
    
    # System access (injected by provider)
    session_store: Any = None  # SessionStore instance
    ari_client: Any = None      # ARIClient instance
    config: Any = None           # Config dict
    tool_registry: Any = None    # Per-call immutable-generation registry
    
    # Provider information
    provider_name: str = None  # "deepgram", "openai_realtime", "custom_pipeline"
    provider_session: Any = None
    
    # Request metadata
    user_input: Optional[str] = None  # Original user utterance
    user_input_recorded: bool = False  # Trusted caller path already persisted this turn
    detected_intent: Optional[str] = None
    confidence: Optional[float] = None
    tool_call_id: Optional[str] = None  # Upstream invocation ID; private runtime metadata
    tool_response_id: Optional[str] = None  # Native parent response, when available

    expected_session: Any = field(default=None, repr=False)
    recovery_input_fence: Optional[Dict[str, int]] = field(default=None, repr=False)
    turn_check: Optional[Callable[[], bool]] = field(default=None, repr=False)

    check_public_route: Optional[Callable[[str, Dict[str, Any]], None]] = field(default=None, repr=False)
    refresh_access: Optional[Callable] = field(default=None, repr=False)
    check_access: Optional[Callable[[], None]] = field(default=None, repr=False)
    owner_pinned: bool = field(init=False, repr=False)

    def __post_init__(self):
        self.owner_pinned = self.expected_session is not None

    @staticmethod
    def is_pending_attended_transfer(session: Any) -> bool:
        """Return True when an attended transfer is awaiting a callee decision."""
        current_action = getattr(session, "current_action", None) or {}
        if not isinstance(current_action, dict):
            return False

        if current_action.get("type") != "attended_transfer":
            return False

        decision = str(current_action.get("decision") or "").strip().lower()
        return decision not in {"accepted", "declined"}
    
    async def get_session(self):
        """
        Get current call session from session store.
        
        Returns:
            Session object with call state
        
        Raises:
            RuntimeError: If session not found
        """
        if not self.session_store:
            raise RuntimeError("SessionStore not available in context")
        
        session = await self.session_store.get_by_call_id(self.call_id)
        if self.expected_session is not None and session is not self.expected_session:
            raise StaleToolContextError("Tool context belongs to a retired conversation")
        if not session:
            raise RuntimeError(f"Session not found for call_id: {self.call_id}")
        from src.core.models import recovery_input_matches
        if not recovery_input_matches(session, self.recovery_input_fence):
            raise StaleToolContextError("Recovered transfer was superseded by caller input")
        if self.expected_session is None:
            self.expected_session = session
        return session
    
    async def update_session(self, **kwargs):
        """
        Update call session with new attributes.
        
        Args:
            **kwargs: Attributes to update on session
        
        Example:
            await context.update_session(
                transfer_active=True,
                transfer_target="2765"
            )
        """
        if not self.session_store:
            raise RuntimeError("SessionStore not available in context")
        
        session = await self.get_session()
        
        from src.core.session_store import SessionStore
        if isinstance(self.session_store, SessionStore):
            if not await self.session_store.update_tool_session(session, kwargs):
                raise StaleToolContextError("Tool context belongs to a retired conversation")
        else:
            for key, value in kwargs.items():
                setattr(session, key, value)
            await self.session_store.upsert_call(session)
        logger.debug(f"Updated session {self.call_id}: {kwargs}")

    async def get_tool_block_response(self, tool_name: Optional[str]) -> Optional[Dict[str, Any]]:
        """
        Return a standardized error result when call lifecycle state should block
        tool execution for the active call.
        """
        try:
            session = await self.get_session()
        except StaleToolContextError:
            return {"status": "error", "error_code": "stale_conversation",
                    "message": "This tool request belongs to a retired conversation.", "will_hangup": False}
        except Exception:
            logger.debug(
                "Unable to load session while checking pending attended transfer guard for call_id=%s tool=%s",
                self.call_id,
                tool_name,
                exc_info=True,
            )
            return None

        if (getattr(session, "audio_diagnostics", None) or {}).get("provider_queue_failed"):
            # Native OpenAI/Grok adapters invoke tools directly, independently
            # of the engine event callback. Keep this boundary closed while the
            # overflow owner flushes media and performs routing-aware teardown.
            return {
                "status": "error",
                "error_code": "provider_audio_queue_overflow",
                "message": "Provider audio failed; the call is terminating and cannot execute tools.",
            }

        no_input_state = getattr(session, "no_input_state", None) or {}
        if isinstance(no_input_state, dict) and bool(no_input_state.get("announcement_active", False)):
            logger.warning(
                "Blocking tool call during engine announcement for call_id=%s tool=%s provider=%s announcement_id=%s",
                self.call_id,
                tool_name,
                self.provider_name,
                no_input_state.get("announcement_id"),
            )
            return {
                "status": "error",
                "message": (
                    "Tool calls are disabled during this engine announcement. "
                    "Speak the requested announcement exactly and do not call tools."
                ),
            }

        if tool_name == "cancel_transfer":
            return None

        if not self.is_pending_attended_transfer(session):
            return None

        logger.warning(
            "Blocking tool call during pending attended transfer for call_id=%s tool=%s provider=%s",
            self.call_id,
            tool_name,
            self.provider_name,
        )
        return {
            "status": "error",
            "message": "Tool calls are blocked while an attended transfer is pending. Wait for the transfer to complete or use cancel_transfer.",
        }
    
    def get_config_value(self, key: str, default: Any = None) -> Any:
        """
        Get configuration value.
        
        Args:
            key: Config key (supports dot notation, e.g., "tools.transfer.destinations.support_agent.target")
            default: Default value if key not found
        
        Returns:
            Config value or default
        """
        if not self.config:
            return default
        
        # Support dot notation for nested keys
        keys = key.split('.')
        value = self.config
        
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        
        return value


@dataclass
class PreCallContext:
    """
    Context provided to pre-call tools.
    
    Pre-call tools run after the call is answered but before the AI speaks.
    They fetch enrichment data (e.g., CRM lookup) to inject into prompts.
    """
    
    # Call identifiers
    call_id: str
    caller_number: str  # ANI (caller's phone number)
    called_number: Optional[str] = None  # DID that was called
    caller_name: Optional[str] = None  # Caller ID name if available
    
    # Context information
    context_name: str = ""  # AI_CONTEXT from dialplan
    call_direction: str = "inbound"  # "inbound" or "outbound"
    
    # Outbound-specific (from campaign dialer)
    campaign_id: Optional[str] = None
    lead_id: Optional[str] = None
    
    # Channel variables from Asterisk
    channel_vars: Dict[str, str] = field(default_factory=dict)
    
    # System access
    config: Any = None  # Config dict
    ari_client: Any = None  # ARIClient instance (for hold audio playback)

    pre_call_results: Dict[str, str] = field(default_factory=dict)
    call_metadata: Dict[str, str] = field(default_factory=dict)
    execution_results: Dict[str, Any] = field(default_factory=dict)
    notification_state: Any = None

    
    def get_config_value(self, key: str, default: Any = None) -> Any:
        """Get configuration value with dot notation support."""
        if not self.config:
            return default
        
        keys = key.split('.')
        value = self.config
        
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        
        return value


@dataclass
class PostCallContext:
    """
    Context provided to post-call tools.
    
    Post-call tools run after the call ends (fire-and-forget).
    They receive comprehensive session data for webhooks, CRM updates, etc.
    """
    
    # Call identifiers
    call_id: str
    caller_number: str  # ANI
    called_number: Optional[str] = None  # DID
    caller_name: Optional[str] = None
    
    # Context and provider
    context_name: str = ""
    provider: str = ""  # Provider used for the call
    call_direction: str = "inbound"
    
    # Call metrics
    call_duration_seconds: int = 0
    call_outcome: str = ""  # e.g., "answered_human", "voicemail", "no_answer"
    call_start_time: Optional[str] = None  # ISO timestamp
    call_end_time: Optional[str] = None  # ISO timestamp
    
    # Conversation data
    conversation_history: List[Dict[str, str]] = field(default_factory=list)  # Transcript
    summary: Optional[str] = None  # AI-generated summary if available
    
    # Tool execution data
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)  # In-call tool executions
    pre_call_results: Dict[str, str] = field(default_factory=dict)  # Data from pre-call tools
    
    # Outbound-specific
    campaign_id: Optional[str] = None
    lead_id: Optional[str] = None
    
    # System access
    config: Any = None
    # Internal service callback used by post-call tools. It is deliberately
    # excluded from ``to_payload_dict`` so no runtime object leaks to webhooks.
    summary_generator: Optional[Callable[..., Any]] = None
    # Appended to preserve the positional constructor contract of all existing
    # fields while exposing final selected values to post-call tools.
    call_metadata: Dict[str, str] = field(default_factory=dict)
    
    execution_results: Dict[str, Any] = field(default_factory=dict)
    transfer_destination: Optional[str] = None
    notification_state: Any = None

    def to_payload_dict(self) -> Dict[str, Any]:
        """
        Convert context to a dictionary suitable for webhook payloads.
        
        Returns:
            Dictionary with all call data for templating.
        """
        import json
        payload: Dict[str, Any] = {
            "call_id": self.call_id,
            "caller_number": self.caller_number,
            "called_number": self.called_number or "",
            "caller_name": self.caller_name or "",
            "context_name": self.context_name,
            "provider": self.provider,
            "call_direction": self.call_direction,
            "call_duration": self.call_duration_seconds,
            "call_outcome": self.call_outcome,
            "call_start_time": self.call_start_time or "",
            "call_end_time": self.call_end_time or "",
            "transcript_json": json.dumps(self.conversation_history),
            "summary": self.summary or "",
            "tool_calls_json": json.dumps(self.tool_calls),
            "pre_call_results_json": json.dumps(self.pre_call_results),
            "call_metadata_json": json.dumps(self.call_metadata),
            "campaign_id": self.campaign_id or "",
            "lead_id": self.lead_id or "",
        }
        # Flatten pre-call enrichment variables into individual placeholders
        # (e.g. {customer_name}) so post-call webhook bodies can reference them
        # directly, mirroring how the prompt and in-call paths expose them.
        # Built-in keys always win; a pre-call variable never clobbers them.
        for key, value in (self.pre_call_results or {}).items():
            if key not in payload:
                payload[key] = str(value) if value else ""
        # Corrected metadata becomes the effective value for individual custom
        # placeholders. Built-ins above always retain precedence, while
        # pre_call_results_json remains the immutable initial lookup snapshot.
        built_in_keys = {
            "call_id", "caller_number", "called_number", "caller_name",
            "context_name", "provider", "call_direction", "call_duration",
            "call_outcome", "call_start_time", "call_end_time", "transcript_json",
            "summary", "tool_calls_json", "pre_call_results_json",
            "call_metadata_json", "campaign_id", "lead_id",
        }
        for key, value in (self.call_metadata or {}).items():
            if key not in built_in_keys:
                payload[key] = str(value) if value is not None else ""
        return payload
