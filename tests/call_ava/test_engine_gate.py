"""The PBX gate sees digits only before the isolated, granted model path."""

import asyncio
import logging
from unittest.mock import AsyncMock
import pytest

from src.core.call_ava import PhoneGate, ENTER, REFUSE
from src.core.session_store import SessionStore

CHANNEL = "synthetic-leg"
TOKEN = "k" * 43
PIN = "531684"
EXT = "fixture-extension"


class Actions:
    def __init__(self):
        self.answer = AsyncMock()
        self.play = AsyncMock(return_value=True)
        self.hangup = AsyncMock()
        self.verify = AsyncMock(
            return_value={"granted": True, "grant": TOKEN, "reason": "granted", "engine": None}
        )
        self.connected = asyncio.Event()
        self.released = asyncio.Event()
        self.record = AsyncMock()
        self.revoke = AsyncMock()

    async def model(self, call_id, grant, route):
        assert (call_id, grant, route) == (CHANNEL, TOKEN, None)
        self.connected.set()
        await self.released.wait()


async def spin(predicate):
    for _ in range(150):
        if predicate():
            return
        await asyncio.sleep(0.002)
    assert predicate()


async def enter(gate, actions):
    task = asyncio.create_task(gate.enter(CHANNEL, EXT))
    await spin(lambda: actions.play.await_count >= 1)
    return task


async def send(gate, value):
    for digit in value:
        assert await gate.digit(CHANNEL, digit)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["#", "gap"])
async def test_grant_requires_completed_digits_and_terminates_on_hangup(ending, caplog):
    caplog.set_level(logging.DEBUG)
    a = Actions()
    gate = PhoneGate(SessionStore(), a, gap=0.02)
    task = await enter(gate, a)
    assert not a.connected.is_set() and not await gate.digit("ordinary", "2")
    await send(gate, PIN + ("#" if ending == "#" else ""))
    await spin(a.connected.is_set)
    a.verify.assert_awaited_once_with(CHANNEL, EXT, PIN)
    assert await gate.end(CHANNEL)
    await task
    a.revoke.assert_awaited_once_with(CHANNEL, TOKEN)
    assert not await gate.digit(CHANNEL, "3")
    a.hangup.assert_not_awaited()
    assert PIN not in caplog.text and TOKEN not in caplog.text


@pytest.mark.asyncio
async def test_duplicate_entry_and_busy_leg_cannot_steal_the_slot():
    a = Actions()
    gate = PhoneGate(SessionStore(), a)
    task = await enter(gate, a)
    await gate.enter(CHANNEL, EXT)
    await gate.enter("other", "fixture")
    assert a.answer.await_count == 2
    a.hangup.assert_awaited_once_with("other")
    assert not await gate.end("other")
    assert await gate.end(CHANNEL)
    await task
    a.verify.assert_not_awaited()


@pytest.mark.asyncio
async def test_three_refusals_including_overlong_pin_do_not_connect():
    a = Actions()
    a.verify.return_value = {"granted": False, "grant": None, "reason": "invalid_pin", "engine": None}
    gate = PhoneGate(SessionStore(), a)
    task = await enter(gate, a)
    for attempt, value in enumerate((PIN + "5", PIN, PIN), 1):
        await send(gate, value + "#")
        await spin(lambda: a.verify.await_count == attempt - 1)
        if attempt < 3:
            await spin(lambda: sum(c.args[-1] == ENTER for c in a.play.await_args_list) > attempt)
    await task
    assert [c.args[-1] for c in a.verify.await_args_list] == [PIN, PIN]
    assert a.play.await_args_list[-1].args[-1] == REFUSE
    a.hangup.assert_awaited_once_with(CHANNEL)
    assert not a.connected.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("issue", ["transport", "malformed_grant", "missing_prompt", "timeout"])
async def test_gate_fails_closed_on_unavailable_prerequisites(issue):
    a = Actions()
    if issue == "transport":
        a.verify.side_effect = OSError(PIN)
    if issue == "malformed_grant":
        a.verify.return_value = {"granted": True, "grant": None}
    if issue == "missing_prompt":
        a.play.return_value = False
    gate = PhoneGate(SessionStore(), a, limit=0.02 if issue == "timeout" else 1)
    task = await enter(gate, a)
    if issue not in {"timeout", "missing_prompt"}:
        await send(gate, PIN + "#")
    await task
    a.hangup.assert_awaited_once_with(CHANNEL)
    assert not a.connected.is_set()
    assert not await gate.end(CHANNEL)


@pytest.mark.asyncio
async def test_only_single_reserved_stasis_argument_selects_phone_even_when_agent_slug_matches():
    from types import SimpleNamespace
    from src.engine import Engine
    from src.core.call_ava import RESERVED

    gate = SimpleNamespace(enter=AsyncMock())
    e = Engine.__new__(Engine)
    e.phone_gate = gate
    e.ari_client = SimpleNamespace(hangup_channel=AsyncMock())
    e._pre_stasis_channels = set()
    e._seen_caller_stasis_channels = set()
    e._handle_caller_stasis_start_hybrid = AsyncMock()
    ch = {
        "id": "leg",
        "name": "PJSIP/fixture",
        "caller": {"number": "fixture"},
        "channelvars": {"AI_AGENT": RESERVED},
    }
    await e._handle_stasis_start({"channel": ch, "args": [RESERVED]})
    gate.enter.assert_awaited_once_with("leg", "fixture")
    e._handle_caller_stasis_start_hybrid.assert_not_called()
    e._handle_agent_action_stasis = AsyncMock()
    await e._handle_stasis_start({"channel": ch, "args": [RESERVED, "extra"]})
    e.ari_client.hangup_channel.assert_awaited_once_with("leg")
    for event in [
        {"channel": {"id":"helper", "name":"Snoop/fixture"}, "args":[RESERVED, "extra"]},
        {"channel": ch, "args":[RESERVED, "extra"], "replace_channel":{"id":"foreign"}},
    ]:
        await e._handle_stasis_start(event)
    e.ari_client.hangup_channel.assert_awaited_once_with("leg")
    gate.enter.assert_awaited_once()
    await e._handle_stasis_start({"channel": ch, "args": []})
    e._handle_caller_stasis_start_hybrid.assert_awaited_once()
    gate.enter.assert_awaited_once()


@pytest.mark.asyncio
async def test_raw_ari_frames_and_dtmf_do_not_reach_normal_adapters_before_grant(caplog):
    from types import SimpleNamespace
    from src.ari_client import ARIClient
    from src.engine import Engine

    caplog.set_level(logging.DEBUG)
    a = Actions()
    store = SessionStore()
    engine = Engine.__new__(Engine)
    engine.session_store = store
    gate = engine.phone_gate = PhoneGate(store, a)
    engine._attended_transfer_agent_channel_to_call_id = {CHANNEL: "ordinary"}
    engine._attended_transfer_dtmf_digits = {}
    engine.conn_to_channel = {"stream": CHANNEL}
    conn = ARIClient.__new__(ARIClient)
    conn.engine = engine
    conn.audio_frame_handler = AsyncMock()
    task = await enter(gate, a)
    try:
        await conn._on_audio_frame({"id": CHANNEL}, {"frame": {"data": "cHJpdmF0ZQ=="}})
        for digit in PIN:
            await engine._handle_dtmf_received({"channel": {"id": CHANNEL}, "digit": digit})
        await engine._websocket_handle_dtmf(CHANNEL, "6")
        await engine._audiosocket_handle_dtmf("stream", "6")
        assert "Channel DTMF received" not in caplog.text
        for rec in caplog.records:
            for digit in PIN:
                assert digit not in rec.getMessage()
        assert "WebSocket DTMF received" not in caplog.text
        assert "AudioSocket DTMF received" not in caplog.text
        conn.audio_frame_handler.assert_not_awaited()
        assert engine._attended_transfer_dtmf_digits == {}
        assert PIN not in caplog.text
        assert not a.connected.is_set()
    finally:
        await gate.end(CHANNEL)
        await task


@pytest.mark.asyncio
async def test_minimal_system_history_excludes_managed_agent_statistics(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from src.core.call_ava import EnginePhone
    from src.core.call_history import CallHistoryStore
    from src.core import call_history

    db = CallHistoryStore(db_path=str(tmp_path / "system.db"))
    monkeypatch.setattr(call_history, "get_call_history_store_async", AsyncMock(return_value=db))
    await EnginePhone(None).record("fixture-system", datetime.now(timezone.utc), True)
    record = await db.get_by_call_id("fixture-system")
    assert record.routing_method == "system_phone" and record.provider_name == "call_ava"
    assert not record.context_name and not record.caller_number and not record.conversation_history
    assert (await db.get_stats())["contexts"] == {}


def test_real_ordinary_agent_with_reserved_spelling_has_its_own_persona(tmp_path):
    import sqlite3
    from src.core.agent_store import EngineAgentStore
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from src.core.transport_orchestrator import TransportOrchestrator
    from src.core.call_ava import RESERVED
    from src.core.call_ava_agent import PROMPT

    path = tmp_path / "agents.db"
    ensure_legacy_contexts_imported(
        {RESERVED: {"prompt": "ordinary fixture persona", "greeting": "ordinary greeting"}},
        db_path=str(path),
    )
    with sqlite3.connect(path) as db:
        slug, display = db.execute("select slug,display_name from agents").fetchone()
    router = TransportOrchestrator.__new__(TransportOrchestrator)
    router.agent_store = EngineAgentStore(db_path=str(path))
    for method, selector in (("ai_agent", slug), ("ai_context", display), ("default", slug)):
        assert router.get_context_config(selector, method).prompt == "ordinary fixture persona"
    assert router.get_context_config(RESERVED, "system_phone").prompt == PROMPT


def test_installer_copies_both_local_gate_prompts(tmp_path):
    import shutil, subprocess, os
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    assets = Path("assets/outbound_prompts/en-US")
    shutil.copytree(root / assets, tmp_path / assets)
    subprocess.run(
        ["bash", str(root / "scripts/install_outbound_prompt_assets.sh")],
        env={**os.environ, "PROJECT_ROOT": str(tmp_path)},
        capture_output=True,
        check=True,
    )
    for stem in ("aava-phone-enter", "aava-phone-refused"):
        name = stem + ".ulaw"
        assert (tmp_path / "asterisk_media/ai-generated" / name).read_bytes() == (
            root / assets / name
        ).read_bytes()


@pytest.mark.asyncio
async def test_live_agent_count_excludes_phone_but_operational_count_keeps_it():
    from src.core.models import CallSession

    store = SessionStore()
    for channel, method in (("desk", "ai_agent"), ("legacy", None), ("system", "system_phone")):
        await store.upsert_call(
            CallSession(call_id=channel, caller_channel_id=channel, routing_method=method)
        )
    stats = await store.get_session_stats()
    assert (stats["active_calls"], stats["active_agent_calls"]) == (3, 2)


@pytest.mark.asyncio
async def test_hangup_while_verification_is_in_flight_retires_its_late_grant():
    a = Actions()
    verifying = asyncio.Event()
    acknowledge = asyncio.Event()

    async def delayed(*_):
        verifying.set()
        await acknowledge.wait()
        return {"granted": True, "grant": TOKEN, "reason": "granted", "engine": None}

    a.verify.side_effect = delayed
    gate = PhoneGate(SessionStore(), a)
    task = await enter(gate, a)
    await send(gate, PIN + "#")
    await verifying.wait()
    assert await gate.end(CHANNEL)
    acknowledge.set()
    await task
    a.revoke.assert_awaited_once_with(CHANNEL, TOKEN)
    assert not a.connected.is_set()
