"""Offline Engine recovery scheduling and truthful outbound terminal results."""
import asyncio
import sqlite3
import threading
from unittest.mock import AsyncMock

import pytest

from src.core.call_history import CallHistoryStore
from src.core.models import CallSession
from src.core.outbound_store import OutboundStore
from src.engine import Engine
from tests.test_outbound_safety_net import _make_engine

TOKEN = 'a' * 32 + ':' + 'b' * 32


async def attempted(store, index=0, campaign=None):
    campaign = campaign or await store.create_campaign({
        'name': 'Synthetic Engine maintenance', 'default_context': 'sales',
        'agent_routing_method': 'ai_agent', 'consent_enabled': False,
        'voicemail_drop_enabled': False,
    })
    await store.import_leads_csv(campaign['id'], f'phone_number\n{97800 + index}\n'.encode())
    lead = (await store.lease_pending_leads(campaign['id'], limit=1))[0]
    attempt = await store.create_attempt(campaign['id'], lead['id'], context='sales')
    assert await store.mark_lead_dialing(lead['id'], attempt_id=attempt)
    await store.set_lead_state(lead['id'], state='amd_pending')
    await store.set_attempt_channel(attempt, f'fixture-{index}')
    return campaign, lead['id'], attempt


async def claimed(store, count):
    rows = []
    for index in range(count):
        c, lead, aid = await attempted(store, index)
        token = 'a' * 32 + ':' + f'{index:032x}'
        assert await store.claim_machine_attempt(lead, aid, token, channel_id=f'fixture-{index}') == 'claimed'
        rows.append((aid, f'fixture-{index}'))
    return sorted(rows)


async def close_tasks(*tasks):
    owned = [task for task in tasks if task is not None]
    for task in owned:
        if not task.done():
            task.cancel()
    await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), 2)


class DispatchReached(BaseException):
    pass


@pytest.mark.asyncio
async def test_foreign_claim_probe_cannot_delay_terminal_retry_or_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db'))
    await claimed(store, 3)
    c, lead, aid = await attempted(store, 99)
    meta = await store.get_active_attempt_runtime_context(aid)
    engine = _make_engine(store=store, meta=meta)
    owner = engine._remember_outbound_completion('fixture-99', aid, meta,
        result={'outcome': 'error', 'error_message': 'synthetic pending terminal'}, lead_state='failed')
    owner['completion_hangup_pending'] = False
    release, dispatched = asyncio.Event(), asyncio.Event()
    async def probe(*_args):
        await asyncio.wait_for(release.wait(), 1)
        return 'indeterminate', ''
    engine._read_outbound_channel_var_state = AsyncMock(side_effect=probe)
    async def list_running():
        dispatched.set()
        raise DispatchReached()
    monkeypatch.setattr(store, 'list_running_campaigns', list_running)
    real_sleep = asyncio.sleep
    async def first_tick(_seconds):
        await real_sleep(0)
    monkeypatch.setattr('src.engine.asyncio.sleep', first_tick)
    task = asyncio.create_task(engine._outbound_scheduler_loop())
    try:
        await asyncio.wait_for(dispatched.wait(), .25)
        with pytest.raises(DispatchReached):
            await asyncio.wait_for(task, 1)
        row = (await store.list_attempts(c['id']))['attempts'][0]
        assert row['ended_at_utc'] and row['outcome'] == 'error'
        engine._read_outbound_channel_var_state.assert_not_awaited()
    finally:
        release.set()
        await close_tasks(task)


@pytest.mark.asyncio
async def test_one_maintenance_owner_keeps_dispatch_free_and_stops_held_probe(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db'))
    await claimed(store, 1)
    engine = _make_engine(store=store, meta={})
    entered, release = asyncio.Event(), asyncio.Event()
    async def probe(*_args):
        entered.set()
        await asyncio.wait_for(release.wait(), 1)
        return 'indeterminate', ''
    engine._read_outbound_channel_var_state = AsyncMock(side_effect=probe)
    task = engine._start_outbound_maintenance()
    try:
        assert engine._start_outbound_maintenance() is task
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(engine._outbound_cleanup_stale_attempts(), .25)
        assert not task.done()
        # A direct overlapping pass cannot submit a second page/probe.
        await asyncio.wait_for(engine._reconcile_outbound_action_claims(), .25)
        assert engine._read_outbound_channel_var_state.await_count == 1
        await asyncio.wait_for(engine._stop_outbound_maintenance(), 1)
        assert task.done() and task.cancelled()
        assert engine._outbound_maintenance_task is None
        assert not engine._outbound_reconciliation_busy
        assert len(await store.list_attempt_action_owners()) == 1
    finally:
        release.set()
        await close_tasks(task)


@pytest.mark.asyncio
async def test_recovery_pages_are_bounded_and_wrap_past_uncertain_claims(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db'))
    expected = await claimed(store, 15)
    engine = _make_engine(store=store, meta={})
    engine._read_outbound_channel_var_state = AsyncMock(return_value=('indeterminate', ''))
    await engine._reconcile_outbound_action_claims()
    assert engine._read_outbound_channel_var_state.await_count == 8
    assert engine._outbound_action_recovery_cursor == expected[7][0]
    await engine._reconcile_outbound_action_claims()
    assert engine._read_outbound_channel_var_state.await_count == 15
    assert engine._outbound_action_recovery_cursor == expected[-1][0]
    await engine._reconcile_outbound_action_claims()
    assert engine._outbound_action_recovery_cursor == expected[7][0]
    channels = [call.args[0] for call in engine._read_outbound_channel_var_state.await_args_list]
    assert channels[:15] == [channel for _aid, channel in expected]
    assert channels[15:] == [channel for _aid, channel in expected[:8]]
    assert len(await store.list_attempt_action_owners()) == 15


@pytest.mark.asyncio
async def test_probe_time_budget_advances_cursor_after_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db'))
    expected = await claimed(store, 3)
    engine = _make_engine(store=store, meta={})
    hold = asyncio.Event()
    async def held_probe(*_args):
        await hold.wait()
        return 'indeterminate', ''
    engine._read_outbound_channel_var_state = AsyncMock(side_effect=held_probe)
    try:
        for index in range(2):
            await asyncio.wait_for(engine._reconcile_outbound_action_claims(probe_budget_seconds=.02), .25)
            assert engine._outbound_action_recovery_cursor == expected[index][0]
        assert engine._read_outbound_channel_var_state.await_count == 2
        assert len(await store.list_attempt_action_owners()) == 3
    finally:
        hold.set()


def legacy_store_with_failed_migration(tmp_path, monkeypatch):
    import src.core.outbound_store as module
    from src.core.oneshot_jobs import create_tables
    path = str(tmp_path / 'legacy.db')
    with sqlite3.connect(path) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        for ddl in OutboundStore._CREATE_TABLES_SQL:
            conn.execute(ddl.replace('            action_owner TEXT,\n', ''))
        create_tables(conn)
    monkeypatch.setattr(module, '_SCHEMA_INIT_BUSY_TIMEOUT_MS', 10)
    monkeypatch.setattr(module, '_SCHEMA_INIT_RETRY_DELAY_SECONDS', 0)
    writer = sqlite3.connect(path)
    try:
        writer.execute('BEGIN IMMEDIATE')
        store = OutboundStore(path)
        assert not store._initialized and not store._enabled
        assert store._configured_enabled
        assert store._db_path == path
    finally:
        writer.rollback()
        writer.close()
    return store


@pytest.mark.asyncio
async def test_cancelled_readiness_waiter_retains_one_worker_until_shutdown(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = legacy_store_with_failed_migration(tmp_path, monkeypatch)
    engine = _make_engine(store=store, meta={})
    entered, release = threading.Event(), threading.Event()
    initialize = store._init_db
    calls = []
    def blocked_initialize():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(2)
        initialize()
    monkeypatch.setattr(store, '_init_db', blocked_initialize)
    first = asyncio.create_task(engine._retry_outbound_store_initialization())
    second = stopped = None
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        worker = engine._outbound_store_recovery_task
        second = asyncio.create_task(engine._retry_outbound_store_initialization())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, 1)
        assert not worker.done() and engine._outbound_store_recovery_task is worker
        assert calls == [calls[0]] and calls[0] != threading.get_ident()
        stopped = asyncio.create_task(engine._stop_outbound_maintenance())
        await asyncio.sleep(0)
        assert not stopped.done()
        with monkeypatch.context() as guard:
            leasing_work = AsyncMock(side_effect=AssertionError('unready Store submitted leasing work'))
            guard.setattr(store, '_run', leasing_work)
            assert await asyncio.wait_for(store.lease_pending_leads('missing', limit=1), .25) == []
            leasing_work.assert_not_awaited()
        release.set()
        assert await asyncio.wait_for(second, 1)
        await asyncio.wait_for(stopped, 1)
        assert engine.outbound_store is store and store._initialized and store._enabled
        assert len(calls) == 1
        campaign = await store.create_campaign({'name': 'Synthetic recovered Store', 'voicemail_drop_enabled': False})
        await store.set_campaign_status(campaign['id'], 'running')
        assert len(await store.list_running_campaigns()) == 1
    finally:
        release.set()
        worker = getattr(engine, '_outbound_store_recovery_task', None)
        if worker is not None:
            await asyncio.wait_for(asyncio.shield(worker), 2)
        await close_tasks(first, second, stopped)


@pytest.mark.asyncio
async def test_maintenance_retries_same_store_with_backoff_when_no_campaign_can_dial(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = legacy_store_with_failed_migration(tmp_path, monkeypatch)
    engine = _make_engine(store=store, meta={})
    initialize = store._init_db
    calls, delays = [], []
    class EndPass(BaseException):
        pass
    def recover_after_two_failures():
        calls.append(threading.get_ident())
        if len(calls) >= 3:
            initialize()
    monkeypatch.setattr(store, '_init_db', recover_after_two_failures)
    real_sleep = asyncio.sleep
    async def controlled_sleep(seconds):
        delays.append(seconds)
        await real_sleep(0)
    monkeypatch.setattr('src.engine.asyncio.sleep', controlled_sleep)
    async def reconciled():
        raise EndPass()
    engine._reconcile_outbound_action_claims = reconciled
    task = asyncio.create_task(engine._outbound_maintenance_loop())
    try:
        with pytest.raises(EndPass):
            await asyncio.wait_for(task, 1)
        assert delays == [1.0, 2.0]
        assert len(calls) == 3 and all(thread != threading.get_ident() for thread in calls)
        assert engine.outbound_store is store and store._initialized
    finally:
        await close_tasks(task, getattr(engine, '_outbound_store_recovery_task', None))


@pytest.mark.asyncio
async def test_configured_disabled_store_never_submits_schema_retry(tmp_path, monkeypatch):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'false')
    path = tmp_path / 'disabled.db'
    store = OutboundStore(str(path))
    engine = _make_engine(store=store, meta={})
    store._init_db = lambda: pytest.fail('configured-disabled Store retried')
    assert not await engine._retry_outbound_store_initialization()
    assert not hasattr(engine, '_outbound_store_recovery_task')
    assert not path.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,expected', [('healthy', 'answered_human'), ('error', 'error'), ('transfer', 'transferred'), ('no_input', 'no_input_timeout')])
@pytest.mark.parametrize('history_state', ['saved', 'false', 'raise', 'disabled', 'getter_error'])
async def test_outbound_result_is_independent_of_history_link(tmp_path, monkeypatch, kind, expected, history_state):
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    store = OutboundStore(str(tmp_path / 'calls.db'))
    c, lead, aid = await attempted(store)
    assert await store.admit_human_attempt(lead, aid, action_owner=TOKEN, channel_id='fixture-0') == 'admitted'
    meta = await store.get_active_attempt_runtime_context(aid)
    engine = _make_engine(store=store, meta=meta)
    engine._outbound_attempt_amd[aid] = {'amd_status': 'HUMAN', 'amd_cause': 'HUMAN', 'consent_result': 'skipped'}
    session = CallSession('fixture-0', 'fixture-0', is_outbound=True, outbound_attempt_id=aid,
                          outbound_campaign_id=c['id'], outbound_lead_id=lead, context_name='sales', provider_name='fixture')
    session._outbound_action_owner = TOKEN
    session._outbound_attempt_owner = meta
    session.conversation_history = [{'role': 'user', 'content': 'Synthetic conversation'}]
    if kind == 'error':
        session.error_message = 'synthetic provider failure'
    elif kind == 'transfer':
        session.transfer_active = True
    elif kind == 'no_input':
        session.call_outcome = 'no_input_timeout'
    history = CallHistoryStore(str(tmp_path / 'calls.db'))
    if history_state == 'false':
        history.save = AsyncMock(return_value=False)
    elif history_state == 'raise':
        history.save = AsyncMock(side_effect=RuntimeError('synthetic history failure'))
    elif history_state == 'disabled':
        history._enabled = False
    getter = AsyncMock(return_value=history)
    if history_state == 'getter_error':
        getter.side_effect = RuntimeError('synthetic History getter failure')
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', getter)
    await engine._persist_call_history(session, 'fixture-0')
    row = (await store.list_attempts(c['id']))['attempts'][0]
    saved_lead = (await store.list_leads(c['id']))['leads'][0]
    assert row['outcome'] == expected and row['ended_at_utc']
    assert saved_lead['state'] == ('failed' if kind == 'error' else 'completed')
    assert row['amd_status'] == 'HUMAN' and row['consent_result'] == 'skipped'
    assert row['context'] == 'sales' and row['provider'] == 'fixture'
    assert row['error_message'] == ('synthetic provider failure' if kind == 'error' else None)
    if history_state == 'saved':
        record = await history.get_by_call_id(getattr(session, 'history_call_id', None) or 'fixture-0')
        assert record is not None
        assert row['call_history_call_id'] == record.id
    else:
        assert row['call_history_call_id'] is None
    assert not await store.list_attempt_action_owners()
    assert not engine._outbound_attempt_meta_by_attempt_id
