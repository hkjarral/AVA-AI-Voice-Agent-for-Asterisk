"""Never forward raw runtime IDs/config through public Admin status surfaces."""
from copy import deepcopy
import json
import pytest
from services.principal import Principal

ADMIN=Principal('user','fixture','Operator',frozenset({'config.read','calls.read'}),True)
LIMITED=Principal('user','fixture-reader','Reader',frozenset({'config.read'}),False)


def sample():
    return {'active_calls':2,'active_agent_calls':1,'sessions':[{'call_id':'PRIVATE-CHANNEL','caller':'PRIVATE-CALLER'}],
            'topology_sessions':[{'reference':'1234567890abcdef','agent_slug':'sales','effective_route':{'kind':'provider','provider_instance':'blue','provider_kind':'google_live','pipeline_name':None,'components':{},'mode':'full_agent'},'routing_method':'ai_agent','started_at':'2026-11-26T12:00:00Z','observed_at':'2026-11-26T12:00:01Z','status':'connected','conversation_state':'listening','private':'PRIVATE-CONFIG'}],
            'topology_agent_counts':[{'agent_slug':'sales','count':1}], 'topology_sessions_truncated':False}


def test_projection_allows_refs_only_with_call_grant_and_strips_unknown_fields(monkeypatch):
    from services import topology
    monkeypatch.setattr(topology,'agent_names',lambda:{'sales':'Sales'})
    allowed=topology.session_details(sample(),include_calls=True,names={'sales':'Sales'})
    assert allowed['active_calls']==1
    assert allowed['topology_sessions'][0]['agent_name']=='Sales'
    assert allowed['topology_sessions'][0]['reference']=='1234567890abcdef'
    assert 'PRIVATE' not in json.dumps(allowed)
    limited=topology.session_details(sample(),include_calls=False,names={'sales':'Sales'})
    assert limited['topology_agent_counts']==[{'agent_slug':'sales','agent_name':'Sales','count':1}]
    assert 'reference' not in json.dumps(limited) and 'sessions' not in limited


def test_legacy_internal_stats_are_not_reconstructed_as_public_sessions():
    from services import topology
    result=topology.session_details({'sessions':[{'call_id':'PRIVATE-CHANNEL'}],'active_calls':1},include_calls=True)
    assert result['topology_available'] is False
    assert result['topology_sessions']==[] and result['active_calls']==1
    assert result['count_scope']=='all_sessions_legacy'
    assert 'PRIVATE' not in json.dumps(result)


@pytest.mark.asyncio
async def test_live_status_and_stream_project_sessions_and_keep_safe_freshness(monkeypatch):
    from api import live_status
    from services import topology
    from unittest.mock import AsyncMock
    monkeypatch.setattr(topology,'agent_names',lambda:{'sales':'Sales'})
    snapshot={'generated_at':'2026-11-26T12:00:01Z','summary':{'state':'ready'},'components':{
        'sessions':{'state':'ready','freshness':'fresh','age_seconds':1,'updated_at':'2026-11-26T12:00:00Z','details':sample()},
        'metrics':{'state':'ready','freshness':'fresh','age_seconds':1,'metrics':{'PRIVATE':'HOST-DATA'}}}}
    monkeypatch.setattr(live_status,'get_live_status',AsyncMock(return_value=deepcopy(snapshot)))
    allowed=await live_status.read_live_status(ADMIN)
    assert 'PRIVATE-CHANNEL' not in json.dumps(allowed)
    limited=await live_status.read_live_status(LIMITED)
    assert limited['components']['sessions']['freshness']=='fresh'
    assert limited['components']['sessions']['age_seconds']==1
    assert 'reference' not in json.dumps(limited) and 'HOST-DATA' not in json.dumps(limited)
    assert limited['generated_at']=='2026-11-26T12:00:01+00:00'


@pytest.mark.asyncio
@pytest.mark.parametrize('capabilities',[frozenset(),frozenset({'calls.read'})])
async def test_authenticated_stream_without_config_grant_keeps_states_only(monkeypatch,capabilities):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from api import live_status
    from services.status_hub import StatusHub,component
    actor=Principal('user','fixture-limited','Limited',capabilities,False)
    hub=StatusHub()
    await hub.upsert_components({'sessions':component(state='ready',summary='private',details=sample())})
    monkeypatch.setattr(live_status,'status_hub',hub)
    monkeypatch.setattr(live_status,'_ensure_probe_loop',lambda:None)
    monkeypatch.setattr(live_status,'stream_principal',AsyncMock(return_value=actor))
    request=SimpleNamespace(is_disconnected=AsyncMock(side_effect=[False,True]))
    response=await live_status.stream_live_status(request,actor)
    chunks=[chunk async for chunk in response.body_iterator]
    body=''.join(chunks)
    assert 'reference' not in body and 'agent_slug' not in body and 'active_calls' not in body
    assert 'topology_agent_counts' not in body and 'PRIVATE' not in body
    assert '"state":"ready"' in body


@pytest.mark.asyncio
async def test_concurrent_public_reads_share_offloop_name_lookup(monkeypatch,tmp_path):
    import asyncio
    import threading
    import time
    from services import topology,dashboard
    from services import connection_check
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'))
    (tmp_path/'agents.db').write_bytes(b'synthetic-identity')
    calls=[]
    main_thread=threading.get_ident()
    def roster():
        calls.append(threading.get_ident())
        time.sleep(.02)
        return [{'slug':'sales','display_name':'Sales'}]
    monkeypatch.setattr(dashboard,'_roster',roster)
    snapshot={'components':{'sessions':{'state':'ready','details':sample()}}}
    try:
        results=await asyncio.gather(*(topology.public_snapshot_for(snapshot,ADMIN) for _ in range(8)))
        assert len(calls)==1 and calls[0]!=main_thread
        assert all(result['components']['sessions']['details']['topology_sessions'][0]['agent_name']=='Sales' for result in results)
        await topology.public_snapshot_for(snapshot,ADMIN)
        assert len(calls)==1  # Bounded completed-name cache, not per-subscriber DB fanout.
        (tmp_path/'agents.db-wal').write_bytes(b'new-roster-generation')
        await topology.public_snapshot_for(snapshot,ADMIN)
        assert len(calls)==2  # SQLite WAL writes invalidate current-name joins.
    finally:
        await connection_check.stop_cached_checks()


@pytest.mark.parametrize('stats,scope,count',[
    ({'active_calls':3},'all_sessions_legacy',3),
    ({'active_calls':3,'active_agent_calls':2},'ordinary_agent_calls',2),
    ({'active_calls':-1},'unknown',None),
])
def test_legacy_counts_survive_all_live_status_projection_stages(stats,scope,count):
    from services import topology
    from api import live_status
    # The compatibility endpoint, probe normalization and public status each
    # project sessions. Empty unavailable arrays must never become observed zero.
    endpoint=topology.session_details({**stats,'reachable':True},include_calls=True)
    normalized=live_status.normalize_probe_results({'sessions':endpoint})
    output=topology.public_snapshot({'components':normalized},ADMIN)
    details=output['components']['sessions']['details']
    assert details['topology_available'] is False
    assert details['active_calls']==count and details['count_scope']==scope
    assert details['topology_sessions']==[]
    pushed=live_status.normalize_push_payload({'components':{'sessions':{'state':'ready','summary':'Legacy','details':stats}}})
    assert topology.public_snapshot({'components':pushed},ADMIN)['components']['sessions']['details']==details | {'reachable':None}


@pytest.mark.asyncio
async def test_real_engine_hybrid_dto_survives_probe_and_public_allowlists():
    from src.core.models import CallSession,EffectiveRoute
    from src.core.session_store import SessionStore
    from api import live_status
    from services import topology
    store=SessionStore()
    session=CallSession(call_id='PRIVATE-channel',caller_channel_id='PRIVATE-channel')
    session.agent_slug='sales'
    session.effective_route=EffectiveRoute(kind='pipeline',pipeline_name='actual',components=(('stt','recognition'),('llm','reasoning'),('tts','speech')),local_components=('stt','tts'),mode='hybrid')
    await store.upsert_call(session)
    stats=await store.get_session_stats()
    normalized=live_status.normalize_probe_results({'sessions':{**stats,'reachable':True}})
    output=topology.public_snapshot({'components':normalized},ADMIN,names={'sales':'Sales'})
    details=output['components']['sessions']['details']
    assert details['active_calls']==1 and details['count_scope']=='ordinary_agent_calls'
    assert details['topology_sessions'][0]['effective_route']['local_components']==['stt','tts']
    assert details['topology_sessions'][0]['agent_name']=='Sales'
    assert 'PRIVATE' not in json.dumps(output)


@pytest.mark.asyncio
async def test_cancelled_reader_does_not_cancel_shared_name_read_or_cache_failure(monkeypatch,tmp_path):
    import asyncio
    import threading
    from services import topology,dashboard,connection_check
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'))
    monkeypatch.setattr(topology,'_names_cache',None)
    entered=threading.Event()
    release=threading.Event()
    calls=[]
    def roster():
        calls.append(True)
        entered.set()
        release.wait(2)
        return [{'slug':'sales','display_name':'Sales'}]
    monkeypatch.setattr(dashboard,'_roster',roster)
    snapshot={'components':{'sessions':{'state':'ready','details':sample()}}}
    try:
        first=asyncio.create_task(topology.public_snapshot_for(snapshot,ADMIN))
        assert await asyncio.to_thread(entered.wait,1)
        second=asyncio.create_task(topology.public_snapshot_for(snapshot,ADMIN))
        first.cancel()
        with pytest.raises(asyncio.CancelledError): await first
        release.set()
        assert (await second)['components']['sessions']['details']['topology_sessions'][0]['agent_name']=='Sales'
        assert len(calls)==1
        monkeypatch.setattr(topology,'_names_cache',None)
        monkeypatch.setattr(dashboard,'_roster',lambda:(_ for _ in ()).throw(OSError('synthetic')))
        assert topology.agent_names()=={}
        monkeypatch.setattr(dashboard,'_roster',lambda:[{'slug':'sales','display_name':'Recovered'}])
        assert topology.agent_names()=={'sales':'Recovered'}
    finally:
        release.set()
        await connection_check.stop_cached_checks()


@pytest.mark.asyncio
@pytest.mark.parametrize('route,roles,local',[
    (dict(kind='provider',provider_instance='onsite',provider_kind='local',mode='full_agent'),
     {'stt':'local','llm':'local','tts':'local'},['stt','llm','tts']),
    (dict(kind='provider',provider_instance='blue',provider_kind='google_live',mode='full_agent'),
     {'stt':'provider','llm':'provider','tts':'provider'},[]),
    (dict(kind='pipeline',pipeline_name='mixed',components=(('stt','a'),('llm','b'),('tts','c')),local_components=('llm',),mode='hybrid'),
     {'stt':'cloud','llm':'local','tts':'cloud'},['llm']),
])
async def test_activity_fields_pass_through_and_local_components_follow_route_roles(route,roles,local):
    from src.core.models import CallSession,EffectiveRoute
    from src.core.session_store import SessionStore
    from api import live_status
    from services import topology
    store=SessionStore()
    session=CallSession(call_id='PRIVATE-channel',caller_channel_id='PRIVATE-channel',conversation_state='processing')
    session.agent_slug='sales'
    session.effective_route=EffectiveRoute(**route)
    session.transcript.append('caller','PRIVATE spoken text')
    await store.upsert_call(session)
    stats=await store.get_session_stats(3)
    normalized=live_status.normalize_probe_results({'sessions':{**stats,'reachable':True}})
    details=topology.public_snapshot({'components':normalized},ADMIN,names={'sales':'Sales'})['components']['sessions']['details']
    assert (details['pbx_observed_channels'],details['engine_admitted_sessions'])==(3,1)
    assert details['observed_at'] is not None
    row=details['topology_sessions'][0]
    assert row['route_roles']==roles
    assert row['effective_route']['local_components']==local
    assert row['last_activity']['state']=='processing' and row['last_activity']['at']
    assert 'PRIVATE' not in json.dumps(details)


def test_activity_fields_are_allowlisted_and_absent_values_stay_unknown():
    from services import topology
    data=sample()
    data.update(pbx_observed_channels='many',engine_admitted_sessions=-1)
    row=data['topology_sessions'][0]
    row['route_roles']={'stt':'local','llm':'PRIVATE','tts':None,'extra':'cloud'}
    row['last_activity']={'state':'PRIVATE','at':'2026-11-26T12:00:00Z'}
    result=topology.session_details(data,include_calls=True)
    assert (result['pbx_observed_channels'],result['engine_admitted_sessions'])==(None,None)
    projected=result['topology_sessions'][0]
    assert projected['route_roles']=={'stt':'local','llm':'none','tts':'none'}
    assert projected['last_activity'] is None
    assert projected['effective_route']['local_components']==['stt']
    del row['route_roles']
    legacy=topology.session_details(data,include_calls=True)['topology_sessions'][0]
    assert legacy['route_roles'] is None and legacy['effective_route']['local_components']==[]
    assert 'PRIVATE' not in json.dumps(result)

@pytest.mark.asyncio
async def test_monotonic_snapshot_clock_survives_wall_adjustment_and_projects_admin_only():
    from services.status_hub import StatusHub
    from services.topology import public_snapshot
    mono = [1.0]
    wall = ['2026-12-01T00:00:00Z']
    hub = StatusHub(monotonic_clock=lambda: mono[0], wall_clock=lambda: wall[0])
    first = await hub.snapshot()
    mono[0] = 4.0
    wall[0] = '2026-12-01T03:00:00Z'
    second = await hub.snapshot()
    assert second['generated_monotonic_ms'] - first['generated_monotonic_ms'] == 3000
    assert first['clock_id'] == second['clock_id']
    assert (await StatusHub().snapshot())['clock_id'] != first['clock_id']
    assert public_snapshot(second, ADMIN)['clock_id'] == first['clock_id']
    assert 'clock_id' not in public_snapshot(second, LIMITED)
