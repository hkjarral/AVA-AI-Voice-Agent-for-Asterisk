"""Tool routes for callers authenticated by the application's service policy."""
import asyncio
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from assistant import evaluation, gate
from services.admin_state import AdminStateError
from assistant.dispatcher import ToolError, call_tool, tool_schemas
from assistant.runtime import Answer, ask
from assistant.settings import settings
from assistant.limits import Limited
from assistant.registry import direct_admin
from services.principal import get_principal
from services.route_policy import ADMIN, cap, policy, service

ask_router = APIRouter(prefix="/api/assistant")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    call_id: str | None = Field(default=None, min_length=1, max_length=160)
    intent: Literal["ask", "review_setting"] = "ask"


@ask_router.get("/status")
@policy(cap("calls.read"))
async def assistant_status(principal=Depends(get_principal)):
    result = await asyncio.to_thread(settings)
    from services.pairing_checks import model_loopback_targets

    keys = ("enabled", "provider", "providers") if direct_admin(principal) else ("enabled",)
    status = {key: result[key] for key in keys}
    if not await asyncio.to_thread(model_loopback_targets, "/assistant/complete"):
        status["model_unavailable"] = "loopback_required"
    return status


@ask_router.post("/ask", response_model=Answer)
@policy(cap("calls.read"))
async def ask_question(body: Question, request: Request, principal=Depends(get_principal)):
    try:
        options = {"intent": body.intent} if body.intent == "review_setting" else {}
        return await _while_connected(request, ask(principal, body.question, call_id=body.call_id, **options))
    except ToolError as exc:
        raise HTTPException(403 if exc.code == "forbidden" else 400, "Setting review unavailable") from None
    except Limited:
        raise HTTPException(429, "Ask AVA is at its request limit. Try again later.") from None


class ModelCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: str = Field(min_length=1, max_length=96)
    model: str = Field(min_length=1, max_length=256)
    qualification: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_all: bool = False


def _gate_status():
    selected = evaluation.current_model()
    if not selected:
        return {"open": False, "reason": "assistant_off_or_unavailable", "provider": None, "model": None, "last_run": None}
    provider, model, qualification = selected
    try:
        latest = gate.last_run(*selected)
        opened = gate.is_open(*selected)
    except (OSError, ValueError, sqlite3.Error, AdminStateError):
        raise HTTPException(503, "The saved model check could not be read.") from None
    return {"open": opened, "reason": "passed" if opened else "check_required",
            "provider": provider, "model": model, "qualification": qualification, "last_run": latest}


@ask_router.get("/gate")
@policy(ADMIN)
async def gate_status():
    return await asyncio.to_thread(_gate_status)


@ask_router.post("/gate/check")
@policy(ADMIN)
async def check_model(body: ModelCheck, request: Request, principal=Depends(get_principal)):
    try:
        await _while_connected(request, evaluation.run(principal, run_all=body.run_all,
                                                       expected=(body.provider, body.model, body.qualification)))
    except evaluation.CheckUnavailable:
        raise HTTPException(409, "Enable a configured text provider before checking it.") from None
    except evaluation.ModelChanged:
        raise HTTPException(409, "The selected model changed. Reload and check the new selection.") from None
    except Limited:
        raise HTTPException(429, "A model check or request limit is active. Try again later.") from None
    except (OSError, ValueError, sqlite3.Error, AdminStateError):
        raise HTTPException(503, "The model check could not be completed.") from None
    return await asyncio.to_thread(_gate_status)


async def _while_connected(request: Request, work):
    # FastAPI has consumed the JSON body. Watch the remaining ASGI receive channel
    # so a closed browser/proxy connection cancels both the current round and later work.
    async def disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    operation = asyncio.create_task(work)
    closed = asyncio.create_task(disconnect())
    try:
        done, _ = await asyncio.wait((operation, closed), return_when=asyncio.FIRST_COMPLETED)
        if closed in done:
            raise HTTPException(499, "Client disconnected")
        return operation.result()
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
