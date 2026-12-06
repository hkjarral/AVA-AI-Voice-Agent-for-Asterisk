"""Administrator-only calling hours, limits and system do-not-call editor."""
from contextlib import contextmanager
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from api.chat import approval_admin
from services import oneshot_controls
from services.principal import Principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, policy

router = APIRouter(route_class=PrivateInputRoute)


class CallingSettings(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    timezone: str = Field(min_length=1, max_length=100)
    window_start: str | None
    window_end: str | None
    daily_cap: int = Field(ge=1, le=50)
    ring_timeout_seconds: int = Field(ge=5, le=60)
    connected_cap_seconds: int = Field(ge=15, le=600)
    outbound_agent_slug: str | None = Field(default=None, max_length=200)
    account_caps: dict[str, int] = Field(default_factory=dict, max_length=1000)
    expected: int = Field(ge=1)


class Suppression(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    number: str = Field(min_length=3, max_length=80)
    expected: int = Field(ge=1)
    remove: bool = False


@contextmanager
def operation(response):
    response.headers["Cache-Control"] = "no-store"
    try:
        yield
    except oneshot_controls.Stale:
        raise HTTPException(409, "Calling controls changed. Refresh Calling before editing them.") from None
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "Calling controls are unavailable. Refresh Calling before requesting a call.") from None
    except ValueError:
        raise HTTPException(422, "Choose valid calling hours, limits, accounts and phone numbers.") from None


@router.get("/calling")
@policy(SESSION_APPROVAL)
def calling(response: Response, principal: Principal = Depends(approval_admin)):
    with operation(response):
        return oneshot_controls.view()


@router.put("/calling")
@policy(SESSION_APPROVAL)
def configure(body: CallingSettings, response: Response, principal: Principal = Depends(approval_admin)):
    with operation(response):
        return oneshot_controls.configure(body.model_dump(exclude={"account_caps", "expected"}), body.account_caps,
                                          expected=body.expected, actor=principal)


@router.put("/calling/suppression")
@policy(SESSION_APPROVAL)
def suppression(body: Suppression, response: Response, principal: Principal = Depends(approval_admin)):
    with operation(response):
        return oneshot_controls.suppress(body.number, expected=body.expected, remove=body.remove, actor=principal)


@router.get("/calling/attempts")
@policy(SESSION_APPROVAL)
def attempts(response: Response, principal: Principal = Depends(approval_admin)):
    from services.chat_call_results import recent
    if not principal.has("calls.read"):
        raise HTTPException(403, "Call History permission is required.")
    with operation(response):
        rows = recent(principal)
        if rows is None:
            raise HTTPException(503, "Call attempts are unavailable. Check Call History before requesting another call.")
        return {"attempts": rows}


class DraftApproval(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=1)
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.get("/calling/drafts/{job_id}")
@policy(SESSION_APPROVAL)
def call_draft(job_id: str, response: Response, principal: Principal = Depends(approval_admin)):
    from services import chat_call_draft_view
    response.headers["Cache-Control"] = "no-store"
    try:
        return chat_call_draft_view.read(principal,job_id)
    except chat_call_draft_view.Unavailable:
        raise HTTPException(404,"Draft unavailable. Request a fresh review from the original linked account.") from None


@router.post("/calling/drafts/{job_id}/approve")
@policy(SESSION_APPROVAL)
def approve_call_draft(job_id: str, body: DraftApproval, response: Response, principal: Principal = Depends(approval_admin)):
    from services import chat_call_web
    with operation(response):
        return chat_call_web.approve(principal,job_id,body.version,body.content_hash)


class RouteTest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    number: str = Field(min_length=1, max_length=80)


@router.post("/bot/calling/route-test")
@policy(SESSION_APPROVAL)
async def route_test(body: RouteTest, response: Response, principal: Principal = Depends(approval_admin)):
    from services import calling_route
    if not principal.has("config.read"):
        raise HTTPException(403, "Configuration read permission is required.")
    response.headers["Cache-Control"] = "no-store"
    try:
        return (await calling_route.check(body.number)).model_dump()
    except ValueError:
        raise HTTPException(422, "Enter the phone number to test, digits only.") from None
