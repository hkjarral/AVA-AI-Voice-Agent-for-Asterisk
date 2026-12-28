"""Synthetic ports only. No actual keypad input, telephony or persistence."""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from src.core.caller_enrollment import EnrollmentReceipt, EnrollmentResult as Result, enroll_preferences
from src.core.caller_identity import CallerIdentity, Trust
from src.core.caller_policy import CallerRules
from src.core.models import CallSession
from src.tools.caller_access import CallerAccess, bind_caller_access
from src.tools.runtime_config import ToolRuntimeGeneration

pytestmark = pytest.mark.asyncio


class Port:
    def __init__(self):
        self.find = AsyncMock(return_value=None)
        self.confirm_private_entry = AsyncMock(return_value=True)
        self.create = AsyncMock(side_effect=self.submit)
        self.discard = AsyncMock()
        self.allowed = True

    def submit(self, attempt, current):
        assert current()
        return EnrollmentReceipt(attempt.attempt_id, "org", "desk", "call", "new")

    async def run(self, owner, consent=True):
        return await enroll_preferences(owner, self, consent=consent, permitted=lambda: self.allowed)


def call(**overrides):
    owner = CallSession("call", "call", caller_number="+15550123", agent_slug="desk")
    rules = CallerRules.compile(dict({"enabled": True, "allow_preference_enrollment": True}, **overrides))
    generation = ToolRuntimeGeneration(1, {}, None, "hash", "now", lambda session: CallerAccess(
        session, tenant="org", allowed_tools=frozenset(), resolve=lambda *_: None,
        is_current=AsyncMock(), ttl_seconds=10, challenge_seconds=5,
    ), rules)
    owner.tool_runtime_generation = generation
    bind_caller_access(owner, generation)
    return owner


async def test_explicit_consent_once_no_grant_or_replay():
    owner, port = call(), Port()
    assert await port.run(owner, 1) is Result.REFUSED
    port.find.assert_not_called()
    assert await port.run(owner) is Result.CREATED
    attempt = port.find.await_args.args[0]
    assert attempt.scope is owner.caller_access.scope
    assert owner.caller_number not in repr(attempt)
    port.confirm_private_entry.assert_awaited_once_with(attempt)
    port.discard.assert_awaited_once_with(attempt)
    assert owner.caller_access.verification.idle
    assert await port.run(owner) is Result.REFUSED
    port.create.assert_awaited_once()


@pytest.mark.parametrize("config", [{"enabled": False}, {"allow_preference_enrollment": False},
                                    {"default": "external"}, {"agents": {"desk": "external"}}])
async def test_policy_denial(config):
    port = Port()
    assert await port.run(call(**config)) is Result.REFUSED
    port.find.assert_not_called()


@pytest.mark.parametrize("field,value", [("is_outbound", True), ("external_platform", "chat"),
                                         ("caller_number", "withheld"), ("cleanup_completed", True),
                                         ("agent_slug", "different"), ("handoff_action_id", "id")])
async def test_wrong_owner_or_direction(field, value):
    owner, port = call(), Port()
    setattr(owner, field, value)
    assert await port.run(owner) is Result.REFUSED
    port.find.assert_not_called()


@pytest.mark.parametrize("profile,expected", [
    (CallerIdentity("org", "existing", Trust.PIN), Result.VERIFY_EXISTING),
    (CallerIdentity("org", "existing", Trust.EXTERNAL), Result.REFUSED),
    (CallerIdentity("other", "existing", Trust.PIN), Result.REFUSED),
    (False, Result.REFUSED),
])
async def test_no_overwrite(profile, expected):
    port = Port()
    port.find.return_value = profile
    assert await port.run(call()) is expected
    port.confirm_private_entry.assert_not_called()
    port.create.assert_not_called()
    port.discard.assert_awaited_once()


@pytest.mark.parametrize("change", ["transfer", "permission", "caller", "isolation", "unavailable", "timeout"])
async def test_uncertain_before_submit(change):
    owner, port = call(), Port()

    async def confirm(attempt):
        if change == "transfer":
            owner.revoke_caller_access()
        if change == "permission":
            port.allowed = False
        if change == "caller":
            owner.caller_number = "2345"
        if change == "timeout":
            raise TimeoutError()
        return change != "isolation"

    if change == "unavailable":
        port.find.side_effect = RuntimeError("private")
    port.confirm_private_entry.side_effect = confirm
    assert await port.run(owner) is Result.REFUSED
    port.create.assert_not_called()
    port.discard.assert_awaited_once()


@pytest.mark.parametrize("change", ["tenant", "agent", "attempt_id", "call_id", "subject", "timeout", "cleanup", "retired"])
async def test_unknown_write_stays_blocked(change):
    owner, port = call(), Port()

    def submit(attempt, current):
        if change == "timeout":
            raise TimeoutError()
        receipt = port.submit(attempt, current)
        if change in {"cleanup", "retired"}:
            return receipt
        return replace(receipt, **{change: " " if change == "subject" else "wrong"})

    port.create.side_effect = submit
    if change == "cleanup":
        port.discard.side_effect = RuntimeError("private")
    if change == "retired":
        port.discard.side_effect = lambda _: owner.retire_caller_access()
    assert await port.run(owner) is Result.UNKNOWN
    assert await port.run(owner) is Result.REFUSED
    port.create.assert_awaited_once()
    port.discard.assert_awaited_once()
    assert owner.caller_access.verification.verified_identity is None


async def test_only_one_enrollment_cleanup_cancels_pending_entry():
    owner, port = call(), Port()
    started = asyncio.Event()

    async def wait(attempt):
        started.set()
        await asyncio.Event().wait()

    port.confirm_private_entry.side_effect = wait
    pending = asyncio.create_task(port.run(owner))
    await asyncio.wait_for(started.wait(), 2)
    assert await port.run(owner) is Result.REFUSED
    owner.retire_caller_access()
    with pytest.raises(asyncio.CancelledError):
        await pending
    port.create.assert_not_called()
    port.discard.assert_awaited_once()
    assert owner.caller_access.enrollment_task is None


async def test_actual_deadline_cancels_pending_entry():
    owner, port = call(challenge_seconds=1), Port()

    async def wait(attempt):
        await asyncio.Event().wait()

    port.confirm_private_entry.side_effect = wait
    assert await asyncio.wait_for(port.run(owner), 3) is Result.REFUSED
    port.create.assert_not_called()
    port.discard.assert_awaited_once()


async def test_failed_private_cleanup_prevents_second_attempt():
    owner, port = call(), Port()
    port.confirm_private_entry.return_value = False
    port.discard.side_effect = RuntimeError("private")
    assert await port.run(owner) is Result.REFUSED
    assert await port.run(owner) is Result.REFUSED
    port.confirm_private_entry.assert_awaited_once()
    port.create.assert_not_called()


@pytest.mark.parametrize("complete", [False, True])
async def test_first_enrollment_after_expired_challenge_or_grant(complete):
    from src.core.caller_identity import AccessRequest, Requirement, VerificationPolicy, VerificationSession

    owner, port = call(), Port()
    access = owner.caller_access
    now = 0
    session = VerificationSession(access.scope, challenge_seconds=5, ttl_seconds=10, clock=lambda: now)
    access.verification = session
    person = CallerIdentity("org", "previous", Trust.PIN)
    request = AccessRequest(access.scope, "lamp", "lamp", person)
    policy = VerificationPolicy(True, tool=Requirement.PIN)
    ticket = session.begin(request, policy, permitted=True)
    if complete:
        assert session.complete(ticket, request, person, policy, permitted=True)
    assert await port.run(owner) is Result.REFUSED
    now = 11
    assert await port.run(owner) is Result.CREATED
    port.find.assert_awaited_once()
