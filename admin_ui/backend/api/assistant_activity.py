"""Administrator view of the chat Activity log and its opt-in text capture."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StrictBool

from services import assistant_actions
from services.principal import get_principal
from services.route_policy import SESSION_APPROVAL, policy

router = APIRouter()


class Capture(BaseModel):
    model_config = ConfigDict(extra='forbid')
    capture_text: StrictBool
    expected: StrictBool


@router.get('/activity')
@policy(SESSION_APPROVAL)
async def activity(before: int | None = Query(None,gt=0,lt=2**63),limit: int = Query(25,ge=1,le=100)):
    return await asyncio.to_thread(assistant_actions.recent,before=before,limit=limit)


@router.get('/activity/settings')
@policy(SESSION_APPROVAL)
async def settings():
    return await asyncio.to_thread(assistant_actions.settings)


@router.put('/activity/settings')
@policy(SESSION_APPROVAL)
async def capture(body: Capture, principal=Depends(get_principal)):
    try:
        return await asyncio.to_thread(assistant_actions.set_capture, body.capture_text,expected=body.expected,actor=principal.name)
    except assistant_actions.SettingChanged:
        raise HTTPException(409,'Activity settings changed. Refresh before saving.') from None


class EvalCapture(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


@router.get('/activity/eval-capture')
@policy(SESSION_APPROVAL)
async def eval_capture_setting():
    from services import agent_store
    rows = await asyncio.to_thread(agent_store.read, "SELECT eval_capture FROM agent_settings WHERE id=1")
    return {'enabled': bool(rows and rows[0][0])}


@router.put('/activity/eval-capture')
@policy(SESSION_APPROVAL)
async def eval_capture(body: EvalCapture, principal=Depends(get_principal)):
    """Keep redacted assistant tool results for seven days, for building evaluation fixtures."""
    from services import agent_audit
    await asyncio.to_thread(agent_audit.set_eval_capture, principal, body.enabled)
    return {'enabled': body.enabled}
