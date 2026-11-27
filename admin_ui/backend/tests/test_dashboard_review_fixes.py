"""Claude Dashboard review regressions; local synthetic stores only."""
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from unittest.mock import Mock

import pytest
import yaml

from test_dashboard_contract import source, END, ADMIN, insert

SLUGS=['password_reset_desk','secret_shopper','api_key_help','1st_floor','suite_1234567']


@pytest.mark.parametrize('slug',SLUGS)
def test_canonical_agent_slugs_survive_all_dashboard_projections(source,monkeypatch,slug):
    from services import topology
    dashboard,agents,history=source
    with sqlite3.connect(agents) as db:
        db.execute('INSERT INTO agents VALUES(?,?,?,?,?)',(slug,'Operator Agent','local',None,1))
    insert(history,agent=slug)
    result=dashboard.overview(ADMIN,now=END)
    assert slug in {row['slug'] for row in result['agents']['rows']}
    assert result['history']['recent_calls'][0]['agent_slug']==slug
    assert result['history']['recent_calls'][0]['agent_join_state']=='matched'
    assert slug in {row['slug'] for row in dashboard.topology_catalog()['agents']}
    monkeypatch.setattr(topology,'_names_cache',None)
    assert topology.agent_names()[slug]=='Operator Agent'
    details=topology.session_details({'topology_sessions':[{'reference':'0123456789abcdef','agent_slug':slug}],
                                      'topology_agent_counts':[{'agent_slug':slug,'count':1}]},include_calls=True,names={slug:'Operator Agent'})
    assert details['topology_sessions'][0]['agent_slug']==slug
    assert details['topology_agent_counts'][0]['agent_slug']==slug


@pytest.mark.parametrize('base,roles',[('local',['stt','llm','tts']),('openai',['stt','llm','tts']),('deepgram',['stt','tts']),('google',['stt','llm','tts']),('cambai',['tts'])])
def test_canonical_role_keys_fall_back_to_existing_base_provider(source,base,roles):
    dashboard,_,_=source
    providers={base:{'enabled':True,'api_key':'synthetic'}}
    for role in roles:
        raw,kind=dashboard._resolve_component(f'{base}_{role}',role,providers)
        assert raw is not None and kind==base
    providers[f'{base}_{roles[0]}']={'enabled':False,'type':base}
    raw,kind=dashboard._resolve_component(f'{base}_{roles[0]}',roles[0],providers)
    assert raw['enabled'] is False  # An explicit role must not inherit readiness.


@pytest.mark.parametrize('name,role,providers,kind,marker',[
    ('azure_stt_fast','stt',{'azure_stt':{'marker':'first'},'azure_stt_fast':{'marker':'second'}},'azure','first'),
    ('azure_stt_realtime','stt',{'azure_stt_fast':{'marker':'fast'}},'azure','fast'),
    ('groq_stt','stt',{'office_stt':{'type':'groq','marker':'custom'}},'groq','custom'),
    ('groq_tts','tts',{'office_tts':{'type':'groq','marker':'custom'}},'groq','custom'),
    ('elevenlabs_tts','tts',{'voice':{'type':'elevenlabs','marker':'voice'}},'elevenlabs','voice'),
    ('telnyx_llm','llm',{'telnyx_llm':{},'telnyx':{'marker':'base'}},'telnyx','base'),
    ('minimax_llm','llm',{'minimax_llm':{},'minimax':{'marker':'base'}},'minimax','base'),
])
def test_legacy_registered_alias_source_precedence(source,name,role,providers,kind,marker):
    dashboard,_,_=source
    raw,actual=dashboard._resolve_component(name,role,providers)
    assert actual==kind and raw['marker']==marker


CONFIG_ROOT=Path(__file__).resolve().parents[3]/'config'
CONFIGS=sorted(CONFIG_ROOT.glob('ai-agent.golden-*.yaml'))+[CONFIG_ROOT/'ai-agent.example.yaml']


@pytest.mark.parametrize('path',CONFIGS,ids=lambda path:path.name)
def test_every_golden_and_example_catalog_uses_proven_base_fallback(source,monkeypatch,path):
    dashboard,_,_=source
    config=yaml.safe_load(path.read_text())
    providers=config.get('providers',{})
    fallback={'local_stt':'local','local_llm':'local','local_tts':'local',
              'openai_stt':'openai','openai_llm':'openai','openai_tts':'openai',
              'deepgram_stt':'deepgram','deepgram_tts':'deepgram','cambai_tts':'cambai'}
    monkeypatch.setattr(dashboard,'effective_config',lambda:config)
    catalog=dashboard.topology_catalog()
    assert catalog['state']=='ready'
    for pipeline in catalog['pipelines']:
        assert set(pipeline['component_kinds'])=={'stt','llm','tts'}
        for role,key in pipeline['components'].items():
            if key not in providers and fallback.get(key) in providers:
                assert pipeline['component_kinds'][role]==fallback[key]
                if fallback[key]=='local': assert role in pipeline['local_components']
        row={'slug':'fixture','display_name':'Fixture','is_active':1,'provider':None,'extra_json':json.dumps({'pipeline':pipeline['name']})}
        issues=dashboard.agent_catalog([row],config,credential_presence=lambda *_:None)['rows'][0]['issues']
        expected_missing=sum(key not in providers and fallback.get(key) not in providers for key in pipeline['components'].values())
        assert sum(issue['code']=='component_missing' for issue in issues)==expected_missing


def test_explicit_credential_file_unseen_by_admin_is_unknown(source,monkeypatch):
    dashboard,_,_=source
    from api import system
    monkeypatch.setattr(system,'_dotenv_value',lambda key:None)
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    monkeypatch.delenv('SYNTHETIC_EMPTY',raising=False)
    monkeypatch.setattr(Path,'stat',Mock(side_effect=PermissionError('synthetic visibility boundary')))
    assert dashboard._credential_presence('openai_stt',{'api_key_file':'/engine-only/key'}) is None
    assert dashboard._credential_presence('openai_stt',{'api_key_file':'/engine-only/key','api_key_env':'SYNTHETIC_EMPTY'}) is None
    assert dashboard._credential_presence('openai_stt',{'api_key_file':'/engine-only/key','api_key':'${SYNTHETIC_EMPTY}'}) is None


def test_slow_optional_latency_keeps_outcomes_recent_and_arrivals(source,monkeypatch):
    dashboard,_,history=source
    insert(history)
    monkeypatch.setattr(dashboard,'_latency',Mock(side_effect=sqlite3.OperationalError('interrupted')))
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['state']=='ready' and result['history']['total']==1
    assert len(result['history']['recent_calls'])==1 and result['arrivals']['state']=='ready'
    assert result['history']['latency']['median_ms'] is None


def test_actual_latency_deadline_interrupt_preserves_essential_snapshot(source,monkeypatch):
    dashboard,_,history=source
    call=insert(history)
    with sqlite3.connect(history) as db:
        db.executemany('INSERT INTO call_turns VALUES(?,?,?,?)',[(call,i,i+1,'legacy') for i in range(10000)])
    monkeypatch.setattr(dashboard,'_LATENCY_BUDGET_SECONDS',0)
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['total']==1 and len(result['history']['recent_calls'])==1
    assert result['arrivals']['state']=='ready' and result['history']['latency']['median_ms'] is None


def test_window_predicate_uses_indexable_slack_without_changing_offset_bounds(source):
    dashboard,_,history=source
    insert(history,at=END-timedelta(hours=23))
    sql,params=dashboard._window_filter(END-timedelta(hours=24),END)
    assert 'start_time>=?' in sql and 'start_time<?' in sql and 'julianday(start_time)' in sql
    with sqlite3.connect(history) as db:
        db.execute('CREATE INDEX idx_start ON call_records(start_time)')
        plan=' '.join(str(row) for row in db.execute('EXPLAIN QUERY PLAN SELECT * FROM call_records WHERE '+sql,params))
    assert 'SEARCH' in plan and 'idx_start' in plan


@pytest.mark.asyncio
async def test_declared_cadence_controls_server_and_public_freshness(monkeypatch):
    from services.status_hub import StatusHub,component
    from services import topology
    clock=[100.0]
    hub=StatusHub(monotonic_clock=lambda:clock[0])
    hub.configure_cadence(15)
    await hub.upsert_components({'sessions':component(state='ready',summary='Synthetic')})
    clock[0]+=16
    snapshot=await hub.snapshot()
    assert snapshot['observation_cadence_seconds']==15
    assert snapshot['components']['sessions']['freshness']=='fresh'
    public=topology.public_snapshot(snapshot,ADMIN)
    assert public['observation_cadence_seconds']==15
    clock[0]=138
    assert (await hub.snapshot())['components']['sessions']['freshness']=='stale'
    clock[0]=213
    assert (await hub.snapshot())['components']['sessions']['freshness']=='expired'


@pytest.mark.parametrize('value',[None,[],{'components':[]}])
@pytest.mark.asyncio
async def test_public_snapshot_wrapper_checks_type_before_get(value):
    from services import topology
    assert isinstance(await topology.public_snapshot_for(value,ADMIN),dict)


@pytest.mark.asyncio
async def test_system_probe_does_not_lookup_unused_agent_names(monkeypatch):
    from api import system
    from services import topology
    from unittest.mock import AsyncMock
    monkeypatch.setattr(system,'_fetch_ai_engine_sessions_stats',AsyncMock(return_value={'active_agent_calls':1}))
    read=Mock(side_effect=AssertionError('names joined only in public projection'))
    monkeypatch.setattr(topology,'agent_names',read)
    await system.get_active_sessions()
    read.assert_not_called()


@pytest.mark.asyncio
async def test_activity_counts_only_ordinary_calls_from_runtime_dto(monkeypatch):
    from api import alerts,live_status
    from services import home_health,topology
    from unittest.mock import AsyncMock
    from src.core.models import CallSession
    from src.core.session_store import SessionStore
    store=SessionStore()
    await store.upsert_call(CallSession(call_id='ordinary',caller_channel_id='ordinary'))
    await store.upsert_call(CallSession(call_id='phone',caller_channel_id='phone',routing_method='system_phone'))
    details=topology.session_details(await store.get_session_stats(),include_calls=True)
    monkeypatch.setattr(live_status,'get_live_status',AsyncMock(return_value={'components':{'sessions':{'freshness':'fresh','state':'ready','details':details}}}))
    monkeypatch.setattr(home_health,'trends',lambda *_:[])
    assert (await alerts.home_activity())['active_calls']==1
