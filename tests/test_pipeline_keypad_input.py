"""Opt-in tools.keypad_input: finishing keypad entry starts the caller's next pipeline turn, without the digits."""

from __future__ import annotations

import asyncio

import pytest

from src.config import AppConfig
from src.core.models import CallSession
from src.engine import KEYPAD_DONE_NOTE, Engine

CALL_ID = "keypad-call"


async def _engine(monkeypatch, keypad):
    engine = Engine(AppConfig(
        default_provider="local",
        providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "username": "u", "password": "p"},
        llm={"initial_greeting": "", "prompt": "You are helpful"},
        pipelines={"p": {}},
        active_pipeline="p",
        audio_transport="audiosocket",
    ))
    monkeypatch.setattr(engine, "_tool_config_for_session", lambda session: {"tools": {"keypad_input": keypad}})
    monkeypatch.setattr(Engine, "_KEYPAD_PAUSE_RANGE_SEC", (0.01, 30.0))  # short pauses keep the tests fast
    await engine.session_store.upsert_call(CallSession(call_id=CALL_ID, caller_channel_id=CALL_ID))
    queue = asyncio.Queue(maxsize=8)
    engine._pipeline_transcript_queues[CALL_ID] = queue
    return engine, queue


async def _press(engine, digits, channel_id=CALL_ID):
    for digit in digits:
        await engine._handle_dtmf_received({"channel": {"id": channel_id}, "digit": digit})


def _texts(queue):
    items = []
    while not queue.empty():
        items.append(queue.get_nowait()[0])
    return items


@pytest.mark.asyncio
async def test_hash_ends_entry_once_without_digits(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 5})
    await _press(engine, "4821")
    await asyncio.sleep(0.05)
    assert queue.empty()  # digits alone, before the pause, don't start a turn
    await _press(engine, "#")
    await asyncio.sleep(0.05)
    texts = _texts(queue)
    assert texts == [KEYPAD_DONE_NOTE]
    assert not any(ch.isdigit() for ch in texts[0])
    await asyncio.sleep(0.05)
    assert queue.empty()


@pytest.mark.asyncio
async def test_pause_after_last_digit_ends_entry(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 2})
    loop = asyncio.get_running_loop()
    scheduled = []  # (delay, handle, callback): the test fires callbacks itself, so no wall-clock race

    def call_later(delay, callback, *args):
        handle = asyncio.TimerHandle(loop.time() + 3600, callback, args, loop)
        scheduled.append((delay, handle, callback))
        return handle

    monkeypatch.setattr(loop, "call_later", call_later)
    await _press(engine, "73")
    await _press(engine, "9")  # restarts the pause
    assert [d for d, _h, _c in scheduled] == [2.0, 2.0, 2.0]
    assert all(h.cancelled() for _d, h, _c in scheduled[:2]) and not scheduled[2][1].cancelled()
    assert queue.empty()
    scheduled[2][2]()  # the last pause runs out
    for _ in range(5):  # completion runs as a task; sleep(0) because call_later is patched
        await asyncio.sleep(0)
    assert _texts(queue) == [KEYPAD_DONE_NOTE]


@pytest.mark.asyncio
async def test_each_key_is_caller_activity_for_the_no_input_watchdog(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 5})
    seen = []

    async def note_activity(call_id, source):
        seen.append((call_id, source))

    monkeypatch.setattr(engine, "_no_input_note_activity", note_activity)
    await _press(engine, "48")
    assert seen == [(CALL_ID, "pipeline:keypad")] * 2
    await _press(engine, "1", channel_id="other-channel")  # not a pipeline call: no activity
    assert len(seen) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("keypad", [None, {"enabled": False}])
async def test_off_by_default(monkeypatch, keypad):
    engine, queue = await _engine(monkeypatch, keypad)
    await _press(engine, "12#")
    await asyncio.sleep(0.05)
    assert queue.empty()


@pytest.mark.asyncio
async def test_unknown_call_is_ignored(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 0.01})
    await _press(engine, "5#", channel_id="other-channel")
    await asyncio.sleep(0.05)
    assert queue.empty()
    assert not engine._keypad_timers


@pytest.mark.asyncio
async def test_ended_call_gets_no_note(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 0.05})
    await _press(engine, "8")
    engine._pipeline_transcript_queues.pop(CALL_ID)
    await asyncio.sleep(0.1)
    assert queue.empty()


@pytest.mark.asyncio
async def test_hangup_cleanup_cancels_a_pending_entry(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": 0.05})
    await _press(engine, "8")
    assert CALL_ID in engine._keypad_timers
    await engine._cleanup_call(CALL_ID)
    assert CALL_ID not in engine._keypad_timers
    await asyncio.sleep(0.1)
    assert queue.empty()


@pytest.mark.parametrize(
    "value, expected",
    [(None, 3.0), (2, 2.0), (0, 0.5), (-1, 0.5), (999, 30.0), ("3", 3.0), ("soon", 3.0), (True, 3.0),
     (float("nan"), 3.0)],
)
def test_pause_sec_is_validated_and_clamped(value, expected):
    assert Engine._keypad_pause_sec(value, warn=False) == expected


@pytest.mark.asyncio
async def test_invalid_pause_sec_never_fires_at_once(monkeypatch):
    engine, queue = await _engine(monkeypatch, {"enabled": True, "pause_sec": -5})
    monkeypatch.setattr(Engine, "_KEYPAD_PAUSE_RANGE_SEC", (0.5, 30.0))
    await _press(engine, "4")
    await asyncio.sleep(0.05)
    assert queue.empty()  # clamped to 0.5 s, not fired immediately


@pytest.mark.asyncio
async def test_retired_keypad_callback_does_not_pop_replacement_timer_or_inject(monkeypatch):
    engine,old_queue=await _engine(monkeypatch,{'enabled':True,'pause_sec':5})
    original=await engine.session_store.get_by_call_id(CALL_ID)
    engine._note_caller_keypad(original,'1',5)
    old_callback=engine._keypad_timers[CALL_ID]._callback
    replacement=CallSession(call_id=CALL_ID,caller_channel_id=CALL_ID)
    await engine.session_store.upsert_call(replacement)
    new_queue=asyncio.Queue(maxsize=8);engine._pipeline_transcript_queues[CALL_ID]=new_queue
    engine._note_caller_keypad(replacement,'2',5)
    replacement_timer=engine._keypad_timers[CALL_ID]
    old_callback()
    await asyncio.sleep(.01)
    assert engine._keypad_timers.get(CALL_ID) is replacement_timer
    assert old_queue.empty() and new_queue.empty()
    replacement_timer.cancel()


@pytest.mark.asyncio
async def test_keypad_callback_requires_original_session_even_if_queue_was_reused(monkeypatch):
    engine,queue=await _engine(monkeypatch,{'enabled':True,'pause_sec':5})
    original=await engine.session_store.get_by_call_id(CALL_ID)
    engine._note_caller_keypad(original,'1',5)
    timer=engine._keypad_timers[CALL_ID]
    await engine.session_store.upsert_call(CallSession(call_id=CALL_ID,caller_channel_id=CALL_ID))
    timer._callback()
    await asyncio.sleep(.01)
    assert queue.empty()
    timer.cancel()


@pytest.mark.asyncio
async def test_stale_cleanup_keeps_replacement_keypad_and_message_state(monkeypatch):
    engine,queue=await _engine(monkeypatch,{'enabled':True,'pause_sec':5})
    retired=await engine.session_store.get_by_call_id(CALL_ID)
    replacement=CallSession(call_id=CALL_ID,caller_channel_id=CALL_ID)
    await engine.session_store.upsert_call(replacement)
    engine._note_caller_keypad(replacement,'2',5)
    timer=engine._keypad_timers[CALL_ID]
    engine._message_recovery_calls.add(CALL_ID)
    await engine._cleanup_call(CALL_ID,expected_session=retired)
    assert engine._keypad_timers[CALL_ID] is timer
    assert CALL_ID in engine._message_recovery_calls and engine._pipeline_transcript_queues[CALL_ID] is queue
    timer.cancel()
