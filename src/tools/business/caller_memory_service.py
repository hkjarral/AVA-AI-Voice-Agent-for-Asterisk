"""Verified, caller-approved memory. Not registered as a tool and not connected to live calls."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import re
import time
from typing import Awaitable, Callable

from src.core.caller_memory_store import WITHDRAWN_STATES, CallerMemoryStore, text_digest
from src.tools.business.supermemory_client import MemoryProviderError

NOTE_LIMIT = 280
PROPOSAL_TTL = 120
LEASE = 15
WRITE_HORIZON = 120
MAX_SAVE_ATTEMPTS = 5

YES = re.compile(r"^(yes|yeah|yep|yup|sure|correct|ok|okay|please do|go ahead)\b")
NO = re.compile(r"\b(no|nope|not|don't|dont|never|stop|cancel)\b")
CHANGED = re.compile(r"\b(but|actually|instead|change|except|wait|rather)\b")
PROHIBITED = re.compile(r"(?:\d[ -]?){9,}|\b(?:password|passcode|pin|cvv|security code)\b", re.IGNORECASE)


class CallerMemoryError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Digits:
    def __init__(self, value: str):
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Digits(redacted)"


@dataclass(frozen=True)
class CallerTurn:
    seq: int
    turn_id: str
    text: str = field(repr=False)


@dataclass
class CallView:
    call_id: str
    tenant: str
    agent: str
    last_caller_turn: CallerTurn | None = None


@dataclass(frozen=True)
class Binding:
    call_id: str
    tenant: str
    agent: str
    epoch: int
    owner: str = field(repr=False)


def caller_decision(text: str) -> str:
    words = text.lower().replace("\u2019", "'").strip()
    if CHANGED.search(words):
        return "changed"
    if NO.search(words):
        return "no"
    return "yes" if YES.search(words) else "unclear"


class CallerVerification:
    def __init__(self, store: CallerMemoryStore, verifier: Callable[[str, str, str], Awaitable[str | None]], *,
                 attempts: int = 3, lockout: float = 900, timeout: float = 5, clock: Callable[[], float] = time.time):
        self._store, self._verifier, self._clock = store, verifier, clock
        self._attempts, self._lockout, self._timeout = attempts, lockout, timeout
        self._epochs: dict[str, int] = {}
        self._bindings: dict[str, Binding] = {}

    def invalidate(self, call_id: str) -> int:
        self._bindings.pop(call_id, None)
        self._epochs[call_id] = self._epochs.get(call_id, 0) + 1
        return self._epochs[call_id]

    async def submit(self, call: CallView, candidate: str, digits: Digits) -> str:
        epoch, tenant, agent = self.invalidate(call.call_id), call.tenant, call.agent
        keys = (self._store.owner(tenant, "candidate:" + candidate), self._store.owner(tenant, "call:" + call.call_id))
        if not await asyncio.to_thread(self._store.reserve_attempt, keys, self._clock(), self._attempts, self._lockout):
            return "locked"
        try:
            async with asyncio.timeout(self._timeout):
                customer_id = await self._verifier(tenant, candidate, digits.reveal())
        except Exception:
            await asyncio.to_thread(self._store.release_attempt, keys, verified=False)
            return "unavailable"
        if not customer_id:
            return "rejected"
        await asyncio.to_thread(self._store.release_attempt, keys, verified=True)
        if self._epochs.get(call.call_id) != epoch or (call.tenant, call.agent) != (tenant, agent):
            return "stale"
        self._bindings[call.call_id] = Binding(call.call_id, tenant, agent, epoch, self._store.owner(tenant, customer_id))
        return "verified"

    def current(self, call: CallView) -> Binding | None:
        binding = self._bindings.get(call.call_id)
        return binding if binding and (binding.tenant, binding.agent) == (call.tenant, call.agent) else None


class CallerMemoryService:
    def __init__(self, store: CallerMemoryStore, provider, verification: CallerVerification,
                 permitted: Callable[[str, str, str], bool], *, clock: Callable[[], float] = time.time):
        self._store, self._provider, self._verification = store, provider, verification
        self._permitted, self._clock = permitted, clock

    def _authorize(self, call: CallView, action: str, expected: Binding | None = None) -> Binding:
        binding = self._verification.current(call)
        if binding is None or (expected is not None and binding != expected):
            raise CallerMemoryError("verification_required")
        if not self._permitted(call.tenant, call.agent, action):
            raise CallerMemoryError("not_permitted")
        return binding

    async def propose(self, call: CallView, text: str, replaces: str | None = None) -> dict:
        binding = self._authorize(call, "write")
        text = " ".join(text.split())
        if not text or len(text) > NOTE_LIMIT or PROHIBITED.search(text):
            raise CallerMemoryError("note_not_allowed")
        after = call.last_caller_turn.seq if call.last_caller_turn else -1
        proposal_id = await asyncio.to_thread(self._store.propose, call.call_id, binding.epoch, binding.owner, text, after, self._clock() + PROPOSAL_TTL, replaces)
        self._authorize(call, "write", binding)
        return {"status": "confirmation_required", "confirmation_reference": proposal_id, "read_back": text}

    async def confirm(self, call: CallView, proposal_id: str) -> dict:
        binding, turn = self._authorize(call, "write"), call.last_caller_turn
        proposal = await asyncio.to_thread(self._store.proposal, proposal_id)
        if not proposal or (proposal["call_id"], proposal["epoch"], proposal["owner"]) != (call.call_id, binding.epoch, binding.owner):
            raise CallerMemoryError("confirmation_not_found")
        if proposal["state"] == "open":
            if proposal["expires"] <= self._clock():
                await asyncio.to_thread(self._store.close_proposal, proposal_id, "expired")
                raise CallerMemoryError("confirmation_expired")
            if turn is None or turn.seq <= proposal["after_turn"]:
                raise CallerMemoryError("caller_answer_required")
            decision = caller_decision(turn.text)
            if decision != "yes":
                await asyncio.to_thread(self._store.close_proposal, proposal_id, "denied" if decision == "no" else "superseded")
                return {"status": "declined" if decision == "no" else "confirmation_changed_reconfirm"}
        self._authorize(call, "write", binding)
        note_id = await asyncio.to_thread(self._store.approve, proposal_id, turn.turn_id if turn else "", self._clock())
        if note_id is None:
            raise CallerMemoryError("confirmation_not_found")
        await self._save(note_id)
        if proposal["replaces"]:
            await self._erase(proposal["replaces"])
        state = (await asyncio.to_thread(self._store.note, note_id))["state"]
        status = "saved" if state == "active" else "withdrawn" if state in WITHDRAWN_STATES else "pending"
        return {"status": status, "reference": note_id}

    async def recall(self, call: CallView, query: str, limit: int = 5) -> dict:
        binding = self._authorize(call, "read")
        if not await asyncio.to_thread(self._store.recallable, binding.owner):
            self._authorize(call, "read", binding)
            return {"status": "ok", "untrusted_notes": []}
        try:
            results = await self._provider.search("ava_" + binding.owner, query, limit)
        except MemoryProviderError:
            return {"status": "unavailable", "untrusted_notes": []}
        allowed = await asyncio.to_thread(self._store.recallable, binding.owner)
        self._authorize(call, "read", binding)
        notes = [{"reference": note_id, "note": text} for note_id, text in results if allowed.get(note_id) == text_digest(text)]
        unexpected = [note_id for note_id, _ in results if note_id not in allowed]
        if unexpected:
            await asyncio.to_thread(self._store.reopen_delete, binding.owner, unexpected, self._clock())
            self._authorize(call, "read", binding)
        return {"status": "ok", "untrusted_notes": notes}

    async def withdraw(self, call: CallView, note_id: str) -> dict:
        binding = self._authorize(call, "delete")
        if not await asyncio.to_thread(self._store.withdraw, binding.owner, note_id, self._clock()):
            raise CallerMemoryError("note_not_found")
        await self._erase(note_id)
        state = (await asyncio.to_thread(self._store.note, note_id))["state"]
        return {"status": "withdrawn", "source_erased": state == "erased"}

    async def _save(self, note_id: str) -> None:
        claimed = await asyncio.to_thread(self._store.claim, note_id, ("save_pending", "saving"), self._clock(), LEASE, WRITE_HORIZON)
        if claimed is None:
            return
        outcome, retry_after = "saved", 2 ** min(claimed["attempts"], 6)
        try:
            await self._provider.save("ava_" + claimed["owner"], note_id, claimed["text"])
        except MemoryProviderError as exc:
            outcome = "unknown" if exc.uncertain else "limited" if exc.code == "rate_limited" else "rejected"
            retry_after = exc.retry_after or retry_after
        now = self._clock()
        await asyncio.to_thread(self._store.finish_save, claimed, outcome, now, now + retry_after, MAX_SAVE_ATTEMPTS)

    async def _erase(self, note_id: str) -> None:
        claimed = await asyncio.to_thread(self._store.claim, note_id, ("withdrawn",), self._clock(), LEASE)
        if claimed is None:
            return
        absent, retry_after = False, 2 ** min(claimed["attempts"], 6)
        try:
            absent = await self._provider.delete("ava_" + claimed["owner"], note_id) in ("deleted", "absent")
        except MemoryProviderError as exc:
            retry_after = exc.retry_after or retry_after
        now = self._clock()
        await asyncio.to_thread(self._store.finish_delete, note_id, absent, now, now + retry_after)

    async def reconcile(self) -> int:
        due = await asyncio.to_thread(self._store.due, self._clock())
        for note_id, state in due:
            await (self._erase(note_id) if state == "withdrawn" else self._save(note_id))
        return len(due)
