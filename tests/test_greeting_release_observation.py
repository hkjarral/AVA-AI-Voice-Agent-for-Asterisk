"""An interrupted greeting requires an ordered, PBX-owned file playback lifecycle."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1] / "admin_ui" / "backend"
sys.path.insert(0, str(BACKEND_ROOT))

from src.ari_client import ARIClient
from src.core.models import PlaybackRef
from src.core.call_history import CallHistoryStore
from tests.test_stage_marks import call


def playback(event, state, *, pid="file", target="channel:call"):
    return {"type": event, "playback": {"id": pid, "state": state, "target_uri": target}}


def channel(event, cid="call"):
    return {"type": event, "channel": {"id": cid}, "cause": 16}


START = playback("PlaybackStarted", "playing")
REQUEST = channel("ChannelHangupRequest")
FAILED = playback("PlaybackFinished", "failed")
DONE = playback("PlaybackFinished", "done")
END = channel("ChannelDestroyed")


@pytest.mark.asyncio
@pytest.mark.parametrize("connections,purpose,expected", [
    ([[START, REQUEST, FAILED, END]], "greeting_audio_first_sent", True),
    ([[START, DONE, REQUEST, END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST, DONE, END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST, END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST], [FAILED, END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST, FAILED, channel("StasisStart"), END]], "greeting_audio_first_sent", False),
    ([[START, channel("ChannelHangupRequest", "other"), FAILED, END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST, playback("PlaybackFinished", "failed", pid="other"), END]], "greeting_audio_first_sent", False),
    ([[START, REQUEST, FAILED, END]], "reply_audio_first_sent", False),
    ([[playback("PlaybackStarted", "playing", target="bridge:call"), REQUEST, FAILED, END]], "greeting_audio_first_sent", False),
    ([[{**END, "_ava_greeting_record_id": "forged"}]], "greeting_audio_first_sent", False),
])
async def test_ordered_listener_to_saved_call_card(tmp_path, monkeypatch, connections, purpose, expected):
    from services.call_cards import _verdict

    engine, session = await call()
    await engine.session_store.add_playback(PlaybackRef("file", "call", "call", None, "", "", stage_event=purpose))
    history = CallHistoryStore(str(tmp_path / "history.db"))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    client = ARIClient("user", "fixture", "http://127.0.0.1/ari", "fixture")
    client.engine = engine
    received = asyncio.Event()

    async def destroyed(event):
        await engine._record_channel_hangup(event, destroyed=True)
        received.set()

    client.event_handlers["ChannelDestroyed"] = [destroyed]
    client._mark_disconnected_and_backoff = AsyncMock(return_value=False)
    for events in connections:
        async def frames():
            for event in events:
                yield json.dumps(event)
        client.running = client._should_reconnect = True
        client.websocket = frames()
        await client._listen_with_reconnect()
    await asyncio.wait_for(received.wait(), timeout=1)
    await engine._persist_call_history(session, "call")
    record = await history.get_by_call_id("call")
    obs = record.diagnostics_snapshot["stage_events"]["hangup"]
    assert obs.get("during_greeting", False) is expected
    assert ("during the greeting" in _verdict(record.to_dict())[1]) is expected
    assert obs["side"] == "remote"


def test_ava_side_supersedes_greeting_interruption():
    from src.core.stage_events import merge_hangup
    remote = dict(side="remote", source="asterisk", at_ms=2, cause="16", during_greeting=True)
    ava = dict(side="ava", source="engine", at_ms=1, cause=None)
    assert "during_greeting" not in merge_hangup(remote, ava)
    assert "during_greeting" not in merge_hangup(ava, remote, terminal_cause=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("reuse", [False, True])
async def test_late_greeting_only_updates_the_exact_saved_call(tmp_path, monkeypatch, reuse):
    import sqlite3
    engine, session = await call()
    history = CallHistoryStore(str(tmp_path / "saved.db"))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    await engine._persist_call_history(session, "call")
    record = await history.get_by_call_id("call")
    if reuse:
        # A restored/older database can associate the same native ID with another record.
        with sqlite3.connect(tmp_path / "saved.db") as conn:
            conn.execute("UPDATE call_records SET id='different' WHERE id=?", (record.id,))
    await engine.session_store.remove_call("call")
    await engine._record_channel_hangup({**END, "_ava_greeting_record_id": session.history_record_id}, destroyed=True)
    actual = (await history.get_by_call_id("call")).diagnostics_snapshot["stage_events"]["hangup"]
    assert actual.get("during_greeting", False) is (not reuse)


@pytest.mark.asyncio
async def test_store_bounds_and_expires_ordered_and_post_cleanup_evidence(monkeypatch):
    from src.core import session_store
    from src.core.models import CallSession

    store = session_store.SessionStore()
    clock = [100.]
    monkeypatch.setattr(session_store, "_release_clock", lambda: clock[0])
    monkeypatch.setattr(session_store, "MAX_RELEASE_OBSERVATIONS", 2)
    stream = object()
    for cid in ("first", "second", "third"):
        session = CallSession(cid, cid)
        await store.upsert_call(session)
        await store.add_playback(PlaybackRef(cid, cid, cid, None, "", "", stage_event="greeting_audio_first_sent"))
        await store.observe_greeting_release(playback("PlaybackStarted", "playing", pid=cid, target=f"channel:{cid}"), stream)
        await store.remember_persisted_hangup(session)
        await store.remove_call(cid)
    for cid in ("first", "second", "third"):
        await store.observe_greeting_release(channel("ChannelHangupRequest", cid), stream)
        await store.observe_greeting_release(playback("PlaybackFinished", "failed", pid=cid, target=f"channel:{cid}"), stream)
    assert not await store.observe_greeting_release(channel("ChannelDestroyed", "first"), stream)
    assert await store.observe_greeting_release(channel("ChannelDestroyed", "second"), stream)
    assert not (await store.hangup_owner("first"))[1]
    assert (await store.hangup_owner("second"))[1]
    clock[0] += session_store.GREETING_RELEASE_TTL
    assert not await store.observe_greeting_release(channel("ChannelDestroyed", "third"), stream)
    clock[0] += session_store.PERSISTED_HANGUP_TTL
    assert not (await store.hangup_owner("second"))[1]


@pytest.mark.asyncio
async def test_reused_channel_and_delayed_save_cannot_revive_previous_owner():
    from src.core.models import CallSession
    engine, old = await call()
    store = engine.session_store
    stream = object()
    await store.add_playback(PlaybackRef("file", "call", "call", None, "", "", stage_event="greeting_audio_first_sent"))
    await store.observe_greeting_release(START, stream)
    await store.observe_greeting_release(REQUEST, stream)
    await store.remember_persisted_hangup(old)
    await store.remove_call("call")
    fresh = CallSession("call", "call")
    await store.upsert_call(fresh)
    await store.remember_persisted_hangup(old)
    assert await store.hangup_owner("call") == (fresh, None)
    await store.observe_greeting_release(FAILED, stream)
    assert not await store.observe_greeting_release(END, stream)
    await engine._record_channel_hangup({**END, "_ava_greeting_record_id": old.history_record_id}, destroyed=True)
    assert fresh.stage_events.hangup_observation is None


@pytest.mark.asyncio
async def test_observer_fault_is_debugged_and_failed_sequence_is_discarded(monkeypatch):
    from unittest.mock import Mock
    from src import ari_client
    engine, _ = await call()
    store = engine.session_store
    await store.add_playback(PlaybackRef("file", "call", "call", None, "", "", stage_event="greeting_audio_first_sent"))
    observe = store.observe_greeting_release
    async def fail_one(event, stream):
        if event.get("type") == "StasisStart":
            raise ValueError("fixture error")
        return await observe(event, stream)
    monkeypatch.setattr(store, "observe_greeting_release", fail_one)
    debug = Mock()
    monkeypatch.setattr(ari_client.logger, "debug", debug)
    client = ARIClient("user", "fixture", "http://127.0.0.1/ari", "fixture")
    client.engine = engine
    client.running = True
    client._mark_disconnected_and_backoff = AsyncMock(return_value=False)
    received = asyncio.Event()
    result = []
    async def record(event):
        result.append(event.get("_ava_greeting_record_id"))
        received.set()
    client.on_event("ChannelDestroyed", record)
    async def frames():
        for event in (START, REQUEST, channel("StasisStart"), FAILED, END):
            yield json.dumps(event)
    client.websocket = frames()
    await client._listen_with_reconnect()
    await asyncio.wait_for(received.wait(), timeout=1)
    assert result == [None]
    assert any(c.kwargs.get("error_type") == "ValueError" for c in debug.call_args_list)


@pytest.mark.asyncio
async def test_new_stasis_before_registration_invalidates_an_old_history_target():
    engine, session = await call()
    store = engine.session_store
    await store.remember_persisted_hangup(session)
    await store.remove_call("call")
    await store.observe_greeting_release(channel("StasisStart"), object())
    assert await store.hangup_owner("call") == (None, None)


@pytest.mark.asyncio
async def test_retried_save_keeps_late_evidence_bound_to_the_first_row(tmp_path, monkeypatch):
    engine, session = await call()
    history = CallHistoryStore(str(tmp_path / "saved.db"))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    await engine._persist_call_history(session, "call")
    saved = await history.get_by_call_id("call")
    await engine._persist_call_history(session, "call")
    await engine.session_store.remove_call("call")
    await engine._record_channel_hangup({**END, "_ava_greeting_record_id": saved.id}, destroyed=True)
    row = await history.get_by_call_id("call")
    assert row.id == saved.id
    assert row.diagnostics_snapshot["stage_events"]["hangup"]["during_greeting"] is True


@pytest.mark.asyncio
async def test_late_playback_start_for_a_previous_use_of_the_channel():
    from src.core.models import CallSession
    engine, _ = await call()
    store, stream = engine.session_store, object()
    await store.add_playback(PlaybackRef("file", "call", "call", None, "", "", stage_event="greeting_audio_first_sent"))
    await store.remove_call("call")
    await store.upsert_call(CallSession("call", "call"))
    for event in (START, REQUEST, FAILED, END):
        assert await store.observe_greeting_release(event, stream) is None

@pytest.mark.asyncio
async def test_observer_warning_resets_on_reconnect_and_never_logs_call_content(monkeypatch):
    from unittest.mock import Mock
    from src import ari_client

    engine, _ = await call()
    client = ARIClient("user", "fixture", "http://127.0.0.1/ari", "fixture")
    client.engine = engine
    private = "fixture-private-transcript"
    async def fail(event, stream):
        raise ValueError(private)
    monkeypatch.setattr(engine.session_store, "observe_greeting_release", fail)
    log = Mock()
    monkeypatch.setattr(ari_client, "logger", log)
    async def frames():
        for _ in range(5):
            yield json.dumps({"type": "PlaybackStarted", "playback": {"id": private}})
    async def connect():
        client.running = True
        client.websocket = frames()
    async def disconnected(_):
        client.running = False
        client.websocket = None
        return client.connect.await_count == 1
    client.connect = AsyncMock(side_effect=connect)
    client._mark_disconnected_and_backoff = disconnected
    await client._listen_with_reconnect()
    assert client.connect.await_count == 2
    assert log.warning.call_count == 2
    assert log.debug.call_count == 2
    for entry in log.debug.call_args_list:
        assert entry.kwargs["event_type"] == "PlaybackStarted"
        assert entry.kwargs["error_type"] == "ValueError"
        assert entry.kwargs["location"].endswith(":fail")
        assert not entry.kwargs.get("exc_info")
    assert private not in repr(log.mock_calls)
