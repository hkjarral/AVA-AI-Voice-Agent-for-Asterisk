"""Bounded, call-local live transcript kept beside the conversation history.

Only plain caller and AVA text is recorded. Tool and system messages stay in
``conversation_history`` (LLM context) and never enter this log. Everything here
is synchronous and in memory: callers run on the event loop and never await
while mutating, so no lock is needed inside the log itself.
"""
from __future__ import annotations

import time
from bisect import bisect_right
from typing import Any, Dict, List, Optional

CAPABILITIES = ("finals", "finals_lagged", "finals_no_corrections", "none")
_ROLES = {"user": "caller", "assistant": "ava"}


class TranscriptLog:
    """Entries keep call-local ``id``/``seq`` from 1. A changed entry keeps its
    ``id``, gets ``rev + 1`` and a new ``seq``, so delta readers see it again."""

    def __init__(self, max_messages: int = 500, max_bytes: int = 262144):
        self.max_messages = max_messages
        self.max_bytes = max_bytes
        self._entries: List[Dict[str, Any]] = []  # ordered by seq
        self._next_id = 1
        self._seq = 0
        self._bytes = 0
        self._dropped_seq = 0  # highest seq evicted by the caps
        self.truncated = False
        self.capability = "none"
        self.ended_at: Optional[float] = None
        self.history_record_id: Optional[str] = None

    @property
    def last_seq(self) -> int:
        return self._seq

    def append(self, role: str, text: str, *, final: bool = True, at: Optional[float] = None) -> Optional[int]:
        if role not in ("caller", "ava") or not isinstance(text, str) or not text.strip():
            return None
        self._seq += 1
        entry = {"id": self._next_id, "seq": self._seq, "rev": 0, "role": role, "text": text,
                 "at": time.time() if at is None else float(at), "final": bool(final),
                 "corrected": False, "interrupted": False}
        self._next_id += 1
        self._entries.append(entry)
        self._bytes += len(text.encode("utf-8", "replace"))
        self._enforce_caps()
        return entry["id"]

    def _reissue(self, entry: Dict[str, Any], **changes) -> None:
        self._entries.remove(entry)
        self._bytes -= len(entry["text"].encode("utf-8", "replace"))
        self._seq += 1
        updated = {**entry, **changes, "rev": entry["rev"] + 1, "seq": self._seq}
        self._entries.append(updated)
        self._bytes += len(updated["text"].encode("utf-8", "replace"))
        self._enforce_caps()

    def correct(self, entry_id: int, text: str) -> bool:
        entry = next((item for item in self._entries if item["id"] == entry_id), None)
        if entry is None or not isinstance(text, str) or not text.strip():
            return False
        self._reissue(entry, text=text, corrected=True)
        return True

    def mark_last_interrupted(self) -> bool:
        """Mark the newest AVA entry interrupted without rewriting its text."""
        entry = next((item for item in reversed(self._entries) if item["role"] == "ava"), None)
        if entry is None or entry["interrupted"]:
            return False
        self._reissue(entry, interrupted=True)
        return True

    def mark_ended(self, at: Optional[float] = None) -> None:
        if self.ended_at is None:
            self.ended_at = time.time() if at is None else float(at)

    def _enforce_caps(self) -> None:
        while len(self._entries) > 1 and (len(self._entries) > self.max_messages or self._bytes > self.max_bytes):
            dropped = self._entries.pop(0)
            self._bytes -= len(dropped["text"].encode("utf-8", "replace"))
            self._dropped_seq = max(self._dropped_seq, dropped["seq"])
            self.truncated = True

    def slice(self, after: int = 0, backfill: int = 200) -> Dict[str, Any]:
        """Copy what a reader needs. Entry values are immutable scalars, so
        shallow copies are safe to serialize after the caller drops its lock."""
        after = after if isinstance(after, int) and after > 0 else 0
        if after and self._dropped_seq <= after <= self._seq:
            start = bisect_right([entry["seq"] for entry in self._entries], after)
            entries, reset = self._entries[start:], False
        else:
            entries = self._entries[-backfill:] if backfill > 0 else []
            reset = bool(after) or len(self._entries) > len(entries) or self._dropped_seq > 0
        return {"messages": [dict(entry) for entry in entries], "reset": reset,
                "truncated": self.truncated, "last_seq": self._seq}


def append_history(session: Any, role: str, content: Any, *, history: Optional[list] = None,
                   final: bool = True, **extra) -> dict:
    """Append one conversation-history entry and, for plain caller/AVA text,
    the matching live transcript entry.

    ``history`` lets pipeline turns keep appending to their working copy of the
    history list before it is assigned back to the session.
    """
    extra.pop("timestamp", None)
    message = {"role": role, "content": content, "timestamp": time.time()}
    message.update(extra)
    target = history
    if target is None:
        target = getattr(session, "conversation_history", None)
        if target is None:
            target = []
            session.conversation_history = target
    target.append(message)
    transcript_role = _ROLES.get(role)
    log = getattr(session, "transcript", None)
    if transcript_role and isinstance(log, TranscriptLog) and isinstance(content, str) and content.strip():
        log.append(transcript_role, content, final=final, at=message["timestamp"])
    return message
