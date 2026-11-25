"""Ordinary session authorization for the reviewed PBX display catalog."""

import asyncio
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from api.chat import approval_admin
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, cap, policy
from services import pbx_catalog as catalog, pbx_catalog_settings as settings
from pbx_helper.catalog import resolve_request, Refused

router = APIRouter(route_class=PrivateInputRoute)


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(strict=True, max_length=128)
    listing_schema: int = Field(default=1, strict=True, ge=1, le=2)


class Update(settings.Policy):
    expected: int = Field(strict=True, ge=1, lt=2**63)


@router.get("/catalog/settings")
@policy(cap("config.read"))
async def view(response: Response, principal: Principal = Depends(get_principal)):
    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or not principal.has("config.read"):
        raise HTTPException(403, "Human configuration read permission is required.")
    try:
        return await asyncio.to_thread(settings.read)
    except settings.Unavailable:
        raise HTTPException(503, "Display settings unavailable.") from None


@router.put("/catalog/settings")
@policy(SESSION_APPROVAL)
async def save(
    body: Update, response: Response, principal: Principal = Depends(approval_admin)
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await asyncio.to_thread(
            settings.configure,
            body.model_dump(exclude={"expected"}),
            expected=body.expected,
            actor=principal,
        )
    except settings.Stale:
        raise HTTPException(
            409, "Display settings changed. Reload before saving."
        ) from None
    except settings.Unavailable:
        raise HTTPException(503, "Display settings unavailable.") from None


@router.post("/catalog/read")
@policy(cap("config.read"))
async def read(
    body: Read, response: Response, principal: Principal = Depends(get_principal)
):
    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or not principal.has("config.read"):
        raise HTTPException(403, "Human configuration read permission is required.")
    try:
        key, queue = resolve_request(body.command)
    except Refused as error:
        raise HTTPException(400, {"reason": str(error)}) from None
    projection = {"listing_schema": 2} if body.listing_schema == 2 else {}
    if queue is not None:
        projection["module" if key == "module" else "queue"] = queue
    return await catalog.read(principal, key, **projection)
