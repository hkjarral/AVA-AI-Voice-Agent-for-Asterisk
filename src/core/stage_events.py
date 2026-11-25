"""Bounded, in-memory observations for a single call's diagnostic snapshot."""

import time
from typing import Callable, Literal

Source = Literal["engine", "provider", "asterisk"]
TransferState = Literal["requested", "pbx_accepted", "answered", "failed"]
HangupSide = Literal["ava", "remote", "unknown"]


def merge_hangup(prior, observed, *, terminal_cause=False):
    """Keep the strongest side evidence and the owning channel's final cause."""
    if not prior:
        return observed.copy()
    if prior["side"] in ("caller", "pbx", "agent"):
        return prior  # Recorded by the historical classifier. Preserve its evidence.
    precedence = {"unknown": 0, "remote": 1, "ava": 2}
    replace_side = precedence.get(observed["side"], 0) > precedence.get(prior["side"], 0)
    if (prior["side"] == observed["side"] == "unknown"
            and prior["source"] == "engine" and observed.get("cause")):
        replace_side = True
    result = (observed if replace_side else prior).copy()
    if result["side"] == "remote" and observed.get("during_greeting") is True and terminal_cause:
        result["during_greeting"] = True
    if observed.get("cause") and (terminal_cause or not prior.get("cause")):
        cause = observed
    elif prior.get("cause"):
        cause = prior
    else:
        return result
    if cause["cause"] != result.get("cause") or (
        replace_side and cause is prior and cause["source"] != result["source"]
    ):
        result.update(cause=cause["cause"], cause_source=cause.get("cause_source", cause["source"]),
                      cause_at_ms=cause.get("cause_at_ms", cause["at_ms"]))
    return result


class StageAudioChunk(bytes):
    """First provider chunk of a turn, carried through both existing media queues."""

    def __new__(cls, payload, purpose):
        obj = super().__new__(cls, payload)
        obj.stage_purpose = purpose
        obj.audio_item_key = getattr(payload, "audio_item_key", None)
        return obj


class StageRecorder:
    awaiting_provider_audio = True
    turn_purpose = None
    awaiting_turn_audio = True
    _queued_purpose = None
    seen_caller_frame = False
    seen_model_output = False
    seen_reply_audio = False
    seen_greeting_audio = False

    _event_names = frozenset({
        "session_registered", "caller_answered", "greeting_audio_first_sent", "caller_frame_first_received",
        "user_transcript_first_final", "model_output_first", "reply_audio_first_sent",
    })

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._origin = clock()
        self._events = {}
        self._tools = {}
        self._transfer = None
        self._transfer_attempts = {}
        self._hangup = None
        self._first_hangup_signal = None
        self.received_terminal_cause = False
        self._errors = {}
        self._tools_truncated = False

    def elapsed_ms(self) -> int:
        return int((self._clock() - self._origin) * 1000)

    def mark(self, event: str, *, source: Source, detail: str | None = None) -> bool:
        if event not in self._event_names or source not in ("engine", "provider", "asterisk"):
            raise ValueError("Unrecognised stage event or source")
        if event in self._events:
            return False
        self._events[event] = {"source": source, "detail": detail, "at_ms": self.elapsed_ms()}
        if event == "caller_frame_first_received":
            self.seen_caller_frame = True
        elif event == "model_output_first":
            self.seen_model_output = True
        elif event == "reply_audio_first_sent":
            self.seen_reply_audio = True
        elif event == "greeting_audio_first_sent":
            self.seen_greeting_audio = True
        return True

    def observe_provider_audio(self, event):
        if event.get("_handoff_real_audio", True):
            self.awaiting_provider_audio = False
            self.turn_purpose = event.get("stage_purpose")
            if self.turn_purpose == "model_reply" and not self.seen_model_output:
                self.mark("model_output_first", source="provider")

    def tag_turn_audio(self, payload):
        if self.awaiting_provider_audio:
            return payload
        self.awaiting_turn_audio = False
        purpose = self.turn_purpose
        if purpose == self._queued_purpose and not self.pending_audio(purpose):
            return payload
        self._queued_purpose = purpose
        return StageAudioChunk(payload, purpose)

    def pending_audio(self, purpose: str | None) -> str | None:
        if purpose == "greeting" and not self.seen_greeting_audio:
            return "greeting_audio_first_sent"
        if purpose == "model_reply" and not self.seen_reply_audio:
            return "reply_audio_first_sent"
        return None

    def current_audio_event(self):
        return None if self.awaiting_provider_audio else self.pending_audio(self.turn_purpose)

    @staticmethod
    def has_audio(payload: bytes, encoding: str, start: int = 0) -> bool:
        """Digital silence includes both signed zero codes in G.711."""
        size = len(payload) - start
        if size <= 0:
            return False
        if encoding in ("ulaw", "mulaw", "g711_ulaw", "pcmu"):
            silent = payload.count(0xFF, start) + payload.count(0x7F, start) == size
        elif encoding in ("alaw", "g711_alaw", "pcma"):
            silent = payload.count(0xD5, start) + payload.count(0x55, start) == size
        elif encoding in ("slin", "slin16", "linear16", "pcm16", "pcm16le"):
            silent = payload.count(0, start) == size
        else:
            return False
        return not silent

    def audio_written(self, event: str, payload: bytes, encoding: str, start: int = 0) -> bool:
        if not self.has_audio(payload, encoding, start):
            return False
        self.mark(event, source="engine")
        return True

    def _tool(self, invocation_id: str) -> dict | None:
        row = self._tools.get(invocation_id)
        if row is None and len(self._tools) < 100:
            row = {"invocation_id": invocation_id, "name": None, "start_ms": None,
                   "end_ms": None, "status": None, "source": "engine"}
            self._tools[invocation_id] = row
        if row is None:
            self._tools_truncated = True
        return row

    def tool_started(self, invocation_id: str, name: str) -> None:
        row = self._tool(invocation_id)
        if row is not None and row["start_ms"] is None and row["end_ms"] is None:
            row.update(name=name, start_ms=self.elapsed_ms())

    def tool_finished(self, invocation_id: str, status: Literal["ok", "failed", "pending", "skipped", "unknown"]) -> None:
        row = self._tool(invocation_id)
        if row is not None and row["end_ms"] is None:
            row.update(status=status, end_ms=self.elapsed_ms())

    def transfer(self, kind: str, state: TransferState, *, evidence: str,
                 source: Source | None = None, attempt_id: str | None = None,
                 outcome: Literal["unanswered"] | None = None) -> bool:
        """Record the observation and report whether it advanced the current attempt."""
        key = (kind, attempt_id)
        previous = self._transfer_attempts.get(key)
        if previous is None:
            if len(self._transfer_attempts) >= 100:
                return False
            attempt = len(self._transfer_attempts) + 1
        else:
            attempt, old_state = previous
            # A delayed acknowledgment cannot undo a terminal outcome or restart
            # an attempt. A separately correlated request gets its own history.
            if old_state in ("failed", "answered") or state in ("requested", old_state):
                return False
        self._transfer_attempts[key] = (attempt, state)
        observation = {
            "kind": kind, "state": state, "evidence": evidence, "at_ms": self.elapsed_ms(),
            "source": source or ("asterisk" if state in ("answered", "pbx_accepted") else "engine"),
            "attempt": attempt,
        }
        if outcome == "unanswered" and state == "failed":
            observation["outcome"] = outcome
        if self._transfer is None:
            self._transfer = {"observations": []}
        self._transfer["observations"].append(observation)
        if attempt == len(self._transfer_attempts):
            self._transfer.pop("outcome", None)
            self._transfer.update(observation)
            if state in ("pbx_accepted", "answered") and observation["source"] == "asterisk":
                # The requested transfer has actually handed the call off.
                self._hangup = merge_hangup(self._hangup, {
                    "side": "ava", "cause": None, "source": "engine", "at_ms": observation["at_ms"],
                })
            return True
        return False

    @property
    def hangup_observation(self):
        return self._hangup.copy() if self._hangup else None

    def note_hangup_signal(self, signal: Literal["ari_release", "ava_delete"]) -> bool:
        """Remember the first owning-leg release signal; only a DELETE issued first can claim AVA."""
        if self._first_hangup_signal is None:
            self._first_hangup_signal = signal
        return self._first_hangup_signal == "ava_delete"

    def hangup(self, *, side: HangupSide, cause: str | None, source: Source, terminal_cause=False, during_greeting=False) -> None:
        observation = {"side": side, "cause": cause, "source": source, "at_ms": self.elapsed_ms()}
        if during_greeting and terminal_cause and side == "remote" and source == "asterisk":
            observation["during_greeting"] = True
        self._hangup = merge_hangup(self._hangup, observation, terminal_cause=terminal_cause)
        if terminal_cause and cause:
            self.received_terminal_cause = True

    def record_error(self, stage: str, error_class: str, *, source: Source) -> None:
        if stage not in self._errors and error_class in ("authentication", "timeout", "provider_error", "transport_error"):
            self._errors[stage] = {"at_ms": self.elapsed_ms(), "source": source, "error_class": error_class}

    def error(self, stage: str, exc: Exception, *, source: Source = "provider") -> None:
        """Persist a classification only. Exception messages can contain caller data."""
        if stage in self._errors:
            return
        response = getattr(exc, "response", None)
        status = getattr(exc, "status_code", None) or getattr(exc, "status", None) or getattr(response, "status_code", None)
        if status in (401, 403):
            kind = "authentication"
        elif isinstance(exc, TimeoutError) or status in (408, 504):
            kind = "timeout"
        else:
            kind = "transport_error" if source == "engine" else "provider_error"
        self.record_error(stage, kind, source=source)

    def to_dict(self) -> dict:
        """Take a detached JSON snapshot after call processing finishes."""
        transfer = None
        if self._transfer:
            transfer = {**self._transfer, "observations": [o.copy() for o in self._transfer["observations"]]}
        return {
            **({"errors": {k: v.copy() for k, v in self._errors.items()}} if self._errors else {}),
            **({"tools_truncated": True} if self._tools_truncated else {}),
            "v": 1, "events": {key: row.copy() for key, row in self._events.items()},
            "tools": [row.copy() for row in self._tools.values()],
            "transfer": transfer, "hangup": self._hangup.copy() if self._hangup else None,
        }
