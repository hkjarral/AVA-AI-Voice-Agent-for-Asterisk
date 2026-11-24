"""Resolve authenticated people and their current grants at the request boundary."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from time import monotonic as _clock
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request
from jose import JWTError, jwt

from services.accounts import AccountStore, ROLE_CAPABILITIES


@dataclass(frozen=True)
class Principal:
    kind: Literal["user", "service", "token"]
    id: str
    name: str
    capabilities: frozenset[str]
    is_admin: bool
    on_behalf_of: Principal | None = None

    def has(self, capability: str) -> bool:
        return capability in self.capabilities and (self.on_behalf_of is None or self.on_behalf_of.has(capability))


def _unauthorized():
    return HTTPException(401, "Could not validate credentials", headers={"WWW-Authenticate":"Bearer"})


def named_user(account, password_hash):
    import auth
    return auth.UserInDB(username=account.username, hashed_password=password_hash, account_id=account.id,
                         role=account.role, capabilities=sorted(account.capabilities),
                         is_recovery=False, token_version=account.token_version, session_generation=account.session_generation)


def _resolve_session(token):
    import auth
    try:
        claims = jwt.decode(token, auth.SECRET_KEY, algorithms=[auth.ALGORITHM])
    except JWTError:
        raise _unauthorized() from None
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise _unauthorized()
    if subject.startswith("u:") and "tv" in claims:
        store = AccountStore()
        snapshot = store.credential_snapshot(account_id=subject[2:])
        if snapshot is None:
            raise _unauthorized()
        account, password_hash = snapshot
        if (account.disabled or type(claims["tv"]) is not int or account.token_version != claims["tv"]
                or claims.get("ag", "") != account.session_generation
                or any(name.casefold() == account.username.casefold() for name in auth.read_login_directory()[0])):
            raise _unauthorized()
        user = named_user(account, password_hash)
    else:
        user = auth.get_user(subject)
        if user is None or user.disabled:
            raise _unauthorized()
        version = auth.recovery_password_version(subject,user.hashed_password)
        if 'pv' in claims:
            if not isinstance(claims['pv'],str) or not auth.secrets.compare_digest(claims['pv'],version):
                raise _unauthorized()
        elif user.previous_sessions_revoked or not AccountStore().accept_legacy_version(subject,version):
            raise _unauthorized()
        user.capabilities = sorted(ROLE_CAPABILITIES["admin"])
    principal = Principal("user", user.account_id, user.username, frozenset(user.capabilities), user.role == "admin")
    budget_id = claims.get("jti") or json.dumps(claims, sort_keys=True)
    return principal, user, budget_id


async def session(request: Request, token: str):
    from auth import _EXEMPT_PATHS
    # Scope the cached result to this HTTP request. A WebSocket re-check must
    # explicitly resolve a new snapshot from the store.
    cached = getattr(request.state, "ava_session", None)
    if cached is None:
        cached = await asyncio.to_thread(_resolve_session, token)
        request.state.ava_session = cached
    if cached[1].must_change_password and request.url.path not in _EXEMPT_PATHS:
        raise HTTPException(403, "Password change required before using the API")
    request.state.password_budget_id = cached[2]
    return cached[0], cached[1]


def _service(token, behalf):
    from services.service_identities import verify_service_token

    name = verify_service_token(token)
    if name is None:
        raise _unauthorized()
    if name == "assistant":
        if behalf is not None:
            raise HTTPException(403, "This service cannot delegate")
        return Principal("service", name, name, frozenset({"calls.read", "config.read"}), False)
    if not behalf:
        raise HTTPException(400, "A named account is required")
    store = AccountStore()
    account = store.get(behalf)
    import auth
    if (account is None or account.is_recovery or account.disabled
            or any(n.casefold() == account.username.casefold() for n in auth.read_login_directory()[0])):
        raise HTTPException(403, "Delegated account unavailable")
    delegated = Principal("user", account.id, account.username, account.capabilities, account.role == "admin")
    return Principal("service", name, name, delegated.capabilities, False, on_behalf_of=delegated)


async def get_principal(request: Request) -> Principal | None:
    from services.route_policy import MCP_TOKEN, PUBLIC, request_policy

    rule = request_policy(request)
    if rule.kind == "credential":
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.casefold() == "bearer" and value.startswith(("ava_", "avs_")):
            from services.service_identities import is_issued_bearer
            if await asyncio.to_thread(is_issued_bearer, value):
                raise HTTPException(403, "Credential not allowed here")
        return None  # This route authenticates its configured credential in enforce().
    if rule == PUBLIC:
        header = request.headers.get("authorization", "").partition(" ")
        if header[0].casefold() == "bearer" and header[2].startswith(("avs_", "ava_")):
            raise HTTPException(403, "Credential not allowed here")
        return None
    if rule != MCP_TOKEN:
        return await _bearer_principal(request, rule)

    from services import token_reads
    try:
        principal = await _bearer_principal(request, rule)
    except HTTPException as error:
        if error.status_code in {401, 403}:
            label = "mcp_auth_invalid" if "authorization" in request.headers else "mcp_auth_missing"
            await token_reads.mcp_auth_failure(label)
        raise
    if principal.kind != "token" or not principal.has("mcp"):
        await token_reads.mcp_auth_failure("mcp_auth_denied", principal.id if principal.kind == "token" else None)
    return principal


async def _bearer_principal(request, rule):
    from auth import oauth2_scheme
    from services.route_policy import MCP_TOKEN

    token = await oauth2_scheme(request)
    if token.startswith("avs_"):
        if rule.kind != "service":
            raise HTTPException(403, "Credential not allowed here")
        return await asyncio.to_thread(_service, token, request.headers.get("x-ava-on-behalf-of"))
    if token.startswith("ava_"):
        if not (request.url.path.startswith("/api/v1/") or (request.url.path == "/mcp" and rule == MCP_TOKEN)):
            raise HTTPException(403, "Credential not allowed here")
        from services.api_tokens import verify_token
        identity = await asyncio.to_thread(verify_token, token)
        if identity is None:
            raise _unauthorized()
        return Principal("token", identity.id, identity.name, identity.scopes, False)
    principal, _ = await session(request, token)
    return principal


async def stream_principal(request: Request, previous: Principal) -> Principal | None:
    """A status stream rechecks its session on events and on its 20-second idle heartbeat."""
    now = _clock()
    deadline = getattr(request.state, "ava_stream_recheck", None)
    if deadline is None or now < deadline:
        if deadline is None:
            request.state.ava_stream_recheck = now + 30
        return previous
    from auth import oauth2_scheme
    try:
        principal, user, _ = await asyncio.to_thread(_resolve_session, await oauth2_scheme(request))
        if user.must_change_password or principal.id != previous.id:
            return None
    except (HTTPException, OSError, sqlite3.Error):
        return None
    request.state.ava_stream_recheck = now + 30
    return principal
