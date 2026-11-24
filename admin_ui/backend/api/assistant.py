"""Tool routes for callers authenticated by the application's service policy."""
from fastapi import APIRouter, Depends, HTTPException, Request

from pydantic import BaseModel, ConfigDict, Field
from assistant.dispatcher import ToolError, call_tool, tool_schemas
from assistant.runtime import Answer, ask
from services.principal import get_principal
from services.route_policy import cap, policy, service

ask_router = APIRouter(prefix="/api/assistant")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=4000)
    call_id: str | None = Field(default=None, min_length=1, max_length=160)


@ask_router.post("/ask", response_model=Answer)
@policy(cap("calls.read"))
async def ask_question(body: Question, principal=Depends(get_principal)):
    return await ask(principal, body.question, call_id=body.call_id)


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
