"""Tool routes for callers authenticated by the application's service policy."""
import asyncio
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from assistant import evaluation, gate
from services import assistant_models
from services.admin_state import AdminStateError
from assistant.dispatcher import ToolError, call_tool, tool_schemas
from assistant.runtime import Answer, ask
from assistant.settings import settings
from assistant.limits import AskLimits, Limited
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
    admin = direct_admin(principal)
    result = await (asyncio.to_thread(settings, include_model=True) if admin else asyncio.to_thread(settings))
    from services.pairing_checks import model_loopback_targets

    keys = ("enabled", "provider", "providers") if admin else ("enabled",)
    status = {key: result[key] for key in keys}
    if admin:
        status["model"] = result.get("model")
        status["model_override"] = bool(result.get("model_override"))
        status["ineligible"] = result.get("ineligible", [])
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
    profile_required = not opened and gate.profile_check_required(*selected)
    return {"open": opened, "reason": "passed" if opened else "profile_check_required" if profile_required else "check_required",
            **({"instructions": gate.PROFILE_STEPS} if profile_required else {}),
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
    except evaluation.ModelProfileMismatch:
        raise HTTPException(409, {"code":"operator_profile_mismatch", "message":gate.PROFILE_STEPS}) from None
    except evaluation.ModelChanged:
        raise HTTPException(409, "The selected model changed. Reload and check the new selection.") from None
    except Limited:
        raise HTTPException(429, "A model check or request limit is active. Try again later.") from None
    except (OSError, ValueError, sqlite3.Error, AdminStateError):
        raise HTTPException(503, "The model check could not be completed.") from None
    return await asyncio.to_thread(_gate_status)


_PROVIDER = Field(min_length=1, max_length=96, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,95}$")
_MODEL = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,255}$")


class QuickCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    provider: str = _PROVIDER
    model: str = _MODEL


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    provider: str | None = _PROVIDER
    model: str | None = _MODEL


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vendor: Literal["openai", "groq", "deepseek", "openrouter", "xai", "gemini", "other"]
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)] | None = None
    reuse_from: str | None = Field(default=None, min_length=1, max_length=96, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,95}$")
    base_url: str | None = Field(default=None, max_length=2048)
    label: str | None = Field(default=None, max_length=64)


def _saved_entry(provider):
    entry, key = assistant_models.saved_entry(provider)
    if entry is None:
        raise HTTPException(404, "Provider not found")
    return entry, key


@ask_router.get("/models")
@policy(ADMIN)
async def list_models(provider: str = Query(min_length=1, max_length=96, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,95}$")):
    entry, key = await asyncio.to_thread(assistant_models.saved_entry, provider)
    if entry is None:
        return {"provider": provider, "source": "static", "models": [], "hidden_count": 0,
                "error": {"code": "invalid", "message": "This provider is not configured"}}
    return await assistant_models.list_models(provider, entry, key)


@ask_router.post("/models/check")
@policy(ADMIN)
async def quick_check(body: QuickCheck, principal=Depends(get_principal)):
    entry, key = await asyncio.to_thread(_saved_entry, body.provider)
    limits = AskLimits()
    try:
        slot = await asyncio.to_thread(limits.acquire, principal.id)
    except Limited:
        raise HTTPException(429, "Ask AVA is at its request limit. Try again later.") from None
    try:
        return await assistant_models.quick_check(body.provider, entry, key, body.model)
    finally:
        await asyncio.to_thread(limits.release, slot)


@ask_router.put("/selection")
@policy(ADMIN)
async def save_selection(body: Selection):
    from services.config_actor import current_actor
    if body.enabled:
        if body.provider is None:
            raise HTTPException(422, "provider is required to turn the assistant on")
        entry, key = await asyncio.to_thread(assistant_models.saved_entry, body.provider)
        if entry is None:
            raise HTTPException(409, "not_eligible")
        candidate = {**entry, "tools_enabled": True} if body.provider == "groq_llm" else entry
        effective = body.model or candidate.get("chat_model") or candidate.get("model")
        if not isinstance(effective, str) or not await assistant_models.is_listed(body.provider, candidate, key, effective):
            raise HTTPException(409, "not_eligible")
    try:
        restart_required = await asyncio.to_thread(
            assistant_models.save_selection, body.enabled, body.provider, body.model, actor=current_actor())
    except assistant_models.NotEligible:
        raise HTTPException(409, "not_eligible") from None
    except ValueError:
        raise HTTPException(409, "Configuration changed during the edit. Reload and retry.") from None
    result = {"enabled": body.enabled, "provider": body.provider, "model": body.model,
              "apply": {"hot_reload": False, "restart_required": restart_required}}
    if restart_required:
        result["restart"] = await assistant_models.start_engine_restart()
    else:
        result["apply"]["hot_reload"] = await assistant_models.hot_reload()
    return result


class AgentSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


@ask_router.get("/agent")
@policy(ADMIN)
async def agent_switch():
    """Whether chat answers use the AVA agent when it is installed and healthy."""
    return {"enabled": await asyncio.to_thread(assistant_models.agent_enabled)}


@ask_router.put("/agent")
@policy(ADMIN)
async def save_agent_switch(body: AgentSwitch):
    from services.config_actor import current_actor
    try:
        restart_required = await asyncio.to_thread(
            assistant_models.save_agent_enabled, body.enabled, actor=current_actor())
    except ValueError:
        raise HTTPException(409, "Configuration changed during the edit. Reload and retry.") from None
    hot_reload = False if restart_required else await assistant_models.hot_reload()
    return {"enabled": body.enabled, "apply": {"hot_reload": hot_reload, "restart_required": restart_required}}


@ask_router.post("/restart")
@policy(ADMIN)
async def restart_engine():
    return await assistant_models.start_engine_restart()


@ask_router.get("/restart")
@policy(ADMIN)
async def restart_state():
    return assistant_models.restart_status()


@ask_router.post("/keys")
@policy(ADMIN)
async def add_key(body: NewKey):
    if (body.vendor == "other") != bool(body.base_url):
        raise HTTPException(422, "base_url is required for other vendors only")
    if (body.api_key is None) == (body.reuse_from is None) or (body.reuse_from and body.vendor != "gemini"):
        raise HTTPException(422, "Send api_key, or reuse_from with vendor gemini")
    try:
        if body.reuse_from:
            result = await assistant_models.reuse_google_key(body.reuse_from)
        else:
            result = await assistant_models.add_key(body.vendor, body.api_key, body.base_url, body.label)
    except assistant_models.ModelsError as exc:
        if exc.code == "rejected":
            raise HTTPException(409, "key_rejected") from None
        raise HTTPException(422 if exc.code == "invalid" else 502, exc.message) from None
    result["restart"] = await assistant_models.start_engine_restart()
    return result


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
    """The mounting app supplies service('assistant') and its effective principal."""
    router = APIRouter(prefix="/api/assistant/tools")
    principal = Depends(authorize_service)

    @router.get("")
    @policy(service("assistant"))
    async def discover(caller=principal):
        return {"tools": tool_schemas(caller)}

    @router.post("/{name}")
    @policy(service("assistant"))
    async def invoke(name: str, request: Request, caller=principal):
        try:
            args = await request.json()
        except (ValueError, UnicodeError):
            raise HTTPException(422, "bad_args") from None
        try:
            return await call_tool(caller, name, args)
        except ToolError as exc:
            status = {"unknown_tool": 404, "not_found": 404, "forbidden": 403, "bad_args": 422, "too_large": 413}.get(exc.code, 500)
            raise HTTPException(status, exc.code) from None

    return router
