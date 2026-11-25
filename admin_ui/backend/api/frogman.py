"""Session-authorized Core discovery, never a Frogman tool proxy."""

import asyncio
import sqlite3
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from api.chat import approval_admin
from services import frogman as connector
from services.principal import Principal, get_principal
from services.frogman_settings import Update as ConnectionUpdate
from services.private_inputs import PrivateInputRoute
from services.route_policy import ADMIN, SESSION_APPROVAL, cap, policy

router = APIRouter(route_class=PrivateInputRoute)


class DiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


async def _refresh(request, previous, *, read_members=False):
    """A frozen per-request Principal cannot itself prove post-I/O authority."""
    from auth import oauth2_scheme
    from services.principal import _resolve_session

    token = await oauth2_scheme(request)
    fresh, user, _ = await asyncio.to_thread(_resolve_session, token)
    allowed = fresh.is_admin and fresh.has("config.read") and fresh.has("calls.content") if read_members else connector._allowed(fresh)
    if fresh != previous or user.must_change_password or not allowed:
        raise HTTPException(403, "Access changed during the connection check. Sign in with current administrator permission and retry.")
    return user


@router.get("/status")
@policy(cap("config.read"))
async def status(response: Response, principal: Principal = Depends(get_principal)):
    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or principal.on_behalf_of is not None or not principal.has("config.read"):
        raise HTTPException(403, "A human configuration-read session is required.")
    return await asyncio.to_thread(connector.status)


@router.post("/discover")
@policy(SESSION_APPROVAL)
async def discover(
    body: DiscoveryRequest,
    request: Request,
    response: Response,
    principal: Principal = Depends(approval_admin),
):
    response.headers["Cache-Control"] = "no-store"
    if not connector._allowed(principal):
        raise HTTPException(403, "A current administrator session with configuration read and approval permission is required.")
    result = await connector.discover(principal)
    await _refresh(request, principal)
    return result


@router.get("/settings")
@policy(cap("config.read"))
async def connection_settings(response: Response, principal: Principal = Depends(get_principal)):
    from services import frogman_settings
    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or principal.on_behalf_of is not None or not principal.has("config.read"):
        raise HTTPException(403, "A human configuration-read session is required.")
    try:
        return await asyncio.to_thread(frogman_settings.public)
    except (frogman_settings.Unavailable, sqlite3.Error, OSError):
        raise HTTPException(503, "AVA’s private connection settings are unavailable. Ask your installation administrator to check AVA’s private settings storage and its permissions, then reload. Do not put the token in shared Environment settings.") from None


# This writes only Admin connection settings, never any PBX state. The exact
# administrator-selected origin and token are one CAS/audit transaction.
@router.put("/settings")
@policy(SESSION_APPROVAL)
async def save_connection_settings(
    body: ConnectionUpdate,
    request: Request,
    response: Response,
    principal: Principal = Depends(approval_admin),
):
    from services import frogman_settings
    response.headers["Cache-Control"] = "no-store"
    if not connector._allowed(principal):
        raise HTTPException(403, "Current administrator configuration-read and approval permission is required.")
    user = await _refresh(request, principal)
    try:
        return await asyncio.to_thread(
            frogman_settings.configure, body, actor=principal,
            authority_stamp_at_refresh=(user.token_version, user.session_generation),
        )
    except frogman_settings.Forbidden:
        raise HTTPException(403, "Current administrator configuration-read and approval permission is required.") from None
    except frogman_settings.Stale:
        raise HTTPException(409, "The connection settings changed. Reload them before saving.") from None
    except frogman_settings.InvalidCertificate:
        raise HTTPException(400, detail={
            "code": "invalid_certificate",
            "message": "This is not a certificate AVA can read. Copy only the lines from BEGIN CERTIFICATE to END CERTIFICATE.",
        }) from None
    except frogman_settings.Invalid:
        raise HTTPException(400, "Use one HTTPS origin, a valid dedicated token and, optionally, up to eight PEM certificates (64 KiB maximum), without private keys. Changing the origin requires a fresh token; an enabled connection requires both origin and token.") from None
    except (frogman_settings.Unavailable, sqlite3.Error, OSError):
        raise HTTPException(503, "AVA’s private connection settings are unavailable. Ask your installation administrator to check AVA’s private settings storage and its permissions, then reload. Do not put the token in shared Environment settings.") from None


@router.get("/groups")
@policy(ADMIN)
async def passive_groups(
    response: Response, principal: Principal = Depends(get_principal)
):
    from services import frogman_groups, frogman_reads

    response.headers["Cache-Control"] = "no-store"
    try:
        await asyncio.to_thread(frogman_reads._authority, principal)
        return await asyncio.to_thread(frogman_groups.public)
    except (frogman_reads.Refused, connector.Forbidden):
        raise HTTPException(
            403,
            "A current named human administrator configuration-read session is required.",
        ) from None
    except (ValueError, sqlite3.Error, OSError):
        raise HTTPException(
            503, "Private Frogman group settings are unavailable."
        ) from None


from services.frogman_groups import Update as GroupUpdate


@router.put("/groups")
@policy(SESSION_APPROVAL)
async def save_passive_groups(
    body: GroupUpdate,
    request: Request,
    response: Response,
    principal: Principal = Depends(approval_admin),
):
    from services import frogman_groups, frogman_settings

    response.headers["Cache-Control"] = "no-store"
    user = await _refresh(request, principal)
    if principal.id.startswith("legacy:"):
        raise HTTPException(403, "Use a current named administrator account.")
    try:
        return await asyncio.to_thread(
            frogman_groups.save,
            body,
            actor=principal,
            authority_stamp=(user.token_version, user.session_generation),
        )
    except frogman_settings.Forbidden:
        raise HTTPException(
            403, "Current named administrator approval is required."
        ) from None
    except frogman_settings.Stale:
        raise HTTPException(
            409, "The connection or group settings changed. Reload before saving."
        ) from None
    except frogman_settings.Invalid:
        raise HTTPException(
            400,
            "Enable and configure the private connection before approving passive groups.",
        ) from None
    except (ValueError, sqlite3.Error, OSError):
        raise HTTPException(
            503, "Private Frogman group settings are unavailable."
        ) from None


@router.get("/ring-groups/{group_id}/members")
@policy(cap("calls.content"))
async def current_members(group_id: str, group_version: int, connection_version: int,
                          request: Request, response: Response, principal: Principal = Depends(get_principal)):
    from services import frogman_reads as reads

    response.headers["Cache-Control"] = "no-store"
    if principal.kind != "user" or principal.on_behalf_of is not None or not principal.has("calls.content"):
        raise HTTPException(403, "Sign in with a named administrator account that can read call content.")
    try:
        result = await reads.read(principal, "fm_get_ringgroup", {"id": group_id},
                                  expected_versions=(group_version, connection_version))
        await _refresh(request, principal, read_members=True)
        current = await asyncio.to_thread(reads.member_binding, principal)
        if current is None or current[1:] != (group_version, connection_version):
            raise reads.Refused("The selected connection changed.")
        return {"group_id": result["data"]["grpnum"], "members": result["data"]["members"]}
    except reads.ConnectionRefused as error:
        raise HTTPException(409, reads.failure_notice(error)) from None
    except reads.Refused:
        raise HTTPException(409, "AVA could not verify the current members. Reload the connection or check the list in FreePBX.") from None
