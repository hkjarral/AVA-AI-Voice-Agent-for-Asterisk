"""Synthetic contract tests. No caller data, credentials, network, timers or PBX."""

from dataclasses import FrozenInstanceError, replace
from itertools import product

import pytest

from src.core.caller_identity import (
    AccessRequest,
    CallerIdentity,
    CallScope,
    Decision,
    Requirement,
    Trust,
    VerificationPolicy,
    VerificationSession,
)

PIN = CallerIdentity("tenant-a", "opaque-subject", Trust.PIN)
EXTERNAL = replace(PIN, trust=Trust.EXTERNAL)
PROTECTED = VerificationPolicy(enabled=True, tool=Requirement.EITHER)
PUBLIC = VerificationPolicy()


@pytest.fixture
def call():
    scope = CallScope(PIN.tenant, "call-a", "agent-a")
    now = [100.0]
    session = VerificationSession(scope, challenge_seconds=5, ttl_seconds=20, clock=lambda: now[0])
    request = AccessRequest(scope, "lookup", "resource-a", PIN)
    return session, request, now


def verify(session, request, policy=PROTECTED):
    assert session.check(request, policy, permitted=True) is Decision.VERIFY
    ticket = session.begin(request, policy, permitted=True)
    assert ticket is not None
    assert session.complete(ticket, request, request.candidate, policy, permitted=True)
    assert session.verified_identity == request.candidate
    assert session.check(request, policy, permitted=True) is Decision.ALLOW
    return ticket


@pytest.mark.parametrize("method", [PIN, EXTERNAL])
def test_intersection_at_all_three_levels(call, method):
    session, request, _ = call
    request = replace(request, candidate=method)
    verify(session, request)
    for rules in product(Requirement, repeat=3):
        policy = VerificationPolicy(True, *rules)
        incompatible = Requirement.EXTERNAL if method is PIN else Requirement.PIN
        expected = Decision.DENY if incompatible in rules else Decision.ALLOW
        assert session.check(request, policy, permitted=True) is expected, rules
        assert session.check(request, policy, permitted=False) is Decision.DENY
    for rules in product(Requirement, repeat=3):
        disabled = VerificationPolicy(False, *rules)
        public = all(rule is Requirement.NONE for rule in rules)
        assert session.check(request, disabled, permitted=True) is (
            Decision.ALLOW if public else Decision.DENY
        )
        assert session.begin(request, disabled, permitted=True) is None
        assert session.verified_identity is None


def test_anonymous_and_legacy_access(call):
    session, request, _ = call
    anonymous = replace(request, candidate=None)
    assert session.check(anonymous, PUBLIC, permitted=True) is Decision.ALLOW
    assert session.check(anonymous, PROTECTED, permitted=True) is Decision.DENY
    assert session.begin(anonymous, PROTECTED, permitted=True) is None
    assert session.check(request, None, permitted=True) is Decision.DENY
    assert session.check(None, PUBLIC, permitted=True) is Decision.DENY


@pytest.mark.parametrize("denied", [False, None, 1, "true"])
def test_no_challenge_or_elevation_without_existing_permission(call, denied):
    session, request, _ = call
    assert session.begin(request, PROTECTED, permitted=denied) is None
    assert session.check(request, PUBLIC, permitted=denied) is Decision.DENY
    verify(session, request)
    other = replace(request, tool="change", resource="resource-b")
    assert session.check(other, PROTECTED, permitted=denied) is Decision.DENY
    assert session.check(other, PROTECTED, permitted=True) is Decision.ALLOW


def test_namespaces_and_current_profile(call):
    session, request, _ = call
    verify(session, request)
    other = replace(request, candidate=replace(PIN, subject="different"))
    assert session.check(other, PROTECTED, permitted=True) is Decision.VERIFY
    external = replace(request, candidate=EXTERNAL)
    assert session.check(external, PROTECTED, permitted=True) is Decision.VERIFY
    assert session.check(request, VerificationPolicy(True, Requirement.EXTERNAL),
                         permitted=True) is Decision.DENY
    verify(session, external)
    assert session.check(request, PROTECTED, permitted=True) is Decision.VERIFY


@pytest.mark.parametrize("result", [
    None, "pin", EXTERNAL, replace(PIN, subject="other"), replace(PIN, tenant="tenant-b")
])
def test_failed_proof_consumes_only_current_ticket(call, result):
    session, request, _ = call
    ticket = session.begin(request, PROTECTED, permitted=True)
    assert not session.complete(ticket, request, result, PROTECTED, permitted=True)
    assert not session.complete(ticket, request, PIN, PROTECTED, permitted=True)
    assert session.verified_identity is None


@pytest.mark.parametrize("change", [{}, {"resource": "other"}, {"tool": "change"}, {"candidate": EXTERNAL}])
def test_changed_action_even_same_fields_cannot_redeem_ticket(call, change):
    session, request, _ = call
    ticket = session.begin(request, PROTECTED, permitted=True)
    changed = replace(request, **change)
    assert not session.complete(ticket, changed, PIN, PROTECTED, permitted=True)
    assert not session.complete(ticket, request, PIN, PROTECTED, permitted=True)
    assert session.verified_identity is None


@pytest.mark.parametrize("policy,permitted,next_decision", [
    (None, True, Decision.DENY),
    (VerificationPolicy(True, Requirement.PIN), True, Decision.VERIFY),
    (VerificationPolicy(True, Requirement.EXTERNAL), True, Decision.DENY),
    (PUBLIC, True, Decision.ALLOW),
    (PROTECTED, False, Decision.DENY),
])
def test_permission_and_policy_changes_cancel_pending_action(call, policy, permitted, next_decision):
    session, request, _ = call
    ticket = session.begin(request, PROTECTED, permitted=True)
    assert not session.complete(ticket, request, PIN, policy, permitted=permitted)
    ticket = session.begin(request, PROTECTED, permitted=True)
    assert session.check(request, policy, permitted=permitted) is Decision.DENY
    assert not session.complete(ticket, request, PIN, PROTECTED, permitted=True)
    assert session.verified_identity is None
    assert session.check(replace(request), policy, permitted=permitted) is next_decision


def test_stale_duplicate_and_revoked_results(call):
    session, request, _ = call
    old = session.begin(request, PROTECTED, permitted=True)
    current = session.begin(request, PROTECTED, permitted=True)
    assert not session.complete(old, request, PIN, PROTECTED, permitted=True)
    assert session.complete(current, request, PIN, PROTECTED, permitted=True)
    assert not session.complete(current, request, PIN, PROTECTED, permitted=True)
    assert session.verified_identity == PIN
    session.revoke()
    assert session.verified_identity is None
    cancelled = session.begin(request, PROTECTED, permitted=True)
    session.revoke()
    assert not session.complete(cancelled, request, PIN, PROTECTED, permitted=True)
    verify(session, request)


def test_deadlines_use_verification_time_and_never_slide(call):
    session, request, now = call
    late = session.begin(request, PROTECTED, permitted=True)
    now[0] += 5
    assert not session.complete(late, request, PIN, PROTECTED, permitted=True)
    ticket = session.begin(request, PROTECTED, permitted=True)
    now[0] += 4
    assert session.complete(ticket, request, PIN, PROTECTED, permitted=True)
    now[0] += 19
    assert session.check(request, PROTECTED, permitted=True) is Decision.ALLOW
    now[0] += 1
    assert session.verified_identity is None
    assert session.check(request, PROTECTED, permitted=True) is Decision.VERIFY
    now[0] -= 1
    assert session.verified_identity is None


@pytest.mark.parametrize("change", [{}, {"agent": "new"}, {"call_id": "new"}, {"tenant": "new"}])
def test_isolated_owners_handoff_and_restart_even_with_reused_ids(call, change):
    session, request, _ = call
    other_scope = replace(request.scope, **change)
    other = VerificationSession(other_scope, challenge_seconds=5, ttl_seconds=10)
    candidate = replace(PIN, tenant=other_scope.tenant)
    different = replace(request, scope=other_scope, candidate=candidate)
    old = session.begin(request, PROTECTED, permitted=True)
    current = other.begin(different, PROTECTED, permitted=True)
    assert not other.complete(old, different, candidate, PROTECTED, permitted=True)
    session.close()
    assert not session.complete(old, request, PIN, PROTECTED, permitted=True)
    assert session.begin(request, PROTECTED, permitted=True) is None
    assert session.check(request, PUBLIC, permitted=True) is Decision.DENY
    assert other.complete(current, different, candidate, PROTECTED, permitted=True)
    assert other.check(request, PROTECTED, permitted=True) is Decision.DENY
    assert other.verified_identity == candidate
    other.close()
    other.close()
    assert other.verified_identity is None


@pytest.mark.parametrize("value", [None, "", " ", " x", "x\n", "x\x00y", 1, True])
def test_reject_invalid_identifiers_without_echoing(value):
    with pytest.raises(ValueError, match="^Expected canonical, non-empty identifiers$"):
        replace(PIN, subject=value)


def test_strict_types_immutable_and_private_by_default(call):
    session, request, _ = call
    assert (PIN.trust.value, EXTERNAL.trust.value) == ("pin", "external")
    with pytest.raises(FrozenInstanceError):
        request.resource = "other"
    with pytest.raises(FrozenInstanceError):
        PIN.subject = "other"
    for item in (PIN, request.scope, request, session):
        assert all(s not in repr(item) for s in (PIN.subject, PIN.tenant, request.scope.call_id, request.resource))
    for make in (
        lambda: replace(PIN, trust="pin"),
        lambda: replace(request, scope=None),
        lambda: replace(request, candidate=replace(PIN, tenant="other")),
        lambda: replace(PROTECTED, tool="pin"),
        lambda: replace(PROTECTED, enabled=1),
        lambda: VerificationSession(None, challenge_seconds=1, ttl_seconds=1),
    ):
        with pytest.raises(ValueError):
            make()


@pytest.mark.parametrize("value", [0, -1, True, "5", float("inf"), float("nan")])
def test_no_unbounded_deadlines(call, value):
    _, request, _ = call
    for timeout, ttl in ((value, 1), (1, value)):
        with pytest.raises(ValueError):
            VerificationSession(request.scope, challenge_seconds=timeout, ttl_seconds=ttl)
