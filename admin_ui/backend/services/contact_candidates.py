"""Short-lived human contact choices for a verified chat conversation."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import re
import secrets
import string
import threading
import time

from services.chat_authority import ChatPrincipal
from services.credential_spans import credential_spans

TTL = 300
_MAX_CONVERSATIONS = 1024
_now = time.monotonic
_active = ContextVar("contact_lookup", default=None)
_lock = threading.Lock()


@dataclass(frozen=True)
class Candidate:
    handle: str
    name: str
    phone: str
    source: str
    observed_on: str | None
    match: str


@dataclass
class Choices:
    expires: float
    entries: tuple[Candidate, ...]
    selected: str | None = None
    complete: bool = True


# A restart invalidates all choices. The process never persists contact copies.
_pending: OrderedDict[tuple, Choices] = OrderedDict()


def _prune():
    while _pending and next(iter(_pending.values())).expires <= _now():
        _pending.popitem(last=False)


def _envelope(kind, fields, buttons=()):
    return {"kind": "card", "card": {"kind": kind, "fields": fields, "buttons": list(buttons)}}


class Lookup:
    def __init__(self, principal, conversation_id, human_text, thread_ts):
        self.principal = principal
        self.text = human_text
        self._choices = None
        self._key = None
        if (isinstance(principal, ChatPrincipal) and principal.on_behalf_of
                and principal.audience in {"direct", "call_content"}
                and principal.has("calls.read") and principal.has("calls.content")
                and (principal.group_id is None or principal.group_id == conversation_id)):
            self._key = (principal, conversation_id, thread_ts)

    def accepts(self, name):
        return self._key is not None and bool(re.search(
            r"(?<!\w)" + re.escape(name.casefold()) + r"(?!\w)", self.text.casefold()
        ))

    def publish(self, rows, name, limit, *, count=None):
        entries = []
        for label, phone, day, source in rows[:limit]:
            # Treat the stored name as a literal human label. Omit malformed labels.
            if not label.isprintable() or credential_spans(label, template=True):
                continue
            handle = "cc_" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(24))
            day = day if isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) else None
            match = "exact" if label.strip().casefold() == name.casefold() else "partial"
            entries.append(Candidate(handle, label, phone, source, day, match))
        with _lock:
            _prune()
            _pending.pop(self._key, None)
            if len(_pending) >= _MAX_CONVERSATIONS:
                _pending.popitem(last=False)
            self._choices = Choices(_now() + TTL, tuple(entries),complete=((len(rows) if count is None else count) == len(entries)))
            _pending[self._key] = self._choices
        count = len(rows) if count is None else count
        return {"count": count, "truncated": count > limit,
                "matches": [{"handle": c.handle, "source": c.source, "observed_on": c.observed_on,
                             "match": c.match} for c in entries]}

    def _field(self, i, c):
        source = "Call history" if c.source == "call_history" else "Outbound lead"
        date = " · " + c.observed_on if c.observed_on else ""
        return [str(i), f"{c.name} · {c.phone} · {source}{date}"]

    def card(self):
        with _lock:
            _prune()
            choices = _pending.get(self._key)
            if not choices or choices is not self._choices:
                return None
            fields, buttons = [], []
            for i, c in enumerate(choices.entries, 1):
                fields.append(self._field(i, c))
                buttons.append({"label": str(i), "action": "pick_contact", "item_id": c.handle,
                                "version": 1, "hash": hashlib.sha256(c.handle.encode()).hexdigest()})
            if not fields:
                fields.append(["Contacts", "No matching contact found."])
            return _envelope("contact_candidates", fields, buttons)

    def pick(self, human_text):
        """Accept a button handle or numbered reply from this signed human request."""
        if not self._key or human_text != self.text:
            return None
        answer = human_text.strip()
        with _lock:
            _prune()
            choices = _pending.get(self._key)
            if not choices:
                return None
            for i, c in enumerate(choices.entries, 1):
                if answer == str(i) or answer == "pick " + c.handle:
                    choices.selected = c.handle
                    return _envelope("contact_selected", [self._field(i, c)])
            return None

    def selected_candidate(self):
        with _lock:
            _prune()
            choices=_pending.get(self._key)
            return next((entry for entry in choices.entries if entry.handle==choices.selected),None) if choices else None

    def unique_candidate(self):
        with _lock:
            _prune()
            choices=_pending.get(self._key)
            return (choices.entries[0] if choices is self._choices and choices.complete and len(choices.entries)==1 else None)

    def resolve_selected(self, handle):
        """For the Core draft builder only. Every draft still needs its own approval."""
        with _lock:
            _prune()
            choices = _pending.get(self._key)
            if choices and choices.selected == handle:
                return next((entry for entry in choices.entries if entry.handle == handle), None)
        return None


@contextmanager
def conversation(principal, conversation_id, human_text, *, thread_ts=None):
    lookup = Lookup(principal, conversation_id, human_text, thread_ts)
    token = _active.set(lookup)
    try:
        yield lookup
    finally:
        _active.reset(token)


def for_principal(principal):
    lookup = _active.get()
    if lookup and lookup._key is not None and lookup.principal == principal:
        return lookup
    return None
