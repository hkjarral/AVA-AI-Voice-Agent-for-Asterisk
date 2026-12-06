"""Host networking check and the consented one-click fix for optional containers."""
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from services import host_network_check, host_network_fix
from services.route_policy import ADMIN, SESSION_APPROVAL, policy

router = APIRouter()
Profile = Literal["ava-bot", "ava-agent", "whatsapp"]


class FixInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    profile: Profile = "ava-bot"
    # The Admin UI sends this only after the operator confirmed the named host changes.
    confirm: Literal[True]


@router.get("/host-network")
@policy(ADMIN)
def check_host_network(response: Response, profile: Profile = "ava-bot", fresh: bool = False):
    response.headers["Cache-Control"] = "no-store"
    return host_network_check.check(profile, use_cache=not fresh)


@router.post("/host-network/fix", status_code=202)
@policy(SESSION_APPROVAL)
def fix_host_network(body: FixInput):
    try:
        return host_network_fix.start(body.profile)
    except host_network_fix.Busy:
        raise HTTPException(409, "A host network fix is already running.") from None
    except host_network_fix.HelperUnavailable as failure:
        raise HTTPException(503, {"message": "The update helper could not start. Run this command on the server instead.",
                                  "fallback_command": failure.fallback_command}) from None


@router.get("/host-network/fix/{job_id}")
@policy(ADMIN)
def host_network_fix_status(job_id: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return host_network_fix.status(job_id)
    except (ValueError, LookupError):
        raise HTTPException(404, "Host network fix not found.") from None
