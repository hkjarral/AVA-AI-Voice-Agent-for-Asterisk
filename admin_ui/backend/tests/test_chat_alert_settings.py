"""Operator-only CAS controls, safe fields and current runtime policy."""
import json
from dataclasses import replace
from unittest.mock import AsyncMock
import pytest
from fastapi import FastAPI,Depends
from fastapi.testclient import TestClient
from services.accounts import AccountStore
from services.principal import Principal,get_principal
from services.route_policy import enforce
from services import chat_alert_settings as settings,account_audit
from services import chat_alert_evaluator as evaluator,chat_alert_sources as sources,alerts
from services.chat_alert_conditions import Waiter

@pytest.fixture
def site(tmp_path,monkeypatch):
    root=tmp_path/'state';root.mkdir(mode=0o700);monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(root))
    import auth
    monkeypatch.setattr(auth,'USERS_PATH',str(tmp_path/'users.json'))
    monkeypatch.setattr(account_audit,'deliver_after_write',lambda _:None)
    store=AccountStore();user=store.create('operator','fixture-password','admin')
    actor=Principal('user',user.id,user.username,user.capabilities,True)
    monkeypatch.setattr(settings,'eligible_extensions',lambda:[{'id':'PJSIP/100','label':'PJSIP 100'}])
    return store,actor,root

def body(value):return {k:value[k] for k in ('enabled','thresholds','selected_extensions')}

def client(actor):
    from api.chat_alerts import router
    app=FastAPI(dependencies=[Depends(enforce)]);app.include_router(router,prefix='/api/chat')
    app.dependency_overrides[get_principal]=lambda:actor
    return TestClient(app)

def test_defaults_and_atomic_version_audit(site):
    store,actor,_=site
    initial=settings.view();assert initial['version']==1 and initial['selected_extensions']==[]
    assert initial['thresholds']['failure_count']==3 and initial['thresholds']['wait_hold']==60
    assert all(initial['enabled'].values()) and initial['daily_time'] == '09:00'
    value=body(initial);value['selected_extensions']=['PJSIP/100'];value['thresholds']['wait_hold']=90
    saved=settings.configure(value,expected=1,actor=actor)
    assert saved['version']==2 and settings.read()['thresholds']['wait_hold']==90
    with store.transaction() as db:
        rows=db.execute("SELECT changes FROM account_audit WHERE summary='Configured operator alert rules'").fetchall()
        assert len(rows)==1 and 'PJSIP/100' in rows[0][0]
    with pytest.raises(settings.Stale):settings.configure(value,expected=1,actor=actor)
    assert settings.configure(value,expected=2,actor=actor)['version']==2

@pytest.mark.parametrize('actor_kind,admin,grants',[('user',False,{'config.approve'}),('user',True,set()),('service',True,{'config.approve'}),('token',True,{'config.approve'})])
def test_operator_routes_refuse_non_admin_session_before_settings_read(site,actor_kind,admin,grants,monkeypatch):
    _,actor,_=site;spy=AsyncMock();monkeypatch.setattr(settings,'view',lambda:(_ for _ in ()).throw(AssertionError('read')))
    principal=replace(actor,kind=actor_kind,is_admin=admin,capabilities=frozenset(grants))
    api=client(principal)
    assert api.get('/api/chat/alert-settings').status_code==403
    assert api.put('/api/chat/alert-settings',json={}).status_code==403


def test_routes_redact_invalid_input_and_reject_stale_unknown_or_unwired(site):
    _,actor,_=site;api=client(actor)
    response=api.get('/api/chat/alert-settings');assert response.status_code==200 and response.headers['cache-control']=='no-store'
    original=response.json();value=body(original)
    planted='Bearer synthetic-private-secret-987654321'
    invalid={**value,'expected':1,'thresholds':{**value['thresholds'],'wait_hold':planted}}
    rejected=api.put('/api/chat/alert-settings',json=invalid);assert rejected.status_code==422 and planted not in rejected.text
    assert api.put('/api/chat/alert-settings',json={**value,'expected':0}).status_code==422
    assert api.put('/api/chat/alert-settings',json={**value,'expected':1,'selected_extensions':['PJSIP/9999999']}).status_code==422
    assert api.put('/api/chat/alert-settings',json={**value,'expected':1,'enabled':{**value['enabled'],'invalid_kind':True}}).status_code==422
    assert api.put('/api/chat/alert-settings',json={**value,'expected':1,'thresholds':{**value['thresholds'],'freshness':60}}).status_code==422
    changed={**value,'enabled':{**value['enabled'],'caller_waiting':False}}
    assert api.put('/api/chat/alert-settings',json={**changed,'expected':1}).status_code==200
    assert api.put('/api/chat/alert-settings',json={**value,'expected':1}).status_code==409


@pytest.mark.asyncio
async def test_runtime_honors_enablement_threshold_and_rotated_policy(site,monkeypatch):
    _,actor,_=site
    def batch(now):return sources.Batch((sources.Observation(Waiter(known=True,observed_at=float(now),subject='wait:opaque',reason='queue',start_at=0.,coverage_since=0.),'p1_queue'),),True,float(now))
    value=body(settings.view());value['thresholds']['wait_hold']=90
    settings.configure(value,expected=1,actor=actor)
    monkeypatch.setattr(sources,'collect',AsyncMock(side_effect=lambda **kw:batch(kw['now'])))
    await evaluator.evaluate(now=80.)
    assert evaluator.transitions()==[]
    await evaluator.evaluate(now=90.)
    assert len(evaluator.transitions())==1
    current=settings.view();value=body(current);value['enabled']['caller_waiting']=False
    settings.configure(value,expected=current['version'],actor=actor)
    # Even a complete absent queue snapshot cannot resolve a disabled kind.
    monkeypatch.setattr(sources,'collect',AsyncMock(return_value=sources.Batch((),True,100.)))
    await evaluator.evaluate(now=100.)
    assert len(evaluator.transitions())==1
    with alerts._db() as db:assert db.execute('SELECT state FROM alerts').fetchone()[0]=='open'


def test_missing_runtime_settings_database_is_not_created(tmp_path,monkeypatch):
    import auth
    monkeypatch.delenv('AAVA_ADMIN_STATE_DIR',raising=False);monkeypatch.setattr(auth,'USERS_PATH',str(tmp_path/'users.json'))
    assert settings.read()['version']==1 and not (tmp_path/'accounts.db').exists()


@pytest.mark.parametrize('key',['line_hold','offline_hold','recovery_hold','failure_count','failure_window','wait_hold','volume_min','volume_ratio','baseline_samples','repeat_count','repeat_window'])
def test_every_threshold_has_server_bounds_and_strict_types(site,key):
    _,actor,_=site;value=body(settings.view())
    for bad in (-1,True,float('inf')):
        with pytest.raises(ValueError):settings.OperatorThresholds(**{**value['thresholds'],key:bad})
    with pytest.raises(ValueError):settings.OperatorThresholds(**{**value['thresholds'],key:100001})


@pytest.mark.asyncio
async def test_policy_rotation_during_collection_defers_the_whole_batch(site,monkeypatch):
    _,actor,_=site
    async def changed(**kwargs):
        value=body(settings.view());value['enabled']['caller_waiting']=False
        settings.configure(value,expected=1,actor=actor)
        return sources.Batch((sources.Observation(Waiter(known=True,observed_at=100.,subject='wait:opaque',reason='queue',start_at=0.,coverage_since=0.),'p1_queue'),),True,100.)
    monkeypatch.setattr(sources,'collect',changed)
    await evaluator.evaluate(now=100.)
    assert evaluator.transitions()==[]


@pytest.mark.asyncio
async def test_only_selected_extension_is_projected_and_all_disabled_skips_observation(site,monkeypatch):
    from services.pbx_state import PBXState
    key=b'x'*32
    read=AsyncMock(return_value=PBXState(observed_at=100.,coverage={'state':'known','since':100.},live_channels=0,queued_callers=0,
        endpoints=[{'technology':'PJSIP','resource':str(n),'state':'offline','since':0.} for n in (100,101)]))
    monkeypatch.setattr(sources.PBXStateClient,'read',read)
    local=AsyncMock(return_value=({('PJSIP','100'),('PJSIP','101')},()))
    monkeypatch.setattr(sources,'_bounded_local',local)
    policy=settings.defaults();policy['selected_extensions']=['PJSIP/100']
    batch=await sources.collect(now=100.,key=key,policy=policy)
    endpoints=[o for o in batch.observations if o.driver=='configured_extension']
    assert len(endpoints)==1 and endpoints[0].evidence.subject==sources.reference(key,'extension','PJSIP/100')
    policy["selected_extensions"] = []
    policy["enabled"]["caller_waiting"] = False
    automatic = await sources.collect(now=100., key=key, policy=policy)
    assert {o.evidence.subject for o in automatic.observations if o.driver == "configured_extension"} == {
        sources.reference(key, "extension", endpoint) for endpoint in ("PJSIP/100", "PJSIP/101")
    }
    read.reset_mock();local.reset_mock();policy['enabled']={k:False for k in policy['enabled']}
    assert not (await sources.collect(now=100.,key=key,policy=policy)).observations
    read.assert_not_awaited();local.assert_not_awaited()


def test_unknown_eligibility_and_corrupt_saved_thresholds_fail_closed(site,monkeypatch):
    store,actor,_=site;value=body(settings.view());value['selected_extensions']=['PJSIP/100']
    monkeypatch.setattr(settings,'eligible_extensions',lambda:(_ for _ in ()).throw(settings.Unavailable()))
    assert not settings.view()['extensions_available']
    with pytest.raises(settings.Unavailable):settings.configure(value,expected=1,actor=actor)
    with store.transaction() as db:
        value['thresholds']['wait_hold']=0
        db.execute('UPDATE chat_alert_operator_settings SET document=?',(json.dumps(value),))
    with pytest.raises(settings.Unavailable):settings.read()


@pytest.mark.asyncio
async def test_edited_failure_window_reaches_actual_history_query(site,tmp_path,monkeypatch):
    from datetime import datetime,timezone
    from src.core.call_history import CallHistoryStore,CallRecord
    from agents_store import AgentsStore
    from services.pbx_state import PBXState
    _,actor,_=site
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'));monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(tmp_path/'history.db'))
    with AgentsStore() as db:db.create(display_name='Desk',slug='desk',provider='local',prompt='Help',greeting='Hi')
    history=CallHistoryStore(str(tmp_path/'history.db'))
    for n in range(3):
        await history.save(CallRecord(call_id='call-'+str(n),context_name='desk',routing_method='ai_agent',start_time=datetime.fromtimestamp(100+n,timezone.utc),end_time=datetime.fromtimestamp(101+n,timezone.utc),diagnostics_snapshot={'stage_events':{'v':1,'events':{},'errors':{'greeting':{'at_ms':10,'source':'provider','error_class':'authentication'}}}}))
    monkeypatch.setattr(sources,'_config',lambda:{})
    monkeypatch.setattr(sources.PBXStateClient,'read',AsyncMock(return_value=PBXState(coverage={'state':'unknown','since':500.})))
    await evaluator.evaluate(now=500.);assert evaluator.transitions()==[]
    value=body(settings.view());value['thresholds']['failure_window']=600
    settings.configure(value,expected=1,actor=actor)
    await evaluator.evaluate(now=510.)
    with alerts._db() as db:assert db.execute("SELECT state FROM alerts WHERE kind='agent_failing'").fetchone()[0]=='open'


def test_local_registration_monitor_and_checks_require_explicit_operator_choice(site, monkeypatch):
    from services import pbx_commands
    _, actor, _ = site
    monkeypatch.delenv("AAVA_PBX_REGISTRATION_READ_ENABLED", raising=False)
    api = client(actor)
    original = api.get("/api/chat/alert-settings").json()
    assert original["registration_reads"] is False
    assert not pbx_commands.registration_reads_enabled()
    update = {**body(original), "registration_reads": True, "expected": original["version"]}
    update["enabled"] = {**update["enabled"], "phone_line_down": True}
    assert api.put("/api/chat/alert-settings", json=update).status_code == 200
    assert pbx_commands.registration_reads_enabled()
    update.update(expected=2, registration_reads=False)
    # Subscribing to a line warning never grants access to local phone-system reads.
    assert api.put("/api/chat/alert-settings", json=update).status_code == 200
    assert not pbx_commands.registration_reads_enabled()
