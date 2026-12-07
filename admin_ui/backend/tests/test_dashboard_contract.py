"""Dashboard P1 aggregate, catalog and privacy contracts; synthetic SQLite only."""
from datetime import datetime, timezone, timedelta
import json
import sqlite3
from uuid import uuid4
from unittest.mock import Mock

import pytest
from services.principal import Principal

END = datetime(2026,11,26,12,0,tzinfo=timezone.utc)
ADMIN = Principal('user','fixture-admin','Admin',frozenset({'config.read','calls.read','calls.content'}),True)
COUNTS = Principal('user','fixture-reader','Reader',frozenset({'config.read'}),False)


@pytest.fixture
def source(tmp_path, monkeypatch):
    from services import dashboard
    agents = tmp_path/'agents.db'
    history = tmp_path/'history.db'
    with sqlite3.connect(agents) as db:
        db.execute('CREATE TABLE agents(slug TEXT, display_name TEXT, provider TEXT, extra_json TEXT, is_active INTEGER)')
        db.executemany('INSERT INTO agents VALUES(?,?,?,?,?)', [('sales','Sales','local',None,1),('legacy','Legacy Name','local',None,0)])
    with sqlite3.connect(history) as db:
        db.execute('CREATE TABLE call_records(id TEXT,call_id TEXT,start_time TEXT,end_time TEXT,duration_seconds REAL,outcome TEXT,context_name TEXT,pipeline_name TEXT,routing_method TEXT,caller_name TEXT,caller_number TEXT)')
        db.execute('CREATE TABLE call_turns(call_id TEXT,turn_index INTEGER,total_ms REAL,stack TEXT)')
    monkeypatch.setenv('AGENTS_DB_PATH',str(agents))
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(history))
    monkeypatch.setattr(dashboard,'effective_config',lambda:{'providers':{'local':{'type':'local'}},'pipelines':{}})
    return dashboard,agents,history


def insert(path, *,outcome='completed',agent='sales',pipeline=None,method=None,at=None,duration=10,call_id=None):
    call_id=call_id or str(uuid4())
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO call_records VALUES(?,?,?,?,?,?,?,?,?,?,?)',(str(uuid4()),call_id,(at or END-timedelta(minutes=1)).isoformat(),END.isoformat(),duration,outcome,agent,pipeline,method,'Synthetic Caller','15555550123'))
    return call_id


def test_outcomes_duration_and_arrivals_share_window_and_exclude_internal(source):
    dashboard,_,history=source
    for value in ['completed','transferred','abandoned','no_input_timeout','error','failed',None,'custom']:
        insert(history,outcome=value)
    insert(history,method='system_phone')
    insert(history,at=END-timedelta(hours=24,seconds=1))
    insert(history,at=END)
    result=dashboard.overview(ADMIN,5,now=END)
    assert result['history']['total']==8
    assert result['history']['outcomes']=={'completed':1,'transferred':1,'abandoned':1,'no_response':1,'failed':2,'unknown':2}
    assert sum(result['history']['outcomes'].values())==result['history']['total']
    assert result['history']['duration']['sample_calls']==8
    assert result['history']['duration']['average_seconds']==10
    assert result['history']['duration']['median_seconds']==10
    assert len(result['arrivals']['buckets'])==5
    assert sum(row['calls'] for row in result['arrivals']['buckets'])==8
    assert result['window']['until']==END.isoformat()


def test_public_no_response_label_is_not_an_additional_stored_outcome_alias(source):
    dashboard,_,history=source
    insert(history,outcome='no_response')
    result=dashboard.overview(ADMIN,now=END)['history']['outcomes']
    assert result['unknown']==1 and result['no_response']==0


def test_latency_is_exact_all_pipeline_turn_median_not_median_of_medians(source):
    dashboard,_,history=source
    first=insert(history,pipeline='one')
    second=insert(history,pipeline='two')
    insert(history)  # Full-agent calls do not persist turn samples.
    internal=insert(history,pipeline='one',method='system_phone')
    with sqlite3.connect(history) as db:
        db.executemany('INSERT INTO call_turns VALUES(?,?,?,?)',[(first,0,10,'one'),(first,1,20,'one'),(first,2,30,'one'),(second,0,100,'two'),(internal,0,900,'one')])
    sample=dashboard.overview(ADMIN,30,now=END)['history']['latency']
    assert sample['median_ms']==25
    assert sample['sample_calls']==2 and sample['sample_turns']==4
    assert sample['coverage']=='pipeline_calls_only'


def test_history_join_slug_first_then_legacy_display_without_rewriting(source):
    dashboard,agents,history=source
    with sqlite3.connect(agents) as db:
        db.execute('INSERT INTO agents VALUES(?,?,?,?,?)',('Sales','Different Agent','local',None,1))
    insert(history,agent='Sales')
    insert(history,agent='Legacy Name')
    insert(history,agent='deleted')
    rows=dashboard.overview(ADMIN,5,now=END)['history']['recent_calls']
    assert {row['agent_name'] for row in rows}=={'Different Agent','Legacy Name','Unmatched or removed agent'}
    assert all('call_id' not in row for row in rows)
    with sqlite3.connect(history) as db:
        assert {row[0] for row in db.execute('SELECT context_name FROM call_records')}=={'Sales','Legacy Name','deleted'}


def test_permissions_independent_errors_and_no_false_zero(source,monkeypatch):
    dashboard,_,history=source
    blocked=Mock(side_effect=AssertionError('history must not be queried'))
    monkeypatch.setattr(dashboard,'_history',blocked)
    result=dashboard.overview(COUNTS,5,now=END)
    assert result['history']['state']=='forbidden' and result['history']['total'] is None
    assert result['agents']['enabled']==1 and result['agents']['disabled']==1
    blocked.assert_not_called()
    monkeypatch.undo()


def test_missing_history_keeps_roster_and_unknown_metrics(source):
    dashboard,_,history=source
    history.unlink()
    result=dashboard.overview(ADMIN,5,now=END)
    assert result['history']['state']=='unavailable' and result['history']['total'] is None
    assert result['agents']['total']==2
    assert result['history']['latency']['median_ms'] is None


def test_pure_route_issues_and_catalog_never_return_config_values(source):
    dashboard,_,_=source
    config={'providers':{'local_stt':{'type':'local'},'remote_llm':{'type':'openai','api_key_env':'SYNTHETIC_KEY'},'local_tts':{'type':'local'},'disabled':{'type':'local','enabled':False}},
            'pipelines':{'hybrid':{'stt':'local_stt','llm':'remote_llm','tts':'local_tts'},'broken':{'stt':'missing','llm':'remote_llm','tts':'local_tts'}}}
    rows=[{'slug':'a','display_name':'Agent A','provider':None,'extra_json':json.dumps({'pipeline':'hybrid'}),'is_active':1},
          {'slug':'b','display_name':'Agent B','provider':'disabled','extra_json':None,'is_active':1},
          {'slug':'c','display_name':'Agent C','provider':None,'extra_json':json.dumps({'pipeline':'broken'}),'is_active':0}]
    result=dashboard.agent_catalog(rows,config,credential_presence=lambda key,cfg:False)
    assert result['enabled']==2 and result['disabled']==1 and result['issues']==2
    assert result['rows'][0]['issues'][0]['code']=='credential_missing'
    assert result['rows'][1]['issues'][0]['code']=='provider_disabled'
    assert result['rows'][2]['issues']==[]
    assert 'SYNTHETIC_KEY' not in json.dumps(result)


def test_latency_includes_legacy_stack_aliases_and_duplicate_parent_once(source):
    dashboard,_,history=source
    legacy=insert(history,pipeline=None)
    alias=insert(history,pipeline='renamed-pipeline')
    insert(history,call_id=alias,pipeline='renamed-pipeline')
    with sqlite3.connect(history) as db:
        db.executemany('INSERT INTO call_turns VALUES(?,?,?,?)',[(legacy,0,10,'old-stack'),(alias,0,30,'different-stack'),(alias,1,50,None)])
    sample=dashboard.overview(ADMIN,now=END)['history']['latency']
    assert sample['median_ms']==30
    assert sample['sample_calls']==2 and sample['sample_turns']==3


def test_optional_malformed_turn_table_does_not_discard_history(source):
    dashboard,_,history=source
    insert(history)
    with sqlite3.connect(history) as db:
        db.execute('DROP TABLE call_turns')
        db.execute('CREATE TABLE call_turns(call_id TEXT)')
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['state']=='ready' and result['history']['total']==1
    assert result['history']['latency']['median_ms'] is None
    assert result['arrivals']['state']=='ready'


@pytest.mark.parametrize('raw',[{'type':'invented'}, {'type':['openai']}, {'type':{}}, {'type':'google_live'}])
def test_unsupported_pipeline_component_is_unresolved_and_an_issue(source,raw):
    dashboard,_,_=source
    config={'providers':{'bad_stt':raw,'local_llm':{'type':'local'},'local_tts':{'type':'local'}},
            'pipelines':{'bad':{'stt':'bad_stt','llm':'local_llm','tts':'local_tts'}}}
    row={'slug':'bad','display_name':'Bad','provider':None,'extra_json':'{"pipeline":"bad"}','is_active':1}
    assert dashboard._route(row,config['providers'],config['pipelines'])['mode']=='unresolved'
    assert dashboard.agent_catalog([row],config)['rows'][0]['issues'][0]['code']=='provider_invalid'


@pytest.mark.parametrize('route',[[],{},42])
def test_malformed_agent_pipeline_has_bounded_actionable_issue(source,route):
    dashboard,_,_=source
    row={'slug':'bad','display_name':'Bad','provider':None,'extra_json':json.dumps({'pipeline':route}),'is_active':1}
    result=dashboard.agent_catalog([row],{'providers':{},'pipelines':{}})
    assert result['rows'][0]['issues'][0]['code']=='route_invalid'


def test_disabled_pipeline_has_unresolved_catalog_route(source):
    dashboard,_,_=source
    parts={'stt':'local_stt','llm':'local_llm','tts':'local_tts','enabled':False}
    providers={name:{'type':'local'} for name in ['local_stt','local_llm','local_tts']}
    row={'provider':None,'extra_json':'{"pipeline":"disabled"}'}
    assert dashboard._route(row,providers,{'disabled':parts})['mode']=='unresolved'


def test_credential_presence_uses_canonical_defaults_and_explicit_precedence(source,monkeypatch,tmp_path):
    dashboard,_,_=source
    from api import system
    monkeypatch.setattr(system,'_dotenv_value',lambda key:None)
    for key in set(dashboard._KEYS.values())|{'CAMB_API_KEY','GOOGLE_APPLICATION_CREDENTIALS','ELEVENLABS_AGENT_ID','CUSTOM_API_KEY','EMPTY_KEY'}:
        monkeypatch.delenv(key,raising=False)
    monkeypatch.setenv('CAMB_API_KEY','synthetic')
    assert dashboard._credential_presence('cambai_tts',{}) is True
    monkeypatch.setenv('CUSTOM_API_KEY','synthetic')
    assert dashboard._credential_presence('custom_llm',{'type':'openai'}) is True
    assert dashboard._credential_presence('openai_stt',{'api_key':'synthetic','api_key_env':'EMPTY_KEY'}) is False
    secret=tmp_path/'key'
    secret.write_text('synthetic')
    assert dashboard._credential_presence('openai_stt',{'api_key_file':str(secret),'api_key_env':'EMPTY_KEY'}) is True
    assert dashboard._credential_presence('google_tts',{'credentials_path':str(secret)}) is True
    monkeypatch.setenv('GOOGLE_APPLICATION_CREDENTIALS',str(secret))
    assert dashboard._credential_presence('google_stt',{}) is True
    assert dashboard._credential_presence('elevenlabs_agent',{'api_key':'synthetic'}) is False
    monkeypatch.setenv('ELEVENLABS_AGENT_ID','synthetic-agent')
    assert dashboard._credential_presence('elevenlabs_agent',{'api_key':'synthetic'}) is True


def test_canonical_openai_roles_inherit_shared_credentials(source,monkeypatch):
    dashboard,_,_=source
    from api import system
    monkeypatch.setattr(system,'_dotenv_value',lambda key:None)
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    providers={'openai':{'type':'openai','api_key':'synthetic'}}
    providers.update({f'openai_{role}':{'type':'openai'} for role in ['stt','llm','tts']})
    row={'slug':'a','display_name':'A','provider':None,'extra_json':'{"pipeline":"p"}','is_active':1}
    result=dashboard.agent_catalog([row],{'providers':providers,'pipelines':{'p':{role:f'openai_{role}' for role in ['stt','llm','tts']}}})
    assert result['issues']==0


def test_real_routes_enforce_config_grant_and_isolate_call_sections(source,monkeypatch):
    from fastapi import Depends,FastAPI
    from fastapi.testclient import TestClient
    from api import alerts
    from services.principal import get_principal
    from services.route_policy import enforce
    dashboard,_,_=source
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(alerts.router,prefix='/api')
    actor=[Principal('user','limited','Limited',frozenset({'calls.read'}),False)]
    app.dependency_overrides[get_principal]=lambda:actor[0]
    blocked=Mock(side_effect=AssertionError('history query forbidden'))
    monkeypatch.setattr(dashboard,'_history',blocked)
    with TestClient(app) as client:
        assert client.get('/api/home/overview').status_code==403
        assert client.get('/api/home/topology').status_code==403
        actor[0]=COUNTS
        body=client.get('/api/home/overview?minutes=30').json()
        assert body['history']['state']==body['arrivals']['state']=='forbidden'
        assert body['agents']['total']==2
        assert client.get('/api/home/topology').status_code==200
        assert client.get('/api/home/overview?minutes=6').status_code==422
    blocked.assert_not_called()


def test_arrival_offsets_and_boundary_share_frozen_utc_window(source):
    dashboard,_,history=source
    insert(history,at=END-timedelta(minutes=5))
    insert(history,at=(END-timedelta(minutes=4,seconds=1)).astimezone(timezone(timedelta(hours=-8))))
    insert(history,at=END-timedelta(seconds=1))
    insert(history,at=END-timedelta(minutes=5,microseconds=1000))
    insert(history,at=END)
    result=dashboard.overview(ADMIN,now=END)
    assert [row['calls'] for row in result['arrivals']['buckets']]==[2,0,0,0,1]
    assert result['history']['total']==4


def test_duration_denominator_rejects_nonfinite_negative_and_text(source):
    dashboard,_,history=source
    for duration in [0,10,-1,float('inf'),float('-inf'),None,'bad']:
        insert(history,duration=duration)
    duration=dashboard.overview(ADMIN,now=END)['history']['duration']
    assert duration['sample_calls']==2 and duration['average_seconds']==5
    assert duration['median_seconds']==5


def test_duration_median_uses_middle_sample_for_odd_counts(source):
    dashboard,_,history=source
    for duration in [1,2,30]:
        insert(history,duration=duration)
    duration=dashboard.overview(ADMIN,now=END)['history']['duration']
    assert duration['sample_calls']==3 and duration['median_seconds']==2 and duration['average_seconds']==11


def test_finite_large_samples_do_not_overflow_mean_or_even_median(source):
    dashboard,_,history=source
    call=insert(history,duration=1e308)
    insert(history,duration=1e308)
    with sqlite3.connect(history) as db:
        db.executemany('INSERT INTO call_turns VALUES(?,?,?,?)',[(call,0,1e308,'legacy'),(call,1,1e308,'legacy')])
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['duration']['average_seconds']==1e308
    assert result['history']['duration']['median_seconds']==1e308
    assert result['history']['latency']['median_ms']==1e308
    json.dumps(result,allow_nan=False)


def test_empty_and_legacy_history_schema_remain_readable(source):
    dashboard,_,history=source
    with sqlite3.connect(history) as db:
        db.execute('ALTER TABLE call_records DROP COLUMN routing_method')
        db.execute('ALTER TABLE call_records DROP COLUMN pipeline_name')
        db.execute('DROP TABLE call_turns')
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['state']=='ready' and result['history']['total']==0
    assert result['history']['duration']['average_seconds'] is None
    assert result['history']['duration']['median_seconds'] is None
    assert result['history']['latency']['median_ms'] is None
    assert len(result['arrivals']['buckets'])==5


def test_duplicate_legacy_names_stay_unmatched_and_roster_failure_keeps_history(source,monkeypatch):
    dashboard,agents,history=source
    with sqlite3.connect(agents) as db:
        db.execute('INSERT INTO agents VALUES(?,?,?,?,?)',('duplicate','LEGACY NAME','local',None,1))
    insert(history,agent='legacy name')
    result=dashboard.overview(ADMIN,now=END)
    assert result['history']['recent_calls'][0]['agent_join_state']=='unmatched'
    monkeypatch.setattr(dashboard,'_roster',Mock(side_effect=OSError('synthetic')))
    result=dashboard.overview(ADMIN,now=END)
    assert result['agents']['state']=='unavailable'
    assert result['history']['state']=='ready' and result['history']['total']==1


def test_transcript_availability_requires_stored_valid_array_and_content_grant(source):
    dashboard,_,history=source
    with sqlite3.connect(history) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN conversation_history TEXT')
        for value in ['[{"content":"synthetic"}]','[]','invalid','{}',None]:
            db.execute('INSERT INTO call_records(id,call_id,start_time,outcome,conversation_history) VALUES(?,?,?,?,?)',
                       (str(uuid4()),str(uuid4()),(END-timedelta(minutes=1)).isoformat(),'completed',value))
    result=dashboard.overview(ADMIN,now=END)['history']['recent_calls']
    assert sorted(row['has_transcript'] for row in result if row['has_transcript'] is not None)==[False,True]
    assert all(row['has_recording'] is None for row in result)
    reader=Principal('user','reader','Reader',frozenset({'config.read','calls.read'}),False)
    assert all(row['has_transcript'] is None and row['caller_label']=='Unknown caller'
               for row in dashboard.overview(reader,now=END)['history']['recent_calls'])


def test_unreadable_config_preserves_roster_but_never_claims_route_issues(source,monkeypatch):
    dashboard,_,_=source
    monkeypatch.setattr(dashboard,'effective_config',Mock(side_effect=OSError('synthetic')))
    result=dashboard.overview(ADMIN,now=END)
    assert result['agents']['state']=='ready' and result['agents']['total']==2
    assert result['agents']['issues'] is None and result['agents']['issues_state']=='unavailable'
    assert dashboard.topology_catalog()['state']=='unavailable'


def test_topology_catalog_only_exposes_names_kinds_and_routes(source,monkeypatch):
    dashboard,_,_=source
    config={'providers':{'local':{'type':'local','url':'PRIVATE-ENDPOINT','api_key':'PRIVATE-KEY','prompt':'PRIVATE-PROMPT'},
                         'unknown':{'type':'PRIVATE-TYPE'}},'pipelines':{}}
    monkeypatch.setattr(dashboard,'effective_config',lambda:config)
    result=dashboard.topology_catalog()
    assert result['state']=='ready' and result['providers'][1]['kind'] is None
    assert 'PRIVATE' not in json.dumps(result)
    assert set(result['providers'][0])=={'name','kind','enabled','full_agent'}


@pytest.mark.parametrize('name,raw,expected',[
    ('office_local',{'type':'local'},True),
    ('speech',{'type':'local','capabilities':['stt']},False),
    ('local',{'type':'full','capabilities':['stt','llm','tts']},True),
    ('local',{},True),
    ('local_stt',{'type':'local'},False),
    ('sales',{'type':'google_live'},True),
    ('unknown',{'type':'invented','capabilities':['stt','llm','tts']},False),
    ('malformed',{'type':'invented','capabilities':42},False),
])
def test_catalog_qualifies_full_agents_without_returning_capability_config(source,monkeypatch,name,raw,expected):
    dashboard,_,_=source
    monkeypatch.setattr(dashboard,'effective_config',lambda:{'providers':{name:raw}})
    provider=dashboard.topology_catalog()['providers'][0]
    assert provider['full_agent'] is expected
    assert 'capabilities' not in provider
    route=dashboard._route({'provider':name}, {name:raw},{})
    assert (route['kind']=='provider') is expected


def test_legacy_local_adapter_kind_defaults_are_retained(source):
    dashboard,_,_=source
    providers={f'local_{role}':{} for role in ['stt','llm','tts']}
    assert dashboard._pipeline_mode({role:f'local_{role}' for role in ['stt','llm','tts']},providers)=='fully_local'


def test_vertex_implicit_adc_presence_is_unknown_without_probe(source,monkeypatch):
    dashboard,_,_=source
    from api import system
    monkeypatch.setattr(system,'_dotenv_value',lambda key:None)
    monkeypatch.delenv('GOOGLE_API_KEY',raising=False)
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS',raising=False)
    assert dashboard._credential_presence('google_live',{'use_vertex_ai':True}) is None
    assert dashboard._credential_presence('google_live',{'use_vertex_ai':True,'credentials_path':'/not-present'}) is None


@pytest.mark.parametrize('reference,expected',[
    ('${SYNTHETIC_MISSING_KEY}',False),('${SYNTHETIC_MISSING_KEY:-}',False),
    ('$SYNTHETIC_MISSING_KEY',False),('${SYNTHETIC_MISSING_KEY:-synthetic}',True),
    ('${SYNTHETIC_PRESENT_KEY}',True),('${malformed',None),
])
def test_credential_references_use_presence_after_canonical_expansion(source,monkeypatch,reference,expected):
    dashboard,_,_=source
    from api import system
    monkeypatch.setattr(system,'_dotenv_value',lambda key:None)
    monkeypatch.delenv('SYNTHETIC_MISSING_KEY',raising=False)
    monkeypatch.setenv('SYNTHETIC_PRESENT_KEY','synthetic')
    assert dashboard._credential_presence('openai_stt',{'api_key':reference}) is expected


def test_credential_file_path_environment_reference_is_checked_without_reading(source,monkeypatch,tmp_path):
    dashboard,_,_=source
    path=tmp_path/'secret'
    path.write_text('synthetic')
    monkeypatch.setenv('SYNTHETIC_SECRET_PATH',str(path))
    assert dashboard._credential_presence('openai_stt',{'api_key_file':'${SYNTHETIC_SECRET_PATH}'}) is True


def test_latency_counts_pre_8_0_calls_by_stored_average(source):
    dashboard,_,history=source
    legacy=insert(history)
    turned=insert(history,pipeline='one')
    unmeasured=insert(history)
    with sqlite3.connect(history) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN avg_turn_latency_ms REAL')
        db.execute('UPDATE call_records SET avg_turn_latency_ms=820 WHERE call_id=?',(legacy,))
        db.execute('UPDATE call_records SET avg_turn_latency_ms=999 WHERE call_id=?',(turned,))
        db.execute('UPDATE call_records SET avg_turn_latency_ms=0 WHERE call_id=?',(unmeasured,))
        db.executemany('INSERT INTO call_turns VALUES(?,?,?,?)',[(turned,0,100,'one'),(turned,1,200,'one')])
    sample=dashboard.overview(ADMIN,now=END)['history']['latency']
    assert sample['median_ms']==200
    assert sample['sample_calls']==2 and sample['sample_turns']==2
