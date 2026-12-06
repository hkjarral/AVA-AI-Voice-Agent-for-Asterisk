"""Start the optional local WhatsApp service and list its groups from an administrator session."""
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict

from api.chat import own
from services import whatsapp_service
from services.admin_state import AdminStateError
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, policy

router = APIRouter(route_class=PrivateInputRoute)


class ServiceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["start", "stop"]


@router.get("/bot/channels/whatsapp/service")
@policy(SESSION_APPROVAL)
def whatsapp_service_status(response: Response, admin: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    return whatsapp_service.status()


@router.post("/bot/channels/whatsapp/service")
@policy(SESSION_APPROVAL)
def whatsapp_service_action(body: ServiceInput, admin: str = Depends(own)):
    try:
        return whatsapp_service.act(body.action)
    except whatsapp_service.Busy:
        raise HTTPException(409, "A WhatsApp service run is in progress.") from None
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "WhatsApp setup storage is unavailable.") from None


@router.get("/bot/channels/whatsapp/groups")
@policy(SESSION_APPROVAL)
def whatsapp_groups(response: Response, admin: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return whatsapp_service.groups()
    except LookupError:
        raise HTTPException(409, "Start the WhatsApp service and pair the number first.") from None
    except whatsapp_service.Unavailable:
        raise HTTPException(503, "The WhatsApp service did not return its groups.") from None
