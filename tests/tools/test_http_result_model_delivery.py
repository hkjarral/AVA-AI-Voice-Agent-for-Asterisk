"""HTTP lookup data at model boundaries; no model or network calls."""

import copy
import json

import pytest

from src.config import GoogleProviderConfig
from src.providers.google_live import GoogleLiveProvider
from src.tools.adapters.sanitize import prepare_pipeline_tool_result


@pytest.fixture(params=["google_live", "pipeline"])
def deliver(request):
    if request.param == "google_live":
        provider = GoogleLiveProvider(config=GoogleProviderConfig(), on_event=lambda e: None)
        return lambda result: provider._build_tool_response_payload("lookup", result)
    return lambda result: json.loads(prepare_pipeline_tool_result("lookup", result, {})[0])


def http_result(data, **extra):
    return {"status": "success", "message": "Retrieved data successfully.",
            "http_tool": True, "phase": "in_call", "data": data, **extra}


def test_http_data_is_item_bounded_without_mutating_history(deliver):
    result = http_result([{"slot": f"slot-{i}"} for i in range(100)])
    original = copy.deepcopy(result)
    payload = deliver(result)
    assert payload["data"] == result["data"][:50]
    assert result == original


def test_http_data_obeys_provider_byte_limits(deliver):
    result = http_result({"details": "\U0001f600" * 20000})
    payload = deliver(result)
    assert "data" not in payload
    assert payload["status"] == "success"
    assert len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) <= 8000


def test_http_notification_data_remains_silent(deliver):
    payload = deliver(http_result({"private": "PRIVATE"}, internal_notification=True))
    assert "data" not in payload
    assert "PRIVATE" not in json.dumps(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["plain text", "\U0001f600" * 1900])
async def test_google_http_data_uses_the_measured_encoding_on_the_wire(text):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    provider = GoogleLiveProvider(config=GoogleProviderConfig(), on_event=lambda e: None)
    provider.websocket = SimpleNamespace(send=AsyncMock())
    provider._ws_is_open = lambda: True
    payload = provider._build_tool_response_payload("lookup", http_result(text))
    message = {"toolResponse": {"functionResponses": [
        {"id": "lookup-1", "name": "lookup", "response": payload}
    ]}}
    assert await provider._send_message(message)
    wire = provider.websocket.send.call_args.args[0]
    assert json.loads(wire) == message
    assert json.loads(wire)["toolResponse"]["functionResponses"][0]["response"]["data"] == text
    assert len(wire.encode("utf-8")) <= provider._tool_response_max_bytes


@pytest.mark.parametrize("markers", [{}, {"http_tool": True, "phase": "post_call"}])
def test_unrelated_tool_speech_and_data_filtering_are_unchanged(markers):
    result = {"status": "success", "message": "Caller-facing text", "data": {"private": "PRIVATE"}, **markers}
    options = {"system_prompt": "Business instructions"}
    message, context, effective = prepare_pipeline_tool_result("mcp_tool", result, options)
    assert message == "Caller-facing text"
    assert context == {} and effective is options
    provider = GoogleLiveProvider(config=GoogleProviderConfig(), on_event=lambda e: None)
    assert "data" not in provider._build_tool_response_payload("mcp_tool", result)


def test_pipeline_http_data_reaches_chat_requests_without_changing_options():
    from src.pipelines.openai import OpenAILLMAdapter

    options = {"system_prompt": "Business instructions"}
    original = copy.deepcopy(options)
    message, extra, effective = prepare_pipeline_tool_result("lookup", http_result([{"slot": "10:00"}]), options)
    context = {"prior_messages": [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "lookup-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        ]},
        {"role": "tool", "content": message, "tool_call_id": "lookup-1"},
    ], **extra}
    openai = object.__new__(OpenAILLMAdapter)
    payload = openai._build_chat_payload("", context, {"chat_model": "synthetic", **effective})
    assert json.loads(payload["messages"][-1]["content"])["data"] == [{"slot": "10:00"}]
    assert options == original and effective is options
