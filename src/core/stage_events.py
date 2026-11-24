"""Bounded, in-memory observations for a single call's diagnostic snapshot."""

import time
from typing import Callable, Literal

Source = Literal["engine", "provider", "asterisk"]
TransferState = Literal["requested", "pbx_accepted", "answered", "failed"]
HangupSide = Literal["caller", "agent", "pbx", "unknown"]


class StageRecorder:
    seen_caller_frame = False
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
        self._hangup = None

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
        elif event == "reply_audio_first_sent":
            self.seen_reply_audio = True
        elif event == "greeting_audio_first_sent":
            self.seen_greeting_audio = True
        return True

    def _tool(self, invocation_id: str) -> dict | None:
        row = self._tools.get(invocation_id)
        if row is None and len(self._tools) < 100:
            row = {"invocation_id": invocation_id, "name": None, "start_ms": None,
                   "end_ms": None, "status": None, "source": "engine"}
            self._tools[invocation_id] = row
        return row

    def tool_started(self, invocation_id: str, name: str) -> None:
        row = self._tool(invocation_id)
        if row is not None and row["start_ms"] is None and row["end_ms"] is None:
            row.update(name=name, start_ms=self._at_ms())

    def tool_finished(self, invocation_id: str, status: Literal["ok", "failed"]) -> None:
        row = self._tool(invocation_id)
        if row is not None and row["end_ms"] is None:
            row.update(status=status, end_ms=self._at_ms())

    def transfer(self, kind: str, state: TransferState, *, evidence: str, source: Source | None = None) -> None:
        if self._transfer is None:
            self._transfer = {"kind": kind, "observations": []}
        history = self._transfer["observations"]
        if any(item["kind"] == kind and item["state"] == state for item in history):
            return
        observation = {
            "kind": kind, "state": state, "evidence": evidence, "at_ms": self._at_ms(),
            "source": source or ("asterisk" if state in ("answered", "pbx_accepted") else "engine"),
        }
        history.append(observation)
        self._transfer.update(observation)

    def hangup(self, *, side: HangupSide, cause: str | None, source: Source) -> None:
        if self._hangup is None:
            self._hangup = {"side": side, "cause": cause, "source": source, "at_ms": self._at_ms()}

    def to_dict(self) -> dict:
        """Take a detached JSON snapshot after call processing finishes."""
        transfer = None
        if self._transfer:
            transfer = {**self._transfer, "observations": [o.copy() for o in self._transfer["observations"]]}
        return {
            "v": 1, "events": {key: row.copy() for key, row in self._events.items()},
            "tools": [row.copy() for row in self._tools.values()],
            "transfer": transfer, "hangup": self._hangup.copy() if self._hangup else None,
        }
