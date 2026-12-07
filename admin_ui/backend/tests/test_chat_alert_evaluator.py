"""Durable real SQLite episodes, synthetic PBX/history, no live resources."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import asyncio,json,sqlite3
from unittest.mock import AsyncMock
import pytest
from services import alerts
from services.chat_alert_conditions import Line,Failures,Call,Callback
from services import chat_alert_evaluator as evaluator
from services import chat_alert_sources as sources
from services.pbx_state import PBXState

@pytest.fixture
def site(tmp_path,monkeypatch):
    root=tmp_path/'admin';root.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(root))
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'))
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(tmp_path/'history.db'))
    monkeypatch.setenv('CALL_HISTORY_ENABLED','true')
    from agents_store import AgentsStore
    with AgentsStore() as db:db.create(display_name='Desk',slug='desk',provider='local',prompt='Help',greeting='Hi',tools_json='["blind_transfer"]')
    monkeypatch.setattr(sources,'_config',lambda:{'tools':{'transfer':{'technology':'PJSIP','destinations':{'desk':{'type':'extension','target':'100'}}}}})
    return tmp_path

def line(t,state='bad'):
    return sources.Observation(Line(known=True,observed_at=float(t),subject='trunk:fixture',state=state,source='reachability'),'fixture')

def test_concurrent_opening_and_resolution_once_across_restart(site):
    for t in range(0,61,10):
        with ThreadPoolExecutor(4) as pool:list(pool.map(lambda _:evaluator.apply(sources.Batch((line(t),)),now=float(t)),range(4)))
    with alerts._db() as db:
        assert db.execute("SELECT count(*) FROM alerts WHERE kind='phone_line_down'").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM chat_alert_transitions WHERE phase='opened'").fetchone()[0]==1
    # New Python evaluation objects reload all timers from the same SQLite store.
    for t in range(70,131,10):evaluator.apply(sources.Batch((line(t,'good'),)),now=float(t))
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0]=='resolved'
        assert db.execute("SELECT count(*) FROM chat_alert_transitions WHERE phase='resolved'").fetchone()[0]==1
    assert len(evaluator.transitions())==2

def test_unknown_does_not_resolve_and_known_absence_only_ends_queue(site):
    for t in range(0,61,10):evaluator.apply(sources.Batch((line(t),)),now=float(t))
    evaluator.apply(sources.Batch(()),now=70.)
    with alerts._db() as db:assert db.execute('SELECT state FROM alerts').fetchone()[0]=='open'
    assert len(evaluator.transitions())==1

@pytest.mark.asyncio
async def test_real_history_stage_evidence_callback_and_opaque_subjects(site,monkeypatch):
    from src.core.call_history import CallHistoryStore,CallRecord
    history=CallHistoryStore(str(site/'history.db'))
    bad={'stage_events':{'v':1,'events':{},'errors':{'greeting':{'at_ms':10,'source':'provider','error_class':'authentication'}}}}
    ids=[]
    for n in range(3):
        record=CallRecord(call_id='private-call-'+str(n),caller_number='+15551234567',caller_name='Private Visitor',context_name='desk',routing_method='ai_agent',start_time=datetime.fromtimestamp(100+n,timezone.utc),end_time=datetime.fromtimestamp(101+n,timezone.utc),outcome='error',diagnostics_snapshot=bad)
        assert await history.save(record);ids.append(record.id)
    with sqlite3.connect(site/'history.db') as db:
        db.execute("INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,kind,origin) VALUES(?,?,?,?,?,1,0,?,?,1,'call_back','agent')",('note-private',ids[0],'owner','Private Author','Private callback text','1970-01-01T00:01:50+00:00','1970-01-01T00:01:50+00:00'))
    monkeypatch.setattr(sources.PBXStateClient,'read',AsyncMock(return_value=PBXState(coverage={'state':'unknown','since':100.})))
    await evaluator.evaluate(now=110.)
    with alerts._db() as db:
        assert {r[0] for r in db.execute('SELECT kind FROM alerts')}=={'agent_failing','callback_requested'}
        text=' '.join(str(tuple(r)) for r in db.execute('SELECT * FROM alerts'))
        assert all(s not in text for s in ('15551234567','Private','private-call','note-private'))
        # Legacy Home evaluator cannot duplicate or resolve the newly owned rule.
    claim=alerts._claim(120.)
    alerts._apply(claim,alerts.Facts(agents={'desk':{'failed':0,'unknown':0}}),120.)
    with alerts._db() as db:assert db.execute("SELECT state FROM alerts WHERE kind='agent_failing'").fetchone()[0]=='open'
    good={'stage_events':{'v':1,'events':{'greeting_audio_first_sent':{'at_ms':10,'source':'engine'}}}}
    assert await history.save(CallRecord(call_id='new-positive',context_name='desk',routing_method='ai_agent',start_time=datetime.fromtimestamp(115,timezone.utc),end_time=datetime.fromtimestamp(116,timezone.utc),diagnostics_snapshot=good))
    with sqlite3.connect(site/'history.db') as db:db.execute("UPDATE call_notes SET done=1,done_by='Synthetic operator',done_by_id='fixture',done_at='1970-01-01T00:01:59+00:00' WHERE id='note-private'")
    await evaluator.evaluate(now=120.)
    with alerts._db() as db:
        assert all(r[0]=='resolved' for r in db.execute('SELECT state FROM alerts'))
        assert db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0]==4

@pytest.mark.asyncio
async def test_p1_queue_wait_and_configured_extension_transitions(site,monkeypatch):
    def snapshot(t,state,queue=True,wait=70.):
        return PBXState(observed_at=float(t),coverage={'state':'known','since':float(t)},live_channels=1,queued_callers=int(queue),endpoints=[{'technology':'PJSIP','resource':'100','state':state,'since':float(t)}],queues=[{'channel_id':'private-leg','queue':'Private Queue','state':'known','wait_seconds':wait}] if queue else [])
    from services import chat_alert_settings
    policy=chat_alert_settings.defaults();policy['selected_extensions']=['PJSIP/100']
    monkeypatch.setattr(chat_alert_settings,'read',lambda:policy)
    read=AsyncMock(return_value=snapshot(0,'online',False));monkeypatch.setattr(sources.PBXStateClient,'read',read)
    await evaluator.evaluate(now=0.)
    for t in range(10,81,10):
        read.return_value=snapshot(t,'offline',True,min(float(t),70.));await evaluator.evaluate(now=float(t))
    with alerts._db() as db:
        assert {r[0] for r in db.execute('SELECT kind FROM alerts')}=={'caller_waiting','extension_offline'}
        assert 'Private' not in str([tuple(r) for r in db.execute('SELECT * FROM alerts')])
    read.return_value=PBXState(coverage={'state':'unknown','since':90.});await evaluator.evaluate(now=90.)
    assert len(evaluator.transitions())==2
    read.return_value=snapshot(100,'online',False);await evaluator.evaluate(now=100.)
    with alerts._db() as db:assert db.execute("SELECT state FROM alerts WHERE kind='caller_waiting'").fetchone()[0]=='resolved'


def test_separate_python_workers_commit_one_transition(site):
    import subprocess,sys
    for t in range(0,60,10):evaluator.apply(sources.Batch((line(t),)),now=float(t))
    script="""from services import chat_alert_evaluator as e,chat_alert_sources as s
from services.chat_alert_conditions import Line
e.apply(s.Batch((s.Observation(Line(known=True,observed_at=60.,subject='trunk:fixture',state='bad',source='reachability'),'fixture'),)),now=60.)
"""
    with ThreadPoolExecutor(3) as pool:
        results=list(pool.map(lambda _:subprocess.run([sys.executable,'-c',script],capture_output=True,timeout=8),range(3)))
    assert all(p.returncode==0 for p in results)
    assert len(evaluator.transitions())==1


def test_stale_queue_snapshot_never_resolves_known_waiter(site):
    from services.chat_alert_conditions import Waiter
    waiter=Waiter(known=True,observed_at=100.,subject='wait:opaque',reason='queue',start_at=0.,coverage_since=0.)
    evaluator.apply(sources.Batch((sources.Observation(waiter,'p1_queue'),),True,100.),now=100.)
    evaluator.apply(sources.Batch((),True,100.),now=120.)
    with alerts._db() as db:assert db.execute('SELECT state FROM alerts').fetchone()[0]=='open'
    evaluator.apply(sources.Batch((),True,120.),now=120.)
    assert [r['phase'] for r in evaluator.transitions()]==['opened','resolved']


def test_full_failure_window_recovers_then_never_reopens_from_same_old_calls(site):
    rows=tuple(Call(id='call:'+str(n),stage='greeting',at=100.+n,outcome='failed',verified=True) for n in range(3))
    signal=Failures(known=True,observed_at=110.,subject='desk',calls=rows)
    evaluator.apply(sources.Batch((sources.Observation(signal,'history_agent'),)),now=110.)
    good=Call(id='call:good',stage='greeting',at=115.,outcome='succeeded',verified=True)
    signal=signal.model_copy(update={'observed_at':120.,'calls':rows+(good,)})
    for now in (120.,130.,140.):evaluator.apply(sources.Batch((sources.Observation(signal.model_copy(update={'observed_at':now}),'history_agent'),)),now=now)
    with alerts._db() as db:
        assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==1
        assert db.execute('SELECT state FROM alerts').fetchone()[0]=='resolved'
    assert len(evaluator.transitions())==2


def test_existing_legacy_episode_adopted_without_duplicate_open_notice(site):
    with alerts._db() as db:alerts._episode(db,'agent_failing','desk',True,100.)
    signal=Failures(known=True,observed_at=110.,subject='desk',calls=tuple(Call(id='call:'+str(n),at=100.+n,stage='greeting',outcome='failed',verified=True) for n in range(3)))
    evaluator.apply(sources.Batch((sources.Observation(signal,'history_agent'),)),now=110.)
    with alerts._db() as db:assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==1
    assert evaluator.transitions()==[]


def test_missing_history_mount_is_not_created_and_cannot_invent_stages(site):
    evaluator.initialize()
    key=evaluator._key()
    targets,history=sources._local(100.,key)
    assert not (site/'history.db').exists()
    assert not history


def test_lost_private_identity_key_fails_closed(site):
    evaluator.apply(sources.Batch((line(0),)),now=0.)
    with alerts._db() as db:db.execute("DELETE FROM chat_alert_meta WHERE name='private_key'")
    with pytest.raises(ValueError,match='identity state unavailable'):evaluator._key()


@pytest.mark.asyncio
async def test_generic_transfer_failure_or_request_is_not_unanswered(site,monkeypatch):
    from src.core.call_history import CallHistoryStore,CallRecord
    history=CallHistoryStore(str(site/'history.db'))
    for index,state in enumerate(('requested','failed','pbx_accepted','answered')):
        transfer={'state':state,'source':'asterisk','kind':'extension','attempt':index+1,'at_ms':10,'evidence':'Private arbitrary text says no answer'}
        await history.save(CallRecord(call_id='transfer-'+str(index),context_name='desk',routing_method='ai_agent',start_time=datetime.fromtimestamp(100,timezone.utc),end_time=datetime.fromtimestamp(101,timezone.utc),diagnostics_snapshot={'stage_events':{'v':1,'events':{},'transfer':transfer}}))
    key=evaluator._key();batch,_=sources._history(110.,sources._roster(),key)
    transfers=[o for o in batch if o.driver=='history_transfer']
    assert len(transfers)==1 and transfers[0].evidence.outcome=='answered'
    assert 'Private' not in str(batch)


@pytest.mark.asyncio
async def test_unknown_queue_duration_does_not_open_and_deleted_callback_does_not_resolve(site,monkeypatch):
    from services.chat_alert_conditions import Callback
    callback=Callback(known=True,observed_at=10.,subject='callback:opaque',source='agent_callback_note',completed=False)
    evaluator.apply(sources.Batch((sources.Observation(callback,'callback_note'),)),now=10.)
    snapshot=PBXState(observed_at=20.,coverage={'state':'known','since':20.},live_channels=1,queued_callers=1,queues=[{'channel_id':'private','queue':'Private','state':'known','wait_seconds':None}])
    monkeypatch.setattr(sources.PBXStateClient,'read',AsyncMock(return_value=snapshot))
    await evaluator.evaluate(now=20.)
    with alerts._db() as db:
        assert {r[0] for r in db.execute('SELECT kind FROM alerts')}=={'callback_requested'}
        assert db.execute('SELECT state FROM alerts').fetchone()[0]=='open'


def test_explicit_p2_handoff_preserves_public_m3_without_a_second_agent_owner(site):
    evaluator.initialize()
    claim=alerts._claim(100.)
    alerts._apply(claim,alerts.Facts(agents={'desk':{'failed':5,'unknown':0}}),100.)
    with alerts._db() as db:assert db.execute("SELECT count(*) FROM alerts WHERE kind='agent_failing'").fetchone()[0]==0


@pytest.mark.asyncio
async def test_stalled_read_has_one_bounded_worker_and_no_early_admission_release(site,monkeypatch):
    import threading
    entered,release=threading.Event(),threading.Event()
    def stalled(*args):entered.set();release.wait(3);return None,()
    monkeypatch.setattr(sources,'_local',stalled);monkeypatch.setattr(sources,'LOCAL_TIMEOUT',.02)
    try:
        assert await sources._bounded_local(10.,b'x'*32)==(None,())
        assert entered.is_set()
        assert await sources._bounded_local(10.,b'x'*32)==(None,())
        assert not sources._io.acquire(blocking=False)
    finally:
        release.set()
        for _ in range(100):
            if sources._io.acquire(blocking=False):sources._io.release();break
            await asyncio.sleep(.001)


@pytest.mark.asyncio
async def test_new_call_alerts_hidden_without_call_grant(site):
    signal=Callback(known=True,observed_at=10.,subject='callback:opaque',source='agent_callback_note',completed=False)
    evaluator.apply(sources.Batch((sources.Observation(signal,'callback_note'),)),now=10.)
    assert not await alerts.list_alerts(include_calls=False)
    assert not await alerts.list_alerts(include_calls=True), 'historical work belongs in History, not live Home alerts'


def test_older_but_still_fresh_queue_snapshot_cannot_resolve_newer_wait(site):
    from services.chat_alert_conditions import Waiter
    waiting=Waiter(known=True,observed_at=100.,subject='wait:opaque',reason='queue',start_at=0.,coverage_since=0.)
    evaluator.apply(sources.Batch((sources.Observation(waiting,'p1_queue'),),True,100.),now=100.)
    evaluator.apply(sources.Batch((),True,90.),now=100.)
    assert len(evaluator.transitions())==1
    with alerts._db() as db:assert db.execute('SELECT state FROM alerts').fetchone()[0]=='open'


@pytest.mark.asyncio
async def test_unavailable_alert_identity_state_does_not_prevent_admin_lifespan(site,monkeypatch):
    def unavailable():raise ValueError('private state unavailable')
    async def wait():await asyncio.Event().wait()
    monkeypatch.setattr(evaluator,'initialize',unavailable)
    monkeypatch.setattr(alerts,'periodic',wait)
    from api import live_status
    monkeypatch.setattr(live_status,'stop_probe_loop',AsyncMock())
    async with alerts.background():
        assert any(t.get_name()=='home-alert-evaluator' for t in asyncio.all_tasks())
        assert not any(t.get_name()=='pbx-alert-evaluator' for t in asyncio.all_tasks())


def test_process_death_between_episode_and_transition_rolls_back_both(site):
    import subprocess,sys
    for t in range(0,60,10):evaluator.apply(sources.Batch((line(t),)),now=float(t))
    script="""import os
from services import alerts,chat_alert_evaluator as e,chat_alert_sources as s
from services.chat_alert_conditions import Line
original=alerts._episode
def crash(*args,**kwargs):
 original(*args,**kwargs)
 os._exit(42)
alerts._episode=crash
e.apply(s.Batch((s.Observation(Line(known=True,observed_at=60.,subject='trunk:fixture',state='bad',source='reachability'),'fixture'),)),now=60.)
"""
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,timeout=8)
    assert result.returncode==42
    with alerts._db() as db:
        assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM chat_alert_transitions').fetchone()[0]==0
    evaluator.apply(sources.Batch((line(60),)),now=60.)
    assert len(evaluator.transitions())==1


@pytest.mark.asyncio
async def test_duplicate_history_record_rows_are_not_distinct_calls(site):
    from src.core.call_history import CallHistoryStore,CallRecord
    history=CallHistoryStore(str(site/'history.db'))
    for n in range(3):
        await history.save(CallRecord(call_id='original-'+str(n),context_name='desk',routing_method='ai_agent',start_time=datetime.fromtimestamp(100,timezone.utc),end_time=datetime.fromtimestamp(101,timezone.utc),diagnostics_snapshot={'stage_events':{'v':1,'events':{},'errors':{'greeting':{'at_ms':10,'source':'provider','error_class':'authentication'}}}}))
    with sqlite3.connect(site/'history.db') as db:db.execute("UPDATE call_records SET call_id='one-physical-call'")
    batch,_=sources._history(110.,sources._roster(),evaluator._key())
    evaluator.apply(sources.Batch(batch),now=110.)
    with alerts._db() as db:assert db.execute('SELECT count(*) FROM alerts').fetchone()[0]==0
