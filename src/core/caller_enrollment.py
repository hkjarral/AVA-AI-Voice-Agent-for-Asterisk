"""One call's preference enrollment. No PIN, storage, model or media implementation here."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
import re
import secrets
from typing import Callable, Protocol

from src.core.caller_identity import CallerIdentity, CallScope, Trust


class EnrollmentResult(Enum):
    REFUSED = "refused"
    VERIFY_EXISTING = "verify_existing"
    CREATED = "created"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, repr=False)
class EnrollmentAttempt:
    scope: CallScope
    number: str
    attempt_id: str


@dataclass(frozen=True, slots=True, repr=False)
class EnrollmentReceipt:
    attempt_id: str
    tenant: str
    agent: str
    call_id: str
    subject: str


class EnrollmentPort(Protocol):
    """Trusted adapters only. Never treat an unavailable lookup as an absent profile."""

    async def find(self, attempt: EnrollmentAttempt) -> CallerIdentity | None: ...

    async def confirm_private_entry(self, attempt: EnrollmentAttempt) -> bool:
        """Collect twice under isolation. Return True only after match and safe restoration."""
        ...

    async def create(self, attempt: EnrollmentAttempt, current: Callable[[], bool]) -> EnrollmentReceipt:
        """Recheck current immediately before submission. Create once, never replace."""
        ...

    async def discard(self, attempt: EnrollmentAttempt) -> None:
        """Idempotently drop temporary private state on every exit, including cancellation."""
        ...


async def enroll_preferences(owner, port: EnrollmentPort, *, consent: bool, permitted: Callable[[], bool]) -> EnrollmentResult:
    """Called by a trusted owner after explicit consent, never as an LLM tool.

    Run in a dedicated task. Keep consent and Agent permission live in
    permitted(). Revocation cancels this task, including any private entry.
    No proof is created here. The caller must verify separately. The adapter
    supplies a canonical caller number on the owner and binds private entry
    to this attempt. A failed submission needs authoritative reconciliation.
    """
    access = owner.caller_access
    if consent is not True or access is None or access.rules is None:
        return EnrollmentResult.REFUSED
    rules = access.rules
    methods = rules.policy(access.scope.agent, "").accepted_methods()
    if (not rules.enabled or not rules.allow_preference_enrollment
            or access.enrollment_task is not None or access.enrollment_blocked
            or getattr(owner.tool_runtime_generation, "caller_access_factory", None) is None
            or (methods is not None and Trust.PIN not in methods)
            or owner.is_outbound or owner.external_platform
            or not isinstance(owner.caller_number, str)
            or not re.fullmatch(r"\+?[0-9]{2,32}", owner.caller_number)):
        return EnrollmentResult.REFUSED

    attempt = EnrollmentAttempt(access.scope, owner.caller_number, secrets.token_hex(16))
    verification = access.verification
    # Expiration revokes old state and advances the verification generation.
    if not verification.idle:
        return EnrollmentResult.REFUSED
    generation = verification.generation
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + rules.challenge_seconds

    def current():
        try:
            access.require_owner(owner)
            return (access.enrollment_task is task and not task.cancelling()
                    and verification.idle and verification.generation == generation
                    and not owner.is_outbound and not owner.external_platform
                    and owner.caller_number == attempt.number and loop.time() < deadline
                    and permitted() is True)
        except Exception:
            return False

    submitted = False

    async def run():
        nonlocal submitted
        if not current():
            return EnrollmentResult.REFUSED
        profile = await port.find(attempt)
        if not current():
            return EnrollmentResult.REFUSED
        if profile is not None:
            if (type(profile) is CallerIdentity and profile.tenant == attempt.scope.tenant
                    and profile.trust is Trust.PIN):
                return EnrollmentResult.VERIFY_EXISTING
            return EnrollmentResult.REFUSED
        if await port.confirm_private_entry(attempt) is not True or not current():
            return EnrollmentResult.REFUSED
        submitted = access.enrollment_blocked = True
        receipt = await port.create(attempt, current)
        if (current() and type(receipt) is EnrollmentReceipt
                and receipt.attempt_id == attempt.attempt_id and receipt.tenant == attempt.scope.tenant
                and receipt.agent == attempt.scope.agent and receipt.call_id == attempt.scope.call_id):
            # Validate opaque identifiers with the same contract used for verification.
            CallerIdentity(receipt.tenant, receipt.subject, Trust.PIN)
            return EnrollmentResult.CREATED
        return EnrollmentResult.UNKNOWN

    access.enrollment_task = task
    result = None
    try:
        async with asyncio.timeout_at(deadline):
            result = await run()
    except Exception:
        pass  # Never surface adapter data or retry an uncertain submission.
    finally:
        # A failed or interrupted discard must also prevent another attempt.
        cleaned = False
        try:
            async with asyncio.timeout(2) as cleanup:
                await port.discard(attempt)
            cleaned = not cleanup.expired()
            if not cleaned or not current():
                result = None
        except Exception:
            result = None
        finally:
            if not cleaned:
                access.enrollment_blocked = True
            access.enrollment_task = None
    if result is None:
        return EnrollmentResult.UNKNOWN if submitted else EnrollmentResult.REFUSED
    return result
