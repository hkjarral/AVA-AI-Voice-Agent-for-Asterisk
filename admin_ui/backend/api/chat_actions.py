"""Administrator-session management of installation chat operations."""

from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Response

from api.chat import ApprovalSetting, approval_admin, storage
from services import chat_action_settings
from services.principal import Principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, policy
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(route_class=PrivateInputRoute)


class BackupSettings(BaseModel):
    model_config = ConfigDict(strict=True,extra="forbid")
    default: str | None = Field(None,max_length=128)
    overrides: dict[str,str] = Field(default_factory=dict,max_length=512)
    expected: int = Field(ge=1)


@router.get("/actions/backups")
@policy(SESSION_APPROVAL)
def backups(response:Response,principal:Principal=Depends(approval_admin)):
    from services.chat_engine_settings import view
    with operation(response): return view()


@router.put("/actions/backups")
@policy(SESSION_APPROVAL)
def save_backups(body:BackupSettings,response:Response,principal:Principal=Depends(approval_admin)):
    from services.chat_engine_settings import configure
    with operation(response):
        try:
            return configure(body.default,body.overrides,expected=body.expected,actor=principal)
        except ValueError:
            raise HTTPException(422,"Choose current agents and configured engines.") from None


@router.post("/actions/engine-check/{name}")
@policy(SESSION_APPROVAL)
def engine_check(name:str,response:Response,principal:Principal=Depends(approval_admin)):
    from services.chat_engine_health import check
    with operation(response): return check(name)


@contextmanager
def operation(response):
    response.headers["Cache-Control"] = "no-store"
    with storage():
        try:
            yield
        except chat_action_settings.Stale:
            raise HTTPException(409, "This switch changed. Refresh Operations before editing it.") from None
        except chat_action_settings.Unavailable:
            raise HTTPException(404, "This action has no independent switch.") from None


@router.get("/actions")
@policy(SESSION_APPROVAL)
def operations(response: Response, principal: Principal = Depends(approval_admin)):
    with operation(response):
        return chat_action_settings.read()


@router.put("/actions/master")
@policy(SESSION_APPROVAL)
def master(body: ApprovalSetting, response: Response, principal: Principal = Depends(approval_admin)):
    with operation(response):
        return chat_action_settings.configure_master(body.enabled, expected=body.expected, actor=principal)


@router.put("/actions/settings/{name}")
@policy(SESSION_APPROVAL)
def action(
    name: str, body: ApprovalSetting, response: Response, principal: Principal = Depends(approval_admin)
):
    with operation(response):
        return chat_action_settings.configure_action(
            name, body.enabled, expected=body.expected, actor=principal
        )
