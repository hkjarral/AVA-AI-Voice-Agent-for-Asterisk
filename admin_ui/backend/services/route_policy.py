"""Declare the policy on each endpoint and enforce it before its handler runs."""
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request

from services.accounts import CAPABILITIES
from services.principal import Principal, get_principal


@dataclass(frozen=True)
class Policy:
    kind: str
    names: tuple[str, ...] = ()


CHAT_DECISION_PATH = "/internal/chat/proposal-decision"
CHAT_APPROVAL = Policy("chat-approval", ("config.approve",))
CHAT_SIGNED = Policy("service", ("chat",))
AGENT_SIGNED = Policy("service", ("agent",))
PUBLIC = Policy("public")
AUTHENTICATED = Policy("authenticated")
ADMIN = Policy("admin")
SESSION_APPROVAL = Policy("session", ("config.approve",))
MCP_PATH = "/api/v1/mcp"
MCP_TOKEN = Policy("token", ("mcp",))
PUBLIC_PATHS = frozenset({"/api/auth/login", "/health", "/assets", "/{full_path:path}"})


def cap(name: str) -> Policy:
    if name not in CAPABILITIES:
        raise ValueError("Unknown capability")
    return Policy("cap", (name,))


def service(*names: str) -> Policy:
    if not names or set(names) != {"assistant"}:
        raise ValueError("Unknown service identity")
    return Policy("service", names)


def credential(name: str) -> Policy:
    if name not in {"speech", "engine_push", "engine-phone"}:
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
    if rule in (CHAT_SIGNED, CHAT_APPROVAL):
        from services.chat_boundary import PATHS
        scoped = path == CHAT_DECISION_PATH if rule == CHAT_APPROVAL else path in PATHS and path != CHAT_DECISION_PATH
        return scoped and principal.kind == "service" and principal.id == "chat" and principal.on_behalf_of is None
    if rule == AGENT_SIGNED:
        from services.agent_boundary import PATHS as AGENT_PATHS
        return path in AGENT_PATHS and principal.kind == "service" and principal.id == "agent" and principal.on_behalf_of is None
    if rule == MCP_TOKEN:
        return path == MCP_PATH and principal.kind == "token" and principal.has("mcp")
    if principal.kind == "service":
        return rule.kind == "service" and principal.id in rule.names
    if principal.kind == "token" and not path.startswith("/api/v1/"):
        return False
    if rule == SESSION_APPROVAL:
        return principal.kind == "user" and principal.on_behalf_of is None and principal.is_admin and principal.has("config.approve")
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
    if rule == credential("engine-phone"):
        from api.phone_boundary import has_phone_identity
        if not has_phone_identity(request.scope):
            raise HTTPException(401, "Engine phone signature required")
        return
    if rule.kind == "credential":
        if principal:
            raise HTTPException(403, "Dedicated service credential required")
        if rule.names == ("speech",):
            from api.speech import require_speech_auth
            await require_speech_auth(request)
        else:
            from api.live_status import _require_push_auth
            _require_push_auth(request.headers.get("authorization"))
        return
    if principal is None:
        raise HTTPException(401, "Authentication required")
    token_read = principal.kind == "token" and request.url.path.startswith("/api/v1/") and rule.kind == "cap"
    if not permits(rule, principal, request.url.path):
        if token_read:
            from services.token_reads import refuse_token_route
            await refuse_token_route(principal, request)
        raise HTTPException(403, "Access denied")
    if token_read:
        request.state.v1_read_token = principal
    request.state.ava_policy_admitted = True
