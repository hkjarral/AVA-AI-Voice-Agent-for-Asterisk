"""Declare the policy on each endpoint and enforce it before its handler runs."""
import asyncio
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request

from services.accounts import CAPABILITIES
from services.principal import Principal, get_principal


@dataclass(frozen=True)
class Policy:
    kind: str
    names: tuple[str, ...] = ()


PUBLIC = Policy("public")
AUTHENTICATED = Policy("authenticated")
ADMIN = Policy("admin")
PUBLIC_PATHS = frozenset({"/api/auth/login", "/health", "/assets", "/{full_path:path}"})


def cap(name: str) -> Policy:
    if name not in CAPABILITIES:
        raise ValueError("Unknown capability")
    return Policy("cap", (name,))


def service(*names: str) -> Policy:
    if not names or not set(names) <= {"assistant", "gateway"}:
        raise ValueError("Unknown service identity")
    return Policy("service", names)


def credential(name: str) -> Policy:
    if name not in {"speech", "engine_push"}:
        raise ValueError("Unknown dedicated credential")
    return Policy("credential", (name,))


def policy(value: Policy):
    def decorate(endpoint):
        endpoint.__ava_policy__ = value
        return endpoint
    return decorate


def policy_of(route):
    return getattr(getattr(route, "endpoint", None) or getattr(route, "app", None), "__ava_policy__", None)


def router_policy(router, value: Policy):
    from fastapi.routing import iter_route_contexts
    for resolved in iter_route_contexts(router.routes):
        if policy_of(resolved.route) is None and hasattr(resolved.route, "endpoint"):
            policy(value)(resolved.route.endpoint)


def request_policy(request):
    endpoint = request.scope.get("endpoint")
    return getattr(endpoint, "__ava_policy__", None) or ADMIN


def permits(rule, principal, path):
    if principal.kind == "service":
        return rule.kind == "service" and principal.id in rule.names
    if principal.kind == "token" and not path.startswith("/api/v1/"):
        return False
    if rule == ADMIN:
        return principal.kind == "user" and principal.is_admin
    if rule.kind == "cap":
        return principal.has(rule.names[0])
    return rule == AUTHENTICATED and (principal.kind == "user" or
                                      principal.kind == "token" and path == "/api/v1/openapi.json")


async def enforce(request: Request, principal: Principal | None = Depends(get_principal)):
    rule = request_policy(request)
    if rule == PUBLIC:
        if principal and principal.kind != "user":
            raise HTTPException(403, "Credential not allowed here")
        return
    if rule.kind == "credential":
        if principal:
            raise HTTPException(403, "Dedicated service credential required")
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.casefold() == "bearer" and value.startswith(("ava_", "avs_")):
            from services.service_identities import is_issued_bearer
            if await asyncio.to_thread(is_issued_bearer, value):
                raise HTTPException(403, "Credential not allowed here")
        if rule.names == ("speech",):
            from api.speech import require_speech_auth
            await require_speech_auth(request)
        else:
            from api.live_status import _require_push_auth
            _require_push_auth(request.headers.get("authorization"))
        return
    if principal is None:
        raise HTTPException(401, "Authentication required")
    if not permits(rule, principal, request.url.path):
        raise HTTPException(403, "Access denied")
    request.state.ava_policy_admitted = True
