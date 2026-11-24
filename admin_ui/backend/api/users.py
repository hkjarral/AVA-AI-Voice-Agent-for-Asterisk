"""Administrator-only management of named operators."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from services.account_audit import deliver_after_write
from services.accounts import AccountStore, CAPABILITIES, ROLE_CAPABILITIES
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
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr = Field(min_length=1, max_length=1024)
    role: Literal["admin", "viewer"]
    extra_capabilities: list[str] = Field(default_factory=list)


class Grants(Input):
    role: Literal["admin", "viewer"] | None = None
    extra_capabilities: list[str] | None = None


class Password(Input):
    password: SecretStr = Field(min_length=1, max_length=1024)


class Disabled(Input):
    disabled: StrictBool


def public(account):
    return {"id":account.id, "username":account.username, "role":account.role,
            "extra_capabilities":sorted(account.extra_capabilities), "capabilities":sorted(account.capabilities),
            "is_recovery":account.is_recovery, "disabled":account.disabled}


def mutate(operation):
    store = AccountStore()
    try:
        account = operation(store)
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
                                             body.extra_capabilities, actor=principal.name))


@router.patch("/{account_id}")
def change_access(account_id: str, body: Grants, principal: Principal = Depends(admin)):
    return mutate(lambda store: store.update(account_id, role=body.role, extra_capabilities=body.extra_capabilities,
                                             actor=principal.name))


@router.post("/{account_id}/password")
def reset_password(account_id: str, body: Password, principal: Principal = Depends(admin)):
    return mutate(lambda store: store.set_password(account_id, body.password.get_secret_value(), actor=principal.name))


@router.post("/{account_id}/disabled")
def change_disabled(account_id: str, body: Disabled, principal: Principal = Depends(admin)):
    return mutate(lambda store: store.set_disabled(account_id, body.disabled, actor=principal.name))
