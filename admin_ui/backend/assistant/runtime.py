"""Bounded text-only assistant using the caller's grants and the internal engine."""
import asyncio
import json
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field

from assistant.dispatcher import ToolError, call_tool, tool_schemas
from assistant.prompts import SYSTEM
from assistant.redaction import redact_for
from assistant.registry import Principal


class ToolTrace(BaseModel):
    name: str
    ok: bool


class ModelInfo(BaseModel):
    provider: str
    model: str


class _ToolRequest(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")
    name: str = Field(min_length=1, max_length=128)
    arguments: dict


class _Message(BaseModel):
    role: Literal["assistant"]
    content: str | None = Field(default=None, max_length=32000)
    tool_calls: list[_ToolRequest] = Field(default_factory=list, max_length=12)


class _Completion(ModelInfo):
    message: _Message
    model_binding: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Answer(BaseModel):
    text: str
    evidence: list[str] = Field(default_factory=list)
    not_observed: list[str] = Field(default_factory=list)
    tool_trace: list[ToolTrace] = Field(default_factory=list)
    model: ModelInfo | None = None


class CompletionUnavailable(Exception):
    pass


async def _complete(body):
    from api.system import _ai_engine_health_urls, _get_health_api_token

    urls, token = await asyncio.gather(asyncio.to_thread(_ai_engine_health_urls, '/assistant/complete'),
                                       asyncio.to_thread(_get_health_api_token))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=httpx.Timeout(35, connect=2), follow_redirects=False, trust_env=False) as client:
        for url in urls:
            target = urlsplit(url)
            if target.scheme not in ("http", "https") or not target.hostname or target.username or target.password or target.query or target.fragment:
                raise CompletionUnavailable
            try:
                async with client.stream("POST", url, json=body, headers=headers) as response:
                    if response.status_code != 200:
                        raise CompletionUnavailable
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > 128 * 1024:
                            raise CompletionUnavailable
                        data.extend(chunk)
                    return json.loads(data)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
    raise CompletionUnavailable


def _tool_message(value):
    content = json.dumps({"untrusted_tool_result": value}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(content.encode()) > 7500:
        return '{"untrusted_tool_result":{"error":"result_too_large","hint":"Request a smaller result."}}'
    return content


async def _fallback(principal, call_id, trace, details=None):
    if not call_id:
        return Answer(text="No model was used. No assistant model is available. Configure a tool-capable text model in Providers and check its connection.", tool_trace=trace)
    if details is None:
        try:
            result = await call_tool(principal, "get_call_stages", {"call_id": call_id})
        except ToolError:
            result = {}
        details = result.get("explain") or {}
        trace.append(ToolTrace(name="get_call_stages", ok=bool(details)))
    if not details:
        return Answer(text="No model was used. The recorded stages for this call are unavailable.", tool_trace=trace)
    stage = details["failing_stage"]
    verdict = f"The failing stage was {stage}." if stage else "The recorded evidence establishes no failing stage."
    return Answer(text=f"No model was used. {verdict} {details['next_step']}", evidence=details["evidence"],
                  not_observed=details["not_observed"], tool_trace=trace)


async def ask(principal: Principal, question: str, *, call_id: str | None = None) -> Answer:
    if not principal.has("calls.read"):
        raise ToolError("forbidden")
    if not isinstance(question, str) or not question.strip() or len(question) > 4000 or (
        call_id is not None and (not isinstance(call_id, str) or not 1 <= len(call_id) <= 256)
    ):
        raise ToolError("bad_args")
    schemas = tool_schemas(principal)
    allowed = {spec["function"]["name"] for spec in schemas}
    prompt = {"question": question}
    if call_id:
        prompt["call_id"] = call_id
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": json.dumps(redact_for(principal, prompt), ensure_ascii=False)}]
    trace, evidence, missing = [], [], []
    identifiers = set()
    model = None
    binding = "auto"
    selected_stages = None
    for _ in range(6):
        try:
            body = await _complete({"messages": messages, "tools": schemas, "max_tokens": 1200, "model_binding": binding})
            completion = _Completion.model_validate(body)
            identity = ModelInfo.model_validate(redact_for(principal, {"provider": completion.provider, "model": completion.model}))
            if binding != "auto" and (completion.model_binding != binding or model != identity):
                raise CompletionUnavailable
            model = identity
            requested = completion.message.tool_calls
            ids = {call.id for call in requested}
            if len(ids) != len(requested) or ids & identifiers:
                raise CompletionUnavailable
            identifiers.update(ids)
            if not requested:
                text = completion.message.content
                if not text or not text.strip() or (call_id and not selected_stages):
                    raise CompletionUnavailable
                return Answer(text=redact_for(principal, text), model=model, tool_trace=trace,
                              evidence=evidence, not_observed=missing)
            if completion.model_binding is None:
                # A legacy engine can answer one turn, but cannot safely receive
                # tool results without binding their destination.
                raise CompletionUnavailable
            binding = completion.model_binding
        except Exception:
            # Transport, engine and malformed model responses all use the same
            # local evidence. Never expose provider diagnostics or headers.
            return await _fallback(principal, call_id, trace, selected_stages)
        if len(trace) + len(requested) > 12:
            break
        accepted = [call for call in requested if call.name in allowed]
        if accepted:
            messages.append({"role": "assistant", "content": None, "tool_calls": [call.model_dump() for call in accepted]})
        for call in requested:
            if call.name not in allowed:
                trace.append(ToolTrace(name="unavailable", ok=False))
                continue
            try:
                if call_id and "call_id" in call.arguments and call.arguments["call_id"] != call_id:
                    raise ToolError("forbidden")
                value = await call_tool(principal, call.name, call.arguments)
                ok = True
            except ToolError as exc:
                value, ok = {"error": exc.code}, False
            trace.append(ToolTrace(name=call.name, ok=ok))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": _tool_message(value)})
            if call.name == "get_call_stages" and ok and value.get("explain"):
                selected_stages = value["explain"]
                evidence = value["explain"]["evidence"]
                missing = value["explain"]["not_observed"]
            elif ok and not call_id and call.name not in evidence:
                evidence.append(call.name)
        if len(accepted) < len(requested):
            # The engine accepts history only for the schemas actually offered.
            messages.append({"role": "user", "content": _tool_message({"error": "forbidden"})})
        if len(trace) == 12:
            break
    return Answer(text="The assistant reached its tool limit. Ask a narrower question to continue.",
                  model=model, evidence=evidence, not_observed=missing, tool_trace=trace)
