"""Administrator-session management of installation chat operations."""

from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Response

from api.chat import ApprovalSetting, approval_admin, storage
from services import chat_action_settings
from services.principal import Principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, policy

router = APIRouter(route_class=PrivateInputRoute)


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
