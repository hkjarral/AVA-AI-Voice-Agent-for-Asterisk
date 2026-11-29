"""Engine live transcript endpoint and the topology activity additions."""
import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import src.engine as engine_module
from src.core import call_history
from src.core.models import CallSession, EffectiveRoute
from src.core.session_store import TRANSCRIPT_TERMINAL_TTL, SessionStore
from src.engine import Engine


def _engine(store, *, authorized=True, pre_stasis=()):
    engine = object.__new__(Engine)
    engine.session_store = store
    engine._is_request_authorized = Mock(return_value=authorized)
    engine._pre_stasis_channels = set(pre_stasis)
    return engine


def _request(**query):
    return SimpleNamespace(query={key: str(value) for key, value in query.items()})


async def _call(store, created_at=1700000000.0, **fields):
    session = CallSession(call_id=f"private-{created_at}", caller_channel_id=f"private-{created_at}", created_at=created_at)
    session.agent_slug = "front_desk"
    for key, value in fields.items():
        setattr(session, key, value)
    await store.upsert_call(session)
    reference = (await store.get_session_stats())["topology_sessions"][-1]["reference"]
    return session, reference


async def _get(engine, **query):
    response = await engine._sessions_transcript_handler(_request(**query))
    return response.status, json.loads(response.body if hasattr(response, "body") else response.text)


@pytest.fixture(autouse=True)
def _history_env(monkeypatch):
    monkeypatch.setattr(call_history, "_call_history_store", None)
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")


@pytest.mark.asyncio
async def test_gate_and_validation():
    store = SessionStore()
    assert (await _engine(store, authorized=False)._sessions_transcript_handler(_request(reference="0" * 16))).status == 403
    engine = _engine(store)
    for query in ({"reference": "XYZ"}, {"reference": "0" * 15}, {"reference": "0" * 16, "after": "-1"},
                  {"reference": "0" * 16, "after": "two"}):
        assert (await engine._sessions_transcript_handler(_request(**query))).status == 400
    status, body = await _get(engine, reference="0" * 16)
    assert (status, body) == (404, {"state": "expired"})


@pytest.mark.asyncio
async def test_waiting_backfill_delta_and_exact_shape():
    store = SessionStore()
    session, reference = await _call(store, effective_route=EffectiveRoute(
        kind="provider", provider_instance="desk", provider_kind="openai_realtime", mode="full_agent"))
    session.transcript.capability = "finals"
    session.caller_number = "555-0100"
    engine = _engine(store)
    status, body = await _get(engine, reference=reference)
    assert status == 200 and body["state"] == "waiting" and body["messages"] == [] and body["cursor"] == 0
    engine_module.append_history(session, "assistant", "Thanks for calling, how can I help?")
    engine_module.append_history(session, "user", "I'd like to change my booking.")
    engine_module.append_history(session, "tool", "booking lookup")
    status, body = await _get(engine, reference=reference)
    assert set(body) == {"reference", "state", "agent_slug", "effective_route", "started_at", "observed_at",
                         "capability", "history_stored", "history_record_id", "cursor", "reset", "truncated", "messages"}
    assert (body["reference"], body["state"], body["agent_slug"], body["capability"]) == (
        reference, "live", "front_desk", "finals")
    assert body["effective_route"]["provider_kind"] == "openai_realtime"
    assert body["started_at"] == "2023-11-14T22:13:20Z"
    assert (body["history_stored"], body["history_record_id"], body["cursor"], body["reset"], body["truncated"]) == (
        True, None, 2, False, False)
    assert [(m["role"], m["text"]) for m in body["messages"]] == [
        ("ava", "Thanks for calling, how can I help?"), ("caller", "I'd like to change my booking.")]
    assert set(body["messages"][0]) == {"id", "seq", "rev", "role", "text", "at", "final", "corrected", "interrupted"}
    assert body["messages"][0]["at"].endswith("Z")
    serialized = json.dumps(body)
    assert all(secret not in serialized for secret in ("private-", "555-0100", "booking lookup"))
    status, body = await _get(engine, reference=reference, after=2)
    assert body["messages"] == [] and body["cursor"] == 2 and body["reset"] is False
    engine_module.append_history(session, "assistant", "Of course, which day works?")
    status, body = await _get(engine, reference=reference, after=2)
    assert [m["seq"] for m in body["messages"]] == [3] and body["cursor"] == 3


@pytest.mark.asyncio
async def test_backfill_is_last_200_and_stale_cursor_resets():
    store = SessionStore()
    session, reference = await _call(store)
    session.transcript.max_messages = 300
    for number in range(310):
        session.transcript.append("caller", f"line {number}")
    engine = _engine(store)
    _, body = await _get(engine, reference=reference)
    assert len(body["messages"]) == 200 and body["reset"] is True and body["truncated"] is True
    assert body["cursor"] == 310
    _, body = await _get(engine, reference=reference, after=5)
    assert body["reset"] is True and body["messages"][0]["seq"] == 111


@pytest.mark.asyncio
async def test_body_cap_stops_early_and_cursor_continues():
    store = SessionStore()
    session, reference = await _call(store)
    for number in range(100):
        session.transcript.append("ava", f"{number:03d} " + "x" * 2000)
    engine = _engine(store)
    seen = []
    after = 0
    for _ in range(10):
        response = await engine._sessions_transcript_handler(_request(reference=reference, after=after))
        assert len(response.text.encode()) <= engine_module.TRANSCRIPT_BODY_LIMIT
        body = json.loads(response.text)
        seen.extend(m["seq"] for m in body["messages"])
        if body["cursor"] == after:
            break
        after = body["cursor"]
    assert seen == list(range(1, 101))
    huge, reference_two = await _call(store, created_at=1700000001.0)
    huge.transcript.append("ava", "é" * 70000)
    response = await engine._sessions_transcript_handler(_request(reference=reference_two))
    assert len(response.text.encode()) <= engine_module.TRANSCRIPT_BODY_LIMIT
    assert json.loads(response.text)["cursor"] == 1


@pytest.mark.asyncio
async def test_ended_ttl_late_flush_then_expired_and_restart(monkeypatch):
    store = SessionStore()
    session, reference = await _call(store)
    engine = _engine(store)
    engine_module.append_history(session, "user", "That's all, thank you.")
    session.transcript.mark_ended()
    _, body = await _get(engine, reference=reference)
    assert body["state"] == "ended" and body["history_record_id"] is None
    session.transcript.history_record_id = "record-fixture"
    await store.remove_call(session.call_id)
    # A provider still holding the session object flushes its last line.
    engine_module.append_history(session, "assistant", "You're welcome, goodbye.")
    status, body = await _get(engine, reference=reference, after=1)
    assert status == 200 and body["state"] == "ended" and body["history_record_id"] == "record-fixture"
    assert [m["text"] for m in body["messages"]] == ["You're welcome, goodbye."]
    later = session.transcript.ended_at + TRANSCRIPT_TERMINAL_TTL + 1
    assert await store.transcript_view(reference, 0, now=later) is None
    assert store._held_transcripts == {}
    status, body = await _get(engine, reference=reference)
    assert (status, body) == (404, {"state": "expired"})
    # Restart: a new store has a new key and no sessions.
    _, live_reference = await _call(store, created_at=1700000002.0)
    assert (await _get(_engine(SessionStore()), reference=live_reference))[0] == 404


@pytest.mark.asyncio
async def test_active_session_past_ttl_after_hangup_is_expired():
    store = SessionStore()
    session, reference = await _call(store)
    session.transcript.mark_ended(at=1000.0)
    assert await store.transcript_view(reference, 0, now=1000.0 + TRANSCRIPT_TERMINAL_TTL - 1) is not None
    assert await store.transcript_view(reference, 0, now=1000.0 + TRANSCRIPT_TERMINAL_TTL + 1) is None


@pytest.mark.asyncio
async def test_phone_gate_calls_have_no_transcript():
    store = SessionStore()
    phone = CallSession(call_id="private-phone", caller_channel_id="private-phone", routing_method="system_phone")
    await store.upsert_call(phone)
    reference = store._reference(phone.call_id, phone.created_at)
    assert await store.transcript_view(reference) is None
    await store.remove_call(phone.call_id)
    assert store._held_transcripts == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,expected", [("true", True), ("false", False)])
async def test_history_stored_follows_call_history_setting(monkeypatch, enabled, expected):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", enabled)
    store = SessionStore()
    _, reference = await _call(store)
    assert (await _get(_engine(store), reference=reference))[1]["history_stored"] is expected
    monkeypatch.setattr(call_history, "_call_history_store", SimpleNamespace(_enabled=False))
    assert (await _get(_engine(store), reference=reference))[1]["history_stored"] is False


@pytest.mark.asyncio
async def test_store_lock_is_released_before_serialization(monkeypatch):
    store = SessionStore()
    session, reference = await _call(store)
    session.transcript.append("caller", "Hello there")
    original = engine_module._transcript_body
    seen = []

    def body(*args):
        seen.append(store._lock.locked())
        return original(*args)

    monkeypatch.setattr(engine_module, "_transcript_body", body)
    assert (await _get(_engine(store), reference=reference))[0] == 200
    assert seen == [False]
    assert not inspect.iscoroutinefunction(type(session.transcript).slice)


@pytest.mark.asyncio
@pytest.mark.parametrize("route,roles,local", [
    (EffectiveRoute(kind="provider", provider_instance="desk", provider_kind="google_live", mode="full_agent"),
     {"stt": "provider", "llm": "provider", "tts": "provider"}, []),
    (EffectiveRoute(kind="provider", provider_instance="onsite", provider_kind="local", mode="full_agent"),
     {"stt": "local", "llm": "local", "tts": "local"}, ["stt", "llm", "tts"]),
    (EffectiveRoute(kind="pipeline", pipeline_name="mixed", components=(("stt", "a"), ("llm", "b"), ("tts", "c")),
                    mode="hybrid", local_components=("stt", "tts")),
     {"stt": "local", "llm": "cloud", "tts": "local"}, ["stt", "tts"]),
    (EffectiveRoute(kind="pipeline", pipeline_name="onsite", components=(("stt", "a"), ("llm", "b"), ("tts", "c")),
                    mode="fully_local", local_components=("stt", "llm", "tts")),
     {"stt": "local", "llm": "local", "tts": "local"}, ["stt", "llm", "tts"]),
    (EffectiveRoute(), {"stt": "none", "llm": "none", "tts": "none"}, []),
])
async def test_route_roles_and_derived_local_components(route, roles, local):
    store = SessionStore()
    await _call(store, effective_route=route)
    row = (await store.get_session_stats())["topology_sessions"][0]
    assert row["route_roles"] == roles
    assert row["effective_route"]["local_components"] == local


@pytest.mark.asyncio
async def test_last_activity_reports_state_and_speaking():
    store = SessionStore()
    session, _ = await _call(store, conversation_state="listening", conversation_state_at=1700000100.0)
    row = (await store.get_session_stats())["topology_sessions"][0]
    assert row["last_activity"] == {"state": "listening", "at": "2023-11-14T22:15:00Z"}
    session.tts_playing, session.tts_started_ts = True, 1700000160.0
    row = (await store.get_session_stats())["topology_sessions"][0]
    assert row["last_activity"] == {"state": "speaking", "at": "2023-11-14T22:16:00Z"}
    session.tts_playing, session.conversation_state = False, "PRIVATE text"
    assert (await store.get_session_stats())["topology_sessions"][0]["last_activity"] is None


@pytest.mark.asyncio
async def test_stats_count_pbx_channels_before_stasis_only():
    store = SessionStore()
    await _call(store)
    phone = CallSession(call_id="private-phone", caller_channel_id="private-phone", routing_method="system_phone")
    await store.upsert_call(phone)
    engine = _engine(store, pre_stasis=("pre-1", "pre-2"))
    response = await engine._sessions_stats_handler(SimpleNamespace())
    stats = json.loads(response.body)
    assert (stats["pbx_observed_channels"], stats["engine_admitted_sessions"], stats["active_agent_calls"]) == (2, 1, 1)
    assert stats["observed_at"].endswith("Z")
    engine._pre_stasis_channels.clear()
    assert json.loads((await engine._sessions_stats_handler(SimpleNamespace())).body)["pbx_observed_channels"] == 0


def test_every_provider_adapter_declares_a_capability():
    from src.providers.base import AIProviderInterface
    from src.providers.deepgram import DeepgramProvider
    from src.providers.elevenlabs_agent import ElevenLabsAgentProvider
    from src.providers.google_live import GoogleLiveProvider
    from src.providers.grok import GrokProvider
    from src.providers.local import LocalProvider
    from src.providers.openai_realtime import OpenAIRealtimeProvider
    expected = {OpenAIRealtimeProvider: "finals", GrokProvider: "finals", DeepgramProvider: "finals",
                LocalProvider: "finals", GoogleLiveProvider: "finals_lagged",
                ElevenLabsAgentProvider: "finals_no_corrections"}
    assert AIProviderInterface.transcript_capability == "none"
    subclasses = set()
    pending = list(AIProviderInterface.__subclasses__())
    while pending:
        cls = pending.pop()
        subclasses.add(cls)
        pending.extend(cls.__subclasses__())
    for cls in subclasses:
        if cls.__module__.startswith("src.providers."):
            assert "transcript_capability" in vars(cls), cls
    for cls, capability in expected.items():
        assert cls.transcript_capability == capability


@pytest.mark.asyncio
async def test_pipeline_route_reports_finals():
    from src.pipelines.local import LocalLLMAdapter, LocalSTTAdapter, LocalTTSAdapter
    from src.pipelines.orchestrator import PipelineResolution
    engine = Engine.__new__(Engine)
    engine.providers = {}
    engine._save_session = AsyncMock()
    engine._apply_pipeline_output_resampler_policy = Mock()
    resolution = PipelineResolution(
        call_id="call", pipeline_name="onsite",
        stt_key="recognition", stt_adapter=object.__new__(LocalSTTAdapter), stt_options={},
        llm_key="reasoning", llm_adapter=object.__new__(LocalLLMAdapter), llm_options={},
        tts_key="speech", tts_adapter=object.__new__(LocalTTSAdapter), tts_options={}, prepared=True,
    )
    engine.pipeline_orchestrator = SimpleNamespace(enabled=True, get_pipeline=lambda *_: resolution)
    session = CallSession(call_id="call", caller_channel_id="call")
    await engine._assign_pipeline_to_session(session, "onsite", strict=True)
    assert session.transcript.capability == "finals"


@pytest.mark.asyncio
async def test_elevenlabs_correction_marks_last_reply_interrupted():
    store = SessionStore()
    session, reference = await _call(store, provider_name="elevenlabs_agent")
    engine = object.__new__(Engine)
    engine.session_store = store
    engine_module.append_history(session, "assistant", "Our hours this week are")
    engine_module.append_history(session, "user", "Wait, sorry")
    await engine.on_provider_event({"type": "agent_correction", "call_id": session.call_id,
                                    "original": "Our hours this week are", "corrected": "Our hours"})
    entry = (await store.transcript_view(reference, 2))["messages"][0]
    assert (entry["id"], entry["rev"], entry["interrupted"], entry["corrected"], entry["text"]) == (
        1, 1, True, False, "Our hours this week are")
    assert [m["content"] for m in session.conversation_history] == ["Our hours this week are", "Wait, sorry"]
