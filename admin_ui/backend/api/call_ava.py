"""Operator settings for the built-in Call AVA phone interface."""
from contextlib import contextmanager
import asyncio
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from services import call_ava, call_ava_routes
from services.admin_state import AdminStateError
from services.config_actor import actor_from_principal
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, cap, policy

router = APIRouter(route_class=PrivateInputRoute)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Engine(Input):
    kind: Literal["provider", "pipeline"]
    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")


class Version(Input):
    expected_version: int = Field(ge=1)


class Settings(Version):
    enabled: StrictBool
    allowlist: list[Annotated[str, Field(pattern=r"^[0-9]{1,32}$")]] = Field(max_length=256)
    engine: Engine | None

    @field_validator("allowlist")
    @classmethod
    def unique_extensions(cls, values):
        return sorted(set(values))


@contextmanager
def errors():
    try:
        yield
    except call_ava.StaleSettings:
        raise HTTPException(409, "Call AVA settings changed. Refresh and try again.") from None
    except (AdminStateError, OSError, sqlite3.Error):
        raise HTTPException(503, "Call AVA private settings are unavailable.") from None


@router.get("")
@policy(cap("config.read"))
async def get_settings(response: Response, principal: Principal = Depends(get_principal)):
    response.headers["Cache-Control"] = "no-store"
    own_admin = principal.kind == "user" and principal.is_admin and principal.on_behalf_of is None
    with errors():
        settings = await asyncio.to_thread(call_ava.read, reveal=own_admin)
        settings["extension"] = await call_ava_routes.verified_extension()
        reason, options = await asyncio.to_thread(call_ava_routes.describe, settings["engine"], choices=own_admin)
        settings["route_reason"] = reason
        if own_admin:
            settings["engine_options"] = options
        return settings


@router.put("")
@policy(SESSION_APPROVAL)
def save_settings(body: Settings, principal: Principal = Depends(get_principal)):
    engine = body.engine
    with errors():
        if engine and call_ava_routes.describe(engine.model_dump(), choices=False)[0]:
            raise HTTPException(422, "Choose a configured voice provider or pipeline.")
        return call_ava.update(expected=body.expected_version, actor=actor_from_principal(principal),
                               settings=(body.enabled, body.allowlist, engine.model_dump() if engine else None))


@router.post("/regenerate-pin")
@policy(SESSION_APPROVAL)
def regenerate(body: Version, principal: Principal = Depends(get_principal)):
    with errors():
        return call_ava.update(expected=body.expected_version, actor=actor_from_principal(principal))


@router.post("/locks/{id}/clear")
@policy(SESSION_APPROVAL)
def clear_extension_lock(id: str, principal: Principal = Depends(get_principal)):
    from services.call_ava_gate import clear_lock
    with errors():
        return clear_lock(id, actor_from_principal(principal))
