"""Administrator-only management of named operators."""
from datetime import datetime
import re
import sqlite3
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from services import api_tokens, mcp_settings
from services.admin_state import AdminStateError
from services.config_actor import actor_from_principal
from services.account_audit import deliver_after_write
from services.accounts import AccountAction, AccountStore, CAPABILITIES, ROLE_CAPABILITIES, StaleAccountEdit
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute


def admin(principal: Principal = Depends(get_principal)):
    if principal.kind != "user" or not principal.is_admin:
        raise HTTPException(403, "Administrator access required")
    return principal


router = APIRouter(route_class=PrivateInputRoute, dependencies=[Depends(admin)])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewUser(Input):
    username: str = Field(min_length=3, max_length=64)
    password: SecretStr = Field(min_length=10, max_length=1024)
    role: Literal["admin", "viewer"]
    extra_capabilities: list[str] = Field(default_factory=list)


class Grants(Input):
    role: Literal["admin", "viewer"] | None = None
    extra_capabilities: list[str] | None = None


class Password(Input):
    password: SecretStr = Field(min_length=10, max_length=1024)


class Disabled(Input):
    disabled: StrictBool


def account_action(principal: Principal = Depends(admin), idempotency_key: UUID | None = Header(default=None),
                   if_match: str | None = Header(default=None)):
    if if_match is not None and not re.fullmatch(r'"[0-9a-f]{32}"', if_match):
        raise HTTPException(400, "Invalid account edit version")
    return AccountAction(principal.id, str(idempotency_key) if idempotency_key else None,
                         if_match[1:-1] if if_match else None)


def public(account):
    return {"id":account.id, "username":account.username, "role":account.role,
            "extra_capabilities":sorted(account.extra_capabilities), "capabilities":sorted(account.capabilities),
            "is_recovery":account.is_recovery, "disabled":account.disabled, "edit_version":account.edit_version}


def mutate(operation):
    store = AccountStore()
    try:
        account = operation(store)
    except StaleAccountEdit as exc:
        raise HTTPException(412, {"message":"This user has changed. Review current access and retry.",
                                  "current":public(exc.current)}) from None
    except KeyError:
        raise HTTPException(404, "User not found") from None
    except ValueError as exc:
        message = str(exc)
        if message in {"The recovery account is managed on the host", "Keep at least one enabled administrator",
                       "Username is already in use", "reserved"}:
            raise HTTPException(409, "Username is reserved" if message == "reserved" else message) from None
        raise HTTPException(422, "Invalid account settings") from None
    deliver_after_write(store)
    return public(account)


@router.get("")
def list_users():
    return {"users":[public(a) for a in AccountStore().list()], "capabilities":list(CAPABILITIES),
            "roles":{role:sorted(grants) for role,grants in ROLE_CAPABILITIES.items()}}


@router.post("", status_code=201)
def create_user(body: NewUser, principal: Principal = Depends(admin)):
    return mutate(lambda store: store.create(body.username, body.password.get_secret_value(), body.role,
                                             body.extra_capabilities, actor=actor_from_principal(principal)))


class NewToken(Input):
    name: str = Field(min_length=1, max_length=128)
    scopes: list[str] = Field(min_length=1, max_length=len(api_tokens.SCOPES))
    expires_at: datetime | None = None


class MCPAccess(Input):
    enabled: StrictBool
    expected: StrictBool


@router.get("/mcp-server")
def get_mcp_access():
    try:
        return {"enabled": mcp_settings.current()}
    except (OSError, sqlite3.Error, AdminStateError):
        raise HTTPException(503, "MCP access settings are unavailable.") from None


@router.put("/mcp-server")
def set_mcp_access(body: MCPAccess, principal: Principal = Depends(admin)):
    try:
        return {"enabled": mcp_settings.set_enabled(body.enabled, expected=body.expected,
                                                    actor=actor_from_principal(principal))}
    except mcp_settings.SettingChanged:
        raise HTTPException(409, "MCP access changed. Review the current setting.") from None
    except (OSError, sqlite3.Error, AdminStateError):
        raise HTTPException(503, "MCP access settings are unavailable.") from None


@router.get("/tokens")
def tokens():
    return {"tokens":api_tokens.list_tokens(AccountStore()), "scopes":list(api_tokens.SCOPES)}


@router.post("/tokens", status_code=201)
def create_token(body: NewToken, response: Response, principal: Principal = Depends(admin),
                 idempotency_key: UUID | None = Header(default=None)):
    store = AccountStore()
    try:
        item = api_tokens.issue(store, name=body.name, scopes=body.scopes, expires_at=body.expires_at,
                                actor=actor_from_principal(principal), creator_id=principal.id, request_id=idempotency_key)
    except api_tokens.AlreadyIssued as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    deliver_after_write(store)
    response.headers["Cache-Control"] = "no-store"
    return item


@router.delete("/tokens/{token_id}", status_code=204)
def revoke_token(token_id: str, principal: Principal = Depends(admin)):
    store = AccountStore()
    try:
        api_tokens.revoke(store, token_id, actor_from_principal(principal))
    except KeyError:
        raise HTTPException(404, "API token not found") from None
    deliver_after_write(store)
    return Response(status_code=204)


@router.patch("/{account_id}")
def change_access(account_id: str, body: Grants, principal: Principal = Depends(admin),
                  action: AccountAction = Depends(account_action)):
    return mutate(lambda store: store.update(account_id, role=body.role, extra_capabilities=body.extra_capabilities,
                                             actor=actor_from_principal(principal), action=action))


@router.post("/{account_id}/password")
def reset_password(account_id: str, body: Password, principal: Principal = Depends(admin),
                   action: AccountAction = Depends(account_action)):
    return mutate(lambda store: store.set_password(account_id, body.password.get_secret_value(),
                                                    actor=actor_from_principal(principal), request_id=action.request_id if not action.expected_version else None,
                                                    action=action if action.expected_version else None))


@router.post("/{account_id}/disabled")
def change_disabled(account_id: str, body: Disabled, principal: Principal = Depends(admin),
                    action: AccountAction = Depends(account_action)):
    return mutate(lambda store: store.set_disabled(account_id, body.disabled, actor=actor_from_principal(principal), action=action))
