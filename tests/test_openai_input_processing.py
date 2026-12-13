"""OpenAI-only input processing contracts for #926; no vendor calls."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from pydantic import ValidationError
from structlog.testing import capture_logs

from src.config import GrokProviderConfig, OpenAIRealtimeProviderConfig, load_config, validate_provider_settings
from src.config.normalization import ConfigValidationError
from src.core.call_diagnostics import build_call_diagnostics_snapshot
from src.engine import Engine
from src.providers import openai_realtime as module
from src.providers.openai_realtime import OpenAIRealtimeProvider


def make_provider(**settings):
    provider = OpenAIRealtimeProvider(OpenAIRealtimeProviderConfig(api_key="synthetic", **settings), on_event=AsyncMock())
    provider._call_id = "synthetic-input-processing"
    provider._send_json = AsyncMock()
    return provider


@pytest.mark.asyncio
@pytest.mark.parametrize("settings,expected", [
    ({}, {"type": "server_vad", "create_response": True, "interrupt_response": True}),
    ({"turn_detection": None}, {"type": "server_vad", "create_response": True, "interrupt_response": True}),
    ({"turn_detection": {"type": "server_vad"}}, {
        "type": "server_vad", "create_response": True, "interrupt_response": True,
        "silence_duration_ms": 200, "threshold": 0.5, "prefix_padding_ms": 200,
    }),
    ({"turn_detection": {"type": "server_vad", "threshold": 0, "silence_duration_ms": 1000, "prefix_padding_ms": 0, "eagerness": "low"}}, {
        "type": "server_vad", "create_response": True, "interrupt_response": True,
        "silence_duration_ms": 1000, "threshold": 0, "prefix_padding_ms": 0,
    }),
])
async def test_existing_server_vad_payload_is_unchanged(settings, expected):
    provider = make_provider(**settings)
    await provider._send_session_update()
    audio_input = provider._send_json.await_args.args[0]["session"]["audio"]["input"]
    assert audio_input["turn_detection"] == expected
    assert "noise_reduction" not in audio_input


@pytest.mark.asyncio
@pytest.mark.parametrize("eagerness", ["auto", "low", "medium", "high"])
async def test_semantic_payload_excludes_saved_server_controls(eagerness):
    provider = make_provider(turn_detection={"type": "semantic_vad", "eagerness": eagerness,
                                             "threshold": 0.8, "silence_duration_ms": 1500, "prefix_padding_ms": 400})
    await provider._send_session_update()
    audio_input = provider._send_json.await_args.args[0]["session"]["audio"]["input"]
    assert audio_input["turn_detection"] == {"type": "semantic_vad", "eagerness": eagerness,
                                             "create_response": True, "interrupt_response": True}
    assert provider.config.turn_detection.threshold == 0.8


@pytest.mark.asyncio
@pytest.mark.parametrize("noise,expected", [
    (None, None), ({"type": "near_field"}, {"type": "near_field"}),
    ({"type": "far_field", "strength": None}, {"type": "far_field"}),
    ({"type": "near_field", "strength": 0}, {"type": "near_field", "strength": 0}),
    ({"type": "far_field", "strength": 1}, {"type": "far_field", "strength": 1}),
])
async def test_noise_reduction_payload_and_explicit_off(noise, expected):
    provider = make_provider(noise_reduction=noise)
    await provider._send_session_update()
    audio_input = provider._send_json.await_args.args[0]["session"]["audio"]["input"]
    assert "noise_reduction" in audio_input
    assert audio_input["noise_reduction"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("local_noise,expected", [
    (None, "omitted"),
    ({"type": "near_field", "strength": None}, {"type": "near_field"}),
    ({"type": "near_field", "strength": 0}, {"type": "near_field", "strength": 0}),
])
async def test_operator_local_yaml_null_clears_filter_or_strength_before_runtime(
    tmp_path, monkeypatch, local_noise, expected,
):
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "synthetic")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "synthetic")
    path = tmp_path / "ai-agent.yaml"
    path.write_text(yaml.safe_dump({"default_provider": "sales", "providers": {
        "sales": {"type": "openai_realtime", "turn_detection": {"type": "server_vad"},
                  "noise_reduction": {"type": "far_field", "strength": 0.7}},
    }}))
    path.with_name("ai-agent.local.yaml").write_text(yaml.safe_dump({"providers": {"sales": {
        "noise_reduction": local_noise, "turn_detection": {"type": "semantic_vad", "eagerness": "auto"},
    }}}))
    loaded = load_config(str(path))
    provider = make_provider(**loaded.providers["sales"])
    await provider._send_session_update()
    audio_input = provider._send_json.await_args.args[0]["session"]["audio"]["input"]
    assert audio_input["turn_detection"]["type"] == "semantic_vad"
    if expected == "omitted":
        # Shared local-override semantics delete null keys. A fresh session's
        # noise default is Off, so preserve the historical omitted payload.
        assert "noise_reduction" not in audio_input
    else:
        assert audio_input["noise_reduction"] == expected


@pytest.mark.parametrize("settings", [
    {"turn_detection": {"type": "none"}}, {"turn_detection": {"type": "typo"}},
    {"turn_detection": {"type": "semantic_vad", "eagerness": "fast"}},
    {"turn_detection": {"threshold": -0.1}}, {"turn_detection": {"threshold": 1.1}},
    {"turn_detection": {"threshold": float("nan")}},
    {"turn_detection": {"prefix_padding_ms": -1}}, {"turn_detection": {"silence_duration_ms": -1}},
    {"noise_reduction": {}}, {"noise_reduction": {"type": "none"}},
    {"noise_reduction": {"type": "near_field", "strength": -0.1}},
    {"noise_reduction": {"type": "far_field", "strength": 1.1}},
    {"noise_reduction": {"type": "far_field", "strength": float("inf")}},
    {"api_version": "beta", "turn_detection": {"type": "semantic_vad"}},
    {"api_version": "beta", "noise_reduction": {"type": "near_field"}},
])
def test_invalid_settings_rejected_for_canonical_and_named_openai(settings):
    with pytest.raises(ValidationError):
        OpenAIRealtimeProviderConfig(**settings)
    with pytest.raises(ConfigValidationError):
        validate_provider_settings({"sales": {"type": "openai_realtime", **settings}})


def test_named_openai_engine_hydration_retains_settings_without_changing_other_providers():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(llm=SimpleNamespace(prompt="test", initial_greeting="hello"))
    raw = {"type": "openai_realtime", "turn_detection": {"type": "semantic_vad", "eagerness": "low"},
           "noise_reduction": {"type": "near_field", "strength": 0.7}}
    before = deepcopy(raw)
    cfg = engine._build_openai_realtime_config(raw, "sales")
    assert cfg.turn_detection.eagerness == "low"
    assert cfg.noise_reduction.strength == 0.7
    assert raw == before
    assert GrokProviderConfig.TurnDetectionConfig().model_dump() == {
        "type": "server_vad", "silence_duration_ms": 600, "threshold": 0.5, "prefix_padding_ms": 300,
    }
    assert "noise_reduction" not in GrokProviderConfig.model_fields


@pytest.mark.asyncio
async def test_reconnect_reapplies_selected_input_processing(monkeypatch):
    provider = make_provider(turn_detection={"type": "semantic_vad", "eagerness": "high"},
                             noise_reduction={"type": "far_field", "strength": 0.6})
    await provider._send_session_update()
    before = deepcopy(provider._send_json.await_args.args[0]["session"])
    monkeypatch.setattr(module.websockets, "connect", AsyncMock(return_value=SimpleNamespace(
        recv=AsyncMock(return_value='{"type":"session.created"}'))))
    provider._receive_loop = AsyncMock()
    provider._keepalive_loop = AsyncMock()
    await provider._reconnect_with_backoff()
    assert provider._send_json.await_args.args[0]["session"] == before
    await asyncio.gather(provider._receive_task, provider._keepalive_task)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["server_vad", "semantic_vad"])
async def test_greeting_release_preserves_mode_and_caller_audio(mode):
    provider = make_provider(turn_detection={"type": mode})
    provider.websocket = SimpleNamespace(state=SimpleNamespace(name="OPEN"))
    provider._greeting_transport_guard_active = True
    await provider._re_enable_vad()
    provider._send_json.assert_not_awaited()
    await provider.release_greeting_transport_guard()
    assert provider._greeting_transport_guard_active is False
    assert provider._send_json.await_args.args[0]["type"] == "input_audio_buffer.clear"
    provider._send_json.reset_mock()
    await provider._send_audio_to_openai(b"\x00\x01" * 480)
    assert [call.args[0]["type"] for call in provider._send_json.await_args_list] == ["input_audio_buffer.append"]


@pytest.mark.asyncio
async def test_ack_logs_only_operational_input_settings():
    provider = make_provider()
    with capture_logs() as logs:
        await provider._handle_event({"type": "session.updated", "session": {
            "instructions": "PRIVATE", "audio": {"input": {
                "turn_detection": {"type": "semantic_vad", "eagerness": "low", "private": "PRIVATE"},
                "noise_reduction": {"type": "near_field", "strength": 0.4},
            }},
        }})
    record = next(entry for entry in logs if entry["event"] == "OpenAI input processing acknowledged")
    assert record["turn_detection_type"] == "semantic_vad"
    assert record["noise_reduction_strength"] == 0.4
    assert "PRIVATE" not in str(logs)


@pytest.mark.parametrize("kind", ["openai_realtime", "grok"])
def test_diagnostics_freeze_only_openai_noise_keys(kind):
    raw = {"type": kind, "noise_reduction": {"type": "near_field", "strength": 0, "private": "PRIVATE"}}
    config = SimpleNamespace(providers={"sales": raw})
    session = SimpleNamespace(provider_name="sales", diagnostics_snapshot={})
    first = build_call_diagnostics_snapshot(config, session)
    session.diagnostics_snapshot = first
    raw["noise_reduction"]["strength"] = 1
    frozen = build_call_diagnostics_snapshot(config, session)
    if kind == "openai_realtime":
        assert frozen["configured"]["provider"]["noise_reduction"] == {"type": "near_field", "strength": 0}
    else:
        assert "noise_reduction" not in frozen["configured"]["provider"]
    assert "PRIVATE" not in str(frozen)
