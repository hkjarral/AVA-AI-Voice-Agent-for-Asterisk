"""Public runtime observations must describe the resolved call, not current config."""
import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.engine import Engine
from src.pipelines.local import LocalSTTAdapter, LocalLLMAdapter, LocalTTSAdapter
from src.pipelines.openai import OpenAILLMAdapter, OpenAISTTAdapter, OpenAITTSAdapter
from src.pipelines.ollama import OllamaLLMAdapter
from src.pipelines.orchestrator import PipelineResolution, PipelineOrchestratorError


@pytest.mark.asyncio
async def test_safe_projection_keeps_internal_ids_and_has_stable_distinct_references():
    from src.core.models import EffectiveRoute
    store = SessionStore()
    first = CallSession(call_id="private-channel-1", caller_channel_id="private-channel-1", created_at=1700000000)
    first.agent_slug = "reception"
    first.context_name = "Private legacy name"
    first.caller_number = "+15551234567"
    first.conversation_history = [{"content": "PRIVATE transcript"}]
    first.provider_overrides = {"api_key": "PRIVATE credential"}
    first.effective_route = EffectiveRoute(kind="provider", provider_instance="desk", provider_kind="google_live", mode="full_agent")
    await store.upsert_call(first)
    second = CallSession(call_id="private-channel-2", caller_channel_id="private-channel-2", created_at=1700000000)
    second.agent_slug = "reception"
    await store.upsert_call(second)
    phone = CallSession(call_id="private-phone", caller_channel_id="private-phone", routing_method="system_phone")
    await store.upsert_call(phone)
    stats = await store.get_session_stats()
    assert stats["sessions"][0]["call_id"] == first.call_id
    assert (stats["active_calls"], stats["active_agent_calls"]) == (3, 2)
    rows = stats["topology_sessions"]
    assert len(rows) == 2
    assert set(rows[0]) == {"reference", "agent_slug", "effective_route", "routing_method", "started_at", "status", "conversation_state", "observed_at", "route_roles", "last_activity"}
    assert rows[0]["started_at"] == "2023-11-14T22:13:20Z"
    assert rows[0]["agent_slug"] == "reception"
    assert rows[0]["reference"] != rows[1]["reference"]
    assert rows[0]["reference"] == (await store.get_session_stats())["topology_sessions"][0]["reference"]
    assert rows[1]["effective_route"]["kind"] == "unresolved"
    assert all(secret not in json.dumps(rows) for secret in ("private-channel", "private-phone", "Private legacy", "+1555", "PRIVATE"))
    with pytest.raises(FrozenInstanceError):
        first.effective_route.provider_instance = "edited"
    # Temporary playback names and later configuration/legacy-label changes are not runtime routes.
    Engine._assign_session_provider(Engine.__new__(Engine), first, "pipeline")
    first.context_name = "Renamed legacy context"
    rows[0]["effective_route"]["provider_instance"] = "tampered"
    assert (await store.get_session_stats())["topology_sessions"][0]["effective_route"]["provider_instance"] == "desk"
    await store.remove_call(first.call_id)
    assert len((await store.get_session_stats())["topology_sessions"]) == 1
    await store.cleanup_expired_sessions(max_age_seconds=0)
    assert (await store.get_session_stats())["topology_sessions"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("adapters,expected", [
    ((LocalSTTAdapter, LocalLLMAdapter, LocalTTSAdapter), "fully_local"),
    ((LocalSTTAdapter, OpenAILLMAdapter, LocalTTSAdapter), "hybrid"),
    ((OpenAISTTAdapter, OpenAILLMAdapter, OpenAITTSAdapter), "pipeline"),
    ((OpenAISTTAdapter, OllamaLLMAdapter, OpenAITTSAdapter), "pipeline"),
    ((LocalSTTAdapter, OllamaLLMAdapter, LocalTTSAdapter), "hybrid"),
    ((object, object, object), "unresolved"),
])
async def test_pipeline_snapshot_follows_actual_adapters_and_survives_config_edits(adapters, expected):
    engine = Engine.__new__(Engine)
    engine.providers = {"openai_realtime": object()}
    engine._save_session = AsyncMock()
    engine._apply_pipeline_output_resampler_policy = Mock()
    resolution = PipelineResolution(
        call_id="call", pipeline_name="appointments",
        stt_key="recognition", stt_adapter=object.__new__(adapters[0]), stt_options={},
        llm_key="reasoning", llm_adapter=object.__new__(adapters[1]), llm_options={},
        tts_key="speech", tts_adapter=object.__new__(adapters[2]), tts_options={}, prepared=True,
    )
    engine.pipeline_orchestrator = SimpleNamespace(enabled=True, get_pipeline=lambda *_: resolution)
    session = CallSession(call_id="call", caller_channel_id="call", provider_name="openai_realtime")
    await engine._assign_pipeline_to_session(session, "appointments", strict=True)
    route = session.effective_route
    assert route.kind == "pipeline"
    assert route.mode == expected
    expected_local = {"fully_local": ("stt", "llm", "tts"), "hybrid": ("stt", "tts")}.get(expected, ())
    assert route.local_components == expected_local
    assert dict(route.components) == {"stt": "recognition", "llm": "reasoning", "tts": "speech"}
    assert route.provider_instance is None
    resolution.llm_key = "edited-after-resolution"
    assert dict(route.components)["llm"] == "reasoning"
    assert route.local_components == expected_local
    engine.pipeline_orchestrator.get_pipeline = Mock(side_effect=PipelineOrchestratorError("PRIVATE failure"))
    await engine._assign_pipeline_to_session(session, "missing", strict=True)
    assert session.effective_route.kind == "unresolved"


@pytest.mark.asyncio
async def test_projection_bounds_picker_rows_but_keeps_exact_agent_counts():
    store = SessionStore()
    for number in range(260):
        session = CallSession(call_id=f"channel-{number}", caller_channel_id=f"channel-{number}")
        session.agent_slug = "desk" if number % 2 else None
        await store.upsert_call(session)
    stats = await store.get_session_stats()
    assert len(stats["topology_sessions"]) == 256
    assert stats["topology_sessions_truncated"] is True
    assert stats["active_agent_calls"] == 260
    assert {row["agent_slug"]: row["count"] for row in stats["topology_agent_counts"]} == {"desk": 130, None: 130}


@pytest.mark.asyncio
async def test_untrusted_labels_invalid_times_and_restart_cannot_expose_identifiers():
    from src.core.models import EffectiveRoute
    store = SessionStore()
    session = CallSession(call_id="private-id", caller_channel_id="private-id", created_at=float("nan"))
    session.agent_slug = "https://private.invalid/secret"
    session.status = "PRIVATE status text"
    session.conversation_state = "PRIVATE transcript"
    session.routing_method = "PRIVATE routing"
    session.effective_route = EffectiveRoute(kind="provider", provider_instance="https://private.invalid/secret", provider_kind="PRIVATE kind", mode="full_agent")
    await store.upsert_call(session)
    row = (await store.get_session_stats())["topology_sessions"][0]
    assert row["started_at"] is None
    assert row["agent_slug"] is None
    assert row["status"] == row["conversation_state"] == "unknown"
    assert row["routing_method"] is None
    assert row["effective_route"]["kind"] == "unresolved"
    assert "PRIVATE" not in json.dumps(row) and "private.invalid" not in json.dumps(row)
    restarted = SessionStore()
    await restarted.upsert_call(session)
    assert row["reference"] != (await restarted.get_session_stats())["topology_sessions"][0]["reference"]
