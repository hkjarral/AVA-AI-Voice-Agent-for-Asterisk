"""Recovery, action ownership and operator ordering regressions."""
import json
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
# Match repository-root cross-layer tests without relying on CI's PYTHONPATH.
BACKEND_ROOT = Path(__file__).resolve().parents[1] / "admin_ui" / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from api import outbound
from src.core.call_history import CallHistoryStore
from src.core.outbound_store import OutboundStore
from src.engine import Engine
from tests.test_outbound_safety_net import _make_engine, _make_admission_ownership_engine


async def attempted(store):
    c = await store.create_campaign({"name": "Synthetic recovery gate", "timezone": "UTC", "default_context": "sales", "agent_routing_method": "ai_agent", "consent_enabled": False, "voicemail_drop_enabled": True, "voicemail_drop_media_uri": "sound:fixture"})
    await store.import_leads_csv(c["id"], b"phone_number\n97801\n")
    lead = (await store.lease_pending_leads(c["id"], limit=1))[0]
    aid = await store.create_attempt(c["id"], lead["id"], context="sales")
    assert await store.mark_lead_dialing(lead["id"], attempt_id=aid)
    await store.set_lead_state(lead["id"], state="amd_pending")
    await store.set_attempt_channel(aid, "channel-1")
    return c, lead["id"], aid


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_recovered_machine_cancel_action_boundary(tmp_path, monkeypatch, cancel):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "calls.db")
    store, operator = OutboundStore(path), OutboundStore(path)
    c, lead, aid = await attempted(store)
    e = _make_engine(store=store, meta={})
    e._play_outbound_voicemail = AsyncMock(return_value=True)
    if cancel:
        app = FastAPI();app.include_router(outbound.router)
        monkeypatch.setattr(outbound, "_get_outbound_store", lambda: operator)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
            r = await client.post(f"/outbound/leads/{lead}/cancel")
            assert r.status_code == 200
    await e._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", aid, "MACHINE", "LONGGREETING"])
    assert e._play_outbound_voicemail.await_count == int(not cancel)
    row = (await store.list_attempts(c["id"]))["attempts"][0]
    assert row["outcome"] == ("canceled" if cancel else "voicemail_dropped")


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_action", "during_action"])
async def test_old_sweep_snapshot_cannot_race_recovered_action(tmp_path, monkeypatch, when):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = OutboundStore(str(tmp_path / "calls.db"))
    c, lead, aid = await attempted(store)
    peer = OutboundStore(str(tmp_path / "calls.db"))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            d = datetime.now(timezone.utc) + timedelta(seconds=300)
            return d if tz else d.replace(tzinfo=None)
    monkeypatch.setattr("src.core.outbound_store.datetime", Clock)
    e = _make_engine(store=store, meta={})
    original = store.get_active_attempt_runtime_context
    sweeps = []
    async def read(*args):
        result = await original(*args)
        if when == "before_action":
            sweeps.append(await peer.cleanup_stale_attempts_and_leads(stale_seconds=10, exclude_attempt_ids=[]))
        return result
    async def play(*args):
        if when == "during_action":
            sweeps.append(await peer.cleanup_stale_attempts_and_leads(stale_seconds=10, exclude_attempt_ids=[]))
        return True
    monkeypatch.setattr(store, "get_active_attempt_runtime_context", read)
    e._play_outbound_voicemail = AsyncMock(side_effect=play)
    await e._handle_outbound_amd_result("channel-1", {}, ["outbound_amd", aid, "MACHINE", "LONGGREETING"])
    if when == "before_action":
        e._play_outbound_voicemail.assert_not_awaited()
        assert sweeps[0]["attempts_closed"] == 1
    else:
        e._play_outbound_voicemail.assert_awaited_once()
        assert sweeps[0]["attempts_closed"] == 0
        assert (await store.list_attempts(c["id"]))["attempts"][0]["outcome"] == "voicemail_dropped"


@pytest.mark.asyncio
@pytest.mark.parametrize('flag_failure', [False, True])
async def test_recovered_human_disconnect_before_hydration_finishes_linked_attempt(tmp_path, monkeypatch, flag_failure):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "calls.db")
    store, history = OutboundStore(path), CallHistoryStore(path)
    c, lead, aid = await attempted(store)
    e = _make_admission_ownership_engine();e.outbound_store = store
    e._outbound_attempt_meta_by_attempt_id.clear();e._outbound_attempt_meta_by_channel_id.clear()
    e._handle_caller_stasis_start_hybrid = Engine._handle_caller_stasis_start_hybrid.__get__(e, Engine)
    observed = []
    async def read(method, resource, params=None, **kwargs):
        var = (params or {}).get("variable")
        if var == "AAVA_OUTBOUND":
            if flag_failure:raise json.JSONDecodeError("synthetic flag decode failure", "", 0)
            return {"value": "1"}
        if var == "DIALED_NUMBER" and not observed:
            session = await e.session_store.get_by_call_id("channel-1")
            observed.append(session.outbound_attempt_id == aid and session.outbound_lead_id == lead)
            await e._handle_outbound_channel_destroyed({"channel": {"id": "channel-1"}, "cause_txt": "Normal Clearing"})
            await e._persist_call_history(session, "channel-1")
            session.cleanup_in_progress = True;session.cleanup_completed = True
            await e.session_store.remove_call("channel-1")
        return {"status": 404, "reason": "Channel not found"}
    e.ari_client.send_command = AsyncMock(side_effect=read)
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    await e._handle_outbound_amd_result("channel-1", {"id": "channel-1", "state": "Up"}, ["outbound_amd", aid, "HUMAN", "HUMAN", "", "skipped"])
    assert observed == [True]
    row = (await store.list_attempts(c["id"]))["attempts"][0]
    assert row["ended_at_utc"] and row["call_history_call_id"]
    assert not await e.session_store.get_all_sessions()
    assert not e._outbound_attempt_meta_by_attempt_id
    assert (await e._outbound_campaign_capacity(c["id"], 1))[0] == 1

import asyncio
from types import SimpleNamespace
from src.core.models import CallSession

TOKEN = 'a' * 32 + ':' + 'b' * 32
OTHER = 'c' * 32 + ':' + 'd' * 32


@pytest.mark.asyncio
@pytest.mark.parametrize('human', [False, True])
@pytest.mark.parametrize('order', ['cancel_first', 'claim_first', 'concurrent'])
async def test_cross_store_cancel_and_action_are_mutually_exclusive(tmp_path, monkeypatch, human, order):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db')
    engine, admin = OutboundStore(path), OutboundStore(path)
    c, lead, aid = await attempted(engine)
    async def claim():
        if human:
            return await engine.admit_human_attempt(lead, aid, action_owner=TOKEN, channel_id='actual')
        return await engine.claim_machine_attempt(lead, aid, TOKEN, channel_id='actual')
    if order == 'cancel_first':
        canceled = await admin.cancel_lead(lead); admitted = await claim()
    elif order == 'claim_first':
        admitted = await claim(); canceled = await admin.cancel_lead(lead)
    else:
        admitted, canceled = await asyncio.wait_for(asyncio.gather(claim(), admin.cancel_lead(lead)), 2)
    assert (admitted in {'claimed', 'admitted'}) is not canceled
    assert admitted == ('canceled' if canceled else ('admitted' if human else 'claimed'))
    ctx = await engine.get_active_attempt_runtime_context(aid)
    assert ctx['action_owner'] == (None if canceled else TOKEN)
    if not canceled:
        assert ctx['channel_id'] == 'actual'
        assert not await admin.set_attempt_channel(aid, 'late-originate')
        assert await admin.finish_attempt(aid, outcome='error', only_if_unfinished=True) == 'not_owner'
        assert (await admin.cleanup_stale_attempts_and_leads(stale_seconds=0, exclude_attempt_ids=[]))['attempts_closed'] == 0
        assert await engine.finish_attempt(aid, outcome='answered_human' if human else 'machine_detected', expected_action_owner=TOKEN, expected_action_channel='actual', only_if_unfinished=True) == 'committed'
        assert not await engine.list_attempt_action_owners()


@pytest.mark.asyncio
async def test_terminal_claim_result_fences_conflicts_and_idempotent_retry(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    assert await store.claim_machine_attempt(lead, aid, TOKEN, channel_id='actual') == 'claimed'
    assert await store.finish_attempt(aid, outcome='voicemail_dropped', expected_action_owner=OTHER, only_if_unfinished=True) == 'not_owner'
    assert await store.finish_attempt(aid, outcome='voicemail_dropped', expected_action_owner=TOKEN, expected_action_channel='old', only_if_unfinished=True) == 'not_owner'
    args = dict(outcome='voicemail_dropped', amd_status='MACHINE', expected_action_owner=TOKEN, expected_action_channel='actual', only_if_unfinished=True)
    assert await store.finish_attempt(aid, **args) == 'committed'
    assert await store.finish_attempt(aid, **args) == 'already_committed'
    assert await store.finish_attempt(aid, **{**args, 'outcome': 'error'}) == 'terminal_conflict'
    assert (await store.list_attempts(c['id']))['attempts'][0]['outcome'] == 'voicemail_dropped'
    await store.delete_campaign(c['id'])
    assert await store.finish_attempt(aid, **args) == 'missing'


@pytest.mark.asyncio
@pytest.mark.parametrize('callback_channel', ['channel-1', 'duplicate'])
async def test_busy_duplicate_preserves_both_maps_and_first_action(tmp_path, monkeypatch, callback_channel):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    e = _make_engine(store=store, meta={})
    entered, release = asyncio.Event(), asyncio.Event()
    async def play(*args):
        entered.set(); await asyncio.wait_for(release.wait(), 2); return True
    e._play_outbound_voicemail = AsyncMock(side_effect=play)
    first = asyncio.create_task(e._handle_outbound_amd_result('channel-1', {}, ['outbound_amd', aid, 'MACHINE']))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        owner = e._outbound_attempt_meta_by_attempt_id[aid]
        await e._handle_outbound_amd_result(callback_channel, {}, ['outbound_amd', aid, 'MACHINE'])
        assert e._outbound_attempt_meta_by_attempt_id[aid] is owner
        assert e._outbound_attempt_meta_by_channel_id['channel-1'] is owner
        assert owner['channel_id'] == 'channel-1'
        assert 'duplicate' not in e._outbound_attempt_meta_by_channel_id
        assert e._play_outbound_voicemail.await_count == 1
        e.ari_client.hangup_channel.assert_not_awaited()
        # Independent stale scan cannot commit after this action has claimed.
        peer = OutboundStore(str(tmp_path / 'calls.db'))
        assert (await peer.cleanup_stale_attempts_and_leads(stale_seconds=0, exclude_attempt_ids=[]))['attempts_closed'] == 0
    finally:
        release.set(); await asyncio.wait_for(first, 2)
    assert (await store.list_attempts(c['id']))['attempts'][0]['outcome'] == 'voicemail_dropped'
    assert not e._outbound_attempt_meta_by_attempt_id
    assert not await store.list_attempt_action_owners()


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['present', 'indeterminate', 'channel_missing'])
async def test_foreign_claim_never_replays_or_reaps_without_actual_channel_loss(tmp_path, monkeypatch, state):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db'); store = OutboundStore(path); c, lead, aid = await attempted(store)
    assert await store.claim_machine_attempt(lead, aid, TOKEN, channel_id='actual-remap') == 'claimed'
    fresh = _make_engine(store=OutboundStore(path), meta={})
    fresh._play_outbound_voicemail = AsyncMock(return_value=True)
    fresh._read_outbound_channel_var_state = AsyncMock(return_value=(state, ''))
    # Callback must not alter audit, maps, actual channel, or live owner.
    before = (await store.list_attempts(c['id']))['attempts'][0]
    await fresh._handle_outbound_amd_result('late-callback', {}, ['outbound_amd', aid, 'MACHINE', 'FORGED'])
    assert (await store.list_attempts(c['id']))['attempts'][0] == before
    assert not fresh._outbound_attempt_meta_by_channel_id
    assert (await store.cleanup_stale_attempts_and_leads(stale_seconds=0, exclude_attempt_ids=[]))['attempts_closed'] == 0
    await fresh._reconcile_outbound_action_claims()
    fresh._read_outbound_channel_var_state.assert_awaited_once_with('actual-remap', 'AAVA_ATTEMPT_ID')
    row = (await store.list_attempts(c['id']))['attempts'][0]
    assert bool(row['ended_at_utc']) is (state == 'channel_missing')
    assert row['outcome'] == ('error' if state == 'channel_missing' else None)
    fresh._play_outbound_voicemail.assert_not_awaited(); fresh.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('history_failure', ['disabled', 'false', 'raise', 'get_raise'])
@pytest.mark.parametrize('terminal_failure', [False, True])
async def test_claimed_human_history_failure_retains_terminal_duty(tmp_path, monkeypatch, history_failure, terminal_failure):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    e = _make_engine(store=store, meta={})
    async def adopt(channel_id, channel):
        owner = e._outbound_attempt_meta_by_attempt_id[aid]
        session = CallSession('channel-1', 'channel-1', is_outbound=True, outbound_attempt_id=aid,
                              outbound_campaign_id=c['id'], outbound_lead_id=lead)
        session._outbound_action_owner = owner['action_owner']
        session._outbound_attempt_owner = owner
        await e.session_store.upsert_call(session)
    e._handle_caller_stasis_start_hybrid = AsyncMock(side_effect=adopt)
    await e._handle_outbound_amd_result('channel-1', {}, ['outbound_amd', aid, 'HUMAN', 'HUMAN', '', 'skipped'])
    session = await e.session_store.get_by_call_id('channel-1')
    history = SimpleNamespace(_enabled=history_failure != 'disabled', save=AsyncMock(return_value=False))
    if history_failure == 'raise':history.save.side_effect = RuntimeError('synthetic history failure')
    get = AsyncMock(return_value=history)
    if history_failure == 'get_raise':get.side_effect = RuntimeError('synthetic getter failure')
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', get)
    finish = store.finish_attempt
    if terminal_failure:monkeypatch.setattr(store, 'finish_attempt', AsyncMock(side_effect=RuntimeError('synthetic terminal DB failure')))
    await e._persist_call_history(session, 'channel-1')
    await e.session_store.remove_call('channel-1')
    if terminal_failure:
        current = e._outbound_attempt_meta_by_attempt_id[aid]
        assert current['completion_result']['outcome'] == 'answered_human'
        assert current['action_owner'] == session._outbound_action_owner
        assert await store.list_attempt_action_owners()
        await e._settle_outbound_action_claim(current['_action_claim'])
        assert await store.list_attempt_action_owners()
        monkeypatch.setattr(store, 'finish_attempt', finish)
        current['completion_retry_at'] = 0
        await e._outbound_cleanup_stale_attempts()
    row = (await store.list_attempts(c['id']))['attempts'][0]
    assert row['outcome'] == 'answered_human' and row['ended_at_utc'] and row['call_history_call_id'] is None
    assert row['error_message'] is None
    assert not await store.list_attempt_action_owners()
    assert not e._outbound_attempt_meta_by_attempt_id

@pytest.mark.asyncio
@pytest.mark.parametrize('release_failure', [False, True])
async def test_cancelled_claim_worker_releases_after_commit_and_retries_owned_failure(tmp_path, monkeypatch, release_failure):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    e = _make_engine(store=store, meta={})
    entered, release = asyncio.Event(), asyncio.Event()
    claim = store.claim_machine_attempt
    async def blocked(*args, **kwargs):
        entered.set(); await asyncio.wait_for(release.wait(), 2)
        return await claim(*args, **kwargs)
    monkeypatch.setattr(store, 'claim_machine_attempt', blocked)
    actual_release = store.release_attempt_action
    if release_failure:monkeypatch.setattr(store, 'release_attempt_action', AsyncMock(side_effect=RuntimeError('synthetic release unavailable')))
    e._play_outbound_voicemail = AsyncMock(return_value=True)
    task = asyncio.create_task(e._handle_outbound_amd_result('channel-1', {}, ['outbound_amd', aid, 'MACHINE']))
    record = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        owner = e._outbound_attempt_meta_by_attempt_id[aid]; record = owner['_action_claim']
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await asyncio.wait_for(task, 2)
        assert not record['handler_active']
        assert not record['worker'].cancelled()
        release.set()
        await asyncio.wait_for(record['release_task'], 2)
        if release_failure:
            assert record['release_pending'] and owner['_action_claim'] is record
            assert (await store.list_attempt_action_owners())[0]['action_owner'] == record['token']
            monkeypatch.setattr(store, 'release_attempt_action', actual_release)
            await e._settle_outbound_action_claim(record)
    finally:
        release.set()
        owned = [task]
        if record:
            owned += [t for t in [record.get('worker'), record.get('release_task')] if t is not None]
        for pending in owned:
            if not pending.done():pending.cancel()
        await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), 2)
    assert '_action_claim' not in owner
    assert not await store.list_attempt_action_owners()
    e._play_outbound_voicemail.assert_not_awaited();e.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_same_boot_orphan_recheck_cannot_release_fresh_pending_record(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    e = _make_engine(store=store, meta={})
    token = e._outbound_action_boot() + ':' + 'e' * 32
    assert await store.claim_machine_attempt(lead, aid, token, channel_id='channel-1') == 'claimed'
    context = await store.get_active_attempt_runtime_context(aid)
    e._outbound_attempt_meta_by_attempt_id[aid] = context
    # A stale DB scan must recheck the synchronous pending registry after awaits.
    lookup = e.session_store.get_by_channel_id
    async def install(_channel):
        context['_action_claim'] = {'token': token, 'handler_active': True}
        return await lookup(_channel)
    monkeypatch.setattr(e.session_store, 'get_by_channel_id', install)
    await e._reconcile_outbound_action_claims()
    assert await store.list_attempt_action_owners()
    context.pop('_action_claim')
    monkeypatch.setattr(e.session_store, 'get_by_channel_id', lookup)
    await e._reconcile_outbound_action_claims()
    assert not await store.list_attempt_action_owners()
    assert 'action_owner' not in context


@pytest.mark.asyncio
@pytest.mark.parametrize('response', [{'id': 'late'}, {'status': 500, 'reason': 'fixture'}, {}])
async def test_late_originate_response_cannot_retarget_claimed_owner(tmp_path, monkeypatch, response):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db')); c, lead, aid = await attempted(store)
    meta = await store.get_active_attempt_runtime_context(aid)
    e = _make_engine(store=store, meta=meta)
    e._outbound_choose_endpoint = AsyncMock(return_value='Local/fixture@fixture')
    entered, release = asyncio.Event(), asyncio.Event()
    async def originate(*args, **kwargs):
        entered.set(); await asyncio.wait_for(release.wait(), 2);return response
    e.ari_client.originate_channel = AsyncMock(side_effect=originate)
    lead_row = (await store.list_leads(c['id']))['leads'][0]
    task = asyncio.create_task(e._outbound_originate_attempt(c, lead_row, aid))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        token = e._outbound_action_boot() + ':' + 'f' * 32
        assert await store.claim_machine_attempt(lead, aid, token, channel_id='actual-remap') == 'claimed'
        meta['action_owner'] = token;meta['channel_id'] = 'actual-remap'
        e._outbound_attempt_meta_by_channel_id.clear();e._outbound_attempt_meta_by_channel_id['actual-remap'] = meta
    finally:
        release.set();await asyncio.wait_for(task, 2)
    assert e._outbound_attempt_meta_by_attempt_id[aid] is meta
    assert e._outbound_attempt_meta_by_channel_id == {'actual-remap': meta}
    context = await store.get_active_attempt_runtime_context(aid)
    assert context['channel_id'] == 'actual-remap' and context['action_owner'] == token
    assert (await store.list_attempts(c['id']))['attempts'][0]['ended_at_utc'] is None

@pytest.mark.asyncio
async def test_committed_machine_claim_rejects_supported_cancel_api(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db'); store = OutboundStore(path); c, lead, aid = await attempted(store)
    assert await store.claim_machine_attempt(lead, aid, TOKEN, channel_id='actual') == 'claimed'
    app = FastAPI();app.include_router(outbound.router)
    monkeypatch.setattr(outbound, '_get_outbound_store', lambda: OutboundStore(path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://fixture.invalid') as api:
        result = await api.post(f'/outbound/leads/{lead}/cancel')
    assert result.status_code == 400
    assert (await store.get_active_attempt_runtime_context(aid))['action_owner'] == TOKEN


@pytest.mark.asyncio
async def test_stale_claimed_history_cannot_clear_replacement_token_or_maps(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db'); store = OutboundStore(path); c, lead, aid = await attempted(store)
    assert await store.admit_human_attempt(lead, aid, action_owner=TOKEN, channel_id='channel-1') == 'admitted'
    old = await store.get_active_attempt_runtime_context(aid)
    await store.release_attempt_action(aid, TOKEN)
    assert await store.admit_human_attempt(lead, aid, action_owner=OTHER, channel_id='replacement') == 'admitted'
    current = await store.get_active_attempt_runtime_context(aid)
    e = _make_engine(store=store, meta=current)
    session = CallSession('channel-1', 'channel-1', is_outbound=True, outbound_attempt_id=aid,
                          outbound_campaign_id=c['id'], outbound_lead_id=lead)
    session._outbound_action_owner = TOKEN;session._outbound_attempt_owner = old
    history = CallHistoryStore(path)
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', AsyncMock(return_value=history))
    before = (await store.list_leads(c['id']))['leads'][0]
    await e._persist_call_history(session, 'channel-1')
    assert (await store.list_leads(c['id']))['leads'][0] == before
    assert e._outbound_attempt_meta_by_attempt_id[aid] is current
    assert e._outbound_attempt_meta_by_channel_id['replacement'] is current
    assert (await store.get_active_attempt_runtime_context(aid))['action_owner'] == OTHER
    assert (await store.list_attempts(c['id']))['attempts'][0]['ended_at_utc'] is None


def test_action_owner_legacy_migration_is_mandatory_and_retryable(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'legacy.db')
    # A deployed schema predating this additive column, not a runtime corrupt row.
    with sqlite3.connect(path) as conn:
        for ddl in OutboundStore._CREATE_TABLES_SQL:
            conn.execute(ddl.replace('            action_owner TEXT,\n', ''))
    connect = OutboundStore._get_connection
    def denied_alter(self):
        conn = connect(self)
        conn.set_authorizer(lambda operation, *_: sqlite3.SQLITE_DENY if operation == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK)
        return conn
    monkeypatch.setattr(OutboundStore, '_get_connection', denied_alter)
    store = OutboundStore(path)
    assert not store._initialized and not store._enabled
    monkeypatch.setattr(OutboundStore, '_get_connection', connect)
    store._init_db()
    assert store._initialized and store._enabled
    with sqlite3.connect(path) as conn:
        assert {'agent_routing_method', 'action_owner'} <= {r[1] for r in conn.execute('PRAGMA table_info(outbound_attempts)')}

@pytest.mark.asyncio
@pytest.mark.parametrize('path_kind', ['configuration', 'error_response', 'missing_id'])
async def test_late_originate_terminal_write_cannot_overwrite_committed_action(tmp_path, monkeypatch, path_kind):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db'); store = OutboundStore(path); c, lead, aid = await attempted(store)
    peer = OutboundStore(path)
    meta = await store.get_active_attempt_runtime_context(aid)
    e = _make_engine(store=store, meta=meta)
    e._outbound_choose_endpoint = AsyncMock(return_value='Local/fixture@fixture')
    e.ari_client.originate_channel = AsyncMock(return_value={'status': 500} if path_kind == 'error_response' else {})
    if path_kind == 'configuration':c['voicemail_drop_enabled'] = 'invalid'
    entered, release = asyncio.Event(), asyncio.Event()
    finish = store.finish_attempt
    async def late_finish(*args, **kwargs):
        entered.set();await asyncio.wait_for(release.wait(), 2)
        return await finish(*args, **kwargs)
    monkeypatch.setattr(store, 'finish_attempt', late_finish)
    lead_row = (await store.list_leads(c['id']))['leads'][0]
    task = asyncio.create_task(e._outbound_originate_attempt(c, lead_row, aid))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert await peer.claim_machine_attempt(lead, aid, TOKEN, channel_id='actual') == 'claimed'
        assert await peer.finish_attempt(aid, outcome='voicemail_dropped', amd_status='MACHINE', expected_action_owner=TOKEN, only_if_unfinished=True) == 'committed'
        await peer.set_lead_state(lead, state='completed', last_outcome='voicemail_dropped')
        expected = (await peer.list_attempts(c['id']))['attempts'][0]
    finally:
        release.set()
        try:await asyncio.wait_for(task, 2)
        finally:
            if not task.done():
                task.cancel();await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 2)
    assert (await peer.list_attempts(c['id']))['attempts'][0] == expected
    assert (await peer.list_leads(c['id']))['leads'][0]['state'] == 'completed'

@pytest.mark.asyncio
@pytest.mark.parametrize('install_replacement', [False, True])
async def test_history_finish_cas_refusal_cannot_mutate_replacement_lead_or_owner(tmp_path, monkeypatch, install_replacement):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    path = str(tmp_path / 'calls.db')
    store, peer = OutboundStore(path), OutboundStore(path)
    c, lead, aid = await attempted(store)
    assert await store.admit_human_attempt(lead, aid, action_owner=TOKEN, channel_id='channel-1') == 'admitted'
    old = await store.get_active_attempt_runtime_context(aid)
    e = _make_engine(store=store, meta=old)
    session = CallSession('channel-1', 'channel-1', is_outbound=True, outbound_attempt_id=aid,
                          outbound_campaign_id=c['id'], outbound_lead_id=lead)
    session._outbound_action_owner = TOKEN
    session._outbound_attempt_owner = old
    await peer.release_attempt_action(aid, TOKEN)
    assert await peer.admit_human_attempt(lead, aid, action_owner=OTHER, channel_id='replacement') == 'admitted'
    replacement = await peer.get_active_attempt_runtime_context(aid)
    # RAM still identifies the old Session until the real terminal write occurs.
    assert e._outbound_attempt_meta_by_attempt_id[aid] is old
    before = (await peer.list_leads(c['id']))['leads'][0]
    finish = store.finish_attempt
    receipts = []
    async def observe_finish(*args, **kwargs):
        result = await finish(*args, **kwargs)
        receipts.append(result)
        assert kwargs['expected_action_owner'] == TOKEN
        if install_replacement:
            e._outbound_attempt_meta_by_attempt_id[aid] = replacement
            e._outbound_attempt_meta_by_channel_id.clear()
            e._outbound_attempt_meta_by_channel_id['replacement'] = replacement
        return result
    monkeypatch.setattr(store, 'finish_attempt', observe_finish)
    history = CallHistoryStore(path)
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', AsyncMock(return_value=history))
    await e._persist_call_history(session, 'channel-1')
    assert receipts == ['not_owner']
    assert (await peer.list_leads(c['id']))['leads'][0] == before
    assert (await peer.get_active_attempt_runtime_context(aid))['action_owner'] == OTHER
    assert (await peer.list_attempts(c['id']))['attempts'][0]['ended_at_utc'] is None
    if install_replacement:
        assert e._outbound_attempt_meta_by_attempt_id[aid] is replacement
        assert e._outbound_attempt_meta_by_channel_id == {'replacement': replacement}
    else:
        # Only the obsolete identity-owned duty is retired; durable peer is intact.
        assert not e._outbound_attempt_meta_by_attempt_id
        assert not e._outbound_attempt_meta_by_channel_id
    e.ari_client.hangup_channel.assert_not_awaited()
