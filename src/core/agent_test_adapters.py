"""Bounded model I/O for a typed Agent test, using the configured pipeline adapter."""

import json
from uuid import uuid4

from src.core.agent_test_schema import MAX_BODY, TurnError
from src.core.assistant_model import AssistantTurn, ProviderError, _call, _read_bounded
from src.pipelines.base import LLMResponse
from src.pipelines.google import GoogleLLMAdapter
from src.pipelines.local import LocalLLMAdapter
from src.pipelines.minimax import MiniMaxLLMAdapter
from src.pipelines.ollama import OllamaLLMAdapter
from src.pipelines.openai import OpenAILLMAdapter
from src.pipelines.telnyx import TelnyxLLMAdapter, _make_http_headers

ADAPTERS = {
    "openai": OpenAILLMAdapter,
    "minimax": MiniMaxLLMAdapter,
    "ollama": OllamaLLMAdapter,
    "google": GoogleLLMAdapter,
    "local": LocalLLMAdapter,
    "telnyx": TelnyxLLMAdapter,
}


async def _telnyx(component, turn, options):
    merged = component._compose_options(options)
    if not merged.get("api_key"):
        raise TurnError("no_text_path")
    await component._ensure_session()
    payload = component._build_chat_payload("", turn, merged)
    payload["messages"] = turn["messages"]
    if turn.schemas:
        payload.pop("max_tokens", None)
    endpoint = merged["chat_base_url"].rstrip("/") + "/chat/completions"
    return await turn.send(
        component._session, endpoint, payload, headers=_make_http_headers(merged["api_key"])
    )


def _google_contents(messages):
    contents = []
    pending = {}
    for message in messages:
        role = message["role"]
        if role == "system":
            continue
        if role == "tool":
            try:
                name = pending.pop(message["tool_call_id"])
            except KeyError:
                raise ProviderError() from None
            part = {"functionResponse": {"name": name, "response": {"result": message["content"]}}}
            if (
                contents
                and contents[-1]["role"] == "user"
                and "functionResponse" in contents[-1]["parts"][-1]
            ):
                contents[-1]["parts"].append(part)
                continue
            parts = [part]
        else:
            # Keep native parts intact, including their thought signatures. Only
            # this round can supply IDs for the tool results that follow it.
            pending = {c["id"]: c["function"]["name"] for c in message.get("tool_calls", [])}
            parts = message.get("_google_parts") or [{"text": message["content"]}]
        contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})
    return contents


async def _google(component, turn, options):
    merged = component._compose_options(options)
    messages = turn["messages"]
    merged["system_instruction"] = next((m["content"] for m in messages if m["role"] == "system"), None)
    payload = component._build_payload("", {"google_contents": _google_contents(messages)}, merged)
    if turn.schemas:
        payload["tools"] = [
            {"functionDeclarations": [schema["function"] for schema in turn.schemas.values()]}
        ]
    headers, params = await component._credential_manager.build_auth(component._auth_scopes)
    await component._ensure_session()
    model = merged["model"].removeprefix("models/")
    endpoint = component._provider_defaults.llm_base_url.rstrip("/") + f"/models/{model}:generateContent"
    async with component._session.post(
        endpoint, headers=headers, params=params, json=payload, allow_redirects=False
    ) as response:
        if response.status != 200:
            raise ProviderError()
        doc = await _read_bounded(response.content, MAX_BODY, ProviderError)
    parts = doc["candidates"][0]["content"]["parts"]
    calls = [
        _call(
            p["functionCall"] | {"arguments": p["functionCall"].get("args", {})},
            turn.schemas,
            incoming=False,
        )
        for p in parts
        if "functionCall" in p
    ]
    text = "".join(p["text"] for p in parts if isinstance(p.get("text"), str) and not p.get("thought"))
    # Returned authentication material must never reach the UI or a subsequent request.
    from src.core.agent_test_turn import _no_reflections

    credentials = [
        str(v).removeprefix("Bearer ")
        for k, v in {**(headers or {}), **(params or {})}.items()
        if k.lower() in {"authorization", "key", "x-goog-api-key"} and v
    ]
    _no_reflections(parts, credentials)
    return LLMResponse(text=text, tool_calls=calls, metadata={"_google_parts": parts})


async def _local(component, call_id, turn, options):
    from urllib.parse import urlsplit

    merged = component._compose_options(options)
    url = urlsplit(merged["ws_url"])
    if url.username or url.password or url.query:
        raise TurnError("no_text_path")
    component._typed_test = True
    session = await component._ensure_session(call_id, options)
    messages = turn["messages"]
    # The local server's llm_request consumes one text prompt. Include the
    # conversation and functions in order, then run its ordinary tool interpreter.
    prompt = "\n".join(
        m["role"]
        + ": "
        + str(m.get("content") or "")
        + (" " + json.dumps(m["tool_calls"]) if m.get("tool_calls") else "")
        for m in messages
        if m["role"] != "system"
    )
    if turn.schemas:
        prompt += "\nAvailable functions: " + json.dumps(list(turn.schemas.values()))

    async def exchange(payload, kind):
        # Typed test messages and remote errors are private. The ordinary
        # streaming receive loop logs message previews and close reasons.
        await session.websocket.send(json.dumps(payload))
        while True:
            raw = await session.websocket.recv()
            if not isinstance(raw, str):
                continue
            doc = json.loads(raw)
            if doc.get("type") == kind:
                return doc
            if doc.get("type") == "error":
                raise ProviderError()

    from src.providers.local import PROTOCOL_VERSION

    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    identifier = uuid4().hex
    switched = await exchange(
        {
            "type": "switch_model",
            "scope": "session",
            "call_id": call_id,
            "request_id": identifier,
            "protocol_version": PROTOCOL_VERSION,
            "llm_config": {"system_prompt": system},
        },
        "switch_response",
    )
    if switched.get("status") != "success" or switched.get("request_id") != identifier:
        raise ProviderError()
    doc = await exchange(
        {"type": "llm_request", "mode": "llm", "call_id": call_id, "text": prompt}, "llm_response"
    )
    text = doc["text"]
    if not turn.schemas:
        return LLMResponse(text=text)
    doc = await exchange(
        {
            "type": "llm_tool_request",
            "call_id": call_id,
            "text": text,
            "request_id": uuid4().hex,
            "latest_user_text": messages[-1]["content"],
            "allowed_tools": list(turn.schemas),
            "tools": list(turn.schemas.values()),
        },
        "llm_tool_response",
    )
    return LLMResponse(
        text=doc.get("text", ""),
        tool_calls=[_call(c, turn.schemas, incoming=False) for c in doc.get("tool_calls", [])],
    )


async def generate(engine, path, messages, schemas):
    options = {
        **path.options,
        "chat_model": path.model,
        "model": path.model,
        "max_tokens": 512,
        "max_completion_tokens": 512,
        "max_output_tokens": 512,
        "use_realtime": False,
        "tools": list(schemas),
    }
    turn = AssistantTurn(messages, schemas, 512)
    component = engine.pipeline_orchestrator._build_component(path.provider, options)
    if not isinstance(component, ADAPTERS[path.kind]):
        raise TurnError("no_text_path")
    call_id = "typed-" + uuid4().hex
    try:
        if path.kind == "telnyx":
            return await _telnyx(component, turn, options)
        if path.kind == "google":
            return await _google(component, turn, options)
        if path.kind == "local":
            return await _local(component, call_id, turn, options)
        return await component.generate(call_id, "", turn, options)
    finally:
        await component.stop()
