"""Own-session controls for the engine phone signing identity."""

from fastapi import APIRouter, HTTPException, Request
from services import phone_pairing_checks
from services.route_policy import SESSION_APPROVAL, policy

router = APIRouter()


@router.get("/phone-pairing")
@policy(SESSION_APPROVAL)
async def phone_status():
    return await phone_pairing_checks.check()


@router.post("/phone-pairing/repair")
@policy(SESSION_APPROVAL)
async def repair_phone(request: Request):
    if request.query_params:
        raise HTTPException(400, "This action takes no parameters.")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "This action takes no parameters.")
    return await phone_pairing_checks.check(rotate=True)
