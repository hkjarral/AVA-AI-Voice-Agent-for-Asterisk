"""Independent Asterisk route, diagnostic audio, and human audio observations."""

import asyncio
from contextlib import contextmanager
import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, StrictBool, field_validator

from services import pbx_audio as audio, pbx_journal, pbx_setup
from services.principal import get_principal
from services.route_policy import SESSION_APPROVAL, cap, policy

router = APIRouter()
Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class Agent(audio.Strict):
    agent: Slug


class Consent(Agent):
    consent: StrictBool

    @field_validator("consent")
    @classmethod
    def explicit(cls, value):
        if not value:
            raise ValueError("Confirm human two-way audio after a real call.")
        return value


def _require_admin(principal):
    if getattr(principal, "kind", None) != "user" or not principal.is_admin or principal.on_behalf_of is not None:
        raise HTTPException(403, "An administrator's own session is required.")


@contextmanager
def result_errors():
    try:
        yield
    except audio.Missing:
        raise HTTPException(
            404, "The requested Agent or self-test was not found."
        ) from None
    except (audio.Busy, pbx_setup.Refused):
        raise HTTPException(
            409,
            "The route, idle state or completion of the previous operation could not be verified.",
        ) from None
    except pbx_journal.JournalError as exc:
        if exc.args == ("busy",):
            raise HTTPException(
                409, "Another Asterisk operation is in progress."
            ) from None
        raise HTTPException(503, "The Asterisk setup journal is unavailable.") from None
    except (RuntimeError, OSError, sqlite3.Error, ValueError):
        raise HTTPException(
            503, "Asterisk or the local diagnostic service is unavailable."
        ) from None


@router.post("/selftest", status_code=202, response_model=audio.Started)
@policy(SESSION_APPROVAL)
async def start(body: Agent, principal=Depends(get_principal)):
    _require_admin(principal)
    with result_errors():
        return await audio.start(body.agent)


@router.get("/selftest/{id}", response_model=audio.Report)
@policy(cap("config.read"))
async def report(id: str):
    with result_errors():
        return await audio.report(id)


@router.get("/audio-confirmation", response_model=audio.Confirmation)
@policy(cap("config.read"))
async def confirmation(agent: Annotated[str, Query(pattern=r"^[A-Za-z0-9_-]{1,64}$")]):
    with result_errors():
        return await asyncio.to_thread(audio.confirmation, agent)


@router.post("/confirm-audio", response_model=audio.Confirmation)
@policy(SESSION_APPROVAL)
async def confirm(body: Consent, principal=Depends(get_principal)):
    _require_admin(principal)
    with result_errors():
        return await asyncio.to_thread(audio.confirmation, body.agent, actor=principal)
