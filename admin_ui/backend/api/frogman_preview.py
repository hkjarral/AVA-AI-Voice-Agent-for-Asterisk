"""One explicit private preview route, never a remote membership writer."""

import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request as HTTPRequest, Response
from api.chat import approval_admin
from api.frogman import _refresh
from services import frogman_preview as preview
from services.principal import Principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import SESSION_APPROVAL, policy

from pydantic import Field


class ReviewedRequest(preview.Request):
    connection_version: int = Field(ge=1, lt=2**63)
    group_version: int = Field(ge=1, lt=2**63)


router = APIRouter(route_class=PrivateInputRoute)


@router.post("/ring-groups/preview", response_model=preview.Result)
@policy(SESSION_APPROVAL)
async def ringgroup_preview(
    body: ReviewedRequest,
    request: HTTPRequest,
    response: Response,
    principal: Principal = Depends(approval_admin),
):
    response.headers["Cache-Control"] = "no-store"
    if not await asyncio.to_thread(preview.can_offer, principal):
        raise HTTPException(
            403,
            "A current named administrator with configuration read, approval and private-content permission is required.",
        )
    try:
        binding = await asyncio.to_thread(preview._binding, principal)
    except ValueError:
        await _refresh(request, principal)
        return preview._manual()
    expected = (body.connection_version, body.group_version)
    if (binding[3].version, binding[2]["version"]) != expected:
        raise HTTPException(
            409,
            "The reviewed connection or group settings changed. Reload them before requesting a new preview.",
        )
    request_body = preview.Request(
        operation=body.operation, group_id=body.group_id, member=body.member
    )
    result = await preview.prepare(
        principal, request_body, expected_binding=expected, expected_snapshot=binding
    )
    await _refresh(request, principal)
    return result
