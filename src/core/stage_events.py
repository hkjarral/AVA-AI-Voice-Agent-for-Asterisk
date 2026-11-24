"""Bounded, in-memory observations for a single call's diagnostic snapshot."""

import time
from typing import Callable, Literal

Source = Literal["engine", "provider", "asterisk"]
TransferState = Literal["requested", "pbx_accepted", "answered", "failed"]
HangupSide = Literal["caller", "agent", "pbx", "unknown"]


class StageRecorder:
    seen_caller_frame = False
    seen_model_output = False
    seen_reply_audio = False
    seen_greeting_audio = False

    _event_names = frozenset({
        "session_registered", "greeting_audio_first_sent", "caller_frame_first_received",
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
        self._errors = {}
        self._tools_truncated = False

    def _at_ms(self) -> int:
        return int((self._clock() - self._origin) * 1000)

    def mark(self, event: str, *, source: Source, detail: str | None = None) -> bool:
        if event not in self._event_names or source not in ("engine", "provider", "asterisk"):
            raise ValueError("Unrecognised stage event or source")
        if event in self._events:
            return False
        self._events[event] = {"source": source, "detail": detail, "at_ms": self._at_ms()}
        if event == "caller_frame_first_received":
            self.seen_caller_frame = True
        elif event == "model_output_first":
            self.seen_model_output = True
        elif event == "reply_audio_first_sent":
            self.seen_reply_audio = True
        elif event == "greeting_audio_first_sent":
            self.seen_greeting_audio = True
        return True

    def pending_audio(self, purpose: str | None) -> str | None:
        if purpose == "greeting" and not self.seen_greeting_audio:
            return "greeting_audio_first_sent"
        if purpose == "model_reply" and not self.seen_reply_audio:
            return "reply_audio_first_sent"
        return None

    def audio_written(self, event: str, payload: bytes, encoding: str) -> bool:
        """Digital silence includes both signed zero codes in G.711."""
        if encoding in ("ulaw", "mulaw", "g711_ulaw", "pcmu"):
            silent = payload.count(0xFF) + payload.count(0x7F) == len(payload)
        elif encoding in ("alaw", "g711_alaw", "pcma"):
            silent = payload.count(0xD5) + payload.count(0x55) == len(payload)
        elif encoding in ("slin", "slin16", "linear16", "pcm16", "pcm16le"):
            silent = payload.count(0) == len(payload)
        else:
            return False
        if silent:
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
            row.update(name=name, start_ms=self._at_ms())

    def tool_finished(self, invocation_id: str, status: Literal["ok", "failed"]) -> None:
        row = self._tool(invocation_id)
        if row is not None and row["end_ms"] is None:
            row.update(status=status, end_ms=self._at_ms())

    def transfer(self, kind: str, state: TransferState, *, evidence: str,
                 source: Source | None = None, attempt_id: str | None = None) -> None:
        key = (kind, attempt_id)
        previous = self._transfer_attempts.get(key)
        if previous is None:
            if len(self._transfer_attempts) >= 100:
                return
            attempt = len(self._transfer_attempts) + 1
        else:
            attempt, old_state = previous
            # A delayed acknowledgment cannot undo a terminal outcome or restart
            # an attempt. A separately correlated request gets its own history.
            if old_state in ("failed", "answered") or state in ("requested", old_state):
                return
        self._transfer_attempts[key] = (attempt, state)
        observation = {
            "kind": kind, "state": state, "evidence": evidence, "at_ms": self._at_ms(),
            "source": source or ("asterisk" if state in ("answered", "pbx_accepted") else "engine"),
            "attempt": attempt,
        }
        if self._transfer is None:
            self._transfer = {"observations": []}
        self._transfer["observations"].append(observation)
        if attempt == len(self._transfer_attempts):
            self._transfer.update(observation)

    def hangup(self, *, side: HangupSide, cause: str | None, source: Source) -> None:
        if self._hangup is None:
            self._hangup = {"side": side, "cause": cause, "source": source, "at_ms": self._at_ms()}
        elif self._hangup["cause"] is None and cause and source == "asterisk" and side == "unknown":
            # ARI commonly delivers the numeric cause after accepting AVA's hangup.
            self._hangup.update(cause=cause, cause_source=source, cause_at_ms=self._at_ms())

    def record_error(self, stage: str, error_class: str, *, source: Source) -> None:
        if stage not in self._errors and error_class in ("authentication", "timeout", "provider_error", "transport_error"):
            self._errors[stage] = {"at_ms": self._at_ms(), "source": source, "error_class": error_class}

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
