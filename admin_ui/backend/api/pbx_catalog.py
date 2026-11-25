"""Ordinary session authorization for the reviewed PBX display catalog."""

import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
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
    raw: bool = Field(default=False, strict=True)
    listing_schema: int = Field(default=1, strict=True, ge=1, le=3)

    @model_validator(mode="after")
    def active_endpoints_only(self):
        if (
            self.listing_schema == 3
            and " ".join(self.command.lower().split()) != "pjsip show endpoints"
        ):
            raise ValueError("Active listing schema is only supported for endpoints.")
        return self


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


async def _active_reader(request: Request, previous: Principal, *, calls_read=True):
    """Reauthenticate the original session; bypass its per-request cached grants."""
    from auth import oauth2_scheme
    from services.principal import _resolve_session

    token = await oauth2_scheme(request)
    fresh, user, _ = await asyncio.to_thread(_resolve_session, token)
    if (
        fresh != previous
        or user.must_change_password
        or not fresh.has("config.read")
        or calls_read
        and not fresh.has("calls.read")
    ):
        raise HTTPException(
            403,
            "Access changed during the read. Check your current permissions and retry.",
        )


@router.post("/catalog/read")
@policy(cap("config.read"))
async def read(
    body: Read,
    request: Request,
    response: Response,
    principal: Principal = Depends(get_principal),
):
    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or not principal.has("config.read"):
        raise HTTPException(403, "Human configuration read permission is required.")
    try:
        key, queue = resolve_request(body.command)
    except Refused as error:
        raise HTTPException(400, {"reason": str(error)}) from None
    projection = (
        {"listing_schema": body.listing_schema} if body.listing_schema in {2, 3} else {}
    )
    if queue is not None:
        projection[
            {"installed_display": "form", "module": "module", "application": "application"}.get(key, "queue")
        ] = queue
    if key == "installed_display":
        projection = {"form": queue, "raw": body.raw}
    result = await catalog.read(principal, key, **projection)
    if key in {"bridges", "bridge_technologies", "installed_display"}:
        await _active_reader(request, principal, calls_read=key == "bridges")
    elif body.listing_schema == 3:
        await _active_reader(request, principal)
    elif key == "registrations":
        await _active_reader(request, principal, calls_read=False)
    return result
