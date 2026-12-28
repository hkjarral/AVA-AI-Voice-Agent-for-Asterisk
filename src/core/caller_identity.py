"""In-memory contract for a single Core call owner. No verifier or dispatch I/O."""

import math
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable


def _require_ids(*values: str) -> None:
    if any(type(v) is not str or not v or not v.isprintable() or v.strip() != v for v in values):
        raise ValueError("Expected canonical, non-empty identifiers")


class Trust(str, Enum):
    PIN = "pin"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True, repr=False)
class CallerIdentity:
    """An opaque subject in a tenant and trust namespace. A value alone proves nothing."""

    tenant: str
    subject: str
    trust: Trust

    def __post_init__(self) -> None:
        _require_ids(self.tenant, self.subject)
        if type(self.trust) is not Trust:
            raise ValueError("Invalid trust method")


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class CallScope:
    tenant: str
    call_id: str
    agent: str

    def __post_init__(self) -> None:
        _require_ids(self.tenant, self.call_id, self.agent)


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class AccessRequest:
    """Core creates a fresh instance per action, including any argument or target change."""

    scope: CallScope
    tool: str
    resource: str
    candidate: CallerIdentity | None = None

    def __post_init__(self) -> None:
        _require_ids(self.tool, self.resource)
        if type(self.scope) is not CallScope:
            raise ValueError("Invalid call scope")
        if self.candidate is not None and (
            type(self.candidate) is not CallerIdentity or self.candidate.tenant != self.scope.tenant
        ):
            raise ValueError("Invalid candidate for scope")


class Requirement(Enum):
    NONE = frozenset()
    PIN = frozenset({Trust.PIN})
    EXTERNAL = frozenset({Trust.EXTERNAL})
    EITHER = frozenset(Trust)


@dataclass(frozen=True, slots=True)
class VerificationPolicy:
    enabled: bool = False
    default: Requirement = Requirement.NONE
    agent: Requirement = Requirement.NONE
    tool: Requirement = Requirement.NONE

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool or any(
            type(rule) is not Requirement for rule in (self.default, self.agent, self.tool)
        ):
            raise ValueError("Invalid verification policy")

    def accepted_methods(self) -> frozenset[Trust] | None:
        """None means public. An empty intersection blocks all methods."""
        rules = [r.value for r in (self.default, self.agent, self.tool) if r is not Requirement.NONE]
        if not rules:
            return None
        return frozenset.intersection(*rules) if self.enabled else frozenset()


class Decision(Enum):
    DENY = "deny"
    VERIFY = "verify"
    ALLOW = "allow"


@dataclass(frozen=True, slots=True, repr=False)
class _Pending:
    ticket: object
    request: AccessRequest
    policy: VerificationPolicy
    started_at: float


@dataclass(frozen=True, slots=True, repr=False)
class _Grant:
    identity: CallerIdentity
    verified_at: float


class VerificationSession:
    """Serialize on the owning call's event loop. Never persist, copy or resume this state."""

    def __init__(
        self,
        scope: CallScope,
        *,
        challenge_seconds: float,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(scope) is not CallScope:
            raise ValueError("Invalid call scope")
        for duration in (challenge_seconds, ttl_seconds):
            if type(duration) not in (int, float) or not 0 < duration < math.inf:
                raise ValueError("Expected positive finite timeouts")
        self._scope = scope
        self._timeout = challenge_seconds
        self._ttl = ttl_seconds
        self._clock = clock
        self._closed = False
        self._generation = 0
        self._pending: _Pending | None = None
        self._grant: _Grant | None = None

    @property
    def generation(self) -> int:
        """Invalidate work in flight even when the same profile verifies again."""
        return self._generation

    def revoke(self) -> None:
        """Invalidate on reset, policy/owner changes or cancellation."""
        self._generation += 1
        self._pending = None
        self._grant = None

    def close(self) -> None:
        """Terminal for this owner, even if the next call reuses all its IDs."""
        self._closed = True
        self.revoke()

    def _expire(self) -> float:
        now = self._clock()
        if self._pending and not 0 <= now - self._pending.started_at < self._timeout:
            self.revoke()
        if self._grant and not 0 <= now - self._grant.verified_at < self._ttl:
            self.revoke()
        return now

    @property
    def idle(self) -> bool:
        """Only an open owner with neither a challenge nor a grant can start enrollment."""
        self._expire()
        return not self._closed and self._pending is None and self._grant is None

    @property
    def verified_identity(self) -> CallerIdentity | None:
        """For trusted consumers. Check current action permissions separately."""
        self._expire()
        return self._grant.identity if self._grant else None

    def check(
        self, request: AccessRequest, policy: VerificationPolicy, *, permitted: bool
    ) -> Decision:
        """Evaluate current Agent and resource permission before any challenge or use."""
        self._expire()
        if self._closed or type(request) is not AccessRequest or request.scope is not self._scope:
            return Decision.DENY
        if type(policy) is not VerificationPolicy:
            self.revoke()
            return Decision.DENY
        if self._pending and self._pending.request is request:
            if self._pending.policy != policy or permitted is not True:
                self.revoke()
                return Decision.DENY
        if not policy.enabled:
            self.revoke()
        if permitted is not True:
            return Decision.DENY
        methods = policy.accepted_methods()
        if methods is None:
            return Decision.ALLOW
        if request.candidate is None or request.candidate.trust not in methods:
            return Decision.DENY
        if self._grant and self._grant.identity == request.candidate:
            return Decision.ALLOW
        return Decision.VERIFY

    def begin(
        self, request: AccessRequest, policy: VerificationPolicy, *, permitted: bool
    ) -> object | None:
        """Each new challenge replaces any grant and owns a unique, process-local generation."""
        if self.check(request, policy, permitted=permitted) is not Decision.VERIFY:
            return None
        self.revoke()
        ticket = object()
        self._pending = _Pending(ticket, request, policy, self._clock())
        return ticket

    def complete(
        self,
        ticket: object,
        request: AccessRequest,
        result: CallerIdentity | None,
        policy: VerificationPolicy,
        *,
        permitted: bool,
    ) -> bool:
        """Trusted verifier callback only. Success records identity, never dispatches an action."""
        now = self._expire()
        pending = self._pending
        if pending is None or pending.ticket is not ticket:
            return False
        self._pending = None
        if (
            pending.request is not request
            or type(policy) is not VerificationPolicy
            or pending.policy != policy
            or type(result) is not CallerIdentity
            or result != request.candidate
            or self.check(request, policy, permitted=permitted) is not Decision.VERIFY
        ):
            return False
        self._grant = _Grant(result, now)
        return True
