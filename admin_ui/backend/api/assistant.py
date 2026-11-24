"""Tool routes for callers authenticated by the application's service policy."""
import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from assistant.dispatcher import ToolError, call_tool, tool_schemas
from assistant.runtime import Answer, ask
from assistant.settings import settings
from assistant.limits import Limited
from assistant.registry import direct_admin
from services.principal import get_principal
from services.route_policy import cap, policy, service

ask_router = APIRouter(prefix="/api/assistant")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    call_id: str | None = Field(default=None, min_length=1, max_length=160)


@ask_router.get("/status")
@policy(cap("calls.read"))
async def assistant_status(principal=Depends(get_principal)):
    result = await asyncio.to_thread(settings)
    if not direct_admin(principal):
        return {"enabled": result["enabled"]}
    return result


@ask_router.post("/ask", response_model=Answer)
@policy(cap("calls.read"))
async def ask_question(body: Question, request: Request, principal=Depends(get_principal)):
    # FastAPI has consumed the JSON body. Watch the remaining ASGI receive channel
    # so a closed browser/proxy connection cancels both the current round and later work.
    async def disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    operation = asyncio.create_task(ask(principal, body.question, call_id=body.call_id))
    closed = asyncio.create_task(disconnect())
    try:
        done, _ = await asyncio.wait((operation, closed), return_when=asyncio.FIRST_COMPLETED)
        if closed in done:
            raise HTTPException(499, "Client disconnected")
        try:
            return operation.result()
        except Limited:
            raise HTTPException(429, "Ask AVA is at its request limit. Try again later.") from None
    finally:
        for task in (operation, closed):
            task.cancel()
        await asyncio.gather(operation, closed, return_exceptions=True)


def create_tool_router(authorize_service):
    """The mounting app supplies service('assistant', 'gateway') and its effective principal."""
    router = APIRouter(prefix="/api/assistant/tools")
    principal = Depends(authorize_service)

    @router.get("")
    @policy(service("assistant","gateway"))
    async def discover(caller=principal):
        return {"tools": tool_schemas(caller)}

    @router.post("/{name}")
    @policy(service("assistant","gateway"))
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
