"""Notification bell notices for the signed-in account."""

from fastapi import APIRouter, Depends, HTTPException

from services import notices
from services.principal import Principal, get_principal
from services.route_policy import cap, policy

router = APIRouter()


@router.get("/notices")
@policy(cap("config.read"))
async def list_notices(principal: Principal = Depends(get_principal)):
    return await notices.read(principal)


async def _mark(principal, notice_id, action):
    if principal.kind != "user":
        raise HTTPException(403, "Notices belong to a signed-in account.")
    try:
        return await notices.mark(principal, notice_id, action)
    except notices.NoticeConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except KeyError:
        raise HTTPException(404, "Notice not found.") from None


@router.post("/notices/{notice_id}/read")
@policy(cap("config.read"))
async def read_notice(notice_id: str, principal: Principal = Depends(get_principal)):
    return await _mark(principal, notice_id, "read")


@router.post("/notices/{notice_id}/dismiss")
@policy(cap("config.read"))
async def dismiss_notice(notice_id: str, principal: Principal = Depends(get_principal)):
    return await _mark(principal, notice_id, "dismiss")
