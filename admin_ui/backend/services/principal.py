"""Resolve authenticated people and their current grants at the request boundary."""
from __future__ import annotations

import asyncio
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
                         is_recovery=False, token_version=account.token_version)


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
                or any(name.casefold() == account.username.casefold() for name in auth.load_users())):
            raise _unauthorized()
        user = named_user(account, password_hash)
    else:
        user = auth.get_user(subject)
        if user is None or user.disabled:
            raise _unauthorized()
        user.capabilities = sorted(ROLE_CAPABILITIES["admin"])
    principal = Principal("user", user.account_id, user.username, frozenset(user.capabilities), user.role == "admin")
    return principal, user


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
    return cached


async def get_principal(request: Request) -> Principal | None:
    from auth import oauth2_scheme
    from services.route_policy import PUBLIC, request_policy

    rule = request_policy(request)
    if rule == PUBLIC or rule.kind == "credential":
        header = request.headers.get("authorization", "").partition(" ")
        if header[0].casefold() == "bearer" and header[2].startswith(("avs_", "ava_")):
            raise HTTPException(403, "Credential not allowed here")
        return None
    principal, _ = await session(request, await oauth2_scheme(request))
    return principal
