"""An interrupted greeting requires an ordered, PBX-owned file playback lifecycle."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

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
    ([[{**END, "_ava_greeting_interrupted": True}]], "greeting_audio_first_sent", False),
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
    await engine._record_channel_hangup({**END, "_ava_greeting_interrupted": True}, destroyed=True)
    actual = (await history.get_by_call_id("call")).diagnostics_snapshot["stage_events"]["hangup"]
    assert actual.get("during_greeting", False) is (not reuse)
