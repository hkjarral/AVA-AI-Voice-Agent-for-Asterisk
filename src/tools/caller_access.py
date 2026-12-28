"""Per-call authorization at the in-call tool boundary. No policy comes from model input."""

from __future__ import annotations

import asyncio
import copy
import json
import weakref
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from src.tools.runtime_config import ToolConfigPolicyError, ToolRuntimeGeneration
from src.core.caller_identity import (
    AccessRequest, CallerIdentity, CallScope, Decision, VerificationPolicy, VerificationSession,
)


@dataclass(frozen=True, slots=True, repr=False)
class ToolAccess:
    """Trusted resolution of a canonical tool, its target and existing permissions."""

    resource: str
    permitted: bool
    policy: VerificationPolicy
    candidate: CallerIdentity | None = None


class AccessDenied(Exception):
    """No provider data, action arguments or verifier diagnostics in errors."""


def blocked_result():
    return {"status": "blocked", "error_code": "access_denied",
            "message": "Action unavailable. Do not retry automatically."}


class CallerAccess:
    """One owner per call. Install before dispatch, never serialize or rebind."""

    def __init__(
        self, session, *, tenant: str, resolve: Callable[[str, dict], ToolAccess],
        is_current: Callable[[CallerIdentity], Awaitable[bool]], allowed_tools: frozenset[str],
        ttl_seconds: float, challenge_seconds: float,
    ):
        agent = session.agent_slug or session.context_name
        self.scope = CallScope(tenant, session.call_id, agent)
        self._runtime = session.tool_runtime_generation
        self.rules = self._runtime.caller_rules if isinstance(self._runtime, ToolRuntimeGeneration) else None
        if self.rules is not None:
            ttl_seconds = min(ttl_seconds, self.rules.ttl_seconds)
            challenge_seconds = min(challenge_seconds, self.rules.challenge_seconds)
        self.verification = VerificationSession(
            self.scope, ttl_seconds=ttl_seconds, challenge_seconds=challenge_seconds,
        )
        self._owner = weakref.ref(session)
        self._agent = (session.agent_slug, session.context_name)
        if type(allowed_tools) is not frozenset or not all(type(n) is str and n for n in allowed_tools):
            raise ValueError("Expected canonical Agent tool names")
        self.allowed_tools = allowed_tools
        self._resolve = resolve
        self._is_current = is_current
        self._attempted: set[str] = set()
        self.enrollment_task: asyncio.Task | None = None
        self.enrollment_blocked = False

    def claim(self, invocation):
        # Atomic on the owning event loop. Never evict an uncertain operation to admit a retry.
        if (type(invocation) is not str or not invocation.strip() or len(invocation) > 512
                or invocation in self._attempted or len(self._attempted) >= 1024):
            raise AccessDenied
        self._attempted.add(invocation)

    def protected_invocation(self, invocation):
        return type(invocation) is str and invocation in self._attempted

    def revoke(self):
        self.verification.revoke()
        self._cancel_enrollment()

    def _cancel_enrollment(self):
        task = self.enrollment_task
        if task is not None and task is not asyncio.current_task() and not task.cancelling():
            task.cancel()

    def close(self):
        self.verification.close()
        self._cancel_enrollment()

    def resolve(self, name, arguments):
        rule = self._resolve(name, arguments)
        if (type(rule) is not ToolAccess or type(rule.policy) is not VerificationPolicy
                or type(rule.permitted) is not bool):
            raise AccessDenied
        if self.rules is not None:
            rule = replace(rule, policy=self.rules.restrict(self.scope.agent, name, rule.policy))
        return rule

    def require_owner(self, owner, *, public_cancel=False, retired_message=False):
        if owner is not self._owner() or owner.caller_access is not self:
            raise AccessDenied
        if (owner.tool_runtime_generation is not self._runtime
                or owner.call_id != self.scope.call_id or self._agent != (owner.agent_slug, owner.context_name)
                or (not retired_message and (
                    owner.cleanup_in_progress or owner.cleanup_completed or owner.resamplers is None
                ))):
            self.close()
            raise AccessDenied
        if (owner.handoff_action_id or getattr(owner, "transfer_active", False)
                or owner.transfer_destination or (owner.pending_deferred_transfer and not public_cancel)):
            self.revoke()
            raise AccessDenied

    async def confirm(self, candidate):
        generation = self.verification.generation
        # No automatic retries, including when the authority is unavailable.
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 2
            async with asyncio.timeout_at(deadline) as budget:
                current = await self._is_current(candidate)
            if current is True and not budget.expired() and loop.time() < deadline:
                return
        except Exception:
            pass
        if generation == self.verification.generation:
            self.revoke()
        raise AccessDenied


def _binding_required(generation):
    return isinstance(generation, ToolRuntimeGeneration) and (
        generation.caller_access_factory is not None
        or (generation.caller_rules is not None and generation.caller_rules.has_requirements)
    )


def _without_verifier(session, rules, allowed_tools):
    """Only public requests can proceed through existing Agent and resource checks."""
    from src.tools.base import ToolPhase

    owner_ref = weakref.ref(session)

    async def unavailable(_):
        return False

    def resolve(name, _):
        # The engine separately selects pre/post-call jobs. For in-call effects
        # intersect the pinned Agent surface with any narrower provider list.
        owner = owner_ref()
        if owner is None:
            raise AccessDenied
        registry = owner.tool_runtime_registry
        tool = registry.get(name)
        permitted = True
        if tool is not None and tool.definition.phase == ToolPhase.IN_CALL:
            provider_tools = getattr(owner, "allowed_tools", None)
            permitted = name in allowed_tools and (
                provider_tools is None or registry.is_tool_allowed(name, provider_tools)
            )
        return ToolAccess(name, permitted, VerificationPolicy())

    # There is no tenant authority or candidate in this mode. Even a grant
    # supplied elsewhere cannot satisfy a protected request without a candidate.
    return CallerAccess(
        session, tenant="unconnected", allowed_tools=allowed_tools,
        resolve=resolve,
        is_current=unavailable, ttl_seconds=rules.ttl_seconds, challenge_seconds=rules.challenge_seconds,
    )


def bind_caller_access(session, generation, *, allowed_tools=frozenset()):
    """Bind the trusted generation once. A failed setup cannot silently become public."""
    if not _binding_required(generation):
        return
    try:
        if session.caller_access is not None:
            raise AccessDenied
        if session.tool_runtime_generation is not generation:
            raise AccessDenied
        if generation.caller_access_factory is None:
            access = _without_verifier(session, generation.caller_rules, allowed_tools)
        else:
            access = generation.caller_access_factory(session)
        if type(access) is not CallerAccess or access._owner() is not session:
            raise AccessDenied
        session.caller_access = access
    except Exception:
        raise ToolConfigPolicyError("Caller access unavailable") from None


def retire_access(session):
    access = getattr(session, "caller_access", None)
    if isinstance(access, CallerAccess):
        access.close()


def _binding(owner):
    access = getattr(owner, "caller_access", None)
    generation = getattr(owner, "tool_runtime_generation", None)
    if access is None:
        if _binding_required(generation):
            raise AccessDenied
    elif not isinstance(access, CallerAccess) or owner is not access._owner():
        raise AccessDenied
    return access


def require_public(session, name):
    """Pre/post-call jobs cannot challenge or borrow an in-call grant."""
    access = _binding(session)
    if access is None:
        return
    try:
        canonical = session.tool_runtime_registry.canonicalize_tool_name(name)
        if access.rules is not None and access._runtime.caller_access_factory is None:
            # The engine has already selected this job under its own permissions.
            # Automatic email also has an in-call definition, but cleanup does
            # not require exposing that tool to the model. Still deny protected jobs.
            if (session.tool_runtime_generation is not access._runtime
                    or (session.agent_slug, session.context_name) != access._agent
                    or access.rules.policy(access.scope.agent, canonical).accepted_methods() is not None):
                raise AccessDenied
            return
        rule = access.resolve(canonical, {})
    except Exception:
        raise AccessDenied from None
    if rule.permitted is not True or rule.policy.accepted_methods() is not None:
        raise AccessDenied


class _Invocation:
    """One immutable action snapshot. Recheck before effects and on result delivery."""

    def __init__(self, access, owner, context, tool, name, arguments):
        self.access = access
        self.owner = owner
        self.context = context
        self.tool = tool
        self.registry = owner.tool_runtime_registry
        self.name = self.registry.canonicalize_tool_name(name)
        if (self.name not in access.allowed_tools or self.registry.get(name) is not tool
                or self.name != tool.definition.name
                or self.registry.get(self.name) is not tool or type(arguments) is not dict):
            raise AccessDenied
        self.arguments = arguments
        self.snapshot = self._snapshot()
        self.rule = access.resolve(self.name, json.loads(self.snapshot))
        self.request = AccessRequest(access.scope, self.name, self.rule.resource, self.rule.candidate)
        self.protected = self.rule.policy.accepted_methods() is not None
        self.generation = access.verification.generation
        self.finished = False

    def _snapshot(self):
        return json.dumps(self.arguments, allow_nan=False, sort_keys=True, separators=(",", ":"))

    def check_public_route(self, name, args):
        self.check()
        try:
            if name not in self.access.allowed_tools:
                raise AccessDenied
            selected = self.access.resolve(name, args)
            if not selected.permitted or selected.policy.accepted_methods() is not None:
                raise AccessDenied
        except Exception:
            raise AccessDenied from None

    def check(self, *, retired_message=False):
        try:
            if retired_message and (self.protected or self.name in {
                    "blind_transfer", "live_agent_transfer", "attended_transfer", "leave_voicemail",
                    "cancel_transfer", "hangup_call"}):
                raise AccessDenied
            self.access.require_owner(
                self.owner, public_cancel=self.name == "cancel_transfer" and not self.protected,
                retired_message=retired_message,
            )
            if (self.finished or self.owner.tool_runtime_registry is not self.registry
                    or self.name not in self.access.allowed_tools
                    or self.registry.get(self.name) is not self.tool
                    or self.context.call_id != self.owner.call_id
                    or self.context.expected_session is not self.owner
                    or (self.context.turn_check and not self.context.turn_check())
                    or self.snapshot != self._snapshot()
                    or self.rule != self.access.resolve(self.name, json.loads(self.snapshot))):
                raise AccessDenied
            if self.rule.permitted is not True:
                raise AccessDenied
            if self.protected:
                verification = self.access.verification
                if (verification.generation != self.generation
                        or verification.check(self.request, self.rule.policy, permitted=True) is not Decision.ALLOW):
                    raise AccessDenied
        except Exception:
            raise AccessDenied from None

    async def validate(self):
        self.check()
        if self.protected:
            await self.access.confirm(self.rule.candidate)
            self.check()


async def dispatch_retired_message(tool, parameters, context, name):
    """Only the engine's admitted one-shot save, after ruling out a replacement owner."""
    owner = context.expected_session
    try:
        if owner is None or not context.owner_pinned:
            raise AccessDenied
        access = _binding(owner)
        if access is not None:
            parameters = copy.deepcopy(parameters)
            action = _Invocation(access, owner, context, tool, name, parameters)
            action.check(retired_message=True)
    except Exception:
        return blocked_result()
    # No await between the engine's ownership fence, public policy and dispatch.
    return await tool.execute(parameters, context)


async def dispatch(tool, parameters, context, name):
    """Run the original path for unconfigured calls. Fail closed on invalid bindings."""
    owner = getattr(context, "expected_session", None)
    try:
        if owner is None:
            owner = await context.get_session()
        if owner is None:
            raise AccessDenied
        access = _binding(owner)
    except Exception:
        return blocked_result()
    if access is None:
        return await tool.execute(parameters, context)
    try:
        if not context.owner_pinned or await context.get_session() is not owner:
            raise AccessDenied
        isolated = copy.copy(context)
        arguments = copy.deepcopy(parameters)
        action = _Invocation(access, owner, isolated, tool, name, arguments)
        if action.protected and getattr(tool, "supports_caller_verification", False) is not True:
            # Delayed writers must explicitly support a check at their commit boundary.
            raise AccessDenied
        await action.validate()
        if action.protected:
            access.claim(isolated.tool_call_id)
    except Exception:
        return blocked_result()
    # A public transfer must not inherit a grant or bridge into a protected
    # destination via the live-agent wrapper.
    if action.name in {"blind_transfer", "live_agent_transfer", "attended_transfer", "leave_voicemail"}:
        if action.name == "live_agent_transfer":
            isolated.check_public_route = action.check_public_route
        access.revoke()
    if action.protected:
        isolated.check_access = action.check
        isolated.refresh_access = action.validate
    try:
        result = await tool.execute(arguments, isolated)
        if action.protected:
            await action.validate()
        return result
    except AccessDenied:
        return blocked_result()
    except Exception:
        if action.protected:
            # Preserve the engine's stop-on-uncertain-outcome behavior without
            # exposing transport diagnostics to adapters or the next turn.
            raise RuntimeError("Protected tool outcome unknown") from None
        raise
    finally:
        action.finished = True
