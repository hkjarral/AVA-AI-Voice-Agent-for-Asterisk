"""Event-driven live-status publishes: admission and end push without waiting for the heartbeat."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import src.engine as engine_module
from src.core.models import CallSession
from src.engine import Engine
from tests.test_deferred_transfer_commit_audio_gate import _build_engine


class _Publisher:
    def __init__(self, *, enabled=True, fail=False):
        self.enabled = enabled
        self.fail = fail
        self.published = []

    def publish_now(self, components, *, name=None):
        if self.fail:
            raise RuntimeError("synthetic publish failure")
        self.published.append(components)
        return None


def _bare_engine(publisher):
    engine = Engine.__new__(Engine)
    engine.live_status_publisher = publisher
    engine._build_live_status_components = AsyncMock(return_value={"ai_engine": {"state": "ready"}})
    return engine


async def _drain(engine):
    task = getattr(engine, "_live_status_event_task", None)
    if task is not None:
        await task


async def test_burst_of_triggers_within_debounce_publishes_once(monkeypatch):
    monkeypatch.setattr(engine_module, "_LIVE_STATUS_EVENT_DEBOUNCE_SECONDS", 0.05)
    publisher = _Publisher()
    engine = _bare_engine(publisher)

    for reason in ("call_admitted", "call_admitted", "call_ended"):
        engine._publish_live_status_soon(reason)
    await _drain(engine)

    assert publisher.published == [{"ai_engine": {"state": "ready"}}]
    engine._build_live_status_components.assert_awaited_once()


async def test_trigger_does_not_block_or_build_in_caller(monkeypatch):
    monkeypatch.setattr(engine_module, "_LIVE_STATUS_EVENT_DEBOUNCE_SECONDS", 0.05)
    publisher = _Publisher()
    engine = _bare_engine(publisher)

    assert engine._publish_live_status_soon("call_admitted") is None
    engine._build_live_status_components.assert_not_awaited()
    await _drain(engine)
    assert len(publisher.published) == 1


async def test_trigger_during_publish_reruns_once_after(monkeypatch):
    monkeypatch.setattr(engine_module, "_LIVE_STATUS_EVENT_DEBOUNCE_SECONDS", 0.01)
    publisher = _Publisher()
    engine = _bare_engine(publisher)

    async def build():
        # A call ends while the first event publish is in flight.
        if not publisher.published:
            engine._publish_live_status_soon("call_ended")
        return {"n": len(publisher.published)}

    engine._build_live_status_components = build
    engine._publish_live_status_soon("call_admitted")
    await _drain(engine)

    assert publisher.published == [{"n": 0}, {"n": 1}]


async def test_publish_failure_is_logged_not_raised(monkeypatch):
    monkeypatch.setattr(engine_module, "_LIVE_STATUS_EVENT_DEBOUNCE_SECONDS", 0.01)
    log = Mock()
    monkeypatch.setattr(engine_module, "logger", log)
    engine = _bare_engine(_Publisher(fail=True))

    engine._publish_live_status_soon("call_admitted")
    await _drain(engine)  # Must not raise.

    assert engine._live_status_event_task.exception() is None
    log.debug.assert_called()
    assert "call_admitted" in str(log.debug.call_args)


async def test_no_publish_when_publisher_disabled(monkeypatch):
    monkeypatch.setattr(engine_module, "_LIVE_STATUS_EVENT_DEBOUNCE_SECONDS", 0.01)
    publisher = _Publisher(enabled=False)
    engine = _bare_engine(publisher)

    engine._publish_live_status_soon("call_admitted")
    await _drain(engine)

    assert getattr(engine, "_live_status_event_task", None) is None
    assert publisher.published == []
    engine._build_live_status_components.assert_not_awaited()


async def test_session_admission_triggers_publish():
    engine = Engine.__new__(Engine)
    engine.session_store = SimpleNamespace(upsert_call=AsyncMock(return_value=True))
    engine.conversation_coordinator = None
    engine._publish_live_status_soon = Mock()
    session = CallSession(call_id="fictional-call-1", caller_channel_id="fictional-chan-1")

    await engine._save_session(session)
    engine._publish_live_status_soon.assert_not_called()

    await engine._save_session(session, new=True)
    engine._publish_live_status_soon.assert_called_once_with("call_admitted")


async def test_session_end_triggers_publish(monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    engine = _build_engine()
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    engine.ari_client.destroy_bridge = AsyncMock(return_value=True)
    engine._persist_call_history = AsyncMock()
    engine._publish_live_status_soon = Mock()
    session = CallSession(call_id="fictional-call-2", caller_channel_id="fictional-chan-2")
    await engine.session_store.upsert_call(session)

    await engine._cleanup_call(session.call_id)

    assert await engine.session_store.get_by_call_id(session.call_id) is None
    engine._publish_live_status_soon.assert_any_call("call_ended")


async def test_pre_stasis_caller_channel_triggers_publish():
    engine = Engine.__new__(Engine)
    engine._pre_stasis_channels = set()
    engine._called_number_cache = {}
    engine._publish_live_status_soon = Mock()
    event = {
        "channel": {"id": "fictional-chan-3", "name": "PJSIP/fictional-trunk-0001"},
        "variable": "SOME_VAR",
        "value": "x",
    }

    await engine._handle_channel_varset(event)
    await engine._handle_channel_varset(event)  # Already tracked: no second trigger.

    assert "fictional-chan-3" in engine._pre_stasis_channels
    engine._publish_live_status_soon.assert_called_once_with("caller_channel_observed")
