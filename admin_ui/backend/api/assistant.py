"""Tool routes for callers authenticated by the application's service policy."""
from fastapi import APIRouter, Depends, HTTPException, Request

from assistant.dispatcher import ToolError, call_tool, tool_schemas


def create_tool_router(authorize_service):
    """The mounting app supplies service('assistant', 'gateway') and its effective principal."""
    router = APIRouter(prefix="/api/assistant/tools")
    principal = Depends(authorize_service)

    @router.get("")
    async def discover(caller=principal):
        return {"tools": tool_schemas(caller)}

    @router.post("/{name}")
    async def invoke(name: str, request: Request, caller=principal):
        try:
            args = await request.json()
        except (ValueError, UnicodeError):
            raise HTTPException(422, "bad_args") from None
        try:
            return await call_tool(caller, name, args)
        except ToolError as exc:
            status = {"unknown_tool": 404, "forbidden": 403, "bad_args": 422, "too_large": 413}.get(exc.code, 500)
            raise HTTPException(status, exc.code) from None

    return router
