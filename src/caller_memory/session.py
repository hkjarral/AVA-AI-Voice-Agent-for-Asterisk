"""One call's access to caller memory: verified identity, consent and authorization."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
import secrets
from typing import Awaitable, Callable, TypeVar

from .base import (
    ApprovedNote, CallerIdentity, MemoryProvider, Note, NoteJournal, ProviderError, Trust, memory_scope, text_digest,
)
from .consent import Answer, clean_note, english_answer

T = TypeVar("T")


class Outcome(str, Enum):
    SAVED = "saved"
    PENDING = "pending"
    FAILED = "failed"
    DROPPED = "dropped"
    DECLINED = "declined"
    RECONFIRM = "reconfirm"
    VERIFY_FIRST = "verify_first"
    NOT_ASKED = "not_asked"


class MemoryDenied(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class CallerTurn:
    index: int
    turn_id: str
    text: str = field(repr=False)


@dataclass(frozen=True)
class ReadBack:
    reference: str
    text: str = field(repr=False)
    replaces_text: str | None = field(repr=False)


@dataclass(frozen=True)
class Recall:
    available: bool
    untrusted_notes: tuple[Note, ...]


@dataclass(frozen=True)
class Withdrawal:
    erased: bool


@dataclass
class _Proposal:
    reference: str
    text: str = field(repr=False)
    replaces: str | None
    epoch: int
    asked_at: int | None = None
    turn_id: str = ""


class CallerMemorySession:
    def __init__(self, *, call_id: str, tenant: str, agent: str, provider: MemoryProvider, journal: NoteJournal,
                 permitted: Callable[[str, str, str], bool], scope_key: bytes, provider_timeout: float = 3.0,
                 read_answer: Callable[[str], Answer] = english_answer):
        self._call_id, self._tenant, self._agent = call_id, tenant, agent
        self._provider, self._journal, self._permitted = provider, journal, permitted
        self._scope_key, self._timeout, self._read_answer = scope_key, provider_timeout, read_answer
        self._identity: CallerIdentity | None = None
        self._identity_epoch = self._pending_epoch = 0
        self._proposal: _Proposal | None = None
        self._awaiting_identity: list[_Proposal] = []
        self._seen: dict[str, str] = {}
        self._ended = False

    @property
    def trust(self) -> Trust | None:
        return self._identity.trust if self._identity else None

    def cancel(self) -> None:
        self._pending_epoch += 1
        self._drop_unsaved()

    def drop_identity(self) -> None:
        self.cancel()
        self._forget_identity()

    def handoff(self, agent: str) -> None:
        self.drop_identity()
        self._agent = agent

    def end(self) -> None:
        self._ended = True
        self._drop_unsaved()
        self._forget_identity()

    def _drop_unsaved(self) -> None:
        self._proposal, self._awaiting_identity = None, []

    def _forget_identity(self) -> None:
        self._identity_epoch += 1
        self._identity = None
        self._seen.clear()

    async def verified(self, identity: CallerIdentity) -> tuple[Outcome, ...]:
        if self._ended or type(identity) is not CallerIdentity or identity.tenant != self._tenant:
            raise MemoryDenied("identity_not_accepted")
        if self._identity and self._identity != identity:
            self.drop_identity()
        self._identity = identity
        approved, self._awaiting_identity = self._awaiting_identity, []
        epoch = self._identity_epoch
        outcomes = []
        for index, proposal in enumerate(approved):
            try:
                outcomes.append(await self._save(proposal, identity))
            except (Exception, asyncio.CancelledError):
                # The attempted write may have committed. Never replay it. Restore only
                # untouched approvals still belonging to this exact identity and call.
                if (not self._ended and self._identity_epoch == epoch
                        and self._pending_epoch == proposal.epoch and self._identity == identity):
                    self._awaiting_identity[:0] = approved[index + 1:]
                raise
        return tuple(outcomes)

    def _allowed(self, *actions: str) -> bool:
        try:
            return all(self._permitted(self._tenant, self._agent, action) is True for action in actions)
        except Exception:
            return False

    def _authorize(self, action: str, epoch: int | None = None) -> tuple[str, int]:
        if self._identity is None or epoch not in (None, self._identity_epoch):
            raise MemoryDenied("verification_required")
        if not self._allowed(action):
            raise MemoryDenied("not_permitted")
        return memory_scope(self._scope_key, self._identity), self._identity_epoch

    async def _bounded(self, operation: Awaitable[T]) -> T:
        try:
            async with asyncio.timeout(self._timeout):
                return await operation
        except ProviderError:
            raise
        except Exception:
            raise ProviderError("provider_unavailable", outcome_known=False) from None

    def propose(self, text: str, replaces: str | None = None) -> ReadBack:
        if self._ended or not self._allowed("write"):
            raise MemoryDenied("not_permitted")
        cleaned = clean_note(text)
        if cleaned is None:
            raise MemoryDenied("note_not_allowed")
        if replaces is not None:
            self._authorize("delete")
            if replaces not in self._seen:
                raise MemoryDenied("note_not_found")
        self._proposal = _Proposal("proposal_" + secrets.token_hex(16), cleaned, replaces, self._pending_epoch)
        return ReadBack(self._proposal.reference, cleaned, self._seen[replaces] if replaces else None)

    def read_back_finished(self, reference: str, turn_index: int) -> bool:
        if (self._proposal is None or self._proposal.reference != reference
                or self._proposal.asked_at is not None or type(turn_index) is not int or turn_index < 0):
            return False
        self._proposal.asked_at = turn_index
        return True

    async def answer(self, turn: CallerTurn) -> Outcome:
        proposal = self._proposal
        if proposal is None or proposal.asked_at is None or turn.index <= proposal.asked_at:
            return Outcome.NOT_ASKED
        self._proposal = None
        answer = self._read_answer(turn.text) if turn.index == proposal.asked_at + 1 else Answer.UNCLEAR
        if answer is not Answer.YES:
            return Outcome.DECLINED if answer is Answer.NO else Outcome.RECONFIRM
        proposal.turn_id = turn.turn_id
        if self._identity is None:
            self._awaiting_identity.append(proposal)
            return Outcome.VERIFY_FIRST
        return await self._save(proposal, self._identity)

    def _may_finish(self, proposal: _Proposal) -> bool:
        return proposal.epoch == self._pending_epoch and self._allowed("write", *(["delete"] if proposal.replaces else []))

    async def _save(self, proposal: _Proposal, identity: CallerIdentity) -> Outcome:
        # Admit each note separately. Normal hangup may let a journaled
        # save finish, but must never start another from a detached queue.
        if self._ended or not self._may_finish(proposal):
            return Outcome.DROPPED
        scope = memory_scope(self._scope_key, identity)
        note = Note("note_" + secrets.token_hex(16), proposal.text)
        approved = ApprovedNote(note.note_id, scope, text_digest(note.text), proposal.replaces, identity.trust,
                                self._call_id, proposal.turn_id)
        identity_epoch = self._identity_epoch
        if not await self._journal.begin(approved):
            return Outcome.RECONFIRM
        if not self._may_finish(proposal):
            await self._journal.reject(note.note_id)
            return Outcome.DROPPED
        try:
            await self._bounded(self._provider.save(scope, note))
        except asyncio.CancelledError:
            if not self._may_finish(proposal):
                await self._abandon_uncertain_save(scope, note.note_id)
            raise
        except ProviderError as error:
            if error.outcome_known:
                await self._journal.reject(note.note_id)
                return Outcome.FAILED
            if self._may_finish(proposal):
                return Outcome.PENDING
            await self._abandon_uncertain_save(scope, note.note_id)
            return Outcome.DROPPED
        try:
            activated = await self._journal.activate(note.note_id, lambda: self._may_finish(proposal))
        except asyncio.CancelledError as cancelled:
            # The provider acknowledged this save, but activation might have
            # committed before cancellation. Atomically abort only a pending row.
            try:
                if await self._journal.abort_activation(scope, note.note_id):
                    await self._erase(scope, note.note_id)
            except Exception as error:
                # Leave durable reconciliation to the journal. Preserve cancellation.
                raise cancelled from error
            raise
        if not activated:
            await self._erase(scope, note.note_id)
            return Outcome.DROPPED
        if self._identity_epoch == identity_epoch:
            self._seen[note.note_id] = note.text
        if proposal.replaces:
            self._seen.pop(proposal.replaces, None)
            await self._erase(scope, proposal.replaces)
        return Outcome.SAVED

    async def _abandon_uncertain_save(self, scope: str, note_id: str) -> None:
        # Hide before best-effort deletion. Even a successful delete cannot
        # settle an ambiguous write that could still arrive at the provider.
        await self._journal.withdraw(scope, note_id)
        try:
            await self._bounded(self._provider.delete(scope, note_id))
        except ProviderError:
            pass  # Reconciliation must retry once the write has settled.

    async def recall(self, query: str, limit: int = 5) -> Recall:
        scope, epoch = self._authorize("read")
        active = await self._journal.active(scope)
        self._authorize("read", epoch)
        if not active:
            return Recall(True, ())
        try:
            found = await self._bounded(self._provider.search(scope, query, limit))
        except ProviderError:
            self._authorize("read", epoch)
            return Recall(False, ())
        active = await self._journal.active(scope)
        self._authorize("read", epoch)
        notes = {note.note_id: note for note in found if active.get(note.note_id) == text_digest(note.text)}
        self._seen.update({note_id: note.text for note_id, note in notes.items()})
        return Recall(True, tuple(notes.values())[:limit])

    async def withdraw(self, note_id: str) -> Withdrawal:
        scope, _ = self._authorize("delete")
        if not await self._journal.withdraw(scope, note_id):
            raise MemoryDenied("note_not_found")
        self._seen.pop(note_id, None)
        return Withdrawal(await self._erase(scope, note_id))

    async def _erase(self, scope: str, note_id: str) -> bool:
        try:
            gone = await self._bounded(self._provider.delete(scope, note_id))
        except ProviderError:
            return False
        return gone is True and await self._journal.confirm_erased(note_id)
