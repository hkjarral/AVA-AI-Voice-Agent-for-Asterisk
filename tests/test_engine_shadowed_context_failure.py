"""A YAML/agents.db mismatch must fail before a generic provider starts."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.models import CallSession
from src.engine import Engine
from src.tools.runtime_config import ToolConfigPolicyError, ToolRuntimeGeneration


@pytest.mark.asyncio
async def test_shadowed_yaml_context_records_failure_before_provider_resolution():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(default_provider="local")
    engine.providers = {"local": object()}
    engine.transport_orchestrator = MagicMock()
    engine.transport_orchestrator.agent_store.default_slug.return_value = None
    engine.transport_orchestrator.yaml_context_shadowed_by_agent_db.return_value = True
    engine._save_session = AsyncMock()
    engine._configure_no_input_watchdog = AsyncMock()
    engine.ari_client = MagicMock()

    values = {
        "AI_CONTEXT": "demo_local_full",
        "AI_AGENT": "",
        "AI_PROVIDER": "",
        "AI_AUDIO_PROFILE": "",
    }

    async def send_command(_method, _resource, **kwargs):
        variable = (kwargs.get("params") or {}).get("variable")
        return {"value": values.get(variable, "")}

    engine.ari_client.send_command = AsyncMock(side_effect=send_command)
    session = CallSession(call_id="call-shadowed", caller_channel_id="chan-shadowed")

    await Engine._resolve_audio_profile(engine, session, "chan-shadowed")

    assert session.context_name == "demo_local_full"
    assert session.routing_method == "ai_context"
    assert "authoritative agents.db" in session.context_resolution_error
    assert session.error_message == session.context_resolution_error
    engine.transport_orchestrator.resolve_transport.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_ai_agent_records_failure_before_default_provider_resolution():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(default_provider="local")
    engine.providers = {"local": object()}
    engine.transport_orchestrator = MagicMock()
    engine.transport_orchestrator.agent_store.default_slug.return_value = None
    engine.transport_orchestrator.yaml_context_shadowed_by_agent_db.return_value = False
    engine.transport_orchestrator.get_context_config.return_value = None
    engine._save_session = AsyncMock()
    engine._configure_no_input_watchdog = AsyncMock()
    engine.ari_client = MagicMock()

    values = {
        "AI_CONTEXT": "",
        "AI_AGENT": "missing-agent",
        "AI_PROVIDER": "",
        "AI_AUDIO_PROFILE": "",
    }

    async def send_command(_method, _resource, **kwargs):
        variable = (kwargs.get("params") or {}).get("variable")
        return {"value": values.get(variable, "")}

    engine.ari_client.send_command = AsyncMock(side_effect=send_command)
    session = CallSession(call_id="call-missing-agent", caller_channel_id="chan-missing-agent")

    await Engine._resolve_audio_profile(engine, session, "chan-missing-agent")

    assert session.context_name == "missing-agent"
    assert session.routing_method == "ai_agent"
    assert "could not resolve an active Agent" in session.context_resolution_error
    assert session.error_message == session.context_resolution_error
    engine.transport_orchestrator.resolve_transport.assert_not_called()
    engine._configure_no_input_watchdog.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["policy", "http_template", "a2a_config"])
async def test_invalid_agent_tool_policy_records_failure_before_provider_resolution(failure):
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(default_provider="local")
    engine.providers = {"local": object()}
    engine.transport_orchestrator = MagicMock()
    engine.transport_orchestrator.agent_store.default_slug.return_value = None
    engine.transport_orchestrator.yaml_context_shadowed_by_agent_db.return_value = False
    context_config = SimpleNamespace(tool_configs={"unsupported_scope": {}})
    engine.transport_orchestrator.get_context_config.return_value = context_config
    engine._tool_generation = SimpleNamespace(
        for_agent=MagicMock(
            side_effect=ToolConfigPolicyError(
                "unsupported tool configuration scope(s): unsupported_scope"
            )
        )
    )
    if failure == "http_template":
        context_config.tool_configs = None
        context_config.in_call_http_tools = {
            "working_inline": {"url": "https://example.com"},
            "broken_inline": {"url": "https://example.com", "method": "POST", "body_template": '{"broken":'},
        }
        engine._tool_generation = ToolRuntimeGeneration.build(generation_id=1, config={})
    elif failure == "a2a_config":
        context_config.tool_configs = None
        context_config.in_call_http_tools = {
            "delegate": {
                "kind": "a2a_agent",
                "agent_url": "https://agent.example",
            }
        }
        engine._tool_generation = ToolRuntimeGeneration.build(
            generation_id=1,
            config={"tools": {"delegate": {"enabled": False}}},
        )
    engine._save_session = AsyncMock()
    engine._configure_no_input_watchdog = AsyncMock()
    engine.ari_client = MagicMock()

    values = {
        "AI_CONTEXT": "",
        "AI_AGENT": "bad-policy",
        "AI_PROVIDER": "",
        "AI_AUDIO_PROFILE": "",
    }

    async def send_command(_method, _resource, **kwargs):
        variable = (kwargs.get("params") or {}).get("variable")
        return {"value": values.get(variable, "")}

    engine.ari_client.send_command = AsyncMock(side_effect=send_command)
    session = CallSession(call_id="call-bad-policy", caller_channel_id="chan-bad-policy")

    await Engine._resolve_audio_profile(engine, session, "chan-bad-policy")

    assert "invalid Agent tool policy" in session.context_resolution_error
    expected_detail = {
        "policy": "unsupported_scope",
        "http_template": "invalid_json_template",
        "a2a_config": "Invalid Agent in-call tool configuration",
    }[failure]
    assert expected_detail in session.context_resolution_error
    assert session.error_message == session.context_resolution_error
    engine.transport_orchestrator.resolve_transport.assert_not_called()
    engine._configure_no_input_watchdog.assert_not_awaited()
    if failure == "http_template":
        assert not engine._tool_generation.registry.has("working_inline")
        assert not engine._tool_generation.registry.has("broken_inline")
        assert session.tool_runtime_registry is None
    elif failure == "a2a_config":
        assert not engine._tool_generation.registry.has("delegate")
        assert session.tool_runtime_registry is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel_override", "agent_pipeline", "expected_route"),
    [
        ("", "", None),
        ("", "agent_pipeline", "agent_pipeline"),
        ("invalid_deepgram", "agent_pipeline", None),
        ("local", "agent_pipeline", "local"),
        ("dialplan_pipeline", "agent_pipeline", "dialplan_pipeline"),
    ],
)
async def test_validate_provider_only_when_selected_by_call_route(
    channel_override, agent_pipeline, expected_route,
):
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(
        default_provider="local",
        providers={"invalid_deepgram": {"type": "deepgram", "tts_version": "v3"}},
        pipelines={"agent_pipeline": {}, "dialplan_pipeline": {}},
    )
    engine.providers = {"local": object()}
    engine.transport_orchestrator = MagicMock()
    engine.transport_orchestrator.agent_store.default_slug.return_value = None
    engine.transport_orchestrator.yaml_context_shadowed_by_agent_db.return_value = False
    engine.transport_orchestrator.get_context_config.return_value = SimpleNamespace(
        provider="invalid_deepgram", pipeline=agent_pipeline,
    )
    transport = SimpleNamespace(
        wire_sample_rate=8000, wire_encoding="ulaw", profile_name="test", context=None,
        provider_input_encoding="mulaw", provider_input_sample_rate=8000,
        provider_output_encoding="mulaw", provider_output_sample_rate=8000,
    )
    engine.transport_orchestrator.resolve_transport.return_value = transport
    engine._tool_generation = ToolRuntimeGeneration.build(generation_id=1, config={})
    engine._save_session = AsyncMock()
    engine.ari_client = MagicMock()

    values = {"AI_AGENT": "named-agent", "AI_PROVIDER": channel_override}

    async def get_variable(_method, _resource, **kwargs):
        return {"value": values.get(kwargs["params"]["variable"], "")}

    engine.ari_client.send_command = AsyncMock(side_effect=get_variable)
    session = CallSession(call_id="call-invalid-provider", caller_channel_id="chan-invalid-provider")

    await Engine._resolve_audio_profile(engine, session, "chan-invalid-provider")

    if expected_route is None:
        assert "providers.invalid_deepgram" in session.context_resolution_error
        assert session.error_message == session.context_resolution_error
        engine.transport_orchestrator.resolve_transport.assert_not_called()
    else:
        assert session.context_resolution_error is None
        assert session.transport_profile is transport
        assert engine.transport_orchestrator.resolve_transport.call_args.kwargs["provider_name"] == expected_route


@pytest.mark.asyncio
@pytest.mark.parametrize("selector", ["AI_CONTEXT", "AI_AGENT"])
@pytest.mark.parametrize("slug",["canonical_slug","password_reset_desk","secret_shopper","api_key_help","1st_floor","suite_1234567"])
async def test_canonical_topology_agent_comes_from_resolved_identity_not_selector(selector,slug):
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(default_provider="local")
    engine.providers = {"local": object()}
    engine.transport_orchestrator = MagicMock()
    engine.transport_orchestrator.agent_store.default_slug.return_value = None
    engine.transport_orchestrator.yaml_context_shadowed_by_agent_db.return_value = False
    context = SimpleNamespace(agent_slug=slug, tool_configs={"invalid": {}})
    engine.transport_orchestrator.get_context_config.return_value = context
    # Stop after actual agent resolution through an existing fail-closed policy boundary.
    engine._tool_generation = SimpleNamespace(for_agent=MagicMock(side_effect=ToolConfigPolicyError("bad policy")))
    engine._save_session = AsyncMock()
    engine._configure_no_input_watchdog = AsyncMock()
    engine.ari_client = MagicMock()
    async def command(_method, _resource, **kwargs):
        return {"value": "Legacy display name" if kwargs["params"]["variable"] == selector else ""}
    engine.ari_client.send_command = AsyncMock(side_effect=command)
    session = CallSession(call_id="call", caller_channel_id="call")
    await engine._resolve_audio_profile(session, "call")
    assert session.context_name == "Legacy display name"
    assert session.agent_slug == slug
    context.agent_slug = "renamed-after-resolution"
    assert session.agent_slug == slug
