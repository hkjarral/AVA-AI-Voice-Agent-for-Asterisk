"""Provider-independent caller inactivity watchdog.

The watchdog owns timing only.  The engine supplies provider/pipeline-aware
callbacks for speaking an announcement and hanging up the caller channel.
Keeping those concerns separate makes the timer deterministic and easy to test.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

import structlog
from prometheus_client import Counter, Gauge
from .no_input_fallback import DEFAULT_TRANSFER_MESSAGE

logger = structlog.get_logger(__name__)

_NO_INPUT_EVENTS = Counter(
    "ai_agent_no_input_events_total",
    "Caller inactivity watchdog events",
    labelnames=("action",),
)
_NO_INPUT_ACTIVE = Gauge(
    "ai_agent_no_input_watchdogs_active",
    "Number of active caller inactivity watchdogs",
)

AnnouncementCallback = Callable[[str, str, str], Awaitable[bool]]
HangupCallback = Callable[[str], Awaitable[None]]
PauseCallback = Callable[[str], Awaitable[bool]]

_DEFAULT_CHECK_IN_MESSAGE = "Are you still there?"
_DEFAULT_FINAL_MESSAGE = "I still can't hear you, so I'll end the call now. Goodbye."
# Acoustic bursts alone are weaker evidence than a recognized caller turn.
# Keep a short recognition opportunity without letting fax CNG bursts refresh
# an entire inactivity window. Sustained speech remains protected without ASR.
_SUSTAINED_INPUT_SEC = 1.0


def _coerce_bool(value: Any, default: bool) -> bool:
    """Coerce common YAML/JSON boolean forms without truthy-string surprises."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    return default


def _coerce_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    """Return a finite in-range float or the policy default."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or parsed < minimum or parsed > maximum:
        return default
    return parsed


def _coerce_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    """Return an integral in-range value or the policy default."""
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or not parsed.is_integer():
        return default
    result = int(parsed)
    return result if minimum <= result <= maximum else default


def _coerce_message(value: Any, default: str) -> str:
    """Return a non-empty bounded announcement or its safe default."""
    if value is None:
        return default
    message = str(value).strip()
    return message if 0 < len(message) <= 500 else default


@dataclass(frozen=True)
class NoInputPolicy:
    enabled: bool = True
    inbound_enabled: bool = True
    outbound_enabled: bool = False
    initial_timeout_sec: float = 30.0
    grace_timeout_sec: float = 15.0
    max_check_ins: int = 1
    check_in_message: str = _DEFAULT_CHECK_IN_MESSAGE
    final_message: str = _DEFAULT_FINAL_MESSAGE
    timeout_action: str = "hangup"
    fallback_destination: str = ""

    @classmethod
    def from_mapping(cls, value: Optional[Mapping[str, Any]]) -> "NoInputPolicy":
        """Build a safe policy from merged global and per-agent values."""
        raw = dict(value or {})
        action = "transfer" if raw.get("timeout_action") == "transfer" else "hangup"
        destination = raw.get("fallback_destination")
        destination = destination.strip() if isinstance(destination, str) else ""
        return cls(
            enabled=_coerce_bool(raw.get("enabled", True), True),
            inbound_enabled=_coerce_bool(raw.get("inbound_enabled", True), True),
            outbound_enabled=_coerce_bool(raw.get("outbound_enabled", False), False),
            initial_timeout_sec=_coerce_float(raw.get("initial_timeout_sec", 30.0), 30.0, 1.0, 3600.0),
            grace_timeout_sec=_coerce_float(raw.get("grace_timeout_sec", 15.0), 15.0, 1.0, 3600.0),
            max_check_ins=_coerce_int(raw.get("max_check_ins", 1), 1, 0, 10),
            check_in_message=_coerce_message(raw.get("check_in_message"), _DEFAULT_CHECK_IN_MESSAGE),
            final_message=(
                _coerce_message(raw.get("transfer_message"), DEFAULT_TRANSFER_MESSAGE)
                if action == "transfer" else _coerce_message(raw.get("final_message"), _DEFAULT_FINAL_MESSAGE)
            ),
            timeout_action=action,
            fallback_destination=destination,
        )

    def applies_to(self, *, is_outbound: bool) -> bool:
        """Return whether this policy applies to the call direction."""
        if not self.enabled:
            return False
        return self.outbound_enabled if is_outbound else self.inbound_enabled


@dataclass
class _CallState:
    call_id: str
    policy: NoInputPolicy
    is_outbound: bool
    event: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional[asyncio.Task] = None
    ready: bool = False
    input_active: bool = False
    output_active: bool = False
    processing: bool = False
    protected_processing: bool = False
    suspended: bool = False
    self_announcement: bool = False
    terminal: bool = False
    phase: str = "waiting"
    check_ins: int = 0
    deadline: Optional[float] = None
    output_pause_remaining: Optional[float] = None
    input_pause_remaining: Optional[float] = None
    input_started_at: Optional[float] = None
    input_source: str = ""
    input_sequence: int = 0
    final_announced: bool = False
    # (last_activity_at, input_sequence) when the final timeout step began.
    finish_baseline: tuple = (0.0, 0)
    last_activity_at: float = field(default_factory=time.monotonic)
    last_activity_source: str = "call_start"


class NoInputWatchdog:
    """Per-call inactivity state machine using monotonic time."""

    def __init__(
        self,
        announce: AnnouncementCallback,
        hangup: HangupCallback,
        *,
        should_pause: Optional[PauseCallback] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize the watchdog with engine-owned speech and hangup callbacks."""
        self._announce = announce
        self._hangup = hangup
        self._should_pause = should_pause
        self._clock = clock
        self._states: Dict[str, _CallState] = {}

    def has_call(self, call_id: str) -> bool:
        """Return whether a call currently has a registered watchdog."""
        return call_id in self._states

    def snapshot(self, call_id: str) -> Optional[Dict[str, Any]]:
        """Return an observable copy of a call's watchdog state."""
        state = self._states.get(call_id)
        if not state:
            return None
        return {
            "ready": state.ready,
            "input_active": state.input_active,
            "output_active": state.output_active,
            "processing": state.processing,
            "suspended": state.suspended,
            "phase": state.phase,
            "check_ins": state.check_ins,
            "deadline": state.deadline,
            "last_activity_at": state.last_activity_at,
            "last_activity_source": state.last_activity_source,
            "input_source": state.input_source,
        }

    async def register(
        self,
        call_id: str,
        policy: NoInputPolicy,
        *,
        is_outbound: bool,
        owner_is_current: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> bool:
        """Replace prior state only while the registering call still owns it."""
        if owner_is_current is not None and not await owner_is_current():
            return False
        await self.stop(call_id)
        # Stopping a prior timer can await cancellation while cleanup or a
        # replacement admission wins. Do not register this retired owner.
        if owner_is_current is not None and not await owner_is_current():
            return False
        if not policy.applies_to(is_outbound=is_outbound):
            logger.info(
                "Caller inactivity watchdog disabled for call",
                call_id=call_id,
                is_outbound=is_outbound,
            )
            return False
        state = _CallState(call_id=call_id, policy=policy, is_outbound=is_outbound, last_activity_at=self._clock())
        self._states[call_id] = state
        state.task = asyncio.create_task(self._run(state), name=f"no-input-{call_id}")
        _NO_INPUT_ACTIVE.inc()
        logger.info(
            "Caller inactivity watchdog registered",
            call_id=call_id,
            is_outbound=is_outbound,
            initial_timeout_sec=policy.initial_timeout_sec,
            grace_timeout_sec=policy.grace_timeout_sec,
            max_check_ins=policy.max_check_ins,
        )
        return True

    async def stop(self, call_id: str) -> None:
        """Cancel and remove a call watchdog without leaking its gauge."""
        state = self._states.pop(call_id, None)
        if not state:
            return
        task = state.task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        _NO_INPUT_ACTIVE.dec()

    async def mark_ready(self, call_id: str) -> None:
        """Start inactivity timing after greeting/session setup completes."""
        state = self._states.get(call_id)
        if not state:
            return
        state.ready = True
        if not state.output_active and not state.processing and not state.suspended:
            self._reset_initial_deadline(state)
        self._wake(state)

    async def note_activity(self, call_id: str, source: str) -> None:
        """Reset inactivity state for authoritative caller activity."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        if not state.is_outbound and source == "asterisk:talk_detect_barge_in":
            # TALK_DETECT remains acoustic evidence while interrupting a prompt;
            # it must not bypass the short-burst policy during check-ins.
            await self.note_input_state(call_id, True, "asterisk:talk_detect")
            return
        state.last_activity_at = self._clock()
        state.last_activity_source = source
        state.input_pause_remaining = None
        state.final_announced = False
        state.check_ins = 0
        state.phase = "waiting"
        if state.ready and not state.output_active and not state.processing and not state.suspended:
            self._reset_initial_deadline(state)
        else:
            state.deadline = None
        _NO_INPUT_EVENTS.labels("caller_activity").inc()
        self._log_transition(state, "caller_activity", source)
        self._wake(state)

    async def note_processing(self, call_id: str, active: bool, *, preserve_on_output_end: bool = False) -> None:
        """Pause timing while the agent processes a caller turn."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        # Every admitted modular turn owns a completion, even if earlier
        # audio has already stopped and this turn never produces output.
        state.protected_processing = bool(active and preserve_on_output_end)
        changed = state.processing != bool(active)
        state.processing = bool(active)
        if active:
            state.deadline = None
        elif state.ready and not state.output_active and not state.suspended:
            if not self._resume_deferred_input(state):
                self._reset_initial_deadline(state)
        if changed:
            self._log_transition(state, "processing_pause" if active else "processing_resume")
        self._wake(state)

    async def finish_protected_processing(self, call_id: str) -> None:
        """Release a modular no-output turn without changing ordinary processing policy."""
        state = self._states.get(call_id)
        if state and state.protected_processing:
            await self.note_processing(call_id, False)

    async def note_input_state(self, call_id: str, active: bool, source: str) -> None:
        """Pause for acoustic input; short bursts resume the remaining budget."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        was_active = state.input_active
        # TALK_DETECT and provider VAD end events are not guaranteed to be paired
        # with a start event.  An unmatched/duplicate end must be a no-op: resetting
        # the deadline here can indefinitely postpone the post-check-in grace timeout.
        if bool(active) == was_active:
            return
        state.input_active = bool(active)
        if state.is_outbound:
            # Keep existing campaign behavior; qualify inbound changes first.
            if active:
                state.last_activity_at = self._clock()
                state.last_activity_source = source
                state.check_ins = 0
                state.phase = "waiting"
                state.deadline = None
            elif state.ready and not state.output_active and not state.processing and not state.suspended:
                self._reset_initial_deadline(state)
            self._log_transition(state, "input_pause" if active else "input_resume", source)
            self._wake(state)
            return
        if active:
            state.input_started_at = self._clock()
            state.input_source = source
            state.input_sequence += 1
            state.input_pause_remaining = (
                max(0.0, state.deadline - self._clock()) if state.deadline is not None else None
            )
            state.deadline = None
            self._log_transition(state, "input_pause", source)
        else:
            duration = max(0.0, self._clock() - (state.input_started_at if state.input_started_at is not None else self._clock()))
            state.input_started_at = None
            if duration >= _SUSTAINED_INPUT_SEC:
                await self.note_activity(call_id, source)
            elif self._can_count(state):
                if not self._resume_deferred_input(state) and state.deadline is None and not state.self_announcement:
                    self._reset_initial_deadline(state)
            else:
                self._log_transition(state, "input_resume_deferred", source)
        self._wake(state)

    async def note_agent_output_start(self, call_id: str) -> None:
        """Pause and preserve the current deadline during agent output."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        changed = not state.output_active
        if changed:
            state.output_pause_remaining = (
                max(0.0, float(state.deadline) - self._clock())
                if state.deadline is not None
                else None
            )
        state.output_active = True
        state.protected_processing = False
        state.processing = False
        state.deadline = None
        if changed:
            self._log_transition(state, "output_pause")
        self._wake(state)

    async def note_agent_output_end(
        self,
        call_id: str,
        *,
        reset_timer: bool = True,
        preserve_policy_state: bool = False,
    ) -> None:
        """Resume timing after agent output, optionally preserving remaining time."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        changed = state.output_active
        state.output_active = False
        if state.protected_processing and state.processing:
            # An old playback ending cannot complete a newer modular request.
            # A new output start, or explicit no-output turn completion, releases it.
            state.output_pause_remaining = None
            state.deadline = None
            self._wake(state)
            return
        state.processing = False
        if preserve_policy_state:
            state.output_pause_remaining = None
            self._wake(state)
            return
        if not state.self_announcement and reset_timer:
            state.check_ins = 0
            state.phase = "waiting"
            if state.ready and not state.suspended:
                self._reset_initial_deadline(state)
        elif not state.self_announcement and state.ready and not state.suspended:
            # Hosted full-agent platforms may synthesize a response to their own
            # silence pseudo-turn (for example ElevenLabs' "...").  That output
            # should pause AVA's caller-idle deadline while it is audible, but it
            # must not buy the hosted agent a fresh inactivity window.
            remaining = state.output_pause_remaining
            if state.input_active:
                if state.input_pause_remaining is None:
                    state.input_pause_remaining = remaining
                state.deadline = None
            elif not self._resume_deferred_input(state):
                if remaining is None:
                    self._reset_initial_deadline(state)
                else:
                    state.deadline = self._clock() + max(0.0, remaining)
        state.output_pause_remaining = None
        if changed:
            self._log_transition(state, "output_resume")
        self._wake(state)

    async def set_suspended(self, call_id: str, suspended: bool) -> None:
        """Suspend timing for transfer, hold, or other protected lifecycle states."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return
        changed = state.suspended != bool(suspended)
        state.suspended = bool(suspended)
        if state.suspended:
            state.deadline = None
        elif state.ready and not state.output_active and not state.processing:
            if not self._resume_deferred_input(state):
                self._reset_initial_deadline(state)
        if changed:
            self._log_transition(state, "policy_pause" if suspended else "policy_resume")
        self._wake(state)

    def _resume_deferred_input(self, state: _CallState) -> bool:
        """Resume a short burst's saved budget after another pause finishes."""
        remaining = state.input_pause_remaining
        if remaining is None:
            return False
        if state.input_active:
            state.deadline = None
            return True
        state.input_pause_remaining = None
        recognition_grace = min(1.0, state.policy.initial_timeout_sec, state.policy.grace_timeout_sec)
        state.deadline = self._clock() + max(recognition_grace, remaining)
        self._log_transition(state, "input_resume_remaining", state.input_source)
        return True

    def _log_transition(self, state: _CallState, transition: str, source: Optional[str] = None) -> None:
        """Bounded state diagnostics, never audio, transcripts, or per-frame logs."""
        logger.info(
            "Caller inactivity state changed", call_id=state.call_id, transition=transition,
            source=source or state.last_activity_source, phase=state.phase,
            ready=state.ready, input_active=state.input_active, output_active=state.output_active,
            processing=state.processing, suspended=state.suspended, check_ins=state.check_ins,
            remaining_sec=max(0.0, state.deadline - self._clock()) if state.deadline is not None else None,
        )

    def _wake(self, state: _CallState) -> None:
        """Wake the state machine after a state transition."""
        state.event.set()

    def _reset_initial_deadline(self, state: _CallState) -> None:
        """Set a fresh initial idle deadline from the monotonic clock."""
        state.deadline = self._clock() + state.policy.initial_timeout_sec
        state.input_pause_remaining = None
        state.final_announced = False
        self._log_transition(state, "timer_reset")

    def _can_count(self, state: _CallState) -> bool:
        """Return whether idle time may currently advance."""
        return bool(
            state.ready
            and not state.input_active
            and not state.output_active
            and not state.processing
            and not state.suspended
            and not state.terminal
        )

    async def _wait_for_change(self, state: _CallState, timeout: Optional[float] = None) -> bool:
        """Wait for a state change and report whether one beat the timeout."""
        state.event.clear()
        try:
            if timeout is None:
                await state.event.wait()
            else:
                await asyncio.wait_for(state.event.wait(), timeout=max(0.0, timeout))
            return True
        except asyncio.TimeoutError:
            return False

    async def _run(self, state: _CallState) -> None:
        """Drive check-in and terminal transitions for one call."""
        try:
            while self._states.get(state.call_id) is state and not state.terminal:
                if not self._can_count(state):
                    await self._wait_for_change(state)
                    continue

                if state.deadline is None:
                    self._reset_initial_deadline(state)
                changed = await self._wait_for_change(
                    state,
                    max(0.0, float(state.deadline or self._clock()) - self._clock()),
                )
                if changed or not self._can_count(state):
                    continue

                # Transfer/MOH state can be changed by a tool through SessionStore
                # without emitting a watchdog event. Re-check engine eligibility at
                # the deadline so a caller on hold never hears an inactivity prompt.
                if await self._paused_by_policy(state):
                    continue
                if state.event.is_set():
                    continue  # the caller, the agent or a tool did something during that lookup

                if state.phase == "grace" and state.check_ins >= state.policy.max_check_ins:
                    await self._finish_for_no_input(state)
                    continue

                if state.check_ins < state.policy.max_check_ins:
                    await self._perform_check_in(state)
                    continue

                await self._finish_for_no_input(state)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Caller inactivity watchdog failed", call_id=state.call_id, exc_info=True)
            _NO_INPUT_EVENTS.labels("watchdog_error").inc()
            if self._states.get(state.call_id) is state:
                self._states.pop(state.call_id, None)
                _NO_INPUT_ACTIVE.dec()

    async def _perform_check_in(self, state: _CallState) -> None:
        """Speak one check-in and enter the configured reply grace window."""
        activity_before = state.last_activity_at
        state.check_ins += 1
        state.phase = "announcing"
        state.deadline = None
        state.self_announcement = True
        _NO_INPUT_EVENTS.labels("check_in").inc()
        logger.info(
            "Caller inactivity check-in",
            call_id=state.call_id,
            attempt=state.check_ins,
            max_check_ins=state.policy.max_check_ins,
        )
        try:
            spoken = await self._announce(
                state.call_id,
                state.policy.check_in_message,
                "check_in",
            )
            if not spoken:
                _NO_INPUT_EVENTS.labels("announcement_failed").inc()
        except Exception:
            logger.error(
                "Caller inactivity check-in announcement failed",
                call_id=state.call_id,
                exc_info=True,
            )
            _NO_INPUT_EVENTS.labels("announcement_failed").inc()
        finally:
            state.self_announcement = False

        if state.last_activity_at > activity_before:
            state.check_ins = 0
            state.phase = "waiting"
            self._reset_initial_deadline(state)
            _NO_INPUT_EVENTS.labels("caller_resumed").inc()
            return

        state.output_active = False
        state.phase = "grace"
        state.deadline = self._clock() + state.policy.grace_timeout_sec
        if state.input_active:
            state.input_pause_remaining = state.policy.grace_timeout_sec

    async def _finish_for_no_input(self, state: _CallState) -> None:
        """Speak the terminal warning and attempt the engine-owned hangup."""
        state.finish_baseline = (state.last_activity_at, state.input_sequence)
        if state.policy.final_message and not state.final_announced:
            state.final_announced = True
            state.phase = "final_announcement"
            state.deadline = None
            state.self_announcement = True
            try:
                spoken = await self._announce(
                    state.call_id,
                    state.policy.final_message,
                    "final",
                )
                if not spoken:
                    _NO_INPUT_EVENTS.labels("announcement_failed").inc()
            except Exception:
                logger.error(
                    "Caller inactivity final announcement failed",
                    call_id=state.call_id,
                    exc_info=True,
                )
                _NO_INPUT_EVENTS.labels("announcement_failed").inc()
            finally:
                state.self_announcement = False

        # A caller who speaks during the final warning keeps the call alive.
        if self._resume_after_late_activity(state):
            return

        try:
            # The engine calls commit_timeout() once its own lookups allow the action.
            await self._hangup(state.call_id)
        except Exception:
            logger.error(
                "Caller inactivity hangup callback failed",
                call_id=state.call_id,
                exc_info=True,
            )
            _NO_INPUT_EVENTS.labels("watchdog_error").inc()
        if state.terminal:
            return
        if await self._paused_by_policy(state):
            # A transfer or hold that began during the last lookup keeps the timer for afterwards.
            state.output_active = False
            return
        if not self._resume_after_late_activity(state):
            self._commit(state)

    async def _paused_by_policy(self, state: _CallState) -> bool:
        """Restart the idle timer when a transfer, hold or similar state owns the call."""
        if not self._should_pause or not await self._should_pause(state.call_id):
            return False
        state.check_ins = 0
        state.phase = "waiting"
        self._reset_initial_deadline(state)
        _NO_INPUT_EVENTS.labels("policy_paused").inc()
        return True

    def commit_timeout(self, call_id: str) -> bool:
        """Make the timeout final, unless the caller did something since the final step began."""
        state = self._states.get(call_id)
        if not state or state.terminal:
            return True
        if self._caller_acted(state):
            return False
        self._commit(state)
        return True

    @staticmethod
    def _caller_acted(state: _CallState) -> bool:
        """Return whether the caller did anything since the final timeout step began."""
        activity_before, input_before = state.finish_baseline
        return (
            state.last_activity_at > activity_before
            or state.input_active
            or state.input_sequence != input_before
        )

    def _commit(self, state: _CallState) -> None:
        """Stop observing the call: its timeout action is going ahead."""
        state.terminal = True
        state.phase = state.policy.timeout_action
        _NO_INPUT_EVENTS.labels(state.policy.timeout_action).inc()
        logger.info("Caller inactivity timeout reached", call_id=state.call_id, action=state.policy.timeout_action)

    def _resume_after_late_activity(self, state: _CallState) -> bool:
        """Keep the call open when the caller acted during the final timeout step."""
        if state.last_activity_at > state.finish_baseline[0]:
            state.check_ins = 0
            state.phase = "waiting"
            state.output_active = False
            self._reset_initial_deadline(state)
            _NO_INPUT_EVENTS.labels("caller_resumed").inc()
            return True

        if self._caller_acted(state):
            # Give a brief caller response during the warning a full reply grace.
            # Do not repeat the warning/reset check-ins for unconfirmed bursts:
            # recurring fax tones must eventually exhaust this remaining budget.
            state.phase = "grace"
            state.output_active = False
            state.deadline = self._clock() + state.policy.grace_timeout_sec
            if state.input_active:
                state.input_pause_remaining = state.policy.grace_timeout_sec
            self._log_transition(state, "final_input_grace")
            return True
        return False
