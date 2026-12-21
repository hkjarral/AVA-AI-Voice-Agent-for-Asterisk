"""Public contract for caller memory providers, the note journal and caller identity."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import hmac
import json
from typing import Callable, Protocol, runtime_checkable


class Trust(str, Enum):
    PIN = "pin"
    EXTERNAL = "external"


@dataclass(frozen=True)
class CallerIdentity:
    tenant: str
    subject: str = field(repr=False)
    trust: Trust


@dataclass(frozen=True)
class Note:
    note_id: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class ApprovedNote:
    note_id: str
    scope: str
    digest: str
    replaces: str | None
    trust: Trust
    call_id: str
    turn_id: str


class ProviderError(Exception):
    def __init__(self, code: str, *, outcome_known: bool):
        super().__init__(code)
        self.code, self.outcome_known = code, outcome_known


@runtime_checkable
class MemoryProvider(Protocol):
    name: str

    async def save(self, scope: str, note: Note) -> None: ...
    async def search(self, scope: str, query: str, limit: int) -> list[Note]: ...
    async def delete(self, scope: str, note_id: str) -> bool: ...


@runtime_checkable
class NoteJournal(Protocol):
    async def begin(self, note: ApprovedNote) -> bool: ...
    async def activate(self, note_id: str, still_approved: Callable[[], bool]) -> bool: ...
    async def reject(self, note_id: str) -> None: ...
    async def withdraw(self, scope: str, note_id: str) -> bool: ...
    async def active(self, scope: str) -> dict[str, str]: ...
    async def confirm_erased(self, note_id: str) -> bool: ...


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def memory_scope(key: bytes, identity: CallerIdentity) -> str:
    parts = json.dumps([identity.tenant, identity.trust.value, identity.subject]).encode()
    return "caller_" + hmac.new(key, parts, hashlib.sha256).hexdigest()
