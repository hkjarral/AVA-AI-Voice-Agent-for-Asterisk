"""
SessionStore - Centralized, atomic state management for call sessions.

This replaces the dict soup (active_calls, caller_channels, active_playbacks)
with a single, thread-safe store that enforces invariants.
"""

import asyncio
import hashlib
import hmac
import math
import secrets
from copy import deepcopy
from collections import OrderedDict
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Dict, Set, List
import structlog

from src.core.models import CallSession, PlaybackRef, ProviderSession, canonical_agent_slug, recovery_input_matches

logger = structlog.get_logger(__name__)

# ARI can confirm an answer before a bridge exists and a CallSession can be registered.
PRE_REGISTRATION_TTL = 300
MAX_PRE_REGISTRATION_ANSWERS = 4096
_answer_clock = time.monotonic


# ARI can finish the file or report the terminal cause after the call was persisted.
GREETING_RELEASE_TTL = 60
PERSISTED_HANGUP_TTL = 120
MAX_RELEASE_OBSERVATIONS = 1024
MAX_ONESHOT_RUNTIME = 128
MAX_ONESHOT_OBSERVATIONS = 2048
ONESHOT_RETIRED_TTL = 30
_release_clock = time.monotonic

# A hung-up call's live transcript stays readable briefly for the final flush.
TRANSCRIPT_TERMINAL_TTL = 30
MAX_HELD_TRANSCRIPTS = 256
_ROUTE_ROLES = ("stt", "llm", "tts")
_ACTIVITY_STATES = {"greeting", "listening", "processing", "speaking"}


def _iso(value):
    if isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
        try:
            return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            pass
    return None


def route_roles(fields: dict) -> Dict[str, str]:
    """Where each conversational role runs for a public route projection."""
    if fields.get("kind") == "provider":
        role = "local" if fields.get("provider_kind") == "local" else "provider"
        return {name: role for name in _ROUTE_ROLES}
    if fields.get("kind") == "pipeline":
        local = set(fields.get("local_components") or ())
        # Unrecognized adapters are not claimed as cloud.
        other = "cloud" if fields.get("mode") in {"pipeline", "hybrid", "fully_local"} else "none"
        return {name: "local" if name in local else other for name in _ROUTE_ROLES}
    return {name: "none" for name in _ROUTE_ROLES}


def public_route(route) -> tuple[dict, Dict[str, str]]:
    fields = route.public_fields()
    roles = route_roles(fields)
    fields["local_components"] = [name for name in _ROUTE_ROLES if roles[name] == "local"]
    return fields, roles


def _last_activity(conversation, conversation_at, tts_playing, tts_started, tts_ended):
    if tts_playing:
        state, times = "speaking", (tts_started,)
    else:
        state, times = conversation, (conversation_at, tts_ended)
    if state not in _ACTIVITY_STATES:
        return None
    times = [value for value in times if isinstance(value, (int, float)) and math.isfinite(value) and value > 0]
    return {"state": state, "at": _iso(max(times)) if times else None}


@dataclass
class _GreetingPlayback:
    playback: PlaybackRef
    record_id: str
    stream: object
    expires: float
    phase: str = "playing"


@dataclass(frozen=True)
class PersistedHangup:
    call_id: str
    record_id: str
    saved_at: float
    elapsed_ms: int

    @property
    def expires(self):
        return self.saved_at + PERSISTED_HANGUP_TTL

    def observed_at_ms(self):
        return self.elapsed_ms + round((_release_clock() - self.saved_at) * 1000)


def _expire_release_evidence(entries, now):
    # Entries are ordered by insertion, all with the same lifetime in each map.
    while entries and next(iter(entries.values())).expires <= now:
        entries.popitem(last=False)


class SessionStore:
    """
    Thread-safe store for call sessions and playback references.
    
    Enforces key invariants:
    - Canonical call_id == caller_channel_id
    - A call has two channel entries (caller/local), both share call_id
    - Gating is token/refcount-based per call
    - All operations are atomic
    """
    
    def __init__(self):
        from .pbx_selftest import SelfTests
        self.pbx_selftests = SelfTests()

        # Core session storage
        self._sessions_by_call_id: Dict[str, CallSession] = {}
        self._sessions_by_channel_id: Dict[str, CallSession] = {}
        self._playbacks: Dict[str, PlaybackRef] = {}
        self._provider_sessions: Dict[str, ProviderSession] = {}
        
        self._oneshots = {}
        self._oneshot_retired = OrderedDict()
        self._oneshot_recovery_due = OrderedDict()
        self._phone_call = None
        self._pre_registration_answers: OrderedDict[str, float] = OrderedDict()

        self._greeting_playbacks: OrderedDict[str, _GreetingPlayback] = OrderedDict()
        self._persisted_hangups: OrderedDict[str, PersistedHangup] = OrderedDict()
        self._held_transcripts: OrderedDict[tuple, tuple] = OrderedDict()

        # Thread safety
        self._lock = asyncio.Lock()
        self._topology_reference_key = secrets.token_bytes(32)
        
        logger.info("SessionStore initialized")
    
    def _oneshot_available(self, call_id):
        now = time.monotonic()
        while (
            self._oneshot_retired and next(iter(self._oneshot_retired.values())) <= now
        ):
            self._oneshot_retired.popitem(last=False)
        return call_id not in self._oneshot_retired and (
            call_id in self._oneshots or len(self._oneshots) < MAX_ONESHOT_RUNTIME
        )

    async def claim_oneshot_start(self, call_id):
        async with self._lock:
            if not self._oneshot_available(call_id):
                return None
            state = self._oneshots.setdefault(call_id, {})
            if (
                state.get("start_token")
                or state.get("terminal")
                or state.get("answered")
            ):
                return None
            token = object()
            state["start_token"] = token
            return token

    async def end_oneshot_start(self, call_id, token):
        async with self._lock:
            state = self._oneshots.get(call_id)
            if state is not None and state.get("start_token") is token:
                state.pop("start_token")
                if not state:
                    self._oneshots.pop(call_id)

    async def update_oneshot(self, call_id, *, token=None, **fields):
        allowed = {"originated", "override", "answered", "cap", "outcome", "terminal"}
        if not set(fields) <= allowed:
            raise ValueError("Unknown one-shot runtime field")
        async with self._lock:
            if not self._oneshot_available(call_id):
                return False
            state = self._oneshots.get(call_id)
            if token is not None and (
                state is None or state.get("start_token") is not token
            ):
                return False
            state = self._oneshots.setdefault(call_id, {})
            for key, value in fields.items():
                state[key] = deepcopy(value) if key == "override" else value
            return True

    async def oneshot(self, call_id):
        async with self._lock:
            state = self._oneshots.get(call_id)
            if state is None:
                return None
            return {
                key: deepcopy(value) if key == "override" else value
                for key, value in state.items()
            }

    async def oneshot_items(self, field):
        async with self._lock:
            return [
                (key, deepcopy(value[field]) if field == "override" else value[field])
                for key, value in self._oneshots.items()
                if value.get(field) is not None
            ]

    async def pop_oneshot(self, call_id):
        async with self._lock:
            state = self._oneshots.pop(call_id, None)
            if state is None:
                return None
            self._oneshot_retired[call_id] = time.monotonic() + ONESHOT_RETIRED_TTL
            self._oneshot_retired.move_to_end(call_id)
            while len(self._oneshot_retired) > MAX_ONESHOT_OBSERVATIONS:
                self._oneshot_retired.popitem(last=False)
            return state

    async def retire_oneshot_text(self, call_id):
        async with self._lock:
            state = self._oneshots.get(call_id)
            if state is not None:
                state.pop("override", None)
                if not state:
                    self._oneshots.pop(call_id)

    async def replace_oneshot_cap(self, call_id, task):
        async with self._lock:
            state = self._oneshots.get(call_id)
            if state is None or call_id in self._oneshot_retired:
                return task
            previous = state.get("cap")
            state["cap"] = task
            return previous

    async def retry_oneshot_terminal(self, call_id, outcome, channel_id):
        async with self._lock:
            if (
                call_id not in self._oneshots
                and len(self._oneshots) >= MAX_ONESHOT_RUNTIME
            ):
                return False
            self._oneshot_retired.pop(call_id, None)
            self._oneshots[call_id] = {"terminal": (outcome, channel_id)}
            return True

    async def clear_oneshots(self):
        async with self._lock:
            states = list(self._oneshots.values())
            self._oneshots.clear()
            self._oneshot_retired.clear()
            self._oneshot_recovery_due.clear()
            return states

    async def claim_oneshot_recovery(self, attempts, now):
        async with self._lock:
            eligible = []
            for attempt in attempts:
                if self._oneshot_recovery_due.get(attempt, 0) <= now:
                    eligible.append(attempt)
                    self._oneshot_recovery_due[attempt] = now + 30
                    self._oneshot_recovery_due.move_to_end(attempt)
            while len(self._oneshot_recovery_due) > MAX_ONESHOT_OBSERVATIONS:
                self._oneshot_recovery_due.popitem(last=False)
            return set(eligible)

    async def claim_phone(self, state):
        """Reserve the single authenticated operator-call slot before the first ARI await."""
        async with self._lock:
            if self._phone_call is None:
                self._phone_call = state
                return "claimed"
            return "duplicate" if self._phone_call.call_id == state.call_id else "busy"

    async def phone(self, call_id=None):
        async with self._lock:
            state = self._phone_call
            return state if state and (call_id is None or state.call_id == call_id) else None

    async def release_phone(self, state):
        async with self._lock:
            if self._phone_call is state:
                self._phone_call = None

    async def observe_greeting_release(self, event: dict, stream: object) -> Optional[str]:
        """Return the exact history row only for a complete sequence on one ARI stream."""
        async with self._lock:
            now = _release_clock()
            active = self._greeting_playbacks
            _expire_release_evidence(active, now)
            kind = event.get("type")
            playback = event.get("playback") or {}
            if kind in ("PlaybackStarted", "PlaybackFinished"):
                target, pid = playback.get("target_uri"), playback.get("id")
                if not isinstance(target, str) or not target.startswith("channel:") or not isinstance(pid, str) or not pid:
                    return None
                channel = target.removeprefix("channel:")
            else:
                channel = (event.get("channel") or {}).get("id")

            if kind == "StasisStart":
                active.pop(channel, None)
                if channel not in self._sessions_by_channel_id:
                    self._persisted_hangups.pop(channel, None)
                return None

            if kind == "PlaybackStarted":
                active.pop(channel, None)
                ref = self._playbacks.get(pid)
                owner = self._sessions_by_channel_id.get(channel)
                if (playback.get("state") == "playing" and ref and owner
                        and ref.stage_event == "greeting_audio_first_sent"
                        and ref.owner_record_id == owner.history_record_id
                        and ref.channel_id == channel == owner.caller_channel_id
                        and ref.call_id == owner.call_id):
                    if len(active) >= MAX_RELEASE_OBSERVATIONS:
                        active.popitem(last=False)
                    active[channel] = _GreetingPlayback(ref, owner.history_record_id, stream, now + GREETING_RELEASE_TTL)
                return None

            current = active.get(channel)
            if current is None:
                return None
            if current.stream is not stream or current.playback.cancel_cleanup_pending:
                active.pop(channel)
            elif kind == "PlaybackFinished" and current.playback.playback_id == pid:
                if current.phase == "releasing" and playback.get("state") == "failed":
                    current.phase = "interrupted"
                else:
                    active.pop(channel)
            elif kind == "ChannelHangupRequest" and current.phase == "playing":
                current.phase = "releasing"
            elif kind == "ChannelDestroyed":
                active.pop(channel)
                if current.phase == "interrupted":
                    return current.record_id
            return None

    async def remember_persisted_hangup(self, session: CallSession) -> None:
        """Keep a bounded clock and row ID for terminal ARI events after teardown."""
        async with self._lock:
            channel = session.caller_channel_id
            if self._sessions_by_channel_id.get(channel) is not session:
                return
            recent = self._persisted_hangups
            now = _release_clock()
            _expire_release_evidence(recent, now)
            recent.pop(channel, None)
            if len(recent) >= MAX_RELEASE_OBSERVATIONS:
                recent.popitem(last=False)
            recent[channel] = PersistedHangup(session.history_call_id or session.call_id, session.history_record_id, now,
                                              session.stage_events.elapsed_ms())

    async def hangup_owner(self, channel: str) -> tuple[Optional[CallSession], Optional[PersistedHangup]]:
        """Read current ownership and its post-cleanup clock in the same critical section."""
        async with self._lock:
            _expire_release_evidence(self._persisted_hangups, _release_clock())
            return self._sessions_by_channel_id.get(channel), self._persisted_hangups.get(channel)

    async def note_pre_registration_answer(self, call_id: str) -> None:
        """Keep only confirmed answers until registration or early teardown."""
        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if session is not None:
                session.stage_events.mark("caller_answered", source="asterisk")
                return
            pending = self._pre_registration_answers
            now = _answer_clock()
            while pending and next(iter(pending.values())) <= now:
                pending.popitem(last=False)
            if call_id not in pending:
                if len(pending) >= MAX_PRE_REGISTRATION_ANSWERS:
                    pending.popitem(last=False)
                pending[call_id] = now + PRE_REGISTRATION_TTL

    async def take_pre_registration_answer(self, call_id: str) -> bool:
        async with self._lock:
            return self._pre_registration_answers.pop(call_id, 0) > _answer_clock()

    async def upsert_call(
        self, session: CallSession, *, require_current: bool = False, require_unclaimed: bool = False,
    ) -> bool:
        """Add or update a call session atomically."""
        async with self._lock:
            current = self._sessions_by_call_id.get(session.call_id)
            # Two caller setups can both see an empty store before awaiting ARI.
            # Claim under the lock before consuming any answer or hangup evidence.
            if require_unclaimed and current is not None and current is not session:
                session.retire_caller_access()
                session.retire_resamplers()
                return False
            # Late saves must not resurrect a removed or superseded conversation.
            if current is not session and session.resamplers is None:
                return False
            if require_current and (
                current is not session
                or session.cleanup_in_progress or session.cleanup_completed
            ):
                return False
            if self._pre_registration_answers and self._pre_registration_answers.pop(session.call_id, 0) > _answer_clock():
                session.stage_events.mark("caller_answered", source="asterisk")
            if self._sessions_by_channel_id.get(session.caller_channel_id) is not session:
                self._greeting_playbacks.pop(session.caller_channel_id, None)
                self._persisted_hangups.pop(session.caller_channel_id, None)
            if current is not None and current is not session:
                current.retire_caller_access()
                current.retire_resamplers()
            # Store by call_id (canonical)
            self._sessions_by_call_id[session.call_id] = session
            
            # Store by caller_channel_id
            self._sessions_by_channel_id[session.caller_channel_id] = session
            
            # Store by local_channel_id if present
            if session.local_channel_id:
                self._sessions_by_channel_id[session.local_channel_id] = session
            
            # Store by external_media_id if present
            if session.external_media_id:
                self._sessions_by_channel_id[session.external_media_id] = session
            
            # Store by audiosocket_channel_id if present
            if session.audiosocket_channel_id:
                self._sessions_by_channel_id[session.audiosocket_channel_id] = session

            # Neutral media index covers WebSocket immediately and lets existing
            # transports migrate without teaching every caller another lookup.
            if session.media_channel_id:
                self._sessions_by_channel_id[session.media_channel_id] = session
            
            logger.debug("Call session upserted",
                        call_id=session.call_id,
                        caller_channel_id=session.caller_channel_id,
                        local_channel_id=session.local_channel_id)
            return True
    
    async def get_by_call_id(self, call_id: str) -> Optional[CallSession]:
        """Get session by canonical call_id."""
        async with self._lock:
            return self._sessions_by_call_id.get(call_id)

    def is_current_call(self, session: CallSession) -> bool:
        """Synchronous ownership check for playback callbacks on the store's event loop."""
        return (
            self._sessions_by_call_id.get(session.call_id) is session
            and not session.cleanup_in_progress
            and not session.cleanup_completed
        )

    async def update_tool_session(self, session: CallSession, values: dict) -> bool:
        """Mutate the captured tool owner without re-registering a retired session."""
        async with self._lock:
            if self._sessions_by_call_id.get(session.call_id) is not session:
                return False
            for key, value in values.items():
                setattr(session, key, value)
            return True

    async def arm_completion(
        self, session: CallSession, selected: dict, *, turn_check: Optional[Callable[[], bool]] = None,
    ) -> bool:
        async with self._lock:
            if turn_check is not None and not turn_check():
                return False
            action = session.current_action or {}
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or getattr(session, "transfer_active", False) or getattr(session, "transfer_state", None)
                    or session.transfer_destination or session.pending_deferred_transfer
                    or (isinstance(action, dict) and action.get("type") in {
                        "transfer", "attended_transfer", "predial_transfer", "voicemail"})):
                return False
            if not session.completion_action or session.completion_reserved is False:
                session.completion_action = selected
            session.completion_reserved = True
            session.cleanup_after_tts = True
            return True

    async def release_failed_completion(self, session: CallSession) -> bool:
        """Release only a still-owned, definitively failed terminal request."""
        async with self._lock:
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or session.handoff_action_id or getattr(session, "transfer_active", False)
                    or session.pending_deferred_transfer):
                return False
            session.completion_reserved = False
            session.cleanup_after_tts = False
            if session.completion_action:
                session.completion_action["terminal_result"] = "hangup_failed"
            return True

    async def store_deferred_transfer(self, session: CallSession, action: dict) -> str:
        async with self._lock:
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or getattr(session, "transfer_active", False) or session.handoff_action_id
                    or (session.completion_action and session.completion_reserved is not False)
                    or not recovery_input_matches(session, action.get("_recovery_fence"))):
                return "owned"
            pending = session.pending_deferred_transfer or {}
            if pending:
                same = all(str(pending.get(key) or "") == str(action.get(key) or "")
                           for key in ("transfer_type", "target", "dialplan_context", "source_tool",
                                       "commit_tool", "destination_key"))
                if (same and pending.get("id") == action.get("id")
                        and pending.get("_preparing") is True and action.get("_preparing") is False):
                    session.pending_deferred_transfer = {**pending, **action}
                    return "updated"
                return "duplicate" if same else "conflict"
            session.revoke_caller_access()
            session.pending_deferred_transfer = dict(action)
            return "armed"

    async def cancel_deferred_transfer(self, session: CallSession, expected_id: str, *, on_cancel=None) -> bool:
        async with self._lock:
            pending = session.pending_deferred_transfer or {}
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or session.handoff_action_id or getattr(session, "transfer_active", False)
                    or pending.get("id") != expected_id):
                return False
            if on_cancel is not None:
                on_cancel()  # Synchronous ownership transfer before the routing slot is cleared.
            session.current_action = None
            session.pending_deferred_transfer = None
            session.transfer_context = None
            session.audio_capture_enabled = not bool(session.tts_tokens)
            return True

    async def update_deferred_predial(self, session: CallSession, expected_id: str, values: dict, *, begin=False) -> bool:
        """Fence predial preparation/publication against cancellation and re-entry."""
        async with self._lock:
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or (session.pending_deferred_transfer or {}).get("id") != expected_id
                    or session.handoff_action_id or getattr(session, "transfer_active", False)):
                return False
            if begin:
                session.current_action = dict(values)
            else:
                if (session.current_action or {}).get("deferred_action_id") != expected_id:
                    return False
                session.current_action.update(values)
            return True

    async def retire_failed_predial(self, session: CallSession, expected_id: str) -> None:
        async with self._lock:
            action = session.current_action or {}
            if (self._sessions_by_call_id.get(session.call_id) is session
                    and action.get("type") == "predial_transfer"
                    and action.get("deferred_action_id") == expected_id
                    and not action.get("predial_channel_id") and not action.get("bridged")):
                session.current_action = None

    async def claim_dialplan_handoff(self, session: CallSession, changes: dict, action_id: str,
                                     *, expected_deferred_id: Optional[str] = None, expected_completion_action: Optional[dict] = None) -> bool:
        async with self._lock:
            action = session.current_action or {}
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or getattr(session, "transfer_active", False) or getattr(session, "transfer_state", None)
                    or session.transfer_destination
                    or (session.completion_action and session.completion_reserved is not False and session.completion_action is not expected_completion_action)
                    or ((session.pending_deferred_transfer or {}).get("id") != expected_deferred_id)
                    or not recovery_input_matches(session, (session.pending_deferred_transfer or {}).get("_recovery_fence"))
                    or (isinstance(action, dict) and action.get("type") in {
                        "attended_transfer", "predial_transfer", "blind_transfer", "queue_transfer", "ring_group_transfer", "voicemail"})):
                return False
            for name, value in changes.items():
                setattr(session, name, value)
            session.revoke_caller_access()
            session.handoff_action_id = action_id
            return True

    async def owns_dialplan_handoff(self, session: CallSession, action_id: str,
                                    *, expected_deferred_id: Optional[str] = None, expected_completion_action: Optional[dict] = None) -> bool:
        async with self._lock:
            return (self._sessions_by_call_id.get(session.call_id) is session
                    and not session.cleanup_in_progress and not session.cleanup_completed
                    and session.handoff_action_id == action_id
                    and (not session.completion_action or session.completion_reserved is False or session.completion_action is expected_completion_action)
                    and bool(getattr(session, "transfer_active", False))
                    and recovery_input_matches(session, (session.pending_deferred_transfer or {}).get("_recovery_fence"))
                    and (session.pending_deferred_transfer or {}).get("id") == expected_deferred_id)

    async def restore_dialplan_handoff(self, session: CallSession, previous: dict, action_id: str) -> bool:
        async with self._lock:
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or session.handoff_action_id != action_id):
                return False
            for name, value in previous.items():
                setattr(session, name, value)
            session.handoff_action_id = None
            return True

    async def claim_no_input_transfer(self, session: CallSession, changes: dict) -> bool:
        return await self.claim_dialplan_handoff(session, changes, f"no-input:{session.conversation_id}")

    async def restore_no_input_transfer(self, session: CallSession, previous: dict) -> bool:
        return await self.restore_dialplan_handoff(session, previous, f"no-input:{session.conversation_id}")

    async def append_tool_call_if_active(self, call_id: str, record: dict, *, expected_session: Optional[CallSession] = None) -> bool:
        """Append history only while the call is registered, under one lock."""
        return await self.append_tool_call_and_bind_deferred_origin_if_active(
            call_id,
            record,
            expected_session=expected_session,
        )

    async def append_tool_call_and_bind_deferred_origin_if_active(
        self,
        call_id: str,
        record: dict,
        *,
        deferred_action_id: str = "",
        deferred_origin: Optional[dict] = None,
        stage_status: Optional[str] = None,
        expected_session: Optional[CallSession] = None,
    ) -> bool:
        """Append history and bind its deferred action origin atomically."""
        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if session is None or (expected_session is not None and session is not expected_session):
                return False
            if session.tool_calls is None:
                session.tool_calls = []
            session.tool_calls.append(record)
            invocation = record.get("tool_call_id")
            status = record.get("status")
            if invocation and stage_status in ("ok", "failed", "pending", "skipped", "unknown"):
                session.stage_events.tool_finished(invocation, stage_status)
            elif invocation and status in ("success", "failure", "failed", "error"):
                session.stage_events.tool_finished(invocation, "ok" if status == "success" else "failed")
            pending = getattr(session, "pending_deferred_transfer", None)
            if (
                deferred_action_id
                and isinstance(deferred_origin, dict)
                and isinstance(pending, dict)
                and pending.get("id") == deferred_action_id
                and not isinstance(pending.get("_tool_history_origin"), dict)
            ):
                # Duplicate provider invocations can return the same armed
                # action. Preserve the first invocation as its history owner.
                pending["_tool_history_origin"] = dict(deferred_origin)
            return True

    async def begin_human_request(self, session, channel, invocation=None):
        from uuid import uuid4
        import hashlib
        async with self._lock:
            if self._sessions_by_call_id.get(session.call_id) is not session or session.caller_channel_id != channel or session.cleanup_in_progress or session.cleanup_completed or session.routing_method == 'system_phone':
                return None
            key = hashlib.sha256(invocation.encode()).hexdigest() if isinstance(invocation,str) and 1<=len(invocation)<=256 else uuid4().hex
            prior = session.human_invocations.get(key)
            if prior is not None:
                return session.human_request if session.human_request and session.human_request['id']==prior else None
            if len(session.human_invocations)>=32:
                session.human_request=None
                return None
            request={'id':uuid4().hex,'phase':'unknown','target':None}
            session.human_invocations[key]=request['id']
            session.human_request=request
            return request

    async def finish_human_request(self, session, request, phase, target=None, *, authorize=None):
        import re
        if phase not in {'selected','no_destination_configured'}:return False
        if target is not None and (not isinstance(target,tuple) or len(target)!=2 or target[0] not in {'PJSIP','SIP'} or not isinstance(target[1],str) or not re.fullmatch('[0-9]{1,6}',target[1])):return False
        async with self._lock:
            if self._sessions_by_call_id.get(session.call_id) is not session or session.human_request is not request or session.cleanup_in_progress or session.cleanup_completed:return False
            if authorize is not None:
                authorize()  # Synchronous route check before publishing the PBX observation.
            session.human_request={**request,'phase':phase,'target':target}
            return True

    async def note_human_availability(self,session,channel,result,started):
        import re,math
        if type(started) not in (int,float) or not math.isfinite(started):return
        result=result if isinstance(result,dict) else {}
        raw=result.get('device_state_id')
        identity=raw if isinstance(raw,str) and re.fullmatch(r'(PJSIP|SIP)/[0-9]{1,6}',raw) else None
        records=result.get('device_states')
        records=records if isinstance(records,(list,tuple)) and len(records)<=32 else []
        native=[r for r in records if isinstance(r,dict) and r.get('role')=='native' and r.get('id')==identity]
        proof=result.get('status')=='success' and result.get('availability_source') in {'device_state','device_state+endpoint_channels'} and len(native)==1 and native[0].get('state') in {'NOT_INUSE','BUSY','INUSE','RINGING','RINGINUSE','ONHOLD'}
        state=native[0]['state'] if proof else 'unknown'
        async with self._lock:
            if self._sessions_by_call_id.get(session.call_id) is not session or session.caller_channel_id!=channel or session.cleanup_in_progress or session.cleanup_completed:return
            if identity is None:
                # An uncorrelatable failed read cannot keep old availability
                # alive. A later-started independent read still wins.
                for key,prior in session.human_availability.items():
                    if prior['at']<=started:session.human_availability[key]={'state':'unknown','at':started}
                return
            prior=session.human_availability.get(identity)
            if prior and prior['at']>started:return
            if prior and prior['at']==started and prior['state']!=state:state='unknown'
            if prior is None and len(session.human_availability)>=32:return
            session.human_availability[identity]={'state':state,'at':started}

    async def queue_callback_request(
        self, call_id, channel_id, expected_session, request, invocation=None
    ):
        from src.core.callback_requests import queued, PENDING, ERROR, Request
        import hashlib, json

        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if (
                session is None
                or session is not expected_session
                or not channel_id
                or session.caller_channel_id != channel_id
                or session.cleanup_in_progress
                or session.cleanup_completed
                or session.routing_method == "system_phone"
            ):
                return dict(ERROR)
            value = Request.model_validate(request).model_dump(mode="json")
            fingerprint = hashlib.sha256(
                json.dumps(value, sort_keys=True).encode()
            ).hexdigest()
            if invocation is not None and (
                not isinstance(invocation, str) or not 1 <= len(invocation) <= 200
            ):
                return dict(ERROR)
            previous = (
                session.callback_invocations.get(invocation) if invocation else None
            )
            if previous is not None:
                return dict(PENDING if previous == fingerprint else ERROR)
            if len(session.callback_invocations) >= 16:
                return dict(ERROR)
            session.callback_invocations[
                invocation or "generated:" + str(len(session.callback_invocations))
            ] = fingerprint
            if session.callback_request and all(
                session.callback_request.get(key) == value[key] for key in value
            ):
                return dict(PENDING)
            payload = queued(session, value)
            if session.callback_request:
                # Corrections before finalization remain one caller request.
                payload.update(
                    {
                        key: session.callback_request[key]
                        for key in ("_note_id", "_created_at")
                    }
                )
            session.callback_request = payload
            return dict(PENDING)

    async def update_call_metadata(
        self,
        call_id: str,
        field_name: str,
        value: Any,
        *,
        expected_session: Optional[CallSession] = None,
        check_access=None,
    ) -> Dict[str, Any]:
        """Atomically correct one explicitly allowed metadata field.

        The active-session lookup, lifecycle gate, policy check, size check, and
        mutation all happen under the same lock. A late tool result therefore
        cannot resurrect a removed call or race cleanup.
        """
        from src.core.call_metadata import (
            CallMetadataValidationError,
            MAX_CALL_METADATA_UPDATES,
            normalize_call_metadata_value,
            validate_call_metadata_document,
            validate_call_metadata_key,
        )

        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if check_access is not None:
                check_access()
            if session is None or (expected_session is not None and session is not expected_session):
                return {"status": "error", "message": "The call is no longer active."}
            if bool(getattr(session, "cleanup_in_progress", False)) or bool(
                getattr(session, "cleanup_completed", False)
            ):
                return {"status": "error", "message": "The call is ending; metadata can no longer be changed."}

            try:
                field = validate_call_metadata_key(field_name)
            except CallMetadataValidationError as exc:
                return {"status": "error", "message": str(exc)}
            policy = dict((getattr(session, "call_metadata_policy", {}) or {}).get(field) or {})
            if not policy or not bool(policy.get("correctable", False)):
                return {"status": "error", "message": f"'{field}' is not an allowed correctable field."}

            try:
                normalized = normalize_call_metadata_value(
                    value,
                    max_length=int(policy.get("max_length") or 1024),
                )
                current = dict(getattr(session, "call_metadata", {}) or {})
                previous = current.get(field)
                current[field] = normalized
                current = validate_call_metadata_document(current)
            except CallMetadataValidationError as exc:
                return {"status": "error", "message": str(exc)}

            if previous == normalized:
                return {
                    "status": "success",
                    "message": f"'{field}' already has that value.",
                    "field": field,
                    "changed": False,
                }

            session.call_metadata = current
            updates = list(getattr(session, "call_metadata_updates", []) or [])
            updates.append(
                {
                    "field": field,
                    "source": "agent_correction",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            # The values are bounded above; keep the audit bounded as well.
            session.call_metadata_updates = updates[-MAX_CALL_METADATA_UPDATES:]
            return {
                "status": "success",
                "message": f"Updated '{field}' for this call.",
                "field": field,
                "changed": True,
            }
    
    async def get_by_channel_id(self, channel_id: str) -> Optional[CallSession]:
        """Get session by any channel_id (caller, local, external_media)."""
        async with self._lock:
            return self._sessions_by_channel_id.get(channel_id)

    async def has_active_sessions_for_provider(self, provider_key: str) -> bool:
        """Return whether any active call is currently using provider_key."""
        async with self._lock:
            for session in self._sessions_by_call_id.values():
                if getattr(session, "provider_name", None) == provider_key:
                    return True
            return False
    
    async def remove_call(
        self, call_id: str, *, expected_session: Optional[CallSession] = None,
    ) -> Optional[CallSession]:
        """Remove a call session and all its channel mappings."""
        async with self._lock:
            if expected_session is not None and self._sessions_by_call_id.get(call_id) is not expected_session:
                return None
            session = self._sessions_by_call_id.pop(call_id, None)
            # Keep the independent cap for a primary transferred outside Stasis,
            # while retiring its frozen private text at session cleanup.
            state = self._oneshots.get(call_id)
            if state is not None:
                state.pop("override", None)
            if not session:
                return None
            
            session.retire_caller_access()
            # Direct expiry and terminal playback recovery can bypass Engine cleanup.
            session.retire_resamplers()
            if session.routing_method != "system_phone":
                session.transcript.mark_ended()
                self._held_transcripts[(call_id, session.created_at)] = (
                    session.agent_slug, session.effective_route, session.transcript)
                self._prune_held_transcripts(time.time())

            # Retire private volatile callback text with the owning call.
            session.human_request = None
            session.human_invocations.clear()
            session.human_availability.clear()
            session.callback_request = None
            session.callback_invocations.clear()

            # Remove all channel mappings
            self._sessions_by_channel_id.pop(session.caller_channel_id, None)
            if session.local_channel_id:
                self._sessions_by_channel_id.pop(session.local_channel_id, None)
            if session.external_media_id:
                self._sessions_by_channel_id.pop(session.external_media_id, None)
            if session.audiosocket_channel_id:
                self._sessions_by_channel_id.pop(session.audiosocket_channel_id, None)
            if session.media_channel_id:
                self._sessions_by_channel_id.pop(session.media_channel_id, None)
            
            logger.debug("Call session removed",
                        call_id=call_id,
                        caller_channel_id=session.caller_channel_id)
            
            return session
    
    async def set_gating_token(self, call_id: str, playback_id: str) -> bool:
        """Add a TTS gating token for a call."""
        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if not session:
                logger.warning("Cannot set gating token - call not found", 
                             call_id=call_id, playback_id=playback_id)
                return False

            already_present = playback_id in session.tts_tokens
            prior_count = int(getattr(session, "tts_active_count", 0) or 0)

            if not already_present:
                session.tts_token_generation += 1
                session.tts_token_generations[playback_id] = session.tts_token_generation
            session.tts_tokens.add(playback_id)
            # Invariant: active_count must match the token set size (idempotent under duplicate events).
            session.tts_active_count = len(session.tts_tokens)

            # Only apply "start" side effects on the 0->1 transition.
            if prior_count == 0 and session.tts_active_count > 0:
                session.tts_playing = True
                session.audio_capture_enabled = False
                # A local/file playback can follow provider audio. Its completion
                # must not inherit the previous Google response's drain clock.
                session.google_playback_drained_monotonic = 0.0
                session.google_output_emission_end_monotonic = 0.0
                session.google_output_interrupted = False
                # Record TTS start time for barge-in protection window
                session.tts_started_ts = time.time()

                # Update VAD state
                if session.vad_state:
                    session.vad_state["tts_playing"] = True
                    # Reset VAD buffers to prevent TTS bleed-through
                    session.vad_state["webrtc_speech_frames"] = 0
                    session.vad_state["webrtc_silence_frames"] = 0
                    session.vad_state["webrtc_last_decision"] = False
                    # ARCHITECT FIX: Reset both audio_buffer and frame_buffer
                    if "audio_buffer" in session.vad_state:
                        session.vad_state["audio_buffer"] = b""
                    if "frame_buffer" in session.vad_state:
                        session.vad_state["frame_buffer"] = b""
            else:
                # Ensure we remain gated when tokens exist (even if pre-state drifted).
                if session.tts_active_count > 0:
                    session.tts_playing = True
                    session.audio_capture_enabled = False
            
            logger.info("🔇 TTS GATING - Token added",
                       call_id=call_id,
                       playback_id=playback_id,
                       active_count=session.tts_active_count,
                       audio_capture_enabled=session.audio_capture_enabled,
                       tts_playing=session.tts_playing,
                       already_present=already_present)
            
            return True
    
    async def clear_gating_token(self, call_id: str, playback_id: str, *,
                                 expected_session: Optional[CallSession] = None,
                                 expected_generation: Optional[int] = None) -> bool:
        """Remove a TTS gating token for a call."""
        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if not session:
                logger.warning("Cannot clear gating token - call not found",
                             call_id=call_id, playback_id=playback_id)
                return False

            if expected_session is not None and session is not expected_session:
                return False
            if expected_generation is not None and (
                    playback_id not in session.tts_tokens
                    or session.tts_token_generations.get(playback_id, 0) != expected_generation):
                return False
            was_present = playback_id in session.tts_tokens
            prior_count = int(getattr(session, "tts_active_count", 0) or 0)

            session.tts_tokens.discard(playback_id)
            session.tts_token_generations.pop(playback_id, None)
            # Invariant: active_count must match the token set size (idempotent under duplicate events).
            session.tts_active_count = len(session.tts_tokens)

            # Only apply "end" side effects on the 1->0 transition.
            if prior_count > 0 and session.tts_active_count == 0:
                session.tts_playing = False
                session.audio_capture_enabled = True
                # Record TTS end time so the engine can guard a short post-TTS window
                try:
                    session.tts_ended_ts = time.time()
                    session.tts_ended_monotonic = time.monotonic()
                except Exception:
                    session.tts_ended_ts = 0.0

                # Update VAD state
                if session.vad_state:
                    session.vad_state["tts_playing"] = False
                    # ARCHITECT FIX: Reset both audio_buffer and frame_buffer
                    if "audio_buffer" in session.vad_state:
                        session.vad_state["audio_buffer"] = b""
                    if "frame_buffer" in session.vad_state:
                        session.vad_state["frame_buffer"] = b""
            else:
                # Ensure we remain gated if any tokens remain (even if pre-state drifted).
                if session.tts_active_count > 0:
                    session.tts_playing = True
                    session.audio_capture_enabled = False
            
            logger.info("🔊 TTS GATING - Token removed",
                       call_id=call_id,
                       playback_id=playback_id,
                       active_count=session.tts_active_count,
                       audio_capture_enabled=session.audio_capture_enabled,
                       tts_playing=session.tts_playing,
                       was_present=was_present)
            
            return True
    
    async def add_playback(self, playback_ref: PlaybackRef) -> None:
        """Add a playback reference."""
        async with self._lock:
            if playback_ref.stage_event == "greeting_audio_first_sent":
                owner = self._sessions_by_call_id.get(playback_ref.call_id)
                playback_ref.owner_record_id = owner.history_record_id if owner else None
            self._playbacks[playback_ref.playback_id] = playback_ref
            logger.debug("Playback reference added",
                        playback_id=playback_ref.playback_id,
                        call_id=playback_ref.call_id)
    
    async def pop_playback(self, playback_id: str) -> Optional[PlaybackRef]:
        """Remove and return a playback reference."""
        async with self._lock:
            playback_ref = self._playbacks.pop(playback_id, None)
            if playback_ref:
                logger.debug("Playback reference removed",
                           playback_id=playback_id,
                           call_id=playback_ref.call_id)
            return playback_ref
    
    async def get_playback(self, playback_id: str) -> Optional[PlaybackRef]:
        """Get a playback reference without removing it."""
        async with self._lock:
            return self._playbacks.get(playback_id)

    def snapshot_playbacks_for_call(self, call_id: str) -> Dict[str, PlaybackRef]:
        """Capture exact playback owners without yielding on the store's event loop."""
        return {pid: ref for pid, ref in self._playbacks.items() if ref.call_id == call_id}

    async def list_playbacks_for_call(self, call_id: str) -> List[str]:
        """List playback IDs associated with a given call_id."""
        async with self._lock:
            return [pid for pid, pref in self._playbacks.items() if pref.call_id == call_id]
    
    async def list_active_calls(self) -> List[str]:
        """Get list of active call IDs."""
        async with self._lock:
            return list(self._sessions_by_call_id.keys())
    
    async def pbx_alert_sessions(self):
        """Bounded exact current owners; never allocate a truncated healthy view."""
        async with self._lock:
            if len(self._sessions_by_call_id) > 500:
                return None
            return tuple(self._sessions_by_call_id.values())

    async def pbx_wait_details(
        self, monitor, subject, *, evidence_snapshot=None, **evidence
    ):
        """Project exact current wait ownership and identity under the store lock."""
        from .wait_details import project

        async with self._lock:
            sessions = (
                tuple(self._sessions_by_call_id.values())
                if len(self._sessions_by_call_id) <= 500
                else None
            )
            if evidence_snapshot is not None:
                evidence = evidence_snapshot()
            return project(sessions, monitor, subject, **evidence)

    async def get_all_sessions(self) -> List[CallSession]:
        """Get all active sessions."""
        async with self._lock:
            return list(self._sessions_by_call_id.values())

    async def count_active_outbound_calls(
        self,
        campaign_id: Optional[str] = None,
        *,
        excluding_attempt_ids: Optional[Set[str]] = None,
    ) -> int:
        """Count active outbound calls, optionally excluding attempts counted elsewhere."""
        excluded = {str(value) for value in (excluding_attempt_ids or set()) if str(value)}
        async with self._lock:
            count = 0
            for session in self._sessions_by_call_id.values():
                if not getattr(session, "is_outbound", False):
                    continue
                if campaign_id and getattr(session, "outbound_campaign_id", None) != campaign_id:
                    continue
                attempt_id = str(getattr(session, "outbound_attempt_id", None) or "").strip()
                if attempt_id and attempt_id in excluded:
                    continue
                count += 1
            return count
    
    def _reference(self, call_id, created_at) -> str:
        return hmac.new(self._topology_reference_key,
                        f"{call_id}\0{created_at}".encode(), hashlib.sha256).hexdigest()[:16]

    def _prune_held_transcripts(self, now: float) -> None:
        for key, (_, _, log) in list(self._held_transcripts.items()):
            if log.ended_at is None or now - log.ended_at > TRANSCRIPT_TERMINAL_TTL:
                self._held_transcripts.pop(key, None)
        while len(self._held_transcripts) > MAX_HELD_TRANSCRIPTS:
            self._held_transcripts.popitem(last=False)

    async def transcript_view(self, reference: str, after: int = 0, *, now: Optional[float] = None) -> Optional[dict]:
        """Copy one call's transcript slice by its public reference.

        Only the lookup and the copy run under the lock; the caller formats and
        serializes. Unknown, phone-gate and expired references return None.
        """
        now = time.time() if now is None else now
        async with self._lock:
            self._prune_held_transcripts(now)
            found = None
            for call_id, session in self._sessions_by_call_id.items():
                if session.routing_method != "system_phone" and self._reference(call_id, session.created_at) == reference:
                    found = (session.created_at, session.agent_slug, session.effective_route, session.transcript)
                    break
            if found is None:
                for (call_id, created_at), held in self._held_transcripts.items():
                    if self._reference(call_id, created_at) == reference:
                        found = (created_at, *held)
                        break
            if found is None:
                return None
            created_at, slug, route, log = found
            if log.ended_at is not None and now - log.ended_at > TRANSCRIPT_TERMINAL_TTL:
                return None
            piece = log.slice(after)
            meta = (log.capability, log.ended_at, log.history_record_id)
        capability, ended_at, record_id = meta
        fields, _ = public_route(route)
        state = "ended" if ended_at is not None else "live" if piece["last_seq"] else "waiting"
        return {"reference": reference, "state": state, "agent_slug": canonical_agent_slug(slug),
                "effective_route": fields, "started_at": _iso(created_at),
                "capability": capability if fields["kind"] != "unresolved" else "none",
                "history_record_id": record_id if state == "ended" else None, **piece}

    async def get_session_stats(self, pbx_observed_channels: int = 0) -> Dict[str, any]:
        """Internal IDs remain private to trusted consumers; topology is allowlisted."""
        async with self._lock:
            active_sessions = []
            topology = []
            agent_counts = {}
            ordinary_calls = 0
            for call_id, session in self._sessions_by_call_id.items():
                active_sessions.append({
                    "call_id": call_id, "provider": session.provider_name,
                    "pipeline": session.pipeline_name, "context": session.context_name,
                    "status": session.status, "conversation_state": session.conversation_state,
                })
                if session.routing_method == "system_phone":
                    continue
                ordinary_calls += 1
                slug = canonical_agent_slug(session.agent_slug)
                agent_counts[slug] = agent_counts.get(slug, 0) + 1
                if len(topology) < 256:
                    # Only immutable/scalar evidence is copied while locked. No
                    # agent lookup, config read, serialization or I/O here.
                    topology.append((call_id, session.created_at, slug, session.effective_route,
                                     session.routing_method, session.status, session.conversation_state,
                                     (session.conversation_state, session.conversation_state_at, session.tts_playing,
                                      session.tts_started_ts, session.tts_ended_ts)))
            stats = {
                "active_calls": len(self._sessions_by_call_id),
                "active_agent_calls": ordinary_calls,
                "active_playbacks": len(self._playbacks),
                "provider_sessions": len(self._provider_sessions),
                "sessions": active_sessions,
                "topology_sessions_truncated": ordinary_calls > len(topology),
                "topology_agent_counts": [{"agent_slug": slug, "count": count}
                                          for slug, count in agent_counts.items()],
            }
        observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        stats.update(pbx_observed_channels=pbx_observed_channels,
                     engine_admitted_sessions=stats["active_agent_calls"], observed_at=observed_at)
        rows = []
        for call_id, created_at, slug, route, routing, status, conversation, activity in topology:
            started_at = _iso(created_at)
            reference = self._reference(call_id, created_at)
            routing = routing if routing in {"ai_agent", "ai_context", "default"} else None
            status = status if status in {"initializing", "external_media_created", "websocket_media_connected",
                                          "connected", "audiosocket_channel_connected", "audiosocket_bound"} else "unknown"
            conversation = conversation if conversation in {"greeting", "listening", "processing", "speaking"} else "unknown"
            fields, roles = public_route(route)
            rows.append({"reference": reference, "agent_slug": slug,
                         "effective_route": fields, "routing_method": routing,
                         "started_at": started_at, "status": status,
                         "conversation_state": conversation, "observed_at": observed_at,
                         "route_roles": roles, "last_activity": _last_activity(*activity)})
        stats["topology_sessions"] = rows
        return stats

    async def cleanup_expired_sessions(self, max_age_seconds: float = 3600) -> int:
        """Clean up sessions older than max_age_seconds."""
        # First pass: identify expired calls while holding lock
        async with self._lock:
            current_time = time.time()
            expired_calls = [
                (call_id, session) for call_id, session in self._sessions_by_call_id.items()
                if current_time - session.created_at > max_age_seconds
            ]

        removed = 0
        for call_id, session in expired_calls:
            if await self.remove_call(call_id, expected_session=session) is not None:
                removed += 1
        if removed:
            logger.info("Cleaned up expired sessions", expired_count=removed)
        return removed
