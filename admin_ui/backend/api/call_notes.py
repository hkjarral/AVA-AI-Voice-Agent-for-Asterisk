from contextlib import contextmanager
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from services import call_notes
from services.admin_state import AdminStateError
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import cap, policy

router = APIRouter(route_class=PrivateInputRoute)


class CreateNote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str
    follow_up: bool = False


class EditNote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=1)
    text: str | None = None
    follow_up: bool | None = None
    done: bool | None = None


@contextmanager
def result(response, principal):
    response.headers["Cache-Control"] = "no-store"
    if (
        principal.kind != "user"
        or principal.on_behalf_of is not None
        or principal.id == "recovery"
    ):
        raise HTTPException(403, "Use a named account with call content access.")
    try:
        yield
    except call_notes.Forbidden:
        raise HTTPException(403, "Access to this note is restricted.") from None
    except call_notes.Missing:
        raise HTTPException(404, "Call or note was not found.") from None
    except call_notes.LimitReached:
        raise HTTPException(
            409, "This call has 100 notes. Edit an existing note."
        ) from None
    except call_notes.Conflict:
        raise HTTPException(
            409, "The note changed. Reload the notes before editing."
        ) from None
    except call_notes.Invalid:
        raise HTTPException(
            422, "Use 1 to 2000 characters. Only follow-ups can be marked done."
        ) from None
    except (OSError, sqlite3.Error, AdminStateError):
        raise HTTPException(
            503, "Call notes are unavailable. Check the shared call history connection."
        ) from None


@router.get("/calls/{record_id}/notes")
@policy(cap("calls.content"))
def list_notes(
    record_id: str, response: Response, principal: Principal = Depends(get_principal)
):
    with result(response, principal):
        return call_notes.list_notes(principal, record_id)


@router.post("/calls/{record_id}/notes")
@policy(cap("calls.content"))
def create_note(
    record_id: str,
    body: CreateNote,
    response: Response,
    principal: Principal = Depends(get_principal),
):
    with result(response, principal):
        return call_notes.add_note(
            principal, record_id, body.text, follow_up=body.follow_up
        )


@router.patch("/calls/{record_id}/notes/{note_id}")
@policy(cap("calls.content"))
def edit_note(
    record_id: str,
    note_id: str,
    body: EditNote,
    response: Response,
    principal: Principal = Depends(get_principal),
):
    with result(response, principal):
        return call_notes.edit_note(
            principal,
            record_id,
            note_id,
            body.expected_version,
            body.model_dump(exclude={"expected_version"}, exclude_unset=True),
        )
