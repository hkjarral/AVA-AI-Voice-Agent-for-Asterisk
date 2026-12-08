"""Running-engine witnesses resolve configuration references locally."""
import importlib.util
import re
from pathlib import Path
import pytest
from services.upgrade_prep_inputs import parse_metadata
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('config_gate_report', ROOT / 'cli/internal/prepare8/report.py')
report = importlib.util.module_from_spec(spec); spec.loader.exec_module(report)
STAMP = '2026-12-01T00:00:00Z'
CASES = [
 ('unused', 'fixture: {type: local}\n  unused_tts: {type: cambai, enabled: false, api_key: "${UNUSED_KEY}"}', {}, {}),
 ('dotenv', 'fixture: {type: openai_realtime}', {}, {'OPENAI_API_KEY': True}),
 ('inline', 'fixture: {type: deepgram, api_key: "${SELECTED_KEY}"}', {'SELECTED_KEY': True, 'DEEPGRAM_API_KEY': True}, {}),
 ('url', 'fixture: {type: grok, base_url: "https://api.example.test/v1"}', {'XAI_API_KEY': True}, {}),
 ('endpoint', 'fixture: {type: local, ws_url: "${LOCAL_WS_URL:-ws://127.0.0.1:8765}"}', {}, {}),
]
def roster(provider='fixture', pipeline=None):
 return {'source_state':'observed','migration_complete':True,'rows':[{'slug':'fixture','active':True,'default':True,'provider':provider,'pipeline':pipeline}]}
def inputs(text, process=None, dotenv=None, route=None):
 source = {'schema_version':1,'main':parse_metadata(text),'local':{'schema_version':1,'source_state':'missing'},'external':{'schema_version':1,'source_state':'observed','contexts':[]}}
 requirements = report.configuration_requirements(source, route or roster())
 names = set(requirements.get('environment_names', [])) | set(process or {}) | set(dotenv or {})
 def facts(values):
  return {name:{'state':'nonempty','nonblank':True,'yaml_value':'truthy','yaml_quoted_safe':True} if values.get(name) else {'state':'unset'} for name in names}
 source['schema_version'] = 2
 source['environment'] = {'schema_version':2,'source_state':'observed','process_profile':'engine_container','process':facts(process or {}),'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding','values':facts(dotenv or {})}}
 return source
@pytest.mark.parametrize('name,blocks,process,dotenv', CASES, ids=[case[0] for case in CASES])
def test_running_engine_shapes_compatible(name, blocks, process, dotenv):
 assert report.assess_configuration(inputs('providers:\n  '+blocks,process,dotenv),roster(),checked_at=STAMP)['reason']=='config_agents_compatible'
@pytest.mark.parametrize('name,blocks,process,dotenv', CASES, ids=[case[0] for case in CASES])
def test_missing_routed_secret_remains_missing(name, blocks, process, dotenv):
 source = inputs('providers:\n  '+blocks+'\n  missing: {type: deepgram, api_key: "${MISSING_KEY}"}', process, dotenv)
 source['environment']['process']['MISSING_KEY']={'state':'unset'}
 source['environment']['file']['values']['MISSING_KEY']={'state':'unset'}
 source['environment']['process']['DEEPGRAM_API_KEY']={'state':'unset'}
 source['environment']['file']['values']['DEEPGRAM_API_KEY']={'state':'unset'}
 agents=roster(); agents['rows'].append({'slug':'missing','active':True,'default':False,'provider':'missing','pipeline':None})
 assert report.assess_configuration(source,agents,checked_at=STAMP)['reason']=='config_credentials_missing'
def test_invalid_yaml_remains_invalid():
 assert report.assess_configuration(inputs('providers: ['),roster(),checked_at=STAMP)['reason']=='config_invalid'
def test_all_blocks_discover_credential_references():
 source=inputs('providers:\n  fixture: {type: local}\n  unused_tts: {type: cambai, enabled: false, api_key: "${UNUSED_KEY}"}')
 del source['environment']; source['schema_version']=1
 assert 'UNUSED_KEY' in report.configuration_requirements(source,roster())['environment_names']
@pytest.mark.parametrize('path',[ROOT/'config/ai-agent.yaml']+sorted((ROOT/'config').glob('ai-agent.golden-*.yaml'))+sorted((ROOT/'docs/baselines/golden').glob('*.yaml')),ids=lambda p:p.name)
def test_shipped_configs_with_engine_presence_witness(path):
 text=path.read_text(); names=set(re.findall(r'\$\{([A-Za-z_][A-Za-z0-9_]*)',text))
 source=inputs(text,{name:True for name in names})
 source_v1={key:value for key,value in source.items() if key!='environment'}; source_v1['schema_version']=1
 model=report.combine_config_metadata(source['main'],source['local'])['model']
 route=roster(report._scalar(model.get('default_provider')))
 requirements=report.configuration_requirements(source_v1,route)
 expected='config_agents_compatible'
 assert requirements['source_state']=='observed',requirements
 for name in requirements.get('environment_names',[]):
  source['environment']['process'][name]={'state':'nonempty','nonblank':True,'yaml_value':'truthy','yaml_quoted_safe':True}
  source['environment']['file']['values'][name]={'state':'unset'}
 model=report.combine_config_metadata(source['main'],source['local'])['model']
 provider=report._scalar(model.get('default_provider'))
 result=report.assess_configuration(source,roster(provider),checked_at=STAMP)
 assert result['reason']==expected,(path.name,result)

@pytest.mark.parametrize('name,blocks,process,dotenv', CASES, ids=[case[0] for case in CASES])
def test_admin_packaged_and_cli_share_configuration_results(tmp_path, name, blocks, process, dotenv):
    import shutil
    backend = tmp_path / 'backend'
    services = backend / 'services'
    services.mkdir(parents=True)
    shutil.copyfile(ROOT/'cli/internal/prepare8/report.py', backend/'upgrade_prep_report.py')
    service_path = services/'upgrade_prep.py'
    shutil.copyfile(ROOT/'admin_ui/backend/services/upgrade_prep.py', service_path)
    packaged_spec = importlib.util.spec_from_file_location('packaged_config_gate', service_path)
    packaged = importlib.util.module_from_spec(packaged_spec)
    packaged_spec.loader.exec_module(packaged)
    admin_report = packaged._canonical()
    assert Path(admin_report.__file__) == backend/'upgrade_prep_report.py'
    source = inputs('providers:\n  '+blocks, process, dotenv)
    cli = report.assess_configuration(source, roster(), checked_at=STAMP)
    admin = admin_report.assess_configuration(source, roster(), checked_at=STAMP)
    assert admin == cli
    assert admin['reason'] == 'config_agents_compatible'


def test_unrouted_ambiguity_and_factless_credential_do_not_change_result():
    source=inputs('providers: {fixture: {type: local}, unused_tts: {type: cambai, enabled: on, api_key: "${UNUSED_KEY}"}}')
    source['environment']['process'].pop('UNUSED_KEY',None)
    source['environment']['file']['values'].pop('UNUSED_KEY',None)
    assert report.assess_configuration(source,roster(),checked_at=STAMP)['reason']=='config_agents_compatible'


def test_golden_local_hybrid_declared_llm_resolves_in_runtime(monkeypatch):
    from src.config import load_config
    from src.pipelines.orchestrator import PipelineOrchestrator
    for name in ('OPENAI_API_KEY','ASTERISK_ARI_USERNAME','ASTERISK_ARI_PASSWORD'):
        monkeypatch.setenv(name,'synthetic-key')
    config=load_config(str(ROOT/'config/ai-agent.golden-local-hybrid.yaml'))
    runtime=PipelineOrchestrator(config)
    assert set(config.providers)=={'local','openai_llm'}
    assert 'openai_llm' in runtime._openai_component_configs
    runtime._validate_pipeline_entry('local_hybrid',config.pipelines['local_hybrid'])

@pytest.mark.parametrize('key_present,expected', [(True,'config_agents_compatible'),(False,'config_credentials_missing')])
def test_golden_local_hybrid_assessment_requires_openai_key(key_present,expected):
    text=(ROOT/'config/ai-agent.golden-local-hybrid.yaml').read_text()
    source=inputs(text,{'OPENAI_API_KEY':key_present})
    assert report.assess_configuration(source,roster('local_hybrid'),checked_at=STAMP)['reason']==expected

@pytest.mark.parametrize('engine,file,expected', [
    ({'state':'nonempty','nonblank':True}, {'state':'unset'}, 'present'),
    ({'state':'unset'}, {'state':'nonempty','nonblank':True}, 'present'),
    ({'state':'empty'}, {'state':'nonempty','nonblank':True}, 'missing'),
    ({'state':'unavailable'}, {'state':'nonempty','nonblank':True}, 'unknown'),
])
def test_engine_bindings_precede_dotenv_without_rescuing_unknown_source(engine, file, expected):
    observation={'schema_version':2,'source_state':'observed','process_profile':'engine_container',
                 'process':{'OPENAI_API_KEY':engine},'file':{'schema_version':1,'source_state':'observed',
                 'parser_profile':'python_dotenv_last_binding','values':{'OPENAI_API_KEY':file}}}
    environment=report.qualified_environment_facts(observation)
    assert report.credential_presence('openai',{},environment)==expected


def test_golden_gate_enumeration_covers_all_nine_shipped_baselines():
    assert len(list((ROOT/'config').glob('ai-agent.golden-*.yaml')))==9


def test_known_family_url_without_any_key_is_missing_with_engine_witness():
    source=inputs('providers: {fixture: {type: grok, base_url: "https://api.example.test/v1"}}')
    result=report.assess_configuration(source,roster(),checked_at=STAMP)
    assert result['reason']=='config_credentials_missing'


def test_unset_injected_family_still_removes_nonreference_inline_literal():
    source=inputs('providers: {fixture: {type: deepgram, api_key: "synthetic-inline-literal"}}')
    assert report.assess_configuration(source,roster(),checked_at=STAMP)['reason']=='config_credentials_missing'

@pytest.mark.parametrize('name,url,inline,env,expected', [
 ('fixture_llm','https://api.groq.com/openai/v1','${GROQ_API_KEY}',{'OPENAI_API_KEY':True},'config_credentials_missing'),
 ('deepseek_llm','https://api.deepseek.com/v1','${DEEPSEEK_API_KEY}',{'OPENAI_API_KEY':True},'config_credentials_missing'),
 ('native_llm','http://127.0.0.1:8080/v1','not-needed',{},'config_agents_compatible'),
 ('fixture_llm','https://api.openai.com/v1','discarded',{'OPENAI_API_KEY':True},'config_agents_compatible'),
])
def test_runtime_host_gate_probes(monkeypatch,name,url,inline,env,expected):
 import yaml
 from src.config.loaders import _expand_env_vars_with_defaults
 from src.config.security import inject_provider_api_keys, PROVIDER_KEY_FAMILIES
 for family in PROVIDER_KEY_FAMILIES:
  for variable in family['secret_fields']: monkeypatch.delenv(variable,raising=False)
 for variable in env: monkeypatch.setenv(variable,'synthetic-key')
 block={'type':'openai','chat_base_url':url,'api_key':inline}
 runtime=yaml.safe_load(_expand_env_vars_with_defaults(yaml.safe_dump({'providers':{name:block}})))
 inject_provider_api_keys(runtime)
 source=inputs(yaml.safe_dump({'providers':{name:block, 'local':{'type':'local'}}, 'pipelines':{'fixture':{'stt':'local_stt','llm':name,'tts':'local_tts'}}}),env,route=roster(None,'fixture'))
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']==expected
 metadata=next(entry['fields'] for entry in source['main']['providers'] if entry['name']['value']==name)
 injected=report.apply_provider_injection_metadata(name,metadata,report.qualified_environment_facts(source['environment']))
 assert ('api_key' in injected)==('api_key' in runtime['providers'][name])


def test_shared_type_without_host_witness_is_ambiguous():
 source=inputs('providers: {fixture_llm: {type: openai, base_url: "https://api.openai.com/v1"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True},route=roster(None,'fixture'))
 source['main']['providers'][0]['fields']['base_url']={'endpoint_configured':True}
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_credentials_unavailable'


def test_earlier_host_match_precedes_later_explicit_type(monkeypatch):
 from src.config.security import inject_provider_api_keys
 monkeypatch.setenv('OPENAI_API_KEY','synthetic-openai')
 monkeypatch.setenv('GROQ_API_KEY','synthetic-groq')
 block={'type':'minimax','chat_base_url':'https://api.openai.com/v1'}
 runtime={'providers':{'fixture':dict(block)}}
 inject_provider_api_keys(runtime)
 source=inputs('providers: {fixture_llm: {type: minimax, chat_base_url: "https://api.openai.com/v1"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True},route=roster(None,'fixture'))
 assert runtime['providers']['fixture']['api_key']=='synthetic-openai'
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_agents_compatible'


def test_dynamic_endpoint_witness_is_unknown_even_with_safe_default():
 source=inputs('providers: {fixture_llm: {type: openai, base_url: "${DYNAMIC_ENDPOINT:-https://api.openai.com/v1}"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True},route=roster(None,'fixture'))
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_credentials_unavailable'


def test_family_injection_discards_missing_inline_reference_before_resolution():
 source=inputs('providers: {fixture: {type: deepgram, api_key: "${MISSING_INLINE}"}}',{'DEEPGRAM_API_KEY':True})
 assert report.assess_configuration(source,roster(),checked_at=STAMP)['reason']=='config_agents_compatible'


@pytest.mark.parametrize('active,provider,pipeline,expected', [
 ('fallback','selected',None,'config_agents_compatible'),
 ('selected','fallback',None,'config_credentials_missing'),
 ('fallback','fallback','selected','config_credentials_missing'),
 ('selected','selected','fallback','config_agents_compatible'),
 (None,'fallback',None,'config_metadata_ambiguous'),
])
def test_implicit_pipeline_selection_uses_active_pipeline_for_cli_and_admin(tmp_path,active,provider,pipeline,expected):
 import shutil
 from src.pipelines.orchestrator import selected_pipeline_name
 text='''providers:
  local: {type: local}
  fixture_llm: {type: openai, chat_base_url: "https://synthetic.invalid/v1"}
pipelines:
  selected: {stt: local_stt, llm: fixture_llm, tts: local_tts}
  fallback: {stt: local_stt, llm: local_llm, tts: local_tts}
'''
 if active:
  text+='active_pipeline: '+active+'\n'
 else:
  text+='active_pipeline: null\n'
 route=roster(provider,pipeline)
 source=inputs(text,route=route)
 if active is None:
  source['main'].pop('pipeline_order',None)
 if active or pipeline:
  selected=selected_pipeline_name(pipeline,active,{'selected':None,'fallback':None})
  assert selected==('selected' if expected=='config_credentials_missing' else 'fallback')
 backend=tmp_path/'backend';services=backend/'services';services.mkdir(parents=True)
 shutil.copyfile(ROOT/'cli/internal/prepare8/report.py',backend/'upgrade_prep_report.py')
 service_path=services/'upgrade_prep.py';shutil.copyfile(ROOT/'admin_ui/backend/services/upgrade_prep.py',service_path)
 packaged_spec=importlib.util.spec_from_file_location('packaged_pipeline_gate',service_path)
 packaged=importlib.util.module_from_spec(packaged_spec);packaged_spec.loader.exec_module(packaged)
 admin_report=packaged._canonical()
 cli=report.assess_configuration(source,route,checked_at=STAMP)
 admin=admin_report.assess_configuration(source,route,checked_at=STAMP)
 assert cli==admin
 assert cli['reason']==expected


@pytest.mark.parametrize('unknown_first',[False,True])
def test_ordered_fallback_matches_runtime_and_never_skips_unknown_first(tmp_path,monkeypatch,unknown_first):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator, selected_pipeline_name
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic')
 monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 text='''default_provider: first
active_pipeline: null
providers: {local: {type: local}}
pipelines:
 first: {stt: local_stt, llm: missing_llm, tts: local_tts}
 second: {stt: local_stt, llm: local_llm, tts: local_tts}
'''
 if unknown_first:
  text=text.replace('missing_llm','local_llm')
 path=tmp_path/'ai-agent.yaml';path.write_text(text)
 config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_llm','local_tts')})
 invalid=[]
 for name,entry in config.pipelines.items():
  try:runtime._validate_pipeline_entry(name,entry)
  except Exception:invalid.append(name)
 selected=selected_pipeline_name(None,None,config.pipelines,invalid)
 assert selected==('first' if unknown_first else 'second')
 source=inputs(text,route=roster('first'))
 assert source['main']['pipeline_order']==['first','second']
 if unknown_first:
  next(row['fields'] for row in source['main']['providers'] if row['name']['value']=='local')['enabled']={'typing':'ambiguous'}
 result=report.assess_configuration(source,roster('first'),checked_at=STAMP)
 assert result['reason']==('config_metadata_ambiguous' if unknown_first else 'config_agents_compatible')


def test_pipeline_order_merge_matches_runtime_loader(tmp_path):
 from src.config.loaders import load_yaml_with_local_override
 main='pipelines: {a: {llm: old_llm}, b: {llm: local_llm}, c: {llm: local_llm}}'
 local='pipelines: {b: {llm: local_llm}, a: null, d: {llm: local_llm}}'
 path=tmp_path/'ai-agent.yaml';path.write_text(main);(tmp_path/'ai-agent.local.yaml').write_text(local)
 actual=load_yaml_with_local_override(str(path))
 combined=report.combine_config_metadata(parse_metadata(main),parse_metadata(local))
 assert combined['model']['pipeline_order']==list(actual['pipelines'])==['b','c','d']


@pytest.mark.parametrize('raw,quoted,expected',[
 ('null',False,'config_credentials_missing'),('Null',False,'config_credentials_missing'),
 ('NULL',False,'config_credentials_missing'),('~',False,'config_credentials_missing'),
 (' null ',False,'config_credentials_missing'),('null',True,'config_agents_compatible'),
 ('synthetic-key',False,'config_agents_compatible'),('true',False,'config_agents_compatible'),
])
def test_yaml_null_fact_only_affects_unquoted_bare_refs(raw,quoted,expected,tmp_path):
 from services.upgrade_prep_presence import binding_fact
 import shutil
 ref='"${CUSTOM_KEY}"' if quoted else '${CUSTOM_KEY}'
 text='providers:\n local: {type: local}\n custom_llm:\n  type: openai\n  chat_base_url: https://synthetic.invalid\n  api_key: '+ref+'\npipelines: {fixture: {stt: local_stt, llm: custom_llm, tts: local_tts}}'
 source=inputs(text,route=roster(None,'fixture'))
 source['environment']['process']['CUSTOM_KEY']=binding_fact(raw,defined=True)
 backend=tmp_path/'backend';services=backend/'services';services.mkdir(parents=True)
 shutil.copyfile(ROOT/'cli/internal/prepare8/report.py',backend/'upgrade_prep_report.py')
 service_path=services/'upgrade_prep.py';shutil.copyfile(ROOT/'admin_ui/backend/services/upgrade_prep.py',service_path)
 packaged_spec=importlib.util.spec_from_file_location('packaged_null_gate',service_path)
 packaged=importlib.util.module_from_spec(packaged_spec);packaged_spec.loader.exec_module(packaged)
 cli=report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)
 admin=packaged._canonical().assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)
 assert cli==admin
 assert cli['reason']==expected


@pytest.mark.parametrize('active,expected',[
 ('absent','config_credentials_missing'),('null','config_agents_compatible'),
 ('first','config_credentials_missing'),('second','config_agents_compatible'),
])
def test_absent_active_pins_first_but_explicit_null_skips_missing_key(active,expected,tmp_path,monkeypatch):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator,selected_pipeline_name
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 monkeypatch.delenv('FIRST_API_KEY',raising=False);monkeypatch.delenv('OPENAI_API_KEY',raising=False)
 text='''default_provider: first
providers:
 local: {type: local}
 first_llm: {type: openai, chat_base_url: https://synthetic.invalid}
pipelines:
 first: {stt: local_stt, llm: first_llm, tts: local_tts}
 second: {stt: local_stt, llm: local_llm, tts: local_tts}
'''
 if active!='absent':text+='active_pipeline: '+active+'\n'
 path=tmp_path/'ai-agent.yaml';path.write_text(text);config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_llm','local_tts')})
 invalid=[]
 for name,entry in config.pipelines.items():
  try:runtime._validate_pipeline_entry(name,entry)
  except Exception:invalid.append(name)
 selected=selected_pipeline_name(None,config.active_pipeline,config.pipelines,invalid)
 assert selected==('second' if expected=='config_agents_compatible' else 'first')
 source=inputs(text,route=roster('first'))
 result=report.assess_configuration(source,roster('first'),checked_at=STAMP)
 assert result['reason']==expected


def test_all_automatic_candidates_missing_keys_remains_missing():
 text='active_pipeline: null\nproviders: {local: {type: local}, first_llm: {type: openai, chat_base_url: "https://synthetic.invalid"}}\npipelines: {first: {stt: local_stt, llm: first_llm, tts: local_tts}}'
 source=inputs(text,route=roster('first'))
 assert report.assess_configuration(source,roster('first'),checked_at=STAMP)['reason']=='config_credentials_missing'


def test_shipped_default_without_any_cloud_key_stays_compatible():
 text=(ROOT/'config/ai-agent.yaml').read_text()
 source=inputs(text,route=roster('local_hybrid'))
 assert report.assess_configuration(source,roster('local_hybrid'),checked_at=STAMP)['reason']=='config_agents_compatible'


def test_yaml_null_fact_is_optional_boolean_only():
 assert report._valid_presence_fact({'state':'nonempty','nonblank':True})
 assert report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_null':False})
 assert report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_null':True})
 for value in (None,0,1,'true',[]):
  assert not report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_null':value})


@pytest.mark.parametrize('raw,quoted,accepted',[('null',False,False),('null',True,True),('synthetic-key',False,True)])
def test_yaml_null_assessment_matches_actual_runtime_registration(tmp_path,monkeypatch,raw,quoted,accepted):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator,PipelineOrchestratorError
 from services.upgrade_prep_presence import binding_fact
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 monkeypatch.setenv('CUSTOM_KEY',raw);monkeypatch.delenv('CUSTOM_API_KEY',raising=False);monkeypatch.delenv('OPENAI_API_KEY',raising=False)
 ref='"${CUSTOM_KEY}"' if quoted else '${CUSTOM_KEY}'
 text='default_provider: fixture\nproviders:\n local: {type: local}\n custom_llm:\n  type: openai\n  chat_base_url: https://synthetic.invalid\n  api_key: '+ref+'\npipelines: {fixture: {stt: local_stt, llm: custom_llm, tts: local_tts}}'
 path=tmp_path/'ai-agent.yaml';path.write_text(text);config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_tts')})
 if accepted:runtime._validate_pipeline_entry('fixture',config.pipelines['fixture'])
 else:
  with pytest.raises(PipelineOrchestratorError,match="cannot resolve llm component 'custom_llm'"):
   runtime._validate_pipeline_entry('fixture',config.pipelines['fixture'])
 source=inputs(text,route=roster(None,'fixture'));source['environment']['process']['CUSTOM_KEY']=binding_fact(raw,defined=True)
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']==('config_agents_compatible' if accepted else 'config_credentials_missing')


@pytest.mark.parametrize('later_unknown',[False,True,'typing'])
def test_automatic_first_local_ignores_pipeline_enabled_and_unused_unknown(tmp_path,monkeypatch,later_unknown):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator,selected_pipeline_name
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 monkeypatch.delenv('CUSTOM_API_KEY',raising=False);monkeypatch.delenv('LATER_KEY',raising=False)
 text='''default_provider: first
active_pipeline: null
providers:
 local: {type: local}
 custom_llm: {type: openai, chat_base_url: https://synthetic.invalid/v1, api_key: "${LATER_KEY}"}
pipelines:
 first: {enabled: false, stt: local_stt, llm: local_llm, tts: local_tts}
 later: {stt: local_stt, llm: custom_llm, tts: local_tts}
'''
 path=tmp_path/'ai-agent.yaml';path.write_text(text);config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_llm','local_tts')})
 invalid=[]
 for name,entry in config.pipelines.items():
  try:runtime._validate_pipeline_entry(name,entry)
  except Exception:invalid.append(name)
 assert selected_pipeline_name(None,config.active_pipeline,config.pipelines,invalid)=='first'
 source=inputs(text,route=roster('first'))
 if later_unknown=='typing':
  next(row['fields'] for row in source['main']['providers'] if row['name']['value']=='custom_llm')['enabled']={'typing':'ambiguous'}
  discovery={key:value for key,value in source.items() if key!='environment'};discovery['schema_version']=1
  assert report.configuration_requirements(discovery,roster('first'))['source_state']=='observed'
 elif later_unknown:source['environment']['process']['LATER_KEY']={'state':'unavailable'}
 assert report.assess_configuration(source,roster('first'),checked_at=STAMP)['reason']=='config_agents_compatible'


@pytest.mark.parametrize('active,first_llm,expected',[
 (None,'missing_llm','config_route_unresolved'),
 ('null','disabled_llm','config_agents_compatible'),
])
def test_first_invalid_pin_and_disabled_provider_scan_match_runtime(tmp_path,monkeypatch,active,first_llm,expected):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator,selected_pipeline_name
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 text='''default_provider: first
providers:
 local: {type: local}
 disabled_llm: {type: openai, enabled: false, chat_base_url: https://synthetic.invalid/v1, api_key: not-needed}
pipelines:
 first: {stt: local_stt, llm: FIRST_LLM, tts: local_tts}
 second: {stt: local_stt, llm: local_llm, tts: local_tts}
'''.replace('FIRST_LLM',first_llm)
 if active is not None:text+='active_pipeline: '+active+'\n'
 path=tmp_path/'ai-agent.yaml';path.write_text(text);config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_llm','local_tts')})
 invalid=[]
 for name,entry in config.pipelines.items():
  try:runtime._validate_pipeline_entry(name,entry)
  except Exception:invalid.append(name)
 assert 'first' in invalid
 assert selected_pipeline_name(None,config.active_pipeline,config.pipelines,invalid)==('first' if active is None else 'second')
 source=inputs(text,route=roster('first'))
 assert report.assess_configuration(source,roster('first'),checked_at=STAMP)['reason']==expected


def test_shipped_default_with_synthetic_cloud_keys_is_compatible():
 text=(ROOT/'config/ai-agent.yaml').read_text()
 names=set(re.findall(r'\$\{([A-Za-z_][A-Za-z0-9_]*)',text))
 assert 'OPENAI_API_KEY' in names
 source=inputs(text,{name:True for name in names},route=roster('local_hybrid'))
 assert source['environment']['process']['OPENAI_API_KEY']=={'state':'nonempty','nonblank':True,'yaml_value':'truthy','yaml_quoted_safe':True}
 assert report.assess_configuration(source,roster('local_hybrid'),checked_at=STAMP)['reason']=='config_agents_compatible'


@pytest.mark.parametrize('raw,witness',[
 ('\u00a0null\u00a0','truthy'),('null','null'),('false','falsy'),('0','falsy'),
 ('[]','falsy'),('{}','falsy'),(' ','null'),("' '",'blank'),("''",'falsy'),
 ('true','truthy'),('7','truthy'),('synthetic-key','truthy')])
@pytest.mark.parametrize('quoted',[False,True])
@pytest.mark.parametrize('default',[False,True])
@pytest.mark.parametrize('legacy',[False,True])
def test_yaml_value_witness_matches_actual_runtime_registration(tmp_path,monkeypatch,raw,witness,quoted,default,legacy):
 from src.config import load_config
 from src.pipelines.orchestrator import PipelineOrchestrator,PipelineOrchestratorError
 monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
 monkeypatch.setenv('CUSTOM_KEY',raw);monkeypatch.delenv('OPENAI_API_KEY',raising=False)
 if legacy:monkeypatch.setenv('CUSTOM_API_KEY','synthetic-legacy')
 else:monkeypatch.delenv('CUSTOM_API_KEY',raising=False)
 ref='${CUSTOM_KEY:-synthetic-default}' if default else '${CUSTOM_KEY}'
 if quoted:ref='"'+ref+'"'
 text='default_provider: fixture\nproviders:\n local: {type: local}\n custom_llm:\n  type: openai\n  chat_base_url: https://synthetic.invalid\n  api_key: '+ref+'\npipelines: {fixture: {stt: local_stt, llm: custom_llm, tts: local_tts}}'
 path=tmp_path/'ai-agent.yaml';path.write_text(text);config=load_config(str(path))
 runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_tts')})
 accepted=bool(raw.strip()) if quoted else witness=='truthy' or legacy and witness in ('null','falsy')
 if accepted:runtime._validate_pipeline_entry('fixture',config.pipelines['fixture'])
 else:
  with pytest.raises(PipelineOrchestratorError,match="cannot resolve llm component 'custom_llm'"):
   runtime._validate_pipeline_entry('fixture',config.pipelines['fixture'])
 source=inputs(text,process={'CUSTOM_API_KEY':legacy},route=roster(None,'fixture'))
 source['environment']['process']['CUSTOM_KEY']={'state':'nonempty','nonblank':bool(raw.strip()),'yaml_value':witness,'yaml_quoted_safe':not any(char in raw for char in ("'",'"','\\','$'))}
 expected='config_agents_compatible' if accepted else 'config_credentials_missing'
 if quoted and not source['environment']['process']['CUSTOM_KEY']['yaml_quoted_safe']:expected='config_metadata_ambiguous'
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']==expected


@pytest.mark.parametrize('witness',['null','falsy','blank','truthy','unknown'])
def test_yaml_value_fact_accepts_only_known_enum(witness):
 fact={'state':'nonempty','nonblank':True,'yaml_value':witness}
 assert report._valid_presence_fact(fact)
 assert report._valid_presence_fact(dict(fact,yaml_null=False))
 assert not report._valid_presence_fact(dict(fact,state='unset'))


@pytest.mark.parametrize('witness',[None,True,False,0,1,[],{},'present',''])
def test_yaml_value_fact_rejects_invalid_enum(witness):
 assert not report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_value':witness})


@pytest.mark.parametrize('default',[False,True])
@pytest.mark.parametrize('quoted',[False,True])
@pytest.mark.parametrize('proof',[{}, {'yaml_value':'unknown'}, {'yaml_null':False}])
def test_unproved_yaml_expansion_is_unknown_without_literal_safety_proof(default,quoted,proof):
 token=dict(environment='CUSTOM_KEY',reference_kind='default' if default else 'bare',quoted=quoted,
            default_present=default,default_raw_nonempty=default,default_safe=True)
 env=report._EngineEnvironment(CUSTOM_KEY=dict(state='nonempty',nonblank=True,**proof))
 assert report._reference_resolution(token,env)=='unknown'


@pytest.mark.parametrize('default',[False,True])
def test_legacy_yaml_null_proof_remains_accepted_for_unquoted_references(default):
 token=dict(environment='CUSTOM_KEY',reference_kind='default' if default else 'bare',quoted=False,
            default_present=default,default_raw_nonempty=default,default_safe=True)
 env=report._EngineEnvironment(CUSTOM_KEY={'state':'nonempty','nonblank':True,'yaml_null':True})
 assert report._reference_resolution(token,env)=='empty'


@pytest.mark.parametrize('raw,actual',[
 ('$EMPTY',False),('$SET',True),('synthetic-private-"broken',None),("synthetic-private-'broken",None),
 ('false',True),('0',True),(' ',False)])
@pytest.mark.parametrize('quote',["'",'"'])
@pytest.mark.parametrize('default',[False,True])
def test_unsafe_quoted_expansion_matches_actual_loader_and_stays_unknown(tmp_path,monkeypatch,raw,actual,quote,default):
 from src.config.loaders import load_yaml_with_env_expansion
 from src.config.security import inject_provider_api_keys
 from src.pipelines.orchestrator import PipelineOrchestrator
 from types import SimpleNamespace
 import yaml
 monkeypatch.setenv('SOURCE',raw);monkeypatch.setenv('EMPTY','');monkeypatch.setenv('SET','synthetic-present')
 monkeypatch.delenv('CUSTOM_API_KEY',raising=False);monkeypatch.delenv('OPENAI_API_KEY',raising=False)
 ref='${SOURCE:-synthetic-default}' if default else '${SOURCE}'
 text='providers:\n local: {type: local}\n custom_llm:\n  type: openai\n  chat_base_url: https://synthetic.invalid\n  api_key: '+quote+ref+quote+'\npipelines: {fixture: {stt: local_stt, llm: custom_llm, tts: local_tts}}'
 path=tmp_path/'unsafe.yaml';path.write_text(text)
 # A quote is a syntax failure only in its matching outer quote context.
 invalid=actual is None and quote in raw
 if invalid:
  with pytest.raises(yaml.YAMLError):load_yaml_with_env_expansion(str(path))
 else:
  data=load_yaml_with_env_expansion(str(path));inject_provider_api_keys(data)
  runtime=PipelineOrchestrator.__new__(PipelineOrchestrator);runtime.config=SimpleNamespace(providers=data['providers'])
  registered=[];runtime._make_openai_llm_factory=lambda config:object();runtime.register_factory=lambda name,factory:registered.append(name)
  runtime._register_configured_llm_factories()
  assert bool(registered)==(True if actual is None else actual)
 source=inputs(text,route=roster(None,'fixture'))
 safe=raw in ('false','0',' ')
 source['environment']['process']['SOURCE']={'state':'nonempty','nonblank':bool(raw.strip()),'yaml_value':'unknown','yaml_quoted_safe':safe}
 expected=('config_agents_compatible' if actual else 'config_credentials_missing') if safe else 'config_metadata_ambiguous'
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']==expected


@pytest.mark.parametrize('flag',[True,False])
def test_quoted_safety_fact_is_optional_strict_boolean(flag):
 assert report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_quoted_safe':flag})
 assert not report._valid_presence_fact({'state':'empty','yaml_quoted_safe':flag})


@pytest.mark.parametrize('flag',[None,0,1,'true',[],{}])
def test_quoted_safety_fact_rejects_nonboolean(flag):
 assert not report._valid_presence_fact({'state':'nonempty','nonblank':True,'yaml_quoted_safe':flag})


@pytest.mark.parametrize('proof',[{}, {'yaml_quoted_safe':False}])
def test_legacy_quoted_facts_without_literal_safety_proof_are_unknown(proof):
 token=dict(environment='SOURCE',reference_kind='bare',quoted=True,default_present=False,default_raw_nonempty=False,default_safe=True)
 environment=report._EngineEnvironment(SOURCE=dict(state='nonempty',nonblank=True,**proof))
 assert report._reference_resolution(token,environment)=='unknown'


@pytest.mark.parametrize('missing_key,expected', [
    (None, 'config_route_unresolved'),
    ('DEEPGRAM_API_KEY', 'config_credentials_missing'),
    ('OPENAI_API_KEY', 'config_credentials_missing'),
    ('CAMB_API_KEY', 'config_route_unresolved'),
])
def test_golden_cambai_prepare_retains_existing_shared_tts_limitation(missing_key,expected):
    # Existing Prepare limitation: shared-provider fallback supports local/openai,
    # while runtime also accepts providers.cambai as backing cambai_tts.
    # The golden runtime repair does not change that separate metadata resolver.
    text=(ROOT/'config/ai-agent.golden-cambai.yaml').read_text()
    keys={'DEEPGRAM_API_KEY', 'OPENAI_API_KEY', 'CAMB_API_KEY'}
    route=roster(None,'cambai_pipeline')
    source=inputs(text,{name:name!=missing_key for name in keys},route=route)
    assert report.assess_configuration(source,route,checked_at=STAMP)['reason']==expected
    discovery={key:value for key,value in source.items() if key!='environment'}
    discovery['schema_version']=1
    assert report.configuration_requirements(discovery,route)['source_state']=='unavailable'
