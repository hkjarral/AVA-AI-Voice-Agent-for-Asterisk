"""Complete configuration facts must precede a final configuration Pass."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('configuration_report',ROOT/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
STAMP='2026-11-27T12:00:00Z'


def sources(text='providers: {fixture: {type: local}}',local=None):
    from services.upgrade_prep_inputs import parse_metadata
    return {'schema_version':1,'main':parse_metadata(text),
            'local':parse_metadata(local) if local is not None else {'schema_version':1,'source_state':'missing'},
            'external':{'schema_version':1,'source_state':'observed','contexts':[]},
            'environment':{'schema_version':1,'source_state':'observed','values':{}}}


def agents(*rows,marked=True):
    return {'source_state':'observed','migration_complete':marked,
            'rows':list(rows or [{'slug':'fixture','active':True,'default':True,'provider':'fixture','pipeline':None}])}


def evaluate(inputs=None,roster=None):
    return report.assess_configuration(sources() if inputs is None else inputs,
        agents() if roster is None else roster,checked_at=STAMP)


def test_readable_agent_census_alone_cannot_be_final_configuration_pass():
    observation={'state':'pass','reason':'agents_readable','checked_at':STAMP,
                 'counts':{'agents':1,'active_agents':1,'default_agents':1}}
    item=report.build_report({'config_agents':observation})['items'][3]
    assert item['state']=='not_observed' and item['reason']=='config_inputs_unavailable'


def test_observed_local_route_is_compatible_without_authorizing_record_or_upgrade():
    observation=evaluate()
    assert observation['state']=='pass' and observation['reason']=='config_agents_compatible'
    projection=report.build_report({'config_agents':observation})
    assert projection['items'][3]['state']=='pass'
    assert projection['can_record'] is False and projection['can_upgrade'] is False


@pytest.mark.parametrize('role,state,expected',[
    ('external','unavailable','not_observed'),('environment','unavailable','not_observed'),
    ('external','changed','not_checked'),('external','too_large','not_checked'),
    ('main','changed','not_checked'),('local','too_large','not_checked'),
    ('main','invalid','fail'),('local','invalid','fail'),
])
def test_incomplete_or_changed_source_cannot_be_silently_omitted(role,state,expected):
    inputs=sources();inputs[role]={'schema_version':1,'source_state':state}
    result=evaluate(inputs)
    assert result['state']==expected
    if expected=='not_checked':assert result.get('checked_at') is None


def test_unknown_protocol_fields_are_unavailable_without_echo():
    inputs=sources();inputs['environment']['private']='synthetic-private-value'
    result=evaluate(inputs)
    assert result['state']=='not_observed' and 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('marked,expected',[(False,'legacy_import_pending'),(True,'agents_missing')])
def test_migration_marker_prevents_legacy_agent_resurrection(marked,expected):
    inputs=sources('providers: {fixture: {type: local}}\ncontexts: {Sales: {provider: fixture}}')
    roster={'source_state':'observed','migration_complete':marked,'rows':[]}
    result=evaluate(inputs,roster)
    assert result['state']=='attention' and result['reason']==expected
    assert result['counts']['agents']==0 and result['counts']['legacy_contexts']==1


def test_populated_store_is_authoritative_even_without_marker_and_ignores_unused_legacy_route():
    inputs=sources('providers: {fixture: {type: local}}\ncontexts: {Legacy: {provider: missing}}')
    result=evaluate(inputs,agents(marked=False))
    assert result['state']=='pass'


def test_legacy_slug_collision_is_reported_without_raw_names():
    inputs=sources('providers: {fixture: {type: local}}\ncontexts: {Sales-East: {provider: fixture}, Sales_East: {provider: fixture}}')
    result=evaluate(inputs,{'source_state':'observed','migration_complete':False,'rows':[]})
    assert result['reason']=='agent_slug_collisions' and result['counts']['slug_collisions']==1
    assert 'Sales' not in json.dumps(result)


def test_only_required_active_routes_affect_credentials_or_disabled_configuration():
    inputs=sources('providers: {fixture: {type: local}, unused: {type: openai_realtime, enabled: false}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'fixture','pipeline':None},
                  {'slug':'unused','active':False,'default':False,'provider':'unused','pipeline':None})
    assert evaluate(inputs,roster)['state']=='pass'


@pytest.mark.parametrize('text,environment,expected',[
    ('providers: {fixture: {type: local, enabled: false}}',{},'config_route_unresolved'),
    ('providers: {other: {type: local}}',{},'config_route_unresolved'),
    ('providers: {fixture: {type: custom}}',{},'config_metadata_ambiguous'),
    ('providers: {fixture: {type: local, enabled: on}}',{},'config_metadata_ambiguous'),
    ('providers: {fixture: {type: openai_realtime}}',{'OPENAI_API_KEY':False},'config_credentials_missing'),
    ('providers: {fixture: {type: openai_realtime}}',{},'config_credentials_unavailable'),
    ('providers: {fixture: {type: openai_realtime, api_key: synthetic-private-key}}',{},'config_agents_compatible'),
])
def test_required_provider_kind_enabledness_and_presence_are_truthful(text,environment,expected):
    inputs=sources(text);inputs['environment']['values']=environment
    result=evaluate(inputs)
    assert result['reason']==expected and 'synthetic-private' not in json.dumps(result)


def test_pipeline_precedes_provider_and_checks_each_required_stage_and_option():
    text='''providers:
  local_stt: {type: local}
  local_tts: {type: local}
  cloud_llm: {type: openai, api_key: synthetic-private-provider}
  unused: {type: local, enabled: false}
pipelines:
  fixture: {stt: local_stt, llm: cloud_llm, tts: local_tts, options: {llm: {api_key: synthetic-private-key}}}
'''
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'unused','pipeline':'fixture'})
    assert evaluate(sources(text),roster)['state']=='pass'
    inputs=sources(text.replace('llm: cloud_llm','llm: {provider: cloud_llm}'))
    assert evaluate(inputs,roster)['reason']=='config_metadata_ambiguous'


def test_external_contexts_fill_only_missing_inline_names_and_are_counted_once():
    inputs=sources('providers: {fixture: {type: local}}\ncontexts: {Sales: {provider: fixture}}')
    context=lambda name,provider:{'name':{'value':name},'fields':{'provider':{'value':provider}}}
    inputs['external']['contexts']=[context('Sales','missing'),context('Support','fixture')]
    roster={'source_state':'observed','migration_complete':False,'rows':[]}
    result=evaluate(inputs,roster)
    assert result['reason']=='legacy_import_pending' and result['counts']['legacy_contexts']==2


def test_malformed_roster_cannot_be_treated_as_no_agents_or_expose_payloads():
    roster=agents();roster['rows'][0]['active']='false'
    result=evaluate(roster=roster)
    assert result['state']=='not_observed'


def test_custom_endpoint_without_a_key_is_unobserved_auth_policy_not_a_known_missing_key():
    inputs=sources('providers: {fixture: {type: openai_realtime, base_url: https://synthetic.invalid}}')
    inputs['environment']['values']={'OPENAI_API_KEY':False}
    assert evaluate(inputs)['reason']=='config_credentials_unavailable'


@pytest.mark.parametrize('field,value',[('migration_complete',1),('rows',{}),('source_state','unavailable')])
def test_unobserved_or_invalid_agent_facts_never_become_an_empty_import(field,value):
    roster=agents();roster[field]=value
    assert evaluate(roster=roster)['state']=='not_observed'


def test_final_configuration_projection_validates_complete_count_consistency():
    observation=evaluate();observation['counts']['active_agents']=5
    assert report.build_report({'config_agents':observation})['items'][3]['state']=='not_observed'


def test_required_route_results_are_deterministic_when_roster_order_changes():
    inputs=sources('providers: {first: {type: local, enabled: false}, second: {type: custom}}')
    roster=agents({'slug':'first','active':True,'default':True,'provider':'first','pipeline':None},
                  {'slug':'second','active':True,'default':False,'provider':'second','pipeline':None})
    forward=evaluate(inputs,roster);roster['rows'].reverse()
    assert evaluate(inputs,roster)==forward


def test_complete_explicit_pipeline_does_not_depend_on_an_unused_global_default():
    inputs=sources('''default_provider: unused
providers: {local_stt: {type: local}, local_llm: {type: local}, local_tts: {type: local}}
pipelines: {fixture: {stt: local_stt, llm: local_llm, tts: local_tts}}
''')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['state']=='pass'


def database(tmp_path,*,rows=True,marked=True,pipeline=None):
    import ast
    import sqlite3
    schema=next(ast.literal_eval(node.value) for node in ast.parse((ROOT/'admin_ui/backend/agents_store.py').read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    path=tmp_path/'agents.db';connection=sqlite3.connect(path);connection.executescript(schema)
    if rows:
        connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,extra_json,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
            ('fixture','fixture','synthetic-private-name','fixture','synthetic-private-prompt',json.dumps({'pipeline':pipeline,'private':'synthetic-private-extra'}),1,1,'fixture','fixture'))
    if marked:connection.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'fixture')")
    connection.commit();return path,connection


def test_complete_configuration_uses_a_real_isolated_database_reader_and_metadata_only_output(tmp_path):
    path,connection=database(tmp_path);connection.close();before=path.read_bytes()
    result=report.observe_configuration(path,sources(),checked_at=STAMP)
    assert result['reason']=='config_agents_compatible'
    assert path.read_bytes()==before and 'synthetic-private' not in json.dumps(result)
    assert not (tmp_path/'config').exists()


@pytest.mark.parametrize('marked,reason',[(False,'legacy_import_pending'),(True,'agents_missing')])
def test_actual_marker_and_empty_store_are_observed_in_the_same_transaction(tmp_path,marked,reason):
    path,connection=database(tmp_path,rows=False,marked=marked);connection.close()
    inputs=sources('providers: {fixture: {type: local}}\ncontexts: {Sales: {provider: fixture}}')
    assert report.observe_configuration(path,inputs,checked_at=STAMP)['reason']==reason


@pytest.mark.parametrize('extra,reason',[
    ('{synthetic-private','config_inputs_unavailable'),
    ('[]','config_inputs_unavailable'),
    (json.dumps({'pipeline':3}),'config_inputs_unavailable'),
    ('x'*8193,'input_too_large'),
])
def test_actual_extra_json_is_bounded_and_only_typed_pipeline_leaves_sqlite(tmp_path,extra,reason):
    path,connection=database(tmp_path);connection.execute('UPDATE agents SET extra_json=?',(extra,));connection.commit();connection.close()
    result=report.observe_configuration(path,sources(),checked_at=STAMP)
    assert result['reason']==reason and 'synthetic-private' not in json.dumps(result)


def test_current_committed_wal_routing_is_seen_without_checkpoint_or_prompt_selection(tmp_path,monkeypatch):
    path,writer=database(tmp_path);writer.execute('PRAGMA journal_mode=WAL')
    writer.execute("UPDATE agents SET provider='disabled'");writer.commit()
    connect=report.sqlite3.connect;statements=[]
    def traced(*args,**kwargs):
        connection=connect(*args,**kwargs);connection.set_trace_callback(statements.append);return connection
    monkeypatch.setattr(report.sqlite3,'connect',traced)
    try:
        result=report._observe_configuration(path,STAMP,sources('providers: {fixture: {type: local}, disabled: {type: local, enabled: false}}'))
        assert result['reason']=='config_route_unresolved'
        queries='\n'.join(statements).lower()
        assert 'json_extract' in queries and 'pragma wal_checkpoint' not in queries
        assert 'select *' not in queries and 'prompt' not in queries
        assert writer.execute('SELECT prompt FROM agents').fetchone()==('synthetic-private-prompt',)
    finally:writer.close()


def test_only_validated_redacted_metadata_can_reach_canonical_child_stdin(tmp_path,monkeypatch):
    path,connection=database(tmp_path);connection.close()
    inputs=sources();inputs['main']['private']='synthetic-private-prompt'
    def forbidden(*args,**kwargs):pytest.fail('unvalidated source reached child')
    monkeypatch.setattr(report.subprocess,'Popen',forbidden)
    result=report.observe_configuration(path,inputs,checked_at=STAMP)
    assert result['reason']=='config_inputs_unavailable' and 'synthetic-private' not in json.dumps(result)


def test_real_metadata_stdin_larger_than_pipe_capacity_completes_without_threads(tmp_path):
    path,connection=database(tmp_path);connection.close()
    text='providers:\n  fixture: {type: local}\n'+''.join('  unused_'+str(index)+': {type: local, enabled: false}\n' for index in range(800))
    inputs=sources(text)
    assert 65536<len(json.dumps(inputs).encode())<256*1024
    assert report.observe_configuration(path,inputs,checked_at=STAMP)['reason']=='config_agents_compatible'


def test_stalled_metadata_input_drain_times_out_and_reaps_child(tmp_path,monkeypatch):
    path,connection=database(tmp_path);connection.close()
    text='providers:\n  fixture: {type: local}\n'+''.join('  unused_'+str(index)+': {type: local, enabled: false}\n' for index in range(800))
    popen=report.subprocess.Popen;children=[]
    def blocked(argv,**kwargs):
        child=popen([argv[0],'-I','-c','import time;time.sleep(10)'],**kwargs);children.append(child);return child
    monkeypatch.setattr(report.subprocess,'Popen',blocked);monkeypatch.setattr(report,'PROCESS_SECONDS',.1)
    assert report.observe_configuration(path,sources(text),checked_at=STAMP)['reason']=='config_inputs_unavailable'
    assert len(children)==1 and children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed


@pytest.mark.parametrize('provider_definition,component',[
    ('wrong_stt: {type: google_live, api_key: synthetic-private-key}','wrong_stt'),
    ('wrong: {type: local}','wrong'),
])
def test_modular_routes_cannot_claim_unsupported_kinds_or_unregistrable_component_keys(provider_definition,component):
    inputs=sources('providers: {local_llm: {type: local}, local_tts: {type: local}, '+provider_definition+'}\npipelines: {fixture: {stt: '+component+', llm: local_llm, tts: local_tts}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_metadata_ambiguous'


def test_custom_openai_llm_uses_actual_instance_prefix_fallback_not_unrelated_shared_key():
    inputs=sources('providers: {local_stt: {type: local}, local_tts: {type: local}, native_llm: {type: openai}}\npipelines: {fixture: {stt: local_stt, llm: native_llm, tts: local_tts}}')
    inputs['environment']['values']={'OPENAI_API_KEY':True,'NATIVE_API_KEY':False}
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_credentials_missing'


def test_configuration_child_fd_lifecycle_preserves_serving_process_sqlite_lock(tmp_path):
    import sqlite3
    path,serving=database(tmp_path);serving.execute('PRAGMA journal_mode=WAL');serving.execute('BEGIN IMMEDIATE')
    contender=sqlite3.connect(path,timeout=.01)
    try:
        with pytest.raises(sqlite3.OperationalError):contender.execute('BEGIN IMMEDIATE')
        assert report.observe_configuration(path,sources(),checked_at=STAMP)['reason']=='config_agents_compatible'
        with pytest.raises(sqlite3.OperationalError):contender.execute('BEGIN IMMEDIATE')
        assert serving.in_transaction
    finally:contender.close();serving.rollback();serving.close()


def test_role_allowlists_match_existing_runtime_with_local_speech_support():
    import ast
    tree=ast.parse((ROOT/'src/config/provider_instances.py').read_text())
    namespace={'frozenset':frozenset}
    assignments=[node for node in tree.body if isinstance(node,ast.Assign)
        and any(isinstance(target,ast.Name) and target.id in ('FULL_AGENT_KINDS','MODULAR_LLM_KINDS','MODULAR_STT_KINDS','MODULAR_TTS_KINDS') for target in node.targets)]
    exec(compile(ast.Module(body=assignments,type_ignores=[]),'runtime-kind-contract','exec'),namespace)
    assert report._FULL_AGENT_KINDS==namespace['FULL_AGENT_KINDS']
    for role in ('stt','llm','tts'):
        expected=namespace['MODULAR_'+role.upper()+'_KINDS']
        assert report._MODULAR_ROLE_KINDS[role]==expected|({'local'} if role in ('stt','tts') else set())


def test_canonical_openai_component_inherits_its_actual_enabled_shared_block():
    inputs=sources('providers: {openai: {type: openai, api_key: synthetic-private-key}, openai_llm: {type: openai}, local_stt: {type: local}, local_tts: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: openai_llm, tts: local_tts}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    inputs['environment']['values']={'OPENAI_API_KEY':False}
    assert evaluate(inputs,roster)['state']=='pass'


def test_google_adc_presence_is_unknown_permission_not_a_verified_credential():
    inputs=sources('providers: {fixture: {type: google_live}}')
    inputs['environment']['values']={'GOOGLE_API_KEY':False,'GOOGLE_APPLICATION_CREDENTIALS':True}
    assert evaluate(inputs)['reason']=='config_credentials_unavailable'
    inputs['environment']['values']['GOOGLE_APPLICATION_CREDENTIALS']=False
    assert evaluate(inputs)['reason']=='config_credentials_missing'


def runtime_registered(role,provider,monkeypatch,*,environment=None):
    """Call actual registration code; builders only record, never create adapters."""
    from types import SimpleNamespace
    from src.pipelines.orchestrator import PipelineOrchestrator
    key='cloud_'+role
    for name in ('OPENAI_API_KEY','CLOUD_API_KEY'):
        monkeypatch.delenv(name,raising=False)
    for name,value in (environment or {}).items():
        monkeypatch.setenv(name,value)
    built=[]
    def builder(*args):built.append(True);return lambda *args:None
    if role=='llm':
        fake=SimpleNamespace(config=SimpleNamespace(providers={key:provider}),
            register_factory=lambda *args:None,_make_openai_llm_factory=builder)
        PipelineOrchestrator._register_configured_llm_factories(fake)
    else:
        class Speech:
            config=SimpleNamespace(providers={key:provider})
            _fishaudio_component_configs={}
            _injected_registry={}
            _openai_component_configs={}
            def register_factory(self,*args):pass  # Placeholder registration is not admission.
            def __getattr__(self,name):
                if name.startswith('_make_'):return builder
                raise AttributeError(name)
        PipelineOrchestrator._register_configured_speech_factories(Speech())
    return bool(built)


def stage_inputs(role,provider_key=False,option_key='synthetic-private-option'):
    lines=['providers:']
    for slot in ('stt','llm','tts'):
        if slot==role:
            lines.append('  cloud_'+slot+': {type: openai'+(', api_key: synthetic-private-provider' if provider_key else '')+'}')
        else:lines.append('  local_'+slot+': {type: local}')
    lines+=['pipelines:','  fixture:','    stt: '+('cloud_stt' if role=='stt' else 'local_stt'),
            '    llm: '+('cloud_llm' if role=='llm' else 'local_llm'),
            '    tts: '+('cloud_tts' if role=='tts' else 'local_tts'),
            '    options:','      '+role+': {api_key: '+json.dumps(option_key)+'}']
    result=sources('\n'.join(lines));result['environment']['values']={'OPENAI_API_KEY':False,'CLOUD_API_KEY':False}
    return result


@pytest.mark.parametrize('role',['llm','stt','tts'])
def test_actual_factory_admission_cannot_be_rescued_by_call_time_option_credentials(role,monkeypatch):
    assert runtime_registered(role,{'type':'openai'},monkeypatch) is False
    inputs=stage_inputs(role)
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_credentials_missing'


@pytest.mark.parametrize('role',['llm','stt','tts'])
def test_actual_call_option_empty_key_does_not_fall_back_to_provider_or_environment(role,monkeypatch):
    from types import SimpleNamespace
    from src.config import OpenAIProviderConfig
    from src.pipelines.openai import OpenAILLMAdapter,OpenAISTTAdapter,OpenAITTSAdapter
    assert runtime_registered(role,{'type':'openai','api_key':'synthetic-private-provider'},monkeypatch) is True
    fake=SimpleNamespace(_provider_defaults=OpenAIProviderConfig(api_key='synthetic-private-provider'),
        _pipeline_defaults={'api_key':''},_default_timeout=30,component_key='fixture')
    adapter={'llm':OpenAILLMAdapter,'stt':OpenAISTTAdapter,'tts':OpenAITTSAdapter}[role]
    assert adapter._compose_options(fake,{})['api_key']==''
    inputs=stage_inputs(role,provider_key=True,option_key='')
    inputs['environment']['values']={'OPENAI_API_KEY':True,'CLOUD_API_KEY':True}
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_credentials_missing'


def actual_selected_pipeline(active,available,explicit=None):
    from types import SimpleNamespace
    from src.pipelines.orchestrator import PipelineOrchestrator
    fake=SimpleNamespace(enabled=True,_started=True,_assignments={},_active_pipeline_name=active,
        _invalid_pipelines={},config=SimpleNamespace(pipelines={name:{} for name in available}),
        _build_resolution=lambda call,name,entry:name)
    return PipelineOrchestrator.get_pipeline(fake,'synthetic',explicit)


def test_actual_active_pipeline_fallback_is_used_when_no_monolithic_default_is_selected():
    assert actual_selected_pipeline('fixture',['fixture'])=='fixture'
    inputs=sources('default_provider: openai\nactive_pipeline: fixture\nproviders: {local_stt: {type: local}, local_llm: {type: local}, local_tts: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: local_llm, tts: local_tts}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':None})
    assert evaluate(inputs,roster)['reason']=='config_agents_compatible'


def test_fish_audio_required_voice_identity_is_unobserved_until_presence_is_qualified():
    inputs=sources('providers: {local_stt: {type: local}, local_llm: {type: local}, fishaudio_tts: {type: fishaudio, api_key: synthetic-private-key}}\npipelines: {fixture: {stt: local_stt, llm: local_llm, tts: fishaudio_tts}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_metadata_ambiguous'


@pytest.mark.parametrize('role',['llm','stt','tts'])
def test_registered_openai_stage_accepts_a_nonempty_call_time_key(role,monkeypatch):
    assert runtime_registered(role,{'type':'openai','api_key':'synthetic-private-provider'},monkeypatch)
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(stage_inputs(role,provider_key=True),roster)['state']=='pass'


@pytest.mark.parametrize('role',['llm','stt','tts'])
def test_explicit_null_call_key_does_not_inherit_provider_credentials(role):
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(stage_inputs(role,provider_key=True,option_key=None),roster)['reason']=='config_credentials_missing'


def test_actual_explicit_pipeline_precedes_active_pipeline():
    assert actual_selected_pipeline('other',['fixture','other'],'fixture')=='fixture'
    inputs=sources('''default_provider: openai
active_pipeline: other
providers: {local_stt: {type: local}, local_llm: {type: local}, local_tts: {type: local}}
pipelines:
  fixture: {stt: local_stt, llm: local_llm, tts: local_tts}
  other: {stt: missing_stt, llm: missing_llm, tts: missing_tts}
''')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['state']=='pass'


def test_actual_engine_full_provider_bypass_precedes_automatic_pipeline_selection():
    import ast
    import asyncio
    from types import SimpleNamespace
    # Compile only the exact existing method. No Engine constructor/import,
    # service, provider, adapter or request is started by this boundary proof.
    tree=ast.parse((ROOT/'src/engine.py').read_text())
    engine=next(node for node in tree.body if isinstance(node,ast.ClassDef) and node.name=='Engine')
    method=next(node for node in engine.body if isinstance(node,ast.AsyncFunctionDef) and node.name=='_assign_pipeline_to_session')
    future=ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)
    module=ast.fix_missing_locations(ast.Module(body=[future,method],type_ignores=[]));namespace={}
    exec(compile(module,'actual-engine-pipeline-guard','exec'),namespace)
    def forbidden(*args):pytest.fail('automatic pipeline called despite full-provider bypass')
    fake=SimpleNamespace(providers={'fixture':object()},pipeline_orchestrator=SimpleNamespace(enabled=True,get_pipeline=forbidden))
    assert asyncio.run(namespace['_assign_pipeline_to_session'](fake,SimpleNamespace(provider_name='fixture'))) is None
    inputs=sources('providers: {fixture: {type: local}}\nactive_pipeline: missing\npipelines: {missing: {stt: missing, llm: missing, tts: missing}}')
    assert evaluate(inputs)['state']=='pass'


def test_unproved_first_valid_pipeline_order_stays_unobserved_instead_of_guessing_sorted_names():
    assert actual_selected_pipeline(None,['z_fixture','a_fixture'])=='z_fixture'
    inputs=sources('''default_provider: openai
active_pipeline: null
providers: {local_stt: {type: local}, local_llm: {type: local}, local_tts: {type: local}}
pipelines:
  z_fixture: {stt: local_stt, llm: local_llm, tts: local_tts}
  a_fixture: {stt: local_stt, llm: local_llm, tts: local_tts}
''')
    # This case deliberately lacks the new declaration-order witness.
    inputs['main'].pop('pipeline_order',None)
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':None})
    assert evaluate(inputs,roster)['reason']=='config_metadata_ambiguous'


def test_unsupported_non_openai_call_credential_contract_stays_unobserved():
    inputs=sources('providers: {local_stt: {type: local}, local_tts: {type: local}, google_llm: {type: google, api_key: synthetic-private-provider}}\npipelines: {fixture: {stt: local_stt, llm: google_llm, tts: local_tts, options: {llm: {api_key: synthetic-private-option}}}}')
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    assert evaluate(inputs,roster)['reason']=='config_metadata_ambiguous'


@pytest.mark.parametrize('selector',['environment','reference'])
def test_explicit_custom_llm_sources_are_not_overwritten_by_its_legacy_fallback(selector,monkeypatch):
    import yaml
    from src.config.loaders import _expand_env_vars_with_defaults
    key='synthetic-private-fixture'
    monkeypatch.setenv('OPENAI_API_KEY',key)
    provider={'type':'openai',**({'api_key_env':'OPENAI_API_KEY'} if selector=='environment' else {'api_key':'${OPENAI_API_KEY}'})}
    # Native YAML dump quotes flow-sensitive reference syntax as needed. Both
    # the original metadata parser and actual expanded runtime input are valid.
    text=yaml.safe_dump({'providers':{'local_stt':{'type':'local'},'cloud_llm':provider,'local_tts':{'type':'local'}},
        'pipelines':{'fixture':{'stt':'local_stt','llm':'cloud_llm','tts':'local_tts'}}})
    runtime=yaml.safe_load(_expand_env_vars_with_defaults(text))
    assert runtime_registered('llm',runtime['providers']['cloud_llm'],monkeypatch,environment={'OPENAI_API_KEY':key})
    inputs=sources(text);inputs['environment']['values']={'OPENAI_API_KEY':True,'CLOUD_API_KEY':False}
    roster=agents({'slug':'fixture','active':True,'default':True,'provider':'','pipeline':'fixture'})
    # Nonempty presence alone does not prove safe YAML splicing; the actual
    # synthetic runtime assertion above remains positive. A direct selector
    # does not splice a value into YAML and retains its qualified lookup.
    expected = 'config_credentials_unavailable' if selector=='reference' else 'config_agents_compatible'
    assert evaluate(inputs,roster)['reason']==expected
