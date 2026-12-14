"""SQLite/API receipt boundaries for claimed outbound actions."""
import asyncio
from pathlib import Path
import threading
import uuid
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from src.core.outbound_store import OutboundStore

async def attempted(store):
    c = await store.create_campaign({"name":"Synthetic claim boundary","timezone":"UTC","default_context":"sales","agent_routing_method":"ai_agent","voicemail_drop_enabled":False,"consent_enabled":False})
    await store.import_leads_csv(c["id"], b"phone_number\n97801\n")
    lead = (await store.lease_pending_leads(c["id"], limit=1))[0]["id"]
    aid = await store.create_attempt(c["id"], lead, context="sales")
    assert await store.mark_lead_dialing(lead, attempt_id=aid)
    assert await store.set_attempt_channel(aid, "actual-channel")
    return c, lead, aid

def token():
    return uuid.uuid4().hex + ":" + uuid.uuid4().hex

@pytest.mark.asyncio
@pytest.mark.parametrize("claimed", [False, True])
async def test_terminal_channel_receipt_cannot_be_changed_by_late_setter(tmp_path, monkeypatch, claimed):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "terminal.db")); _, lead, aid = await attempted(store); owner = token()
    if claimed:
        assert await store.claim_machine_attempt(lead, aid, owner, channel_id="actual-channel") == "claimed"
    result = dict(outcome="voicemail_dropped", only_if_unfinished=True, expected_action_channel="actual-channel")
    if claimed: result["expected_action_owner"] = owner
    assert await store.finish_attempt(aid, **result) == "committed"
    assert await store.set_attempt_channel(aid, "late-channel") is False
    assert await store.finish_attempt(aid, **result) == "already_committed"

@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["ignore", "reset", "redial"])
async def test_api_refuses_current_claim_without_modifying_lead_or_attempt(tmp_path, monkeypatch, action):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "admin_ui" / "backend"))
    from api import outbound
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "claimed.db"); store, operator = OutboundStore(path), OutboundStore(path)
    c, lead, aid = await attempted(store)
    assert await store.claim_machine_attempt(lead, aid, token(), channel_id="actual-channel") == "claimed"
    before = ((await store.list_leads(c["id"]))["leads"], (await store.list_attempts(c["id"]))["attempts"])
    monkeypatch.setattr(outbound, "_get_outbound_store", lambda: operator)
    app = FastAPI(); app.include_router(outbound.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        response = await client.post(f"/outbound/leads/{lead}/ignore") if action == "ignore" else await client.post(f"/outbound/leads/{lead}/recycle", json={"mode":action})
    assert response.status_code == 400
    assert ((await store.list_leads(c["id"]))["leads"], (await store.list_attempts(c["id"]))["attempts"]) == before

@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending","leased","dialing","amd_pending","in_progress","completed","failed","canceled"])
async def test_unclaimed_ignore_retains_existing_state_eligibility(tmp_path, monkeypatch, state):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "ignore.db")); _, lead, _ = await attempted(store)
    await store.set_lead_state(lead, state=state)
    assert await store.ignore_lead(lead) is (state not in {"amd_pending","in_progress"})

@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["reset","redial"])
@pytest.mark.parametrize("state", ["pending","leased","dialing","amd_pending","in_progress","completed","failed","canceled"])
async def test_unclaimed_retry_retains_existing_state_and_history_policy(tmp_path, monkeypatch, state, mode):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "retry.db")); c, lead, _ = await attempted(store)
    await store.set_lead_state(lead, state=state)
    assert await store.recycle_lead(lead, mode=mode)
    assert (await store.list_leads(c["id"]))["leads"][0]["state"] == "pending"
    assert len((await store.list_attempts(c["id"]))["attempts"]) == int(mode == "redial")

@pytest.mark.asyncio
async def test_two_stores_serialize_claim_before_reset_without_deleting_owned_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "serialize.db"); store, operator = OutboundStore(path), OutboundStore(path)
    c, lead, aid = await attempted(store)
    selected, release, reset_started = threading.Event(), threading.Event(), threading.Event()
    original_connection, original_operator = store._get_connection, operator._get_connection
    def claimed_connection():
        conn = original_connection()
        def trace(sql):
            if "SELECT l.state" in sql:
                selected.set(); assert release.wait(5)
        conn.set_trace_callback(trace); return conn
    def operator_connection():
        conn = original_operator(); conn.set_trace_callback(lambda sql: reset_started.set() if sql == "BEGIN IMMEDIATE" or "DELETE FROM outbound_attempts" in sql else None); return conn
    monkeypatch.setattr(store, "_get_connection", claimed_connection); monkeypatch.setattr(operator, "_get_connection", operator_connection)
    claim = asyncio.create_task(store.claim_machine_attempt(lead, aid, token(), channel_id="actual-channel")); reset = None
    try:
        assert await asyncio.to_thread(selected.wait, 3)
        reset = asyncio.create_task(operator.recycle_lead(lead, mode="reset"))
        assert await asyncio.to_thread(reset_started.wait, 3)
    finally:
        release.set(); results = await asyncio.wait_for(asyncio.gather(claim, *([reset] if reset else [])), timeout=5)
    assert results == ["claimed",False]
    assert (await store.list_attempts(c["id"]))["attempts"][0]["id"] == aid

@pytest.mark.asyncio
async def test_claim_pages_are_ordered_bounded_and_use_exclusive_cursor(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "pages.db"))
    c = await store.create_campaign({"name":"Synthetic bounded pages","timezone":"UTC","voicemail_drop_enabled":False})
    await store.import_leads_csv(c["id"], ("phone_number\n"+"\n".join(str(9780000+n) for n in range(103))+"\n").encode())
    expected = []
    for lead in await store.lease_pending_leads(c["id"], limit=200):
        aid = await store.create_attempt(c["id"], lead["id"]); assert await store.mark_lead_dialing(lead["id"], attempt_id=aid)
        assert await store.claim_machine_attempt(lead["id"], aid, token(), channel_id="channel-"+aid) == "claimed"
        expected.append(aid)
    expected.sort()
    first = await store.list_attempt_action_owners(limit=2, after_attempt_id="")
    second = await store.list_attempt_action_owners(limit=2, after_attempt_id=first[-1]["attempt_id"])
    assert [r["attempt_id"] for r in first+second] == expected[:4]
    assert len(await store.list_attempt_action_owners(limit=1000)) == 100
    assert len(await store.list_attempt_action_owners()) == 100
    assert len(await store.list_attempt_action_owners(limit=0)) == 1
    tail = await store.list_attempt_action_owners(limit=8, after_attempt_id=expected[99])
    assert [r["attempt_id"] for r in tail] == expected[100:]
    assert await store.list_attempt_action_owners(limit=8, after_attempt_id=expected[-1]) == []
    assert all(set(r)=={"attempt_id","channel_id","action_owner"} for r in first+tail)
