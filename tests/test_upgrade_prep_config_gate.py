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
def inputs(text, process=None, dotenv=None):
 source = {'schema_version':1,'main':parse_metadata(text),'local':{'schema_version':1,'source_state':'missing'},'external':{'schema_version':1,'source_state':'observed','contexts':[]}}
 requirements = report.configuration_requirements(source, roster())
 names = set(requirements.get('environment_names', [])) | set(process or {}) | set(dotenv or {})
 def facts(values):
  return {name:{'state':'nonempty','nonblank':True} if values.get(name) else {'state':'unset'} for name in names}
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
 expected='config_route_unresolved' if path.name=='ai-agent.golden-local-hybrid.yaml' else 'config_agents_compatible'
 assert requirements['source_state']==('unavailable' if expected=='config_route_unresolved' else 'observed'),requirements
 for name in requirements.get('environment_names',[]):
  source['environment']['process'][name]={'state':'nonempty','nonblank':True}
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


def test_golden_local_hybrid_missing_llm_is_also_refused_by_runtime(monkeypatch):
    from src.config import load_config
    from src.pipelines.orchestrator import PipelineOrchestrator, PipelineOrchestratorError
    for name in ('OPENAI_API_KEY','ASTERISK_ARI_USERNAME','ASTERISK_ARI_PASSWORD'):
        monkeypatch.setenv(name,'synthetic-key')
    config=load_config(str(ROOT/'config/ai-agent.golden-local-hybrid.yaml'))
    runtime=PipelineOrchestrator(config)
    assert set(config.providers)=={'local'}
    assert runtime._openai_component_configs=={}
    with pytest.raises(PipelineOrchestratorError,match="cannot resolve llm component 'openai_llm'"):
        runtime._validate_pipeline_entry('local_hybrid',config.pipelines['local_hybrid'])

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
 source=inputs(yaml.safe_dump({'providers':{name:block, 'local':{'type':'local'}}, 'pipelines':{'fixture':{'stt':'local_stt','llm':name,'tts':'local_tts'}}}),env)
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']==expected
 metadata=next(entry['fields'] for entry in source['main']['providers'] if entry['name']['value']==name)
 injected=report.apply_provider_injection_metadata(name,metadata,report.qualified_environment_facts(source['environment']))
 assert ('api_key' in injected)==('api_key' in runtime['providers'][name])


def test_shared_type_without_host_witness_is_ambiguous():
 source=inputs('providers: {fixture_llm: {type: openai, base_url: "https://api.openai.com/v1"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True})
 source['main']['providers'][0]['fields']['base_url']={'endpoint_configured':True}
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_credentials_unavailable'


def test_earlier_host_match_precedes_later_explicit_type(monkeypatch):
 from src.config.security import inject_provider_api_keys
 monkeypatch.setenv('OPENAI_API_KEY','synthetic-openai')
 monkeypatch.setenv('GROQ_API_KEY','synthetic-groq')
 block={'type':'minimax','chat_base_url':'https://api.openai.com/v1'}
 runtime={'providers':{'fixture':dict(block)}}
 inject_provider_api_keys(runtime)
 source=inputs('providers: {fixture_llm: {type: minimax, chat_base_url: "https://api.openai.com/v1"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True})
 assert runtime['providers']['fixture']['api_key']=='synthetic-openai'
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_agents_compatible'


def test_dynamic_endpoint_witness_is_unknown_even_with_safe_default():
 source=inputs('providers: {fixture_llm: {type: openai, base_url: "${DYNAMIC_ENDPOINT:-https://api.openai.com/v1}"}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: fixture_llm, tts: local_tts}}',{'OPENAI_API_KEY':True})
 assert report.assess_configuration(source,roster(None,'fixture'),checked_at=STAMP)['reason']=='config_credentials_unavailable'


def test_family_injection_discards_missing_inline_reference_before_resolution():
 source=inputs('providers: {fixture: {type: deepgram, api_key: "${MISSING_INLINE}"}}',{'DEEPGRAM_API_KEY':True})
 assert report.assess_configuration(source,roster(),checked_at=STAMP)['reason']=='config_agents_compatible'
