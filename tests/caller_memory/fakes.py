"""Deterministic in-process provider and journal. No server, network, key or caller data."""

from __future__ import annotations

import asyncio
import random
from typing import Callable

from src.caller_memory.base import ApprovedNote, Note, ProviderError


class Steps:
    def __init__(self):
        self.calls: list[str] = []
        self._holds: dict[str, tuple[asyncio.Event, asyncio.Event]] = {}
        self.jitter: random.Random | None = None

    def hold(self, step: str) -> asyncio.Event:
        arrived, _ = self._holds[step] = asyncio.Event(), asyncio.Event()
        return arrived

    def release(self, step: str) -> None:
        self._holds.pop(step)[1].set()

    def release_all(self) -> None:
        for step in list(self._holds):
            self.release(step)

    async def reach(self, step: str) -> None:
        self.calls.append(step)
        await asyncio.sleep(self.jitter.random() * 0.002 if self.jitter else 0)
        if step in self._holds:
            arrived, released = self._holds[step]
            arrived.set()
            await released.wait()


class FakeProvider:
    name = "fake"

    def __init__(self, steps: Steps):
        self.steps, self.notes = steps, {}
        self.fail: dict[str, ProviderError | Exception] = {}
        self.accepts_but_loses_reply = False
        self.erases = True

    def texts(self) -> list[str]:
        return sorted(self.notes.values())

    async def _reach(self, operation: str) -> None:
        await self.steps.reach(f"provider.{operation}")
        if operation in self.fail:
            raise self.fail[operation]

    async def save(self, scope: str, note: Note) -> None:
        await self._reach("save")
        self.notes[(scope, note.note_id)] = note.text
        if self.accepts_but_loses_reply:
            raise ProviderError("reply_lost", outcome_known=False)

    async def search(self, scope: str, query: str, limit: int) -> list[Note]:
        found = [Note(note_id, text) for (owner, note_id), text in self.notes.items() if owner == scope]
        await self._reach("search")
        return found[:limit]

    async def delete(self, scope: str, note_id: str) -> bool:
        await self._reach("delete")
        if self.erases:
            self.notes.pop((scope, note_id), None)
        return self.erases


class FakeJournal:
    def __init__(self, steps: Steps):
        self.steps, self.notes = steps, {}
        self.state: dict[str, str] = {}
        self.unresolved: set[str] = set()

    async def begin(self, note: ApprovedNote) -> bool:
        await self.steps.reach("journal.begin")
        if note.replaces is not None and not self._replaceable(note):
            return False
        self.notes[note.note_id], self.state[note.note_id] = note, "pending"
        self.unresolved.add(note.note_id)
        return True

    def _replaceable(self, note: ApprovedNote) -> bool:
        target = self.notes.get(note.replaces)
        return target is not None and target.scope == note.scope and self.state[note.replaces] == "active"

    async def activate(self, note_id: str, still_approved: Callable[[], bool]) -> bool:
        await self.steps.reach("journal.activate")
        self.unresolved.discard(note_id)
        note = self.notes[note_id]
        if self.state[note_id] != "pending":
            return False
        if (note.replaces is not None and not self._replaceable(note)) or still_approved() is not True:
            self.state[note_id] = "withdrawn"
            return False
        self.state[note_id] = "active"
        if note.replaces is not None:
            self.state[note.replaces] = "withdrawn"
        return True

    async def abort_activation(self, scope: str, note_id: str) -> bool:
        await self.steps.reach("journal.abort_activation")
        note = self.notes.get(note_id)
        if not note or note.scope != scope or self.state[note_id] != "pending":
            return False
        self.state[note_id] = "withdrawn"
        self.unresolved.discard(note_id)
        return True

    async def reject(self, note_id: str) -> None:
        await self.steps.reach("journal.reject")
        self.unresolved.discard(note_id)
        self.state[note_id] = "erased"

    async def withdraw(self, scope: str, note_id: str) -> bool:
        await self.steps.reach("journal.withdraw")
        note = self.notes.get(note_id)
        if note is None or note.scope != scope:
            return False
        if self.state[note_id] in ("pending", "active"):
            self.state[note_id] = "withdrawn"
        return True

    async def active(self, scope: str) -> dict[str, str]:
        await self.steps.reach("journal.active")
        return {note_id: note.digest for note_id, note in self.notes.items() if note.scope == scope and self.state[note_id] == "active"}

    async def confirm_erased(self, note_id: str) -> bool:
        await self.steps.reach("journal.confirm_erased")
        if note_id in self.unresolved or self.state[note_id] not in ("withdrawn", "erased"):
            return False
        self.state[note_id] = "erased"
        return True
