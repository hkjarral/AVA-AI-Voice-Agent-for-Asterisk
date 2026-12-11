"""Late-answer refusal and durable recovery must retain call/action ownership."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from src.core.outbound_store import OutboundStore
from tests.test_outbound_engine_maintenance import attempted
from tests.test_outbound_safety_net import _make_engine


async def close_owned(engine):
    tasks = list(engine._outbound_forced_hangup_tasks.values())
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", ["reset", "terminal_during_read"])
@pytest.mark.parametrize("retry_hangup", [False, True])
async def test_refused_late_answer_closes_unowned_channel_without_rewriting_receipt(tmp_path, monkeypatch, removed, retry_hangup):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    operator = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, aid = await attempted(store)
    meta = await store.get_active_attempt_runtime_context(aid)
    engine = _make_engine(store=store, meta=meta if removed == "reset" else {})
    receipts = []
    if removed == "reset":
        assert await operator.recycle_lead(lead, mode="reset")
        receipts.append(await store.list_attempts(campaign["id"]))
    else:
        original = store.get_active_attempt_runtime_context
        async def read_then_finish(attempt_id):
            context = await original(attempt_id)
            if context is not None and not receipts:
                assert await operator.finish_attempt(attempt_id, outcome="machine_detected", amd_status="MACHINE", amd_cause="LONGGREETING", only_if_unfinished=True) == "committed"
                receipts.append(await operator.list_attempts(campaign["id"]))
            return context
        monkeypatch.setattr(store, "get_active_attempt_runtime_context", read_then_finish)
    engine.ari_client.hangup_channel = AsyncMock(side_effect=[False, True] if retry_hangup else [True])
    try:
        await asyncio.wait_for(engine._handle_outbound_answered("channel-1", {"id": "channel-1", "state": "Up"}, ["outbound", aid, campaign["id"], lead]), 2)
        engine.ari_client.continue_in_dialplan.assert_not_awaited()
        assert engine.ari_client.hangup_channel.await_count == 1
        if retry_hangup:
            owned = engine._outbound_forced_hangup_tasks["channel-1"]
            await asyncio.wait_for(asyncio.shield(owned), 2)
            assert engine.ari_client.hangup_channel.await_count == 2
        assert await store.list_attempts(campaign["id"]) == receipts[0]
        assert not engine._outbound_attempt_meta_by_attempt_id
        assert not engine._outbound_attempt_meta_by_channel_id
        assert not await engine.session_store.get_all_sessions()
    finally:
        await close_owned(engine)


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_fails", [False, True])
async def test_refused_answer_never_hangs_up_a_durable_other_owner(tmp_path, monkeypatch, lookup_fails):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, aid = await attempted(store)
    meta = await store.get_active_attempt_runtime_context(aid)
    token = "a" * 32 + ":" + "b" * 32
    assert await store.claim_machine_attempt(lead, aid, token, channel_id="actual-owner") == "claimed"
    before = await store.list_attempts(campaign["id"])
    engine = _make_engine(store=store, meta=meta)
    if lookup_fails:
        monkeypatch.setattr(store, "get_active_attempt_runtime_context", AsyncMock(side_effect=RuntimeError("synthetic storage read failure")))
    await asyncio.wait_for(engine._handle_outbound_answered("channel-1", {"id": "channel-1"}, ["outbound", aid]), 2)
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    assert await store.list_attempts(campaign["id"]) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_foreign_absent_channel_recovery_preserves_durable_amd_evidence(tmp_path, monkeypatch, cached):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, aid = await attempted(store)
    await store.set_attempt_gate_result(aid, amd_status="MACHINE", amd_cause="LONGGREETING")
    token = "a" * 32 + ":" + "b" * 32
    assert await store.claim_machine_attempt(lead, aid, token, channel_id="fixture-0") == "claimed"
    meta = await store.get_active_attempt_runtime_context(aid) if cached else {}
    engine = _make_engine(store=store, meta=meta)
    engine._read_outbound_channel_var_state = AsyncMock(return_value=("channel_missing", ""))
    await asyncio.wait_for(engine._reconcile_outbound_action_claims(), 2)
    row = (await store.list_attempts(campaign["id"]))["attempts"][0]
    assert row["outcome"] == "error" and row["ended_at_utc"]
    assert row["amd_status"] == "MACHINE" and row["amd_cause"] == "LONGGREETING"
    assert not await store.list_attempt_action_owners()
    engine.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_wins", [False, True])
async def test_stale_probe_cannot_steal_recovered_action_claim(tmp_path, monkeypatch, claim_wins):
    from datetime import datetime, timezone, timedelta
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    class Past(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime.now(timezone.utc) - timedelta(seconds=300)
            return value if tz else value.replace(tzinfo=None)
    store = OutboundStore(str(tmp_path / "calls.db"))
    with monkeypatch.context() as clock:
        clock.setattr("src.core.outbound_store.datetime", Past)
        campaign, lead, aid = await attempted(store)
    await store.update_campaign(campaign["id"], {"voicemail_drop_enabled": True, "voicemail_drop_media_uri": "sound:fixture"})
    engine = _make_engine(store=store, meta={} if claim_wins else await store.get_active_attempt_runtime_context(aid))
    gate_enter, gate_release, get_enter, get_release, play_enter, play_release = [asyncio.Event() for _ in range(6)]
    tasks = []
    original_gate = store.set_attempt_gate_result
    async def gate(*args, **kwargs):
        await original_gate(*args, **kwargs)
        gate_enter.set()
        await asyncio.wait_for(gate_release.wait(), 3)
    monkeypatch.setattr(store, "set_attempt_gate_result", gate)
    original_send = engine.ari_client.send_command
    async def send(method, resource, **kwargs):
        if resource == "channels/fixture-0":
            get_enter.set()
            await asyncio.wait_for(get_release.wait(), 3)
            return {"id": "fixture-0"}
        return await original_send(method, resource, **kwargs)
    engine.ari_client.send_command = AsyncMock(side_effect=send)
    async def play(*_args):
        play_enter.set()
        await asyncio.wait_for(play_release.wait(), 3)
        return True
    engine._play_outbound_voicemail = AsyncMock(side_effect=play)
    try:
        if claim_wins:
            amd = asyncio.create_task(engine._handle_outbound_amd_result("fixture-0", {}, ["outbound_amd", aid, "MACHINE", "LONGGREETING"]))
            tasks.append(amd)
            await asyncio.wait_for(gate_enter.wait(), 2)
        sweep = asyncio.create_task(engine._outbound_cleanup_stale_attempts())
        tasks.append(sweep)
        await asyncio.wait_for(get_enter.wait(), 2)
        if claim_wins:
            gate_release.set()
            await asyncio.wait_for(play_enter.wait(), 2)
            row = (await store.list_attempts(campaign["id"]))["attempts"][0]
            assert row["action_owner"] and row["ended_at_utc"] is None
        get_release.set()
        await asyncio.wait_for(sweep, 2)
        row = (await store.list_attempts(campaign["id"]))["attempts"][0]
        if claim_wins:
            assert row["ended_at_utc"] is None and row["outcome"] is None
            engine.ari_client.hangup_channel.assert_not_awaited()
            play_release.set()
            await asyncio.wait_for(amd, 2)
            row = (await store.list_attempts(campaign["id"]))["attempts"][0]
            assert row["outcome"] == "voicemail_dropped" and row["ended_at_utc"]
            engine._play_outbound_voicemail.assert_awaited_once()
        else:
            assert row["outcome"] == "no_answer" and row["ended_at_utc"]
            engine._play_outbound_voicemail.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_awaited_once()
        assert not await store.list_attempt_action_owners()
        assert not engine._outbound_attempt_meta_by_attempt_id
        assert not engine._outbound_attempt_meta_by_channel_id
    finally:
        for event in (gate_release, get_release, play_release):
            event.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
        finally:
            await close_owned(engine)
