"""Portable, versioned JSON files for the Agent editor."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from services import agent_files
from services.config_actor import current_actor
from services.route_policy import ADMIN, cap, get_principal, policy

router = APIRouter()


async def read_document(request):
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > agent_files.MAX_BYTES:
            raise HTTPException(413, "Agent file exceeds 256 KiB.")
        raw.extend(chunk)
    return agent_files.parse_body(raw)


@router.get("/agents/{slug}/export")
@policy(cap("config.read"))
def export_agent(slug: str, principal=Depends(get_principal)):
    try:
        doc = agent_files.export_agent(slug, administrator=principal.is_admin)
        return JSONResponse(
            doc,
            headers={
                "Content-Disposition": 'attachment; filename="agent.json"',
                "Cache-Control": "no-store",
            },
        )
    except agent_files.FileError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post("/agents/import/inspect", response_model=agent_files.ImportPreview)
@policy(ADMIN)
async def inspect_file(request: Request, response: Response):
    try:
        preview = await run_in_threadpool(agent_files.inspect_import, await read_document(request))
        response.headers["ETag"] = preview.etag()
        response.headers["Cache-Control"] = "no-store"
        return preview
    except agent_files.FileError as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.post(
    "/agents/import", status_code=201, response_model=agent_files.Imported,
    openapi_extra={"parameters": [{
        "in": "header", "name": "If-Match", "required": True,
        "schema": {"type": "string"}, "description": "ETag returned by the current Agent file inspection.",
    }]},
    responses={412: {"description": "The reviewed import changed."},
               428: {"description": "The If-Match review precondition is required."}},
)
@policy(ADMIN)
async def import_file(request: Request):
    try:
        return await run_in_threadpool(
            agent_files.import_agent,
            await read_document(request),
            actor=current_actor(),
            if_match=request.headers.get("If-Match"),
        )
    except agent_files.FileError as exc:
        raise HTTPException(exc.status, str(exc)) from None
