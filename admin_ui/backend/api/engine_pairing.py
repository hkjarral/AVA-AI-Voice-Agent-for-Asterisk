"""Session-admin controls for the fixed Admin-to-engine signing identity."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from services import pairing_checks
from services.route_policy import ADMIN, policy

router = APIRouter()


@router.get("/engine-pairing")
@policy(ADMIN)
def pairing_status():
    return pairing_checks.status()


def _repair():
    from services.engine_pairing import repair_pairing
    mounts = pairing_checks.observe_mounts()
    if mounts == "unsafe":
        raise HTTPException(409, "Correct the engine trust volume mounts before re-pairing.")
    state = repair_pairing()
    if state != "paired":
        raise HTTPException(503, "Engine pairing storage is unavailable.")
    return {"status": state, "mounts": mounts}


@router.post("/engine-pairing/repair")
@policy(ADMIN)
async def repair(request: Request):
    if request.query_params:
        raise HTTPException(400, "This action takes no parameters.")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(400, "This action takes no parameters.")
    return await run_in_threadpool(_repair)
