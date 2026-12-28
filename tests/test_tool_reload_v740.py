import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.models import CallSession
from src.engine import Engine
from src.tools.runtime_config import ToolRuntimeGeneration


def _config(destination: str):
    payload = {
        "tools": {
            "transfer": {
                "enabled": True,
                "destinations": {
                    destination: {"type": "extension", "target": "6000"}
                },
            }
        },
        "providers": {},
        "contexts": {},
    }
    return SimpleNamespace(
        dict=lambda: payload,
        providers={},
        contexts={},
        prompts={},
        mcp=None,
    )


def _engine(old_generation):
    engine = Engine.__new__(Engine)
    engine.config = _config("old")
    engine.providers = {}
    engine._tool_generation = old_generation
    engine._next_tool_generation_id = old_generation.generation_id + 1
    engine._tool_reload_lock = asyncio.Lock()
    engine._is_request_authorized = lambda _request: True
    engine._config_hash = "old-hash"
    engine._compute_config_hash = lambda _config=None: "new-hash"
    return engine


@pytest.mark.asyncio
async def test_reload_publishes_new_generation_without_mutating_active_call():
    old = ToolRuntimeGeneration.build(generation_id=1, config=_config("old").dict())
    new = ToolRuntimeGeneration.build(generation_id=2, config=_config("new").dict())
    engine = _engine(old)
    active_call = CallSession(call_id="active", caller_channel_id="active")
    active_call.tool_runtime_generation = old
    active_call.tool_runtime_registry = old.registry
    active_call.tool_runtime_config = old.config
    engine._build_tool_generation = lambda _config: new

    offloaded = []

    async def run_in_thread(function, *args):
        offloaded.append(function)
        return function(*args)

    with patch("src.config.load_config", return_value=_config("new")), patch(
        "src.engine.TransportOrchestrator", return_value=SimpleNamespace()
    ), patch("src.engine.asyncio.to_thread", side_effect=run_in_thread):
        response = await Engine._reload_handler(engine, SimpleNamespace())

    payload = json.loads(response.text)
    assert response.status == 200
    assert payload["tool_generation"] == 2
    assert payload["restart_required"] is False
    assert payload["recommended_apply_method"] == "none"
    assert engine._tool_generation is new
    assert engine._next_tool_generation_id == 3
    assert Engine._tool_registry_for_session(engine, active_call) is old.registry
    assert Engine._tool_config_for_session(engine, active_call)["tools"]["transfer"]["destinations"] == {
        "old": {"type": "extension", "target": "6000"}
    }
    assert Engine._tool_registry_for_session(engine, None) is new.registry
    assert offloaded == [engine._build_tool_generation]
    assert not engine._tool_reload_lock.locked()


@pytest.mark.asyncio
async def test_reload_does_not_misclassify_pipeline_adapters_as_new_providers():
    old = ToolRuntimeGeneration.build(generation_id=1, config=_config("old").dict())
    new = ToolRuntimeGeneration.build(generation_id=2, config=_config("new").dict())
    engine = _engine(old)
    old_config = _config("old")
    new_config = _config("new")
    adapters = {
        "local_stt": {"enabled": True},
        "openai_llm": {"enabled": True},
        "local_tts": {"enabled": True},
    }
    old_config.providers = adapters
    new_config.providers = adapters
    old_config.dict()["providers"] = adapters
    new_config.dict()["providers"] = adapters
    engine.config = old_config
    engine._build_tool_generation = lambda _config: new

    with patch("src.config.load_config", return_value=new_config), patch(
        "src.engine.TransportOrchestrator", return_value=SimpleNamespace()
    ):
        response = await Engine._reload_handler(engine, SimpleNamespace())

    payload = json.loads(response.text)
    assert response.status == 200
    assert payload["restart_required"] is False
    assert not any("detected" in change.lower() for change in payload["changes"])


@pytest.mark.asyncio
async def test_reload_validation_failure_keeps_previous_generation():
    old = ToolRuntimeGeneration.build(generation_id=7, config=_config("old").dict())
    engine = _engine(old)
    engine._build_tool_generation = lambda _config: (_ for _ in ()).throw(ValueError("bad tool config"))

    with patch("src.config.load_config", return_value=_config("new")):
        response = await Engine._reload_handler(engine, SimpleNamespace())

    payload = json.loads(response.text)
    assert response.status == 500
    assert payload["running_tool_generation"] == 7
    assert engine._tool_generation is old
    assert engine._next_tool_generation_id == 8
    assert not engine._tool_reload_lock.locked()


@pytest.mark.asyncio
async def test_actual_http_template_reload_failure_keeps_working_generation():
    old = ToolRuntimeGeneration.build(generation_id=7, config=_config("old").dict())
    engine = _engine(old)
    broken = _config("new")
    broken.dict()["in_call_tools"] = {"broken": {"kind": "in_call_http_lookup", "url": "https://example.invalid",
                                                 "method": "POST", "body_template": '{"broken":'}}
    with patch("src.config.load_config", return_value=broken):
        response = await Engine._reload_handler(engine, SimpleNamespace())
    assert response.status == 500
    assert engine._tool_generation is old
    assert engine.config.dict()["tools"]["transfer"]["destinations"].keys() == {"old"}
    assert engine._next_tool_generation_id == 8
    assert not engine._tool_reload_lock.locked()


@pytest.mark.asyncio
async def test_concurrent_reload_returns_conflict_without_releasing_owner_lock():
    old = ToolRuntimeGeneration.build(generation_id=1, config=_config("old").dict())
    engine = _engine(old)
    await engine._tool_reload_lock.acquire()
    try:
        response = await Engine._reload_handler(engine, SimpleNamespace())
        assert response.status == 409
        assert engine._tool_reload_lock.locked()
    finally:
        engine._tool_reload_lock.release()


@pytest.mark.asyncio
async def test_policy_receipt_comes_from_published_generation():
    from src.config.caller_verification import CallerVerificationConfig

    raw = {"tools": {"lamp": "pin"}, "enabled": True}
    old = ToolRuntimeGeneration.build(generation_id=1, config={})
    new = ToolRuntimeGeneration.build(generation_id=2, config={"caller_verification": raw})
    engine = _engine(old)
    engine._build_tool_generation = lambda _: new
    with patch("src.config.load_config", return_value=_config("new")), patch(
        "src.engine.TransportOrchestrator", return_value=SimpleNamespace()
    ):
        response = await Engine._reload_handler(engine, SimpleNamespace())
    revision = CallerVerificationConfig.model_validate(raw).revision()
    assert json.loads(response.text)["caller_policy_revision"] == revision
    def race():
        engine._tool_generation = old
        return engine.config

    with patch("src.engine.load_config", side_effect=race):
        state = json.loads((await Engine._config_state_handler(engine, None)).text)
    assert state["caller_policy_revision"] == revision
    assert state["tool_generation"] == new.generation_id
    assert state["tool_config_hash"] == new.config_hash
