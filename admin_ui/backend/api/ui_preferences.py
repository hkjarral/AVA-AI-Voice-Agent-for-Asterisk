"""Per-account Admin UI display preferences."""
import asyncio
from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException

from services import ui_preferences
from services.principal import Principal, get_principal
from services.route_policy import AUTHENTICATED, policy

router = APIRouter()


def _owner(principal):
    if principal.kind != "user":
        raise HTTPException(403, "Preferences belong to a signed-in account.")
    return ui_preferences.owner(principal)


@router.get("/ui/preferences")
@policy(AUTHENTICATED)
async def read_preferences(principal: Principal = Depends(get_principal)):
    return await asyncio.to_thread(ui_preferences.read, _owner(principal))


@router.put("/ui/preferences")
@policy(AUTHENTICATED)
async def update_preferences(patch: Dict[str, Any] = Body(...), principal: Principal = Depends(get_principal)):
    if "notices" in patch:
        raise HTTPException(422, "Notice state is changed through the notices endpoints.")
    try:
        return await asyncio.to_thread(ui_preferences.update, _owner(principal), patch)
    except ui_preferences.PreferencesTooLarge:
        raise HTTPException(413, "Preferences are limited to 8 KB.") from None
