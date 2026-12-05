"""
SessionStore - Centralized, atomic state management for call sessions.

This replaces the dict soup (active_calls, caller_channels, active_playbacks)
with a single, thread-safe store that enforces invariants.
"""

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Optional, Dict, Set, List
import structlog

from src.core.models import CallSession, PlaybackRef, ProviderSession, recovery_input_matches

logger = structlog.get_logger(__name__)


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
        # Core session storage
        self._sessions_by_call_id: Dict[str, CallSession] = {}
        self._sessions_by_channel_id: Dict[str, CallSession] = {}
        self._playbacks: Dict[str, PlaybackRef] = {}
        self._provider_sessions: Dict[str, ProviderSession] = {}
        
        # Thread safety
        self._lock = asyncio.Lock()
        
        logger.info("SessionStore initialized")
    
    async def upsert_call(self, session: CallSession, *, require_current: bool = False) -> bool:
        """Add or update a call session atomically."""
        async with self._lock:
            if require_current and (
                self._sessions_by_call_id.get(session.call_id) is not session
                or session.cleanup_in_progress or session.cleanup_completed
            ):
                return False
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

    async def update_tool_session(self, session: CallSession, values: dict) -> bool:
        """Mutate the captured tool owner without re-registering a retired session."""
        async with self._lock:
            if self._sessions_by_call_id.get(session.call_id) is not session:
                return False
            for key, value in values.items():
                setattr(session, key, value)
            return True

    async def arm_completion(self, session: CallSession, selected: dict) -> bool:
        async with self._lock:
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

    async def store_deferred_transfer(self, session: CallSession, action: dict) -> bool:
        async with self._lock:
            if (self._sessions_by_call_id.get(session.call_id) is not session
                    or session.cleanup_in_progress or session.cleanup_completed
                    or getattr(session, "transfer_active", False) or session.handoff_action_id
                    or (session.completion_action and session.completion_reserved is not False)
                    or not recovery_input_matches(session, action.get("_recovery_fence"))):
                return False
            pending = session.pending_deferred_transfer or {}
            if pending and pending.get("id") != action.get("id"):
                return False
            session.pending_deferred_transfer = {**pending, **action}
            return True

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

    async def update_call_metadata(
        self,
        call_id: str,
        field_name: str,
        value: Any,
        *,
        expected_session: Optional[CallSession] = None,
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
    
    async def remove_call(self, call_id: str) -> Optional[CallSession]:
        """Remove a call session and all its channel mappings."""
        async with self._lock:
            session = self._sessions_by_call_id.pop(call_id, None)
            if not session:
                return None
            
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
    
    async def clear_gating_token(self, call_id: str, playback_id: str) -> bool:
        """Remove a TTS gating token for a call."""
        async with self._lock:
            session = self._sessions_by_call_id.get(call_id)
            if not session:
                logger.warning("Cannot clear gating token - call not found",
                             call_id=call_id, playback_id=playback_id)
                return False

            was_present = playback_id in session.tts_tokens
            prior_count = int(getattr(session, "tts_active_count", 0) or 0)

            session.tts_tokens.discard(playback_id)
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

    async def list_playbacks_for_call(self, call_id: str) -> List[str]:
        """List playback IDs associated with a given call_id."""
        async with self._lock:
            return [pid for pid, pref in self._playbacks.items() if pref.call_id == call_id]
    
    async def list_active_calls(self) -> List[str]:
        """Get list of active call IDs."""
        async with self._lock:
            return list(self._sessions_by_call_id.keys())
    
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
    
    async def get_session_stats(self) -> Dict[str, any]:
        """Get statistics about active sessions including per-call details."""
        async with self._lock:
            # Build list of active call details for Admin UI topology
            active_sessions = []
            for call_id, session in self._sessions_by_call_id.items():
                active_sessions.append({
                    "call_id": call_id,
                    "provider": session.provider_name,
                    "pipeline": session.pipeline_name,
                    "context": session.context_name,
                    "status": session.status,
                    "conversation_state": session.conversation_state,
                })
            
            return {
                "active_calls": len(self._sessions_by_call_id),
                "active_playbacks": len(self._playbacks),
                "provider_sessions": len(self._provider_sessions),
                "sessions": active_sessions,
            }
    
    async def cleanup_expired_sessions(self, max_age_seconds: float = 3600) -> int:
        """Clean up sessions older than max_age_seconds."""
        # First pass: identify expired calls while holding lock
        async with self._lock:
            current_time = time.time()
            expired_calls = []
            
            for call_id, session in self._sessions_by_call_id.items():
                if current_time - session.created_at > max_age_seconds:
                    expired_calls.append(call_id)
        
        # Second pass: remove expired calls (each remove_call acquires its own lock)
        for call_id in expired_calls:
            await self.remove_call(call_id)
        
        if expired_calls:
            logger.info("Cleaned up expired sessions",
                       expired_count=len(expired_calls))
        
        return len(expired_calls)
