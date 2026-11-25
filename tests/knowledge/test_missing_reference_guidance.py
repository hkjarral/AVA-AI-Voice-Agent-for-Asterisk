"""Missing optional retrieval dependency keeps only grant-scoped safety guidance."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from src.engine import Engine
from src.core.models import CallSession
from src.tools.registry import ToolRegistry
from src.tools.business import search_knowledge as knowledge
from src.tools.runtime_guidance import build_in_call_tool_runtime_guidance


def test_missing_dependency_preserves_agent_grant_without_enabling_tool(monkeypatch):
    from tests.test_engine_agent_hangup_policy import _generation

    monkeypatch.setattr(knowledge, "search", None)
    engine = Engine.__new__(Engine)
    engine._tool_generation = _generation({"tools": {}})
    engine._tool_generation.registry = ToolRegistry.isolated()
    engine._tool_generation.registry.register(knowledge.SearchKnowledgeTool)
    for folders, expected in [(["Desk"], True), ([], False)]:
        session = CallSession(call_id="fixture", caller_channel_id="fixture")
        engine._resolve_session_tool_runtime(
            session,
            SimpleNamespace(tool_configs={"search_knowledge": {"folders": folders}}),
        )
        tool = session.tool_runtime_registry.get("search_knowledge")
        assert tool.references_unavailable is expected
        assert not tool.is_enabled
        assert not session.tool_runtime_registry.to_openai_schema_filtered(
            ["search_knowledge"]
        )
        text = build_in_call_tool_runtime_guidance(
            {}, [], knowledge_unavailable=tool.references_unavailable
        )
        assert ("reference notes are unavailable" in text) == expected
        assert ("general knowledge" in text) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,prompt",
    [
        ("local", None),
        ("deepgram", None),
        ("grok", None),
        ("openai_realtime", None),
        ("google_live", None),
        ("elevenlabs_agent", "Saved persona"),
        ("elevenlabs_agent", None),
    ],
)
@pytest.mark.parametrize("granted", [False, True])
async def test_real_provider_setup_no_tool_and_only_granted_prompt_boundary(
    kind, prompt, granted, monkeypatch
):
    from tests.test_engine_provider_failure_v701 import (
        _make_engine,
        _register_session,
        _NoGreetingProvider,
    )
    from src.core import route_persona

    monkeypatch.setattr(knowledge, "search", None)
    engine = _make_engine("leave_open")
    session = await _register_session(engine)
    session.context_name = "desk"
    provider = _NoGreetingProvider()
    provider.config = SimpleNamespace(instructions="Default persona")
    provider.start_session = AsyncMock()
    engine.provider_factories["local"] = lambda: provider
    engine._get_provider_kind = lambda _: kind
    monkeypatch.setattr(
        route_persona,
        "resolve_persona",
        lambda *args: SimpleNamespace(prompt="Inherited persona"),
    )
    registry = ToolRegistry.isolated()
    registry.register_instance(
        knowledge.SearchKnowledgeTool(["Desk"] if granted else [])
    )
    session.tool_runtime_registry = registry
    session.tool_runtime_config = {"tools": {}}
    engine.transport_orchestrator.get_context_config.return_value = SimpleNamespace(
        tools=["search_knowledge"],
        disable_global_in_call_tools=[],
        prompt=prompt,
        provider="local",
    )
    await engine._start_provider_session(session.call_id)
    context = provider.start_session.await_args.kwargs["context"]
    assert "search_knowledge" not in context["tools"]
    expected = granted and not (kind == "elevenlabs_agent" and not prompt)
    assert ("reference notes are unavailable" in context.get("prompt", "")) == expected
    if expected:
        assert "general knowledge" in context[
            "prompt"
        ] and "search_knowledge" not in context.get("tool_runtime_guidance", "")
        if kind in {"deepgram", "grok", "openai_realtime", "google_live"}:
            assert provider.config.instructions == context["prompt"]
    if granted and kind == "elevenlabs_agent" and not prompt:
        assert "instructions" not in context and "prompt" not in context


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [False, True])
async def test_real_modular_pipeline_open_keeps_unavailable_boundary_without_tool(
    granted, monkeypatch
):
    import asyncio
    from src.config import AppConfig
    from tests.test_pipeline_runner_lifecycle import _StubLLM, _StubResolution

    monkeypatch.setattr(knowledge, "search", None)
    cfg = AppConfig(
        **{
            "default_provider": "local",
            "providers": {"local": {"enabled": True}},
            "asterisk": {
                "host": "127.0.0.1",
                "port": 8088,
                "username": "synthetic",
                "password": "synthetic",
                "app_name": "test",
            },
            "llm": {"prompt": "Saved business persona", "initial_greeting": ""},
            "pipelines": {"synthetic": {}},
            "active_pipeline": "synthetic",
            "audio_transport": "externalmedia",
        }
    )
    engine = Engine(cfg)
    registry = ToolRegistry.isolated()
    registry.register_instance(
        knowledge.SearchKnowledgeTool(["Desk"] if granted else [])
    )
    monkeypatch.setattr(engine, "_tool_config_for_session", lambda _: {"tools": {}})
    monkeypatch.setattr(engine, "_tool_registry_for_session", lambda _: registry)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *args: SimpleNamespace(
            prompt="Saved business persona",
            tools=["search_knowledge"],
            disable_global_in_call_tools=[],
            greeting="",
        ),
    )

    class Capture(_StubLLM):
        options = None

        async def open_call(self, call_id, options):
            self.options = dict(options)
            raise asyncio.CancelledError()

    llm = Capture()
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *a: _StubResolution(llm_adapter=llm),
    )
    session = CallSession(call_id="pipeline", caller_channel_id="pipeline")
    session.context_name = "desk"
    session.pipeline_name = "synthetic"
    await engine.session_store.upsert_call(session)
    try:
        await engine._pipeline_runner(session.call_id)
    except asyncio.CancelledError:
        pass
    assert llm.options and llm.options["system_prompt"].startswith(
        "Saved business persona"
    )
    assert (
        "reference notes are unavailable" in llm.options["system_prompt"]
    ) == granted
    assert "search_knowledge" not in llm.options.get("tools", [])


@pytest.mark.asyncio
async def test_native_prompt_injection_error_cannot_remove_unavailable_guard(
    monkeypatch,
):
    from tests.test_engine_provider_failure_v701 import (
        _make_engine,
        _register_session,
        _NoGreetingProvider,
    )
    from src.tools import runtime_guidance

    monkeypatch.setattr(knowledge, "search", None)
    engine = _make_engine("leave_open")
    session = await _register_session(engine)
    session.context_name = "desk"
    provider = _NoGreetingProvider()
    provider.start_session = AsyncMock()
    provider.config = SimpleNamespace(instructions="Default")
    engine.provider_factories["local"] = lambda: provider
    engine._get_provider_kind = lambda _: "deepgram"
    registry = ToolRegistry.isolated()
    registry.register_instance(knowledge.SearchKnowledgeTool(["Desk"]))
    session.tool_runtime_registry = registry
    session.tool_runtime_config = {"tools": {}}
    engine.transport_orchestrator.get_context_config.return_value = SimpleNamespace(
        tools=[],
        disable_global_in_call_tools=[],
        prompt="Saved persona",
        provider="local",
    )

    def broken(*args, **kwargs):
        raise ValueError("Synthetic renderer failure")

    monkeypatch.setattr(runtime_guidance, "build_in_call_tool_runtime_guidance", broken)
    await engine._start_provider_session(session.call_id)
    context = provider.start_session.await_args.kwargs["context"]
    assert "reference notes are unavailable" in context["prompt"]
    assert provider.config.instructions == context["prompt"]
