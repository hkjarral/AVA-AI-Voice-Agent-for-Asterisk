"""Named administrator session controls for private phone-line labels."""

import sqlite3
from fastapi import APIRouter, Depends, Response, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from api.chat import approval_admin
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, cap, policy
from services import chat_phone_lines as lines

router = APIRouter(route_class=PrivateInputRoute)


class Name(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected: int = Field(ge=1, lt=2**63)
    name: str | None = Field(max_length=80)


@router.get("/phone-lines")
@policy(cap("config.read"))
async def view(response: Response, principal: Principal = Depends(get_principal)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await lines.view(principal)
    except (sqlite3.Error, OSError, ValueError):
        raise HTTPException(
            503, "Phone line names are unavailable. No line was selected."
        ) from None


@router.put("/phone-lines/{line_id}/name")
@policy(SESSION_APPROVAL)
async def name(
    line_id: str,
    body: Name,
    response: Response,
    principal: Principal = Depends(approval_admin),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await lines.name(
            principal, line_id, expected=body.expected, value=body.name
        )
    except (sqlite3.Error, OSError, ValueError):
        raise HTTPException(
            503, "Phone line names are unavailable. Nothing was changed."
        ) from None
