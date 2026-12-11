"""Atomic HUMAN admission preserves operator cancellation and replacement attempts."""
import asyncio
import sys
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

# Match repository-root cross-layer tests without relying on CI's PYTHONPATH.
BACKEND_ROOT = Path(__file__).resolve().parents[1] / "admin_ui" / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from src.core.models import CallSession
from src.core.outbound_store import OutboundStore
from src.core.call_history import CallHistoryStore
from src.engine import Engine
from tests.test_outbound_safety_net import _make_engine


async def dialed(store):
    campaign = await store.create_campaign({
        "name": "Synthetic HUMAN admission", "timezone": "UTC", "default_context": "sales",
        "agent_routing_method": "ai_agent", "voicemail_drop_enabled": False, "consent_enabled": False,
    })
    await store.import_leads_csv(campaign["id"], b"name,phone_number\nSynthetic,97801\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt = await store.create_attempt(campaign["id"], lead["id"], context="sales")
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt)
    await store.set_lead_state(lead["id"], state="amd_pending")
    await store.set_attempt_channel(attempt, "channel-1")
    return campaign, lead["id"], attempt


async def read_lead(store, campaign):
    rows = (await store.list_leads(campaign["id"]))["leads"]
    return rows[0] if rows else None


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_api_cancel_during_verified_routing_stops_human_attach(tmp_path, monkeypatch, cancel):
    from api import outbound
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    async def adopt(channel_id, channel):
        owner = engine._outbound_attempt_meta_by_attempt_id[attempt]
        adopted = CallSession(channel_id, channel_id, is_outbound=True, outbound_attempt_id=attempt,
                              outbound_campaign_id=campaign["id"], outbound_lead_id=lead)
        adopted._outbound_action_owner = owner["action_owner"]
        adopted._outbound_attempt_owner = owner
        await engine.session_store.upsert_call(adopted)
    engine._handle_caller_stasis_start_hybrid.side_effect = adopt
    operator_store = OutboundStore(str(tmp_path / "calls.db"))
    app = FastAPI()
    app.include_router(outbound.router)
    monkeypatch.setattr(outbound, "_get_outbound_store", lambda: operator_store)
    original = engine.ari_client.set_channel_var_result.side_effect
    responses = []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        async def write(*args, **kwargs):
            if cancel and not responses:
                response = await client.post(f"/outbound/leads/{lead}/cancel")
                responses.append(response)
                assert response.status_code == 200 and response.json() == {"ok": True}
            return await original(*args, **kwargs)
        engine.ari_client.set_channel_var_result.side_effect = write
        await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN", "HUMAN", "", "skipped"])
    assert engine._handle_caller_stasis_start_hybrid.await_count == int(not cancel)
    row = await read_lead(store, campaign)
    saved = (await store.list_attempts(campaign["id"]))["attempts"][0]
    assert row["state"] == ("canceled" if cancel else "in_progress")
    assert saved["outcome"] == ("canceled" if cancel else None)
    assert bool(saved["ended_at_utc"]) is cancel
    assert engine.ari_client.hangup_channel.await_count == int(cancel)
    if cancel:
        # Repeated AMD/destroy callbacks cannot produce a session/history completion.
        await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
        await engine._handle_outbound_channel_destroyed({"channel": {"id": "channel-1"}})
        assert not await engine.session_store.get_all_sessions()
        assert (await read_lead(store, campaign))["state"] == "canceled"
        assert engine._handle_caller_stasis_start_hybrid.await_count == 0
        assert not engine._outbound_attempt_meta_by_attempt_id
    else:
        # The healthy admitted session still reaches actual normal history cleanup.
        history = CallHistoryStore(str(tmp_path / "calls.db"))
        monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
        session = CallSession("channel-1", "channel-1", is_outbound=True, outbound_attempt_id=attempt,
                              outbound_campaign_id=campaign["id"], outbound_lead_id=lead)
        owner = engine._outbound_attempt_meta_by_attempt_id[attempt]
        session._outbound_action_owner = owner.get("action_owner")
        session._outbound_attempt_owner = owner
        await engine._persist_call_history(session, session.call_id)
        assert (await read_lead(store, campaign))["state"] == "completed"
        assert (await history.get_by_call_id(session.call_id)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("state,expected", [
    ("dialing", "admitted"), ("amd_pending", "admitted"), ("in_progress", "admitted"),
    ("canceled", "canceled"), ("failed", "retired"), ("completed", "retired"),
])
async def test_store_admission_matches_only_current_active_generation(tmp_path, monkeypatch, state, expected):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    await store.set_lead_state(lead, state=state)
    assert await store.admit_human_attempt(lead, attempt) == expected
    assert (await read_lead(store, campaign))["state"] == ("in_progress" if expected == "admitted" else state)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "new_attempt", "recycled", "leased", "finished", "wrong_attempt"])
async def test_retired_human_attempt_never_modifies_lead_or_replacement(tmp_path, monkeypatch, case):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    if case == "missing":
        await store.delete_lead(lead)
    elif case == "finished":
        await store.finish_attempt(attempt, outcome="machine_detected")
    elif case == "wrong_attempt":
        assert await store.admit_human_attempt(lead, "unknown-attempt") == "retired"
        return
    else:
        await store.recycle_lead(lead)
        if case != "recycled":
            await store.lease_pending_leads(campaign["id"], limit=1)
        if case == "new_attempt":
            newer = await store.create_attempt(campaign["id"], lead, context="sales")
            assert await store.mark_lead_dialing(lead, attempt_id=newer)
            await store.set_lead_state(lead, state="amd_pending")
    before = await read_lead(store, campaign)
    await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
    after = await read_lead(store, campaign)
    protected = ("state", "last_outcome", "leased_until_utc", "last_attempt_at_utc", "updated_at_utc", "attempt_count")
    assert ({k: after[k] for k in protected} if after else None) == ({k: before[k] for k in protected} if before else None)
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.ari_client.hangup_channel.assert_awaited_once()
    attempts = (await store.list_attempts(campaign["id"]))["attempts"]
    if case != "missing":
        old = next(a for a in attempts if a["id"] == attempt)
        assert old["outcome"] == ("machine_detected" if case == "finished" else "canceled")
    if case == "new_attempt":
        assert next(a for a in attempts if a["id"] == newer)["ended_at_utc"] is None


@pytest.mark.asyncio
async def test_unavailable_store_fails_closed_and_retains_retryable_completion(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "locked.db")
    store = OutboundStore(path)
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    original_connection = store._get_connection
    def connection():
        conn = original_connection()
        conn.execute("PRAGMA busy_timeout=10")
        return conn
    monkeypatch.setattr(store, "_get_connection", connection)
    original_admit = store.admit_human_attempt
    writer = sqlite3.connect(path)
    async def locked_admission(*args, **kwargs):
        writer.execute("BEGIN IMMEDIATE")
        return await original_admit(*args, **kwargs)
    monkeypatch.setattr(store, "admit_human_attempt", locked_admission)
    try:
        await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
        engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_awaited_once()
        owner = engine._outbound_attempt_meta_by_attempt_id[attempt]
        assert not owner["completion_attempt_saved"]
    finally:
        writer.rollback()
        writer.close()
    owner["completion_retry_at"] = 0
    await engine._persist_outbound_completion(owner)
    row = await read_lead(store, campaign)
    assert row["state"] == "failed"
    assert (await store.list_attempts(campaign["id"]))["attempts"][0]["outcome"] == "error"
    assert not engine._outbound_attempt_meta_by_attempt_id


@pytest.mark.asyncio
async def test_configured_disabled_store_cannot_admit_human(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    store = OutboundStore(str(tmp_path / "disabled.db"))
    with pytest.raises(RuntimeError):
        await store.admit_human_attempt("lead", "attempt")
    assert not (tmp_path / "disabled.db").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("retirement", ["completed", "replacement_channel", "cancel_task"])
async def test_admission_await_keeps_seen_marker_and_rechecks_owner(tmp_path, monkeypatch, retirement):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    original = store.admit_human_attempt
    replacement = {"attempt_id": "replacement", "channel_id": "channel-1"}
    async def admit(*args, **kwargs):
        assert "channel-1" in engine._seen_caller_stasis_channels
        result = await original(*args, **kwargs)
        if retirement == "completed":
            completion = engine._remember_outbound_completion("channel-1", attempt, meta, result={"outcome": "canceled"}, lead_state="canceled")
            completion["completion_hangup_pending"] = False
        elif retirement == "replacement_channel":
            engine._outbound_attempt_meta_by_channel_id["channel-1"] = replacement
        else:
            raise asyncio.CancelledError()
        return result
    monkeypatch.setattr(store, "admit_human_attempt", admit)
    if retirement == "cancel_task":
        with pytest.raises(asyncio.CancelledError):
            await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
    else:
        await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    if retirement == "replacement_channel":
        assert engine._outbound_attempt_meta_by_channel_id["channel-1"] is replacement
        engine.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_canceled_human_completion_retries_without_touching_replacement_lead(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    assert await store.cancel_lead(lead)
    original_finish = store.finish_attempt
    calls = 0
    async def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise sqlite3.OperationalError("synthetic transient write failure")
        return await original_finish(*args, **kwargs)
    monkeypatch.setattr(store, "finish_attempt", fail_once)
    await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
    owner = engine._outbound_attempt_meta_by_attempt_id[attempt]
    assert owner["completion_lead_saved"] and not owner["completion_attempt_saved"]
    await store.recycle_lead(lead)
    await store.lease_pending_leads(campaign["id"], limit=1)
    newer = await store.create_attempt(campaign["id"], lead)
    assert await store.mark_lead_dialing(lead, attempt_id=newer)
    before = await read_lead(store, campaign)
    owner["completion_retry_at"] = 0
    await engine._persist_outbound_completion(owner)
    assert await read_lead(store, campaign) == before
    assert not engine._outbound_attempt_meta_by_attempt_id
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()


@pytest.mark.asyncio
async def test_admission_transaction_serializes_operator_cancel(tmp_path, monkeypatch):
    import threading
    from api import outbound
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "transaction.db")
    admission_store, operator_store = OutboundStore(path), OutboundStore(path)
    campaign, lead, attempt = await dialed(admission_store)
    assert (await read_lead(admission_store, campaign))["leased_until_utc"] is None
    selected, release, cancel_entered = threading.Event(), threading.Event(), threading.Event()
    transaction_holds = []
    original_admission_connection = admission_store._get_connection
    original_operator_connection = operator_store._get_connection
    def admission_connection():
        conn = original_admission_connection()
        def trace(sql):
            if "SELECT l.state" in sql:
                selected.set()
                transaction_holds.append(release.wait(3))
        conn.set_trace_callback(trace)
        return conn
    def operator_connection():
        conn = original_operator_connection()
        conn.set_trace_callback(lambda sql: cancel_entered.set() if "SET state='canceled'" in sql else None)
        return conn
    monkeypatch.setattr(admission_store, "_get_connection", admission_connection)
    monkeypatch.setattr(operator_store, "_get_connection", operator_connection)
    app = FastAPI()
    app.include_router(outbound.router)
    monkeypatch.setattr(outbound, "_get_outbound_store", lambda: operator_store)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        admission = asyncio.create_task(admission_store.admit_human_attempt(lead, attempt))
        cancel = None
        try:
            assert await asyncio.to_thread(selected.wait, 2)
            cancel = asyncio.create_task(client.post(f"/outbound/leads/{lead}/cancel"))
            assert await asyncio.to_thread(cancel_entered.wait, 2)
        finally:
            release.set()
            results = await asyncio.gather(admission, *([cancel] if cancel is not None else []))
    assert transaction_holds == [True]
    assert results[0] == "admitted"
    assert results[1].status_code == 400
    assert (await read_lead(admission_store, campaign))["state"] == "in_progress"


@pytest.mark.asyncio
async def test_canceled_admission_retains_owner_until_hangup_retry_accepts(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    campaign, lead, attempt = await dialed(store)
    meta = await store.get_active_attempt_runtime_context(attempt)
    engine = _make_engine(store=store, meta=meta)
    assert await store.cancel_lead(lead)
    engine.ari_client.hangup_channel.side_effect = [False, True]
    await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
    owner = engine._outbound_attempt_meta_by_attempt_id[attempt]
    assert owner["completion_attempt_saved"] and owner["completion_lead_saved"]
    assert owner["completion_hangup_pending"]
    task = engine._outbound_forced_hangup_tasks["channel-1"]
    try:
        await engine._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", attempt, "HUMAN"])
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
            await task
    assert engine.ari_client.hangup_channel.await_count == 2
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    assert not engine._outbound_attempt_meta_by_attempt_id
    assert not engine._outbound_forced_hangup_tasks
    assert (await read_lead(store, campaign))["state"] == "canceled"
