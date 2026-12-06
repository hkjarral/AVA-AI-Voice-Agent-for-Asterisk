"""Requirements are canonical, bounded and selected before credential reads."""
import importlib.util
from pathlib import Path

import pytest
from services.upgrade_prep_inputs import parse_metadata

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('requirements_report',ROOT/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)


def source(text):
    return {'schema_version':1,'main':parse_metadata(text),
        'local':{'schema_version':1,'source_state':'missing'},
        'external':{'schema_version':1,'source_state':'observed','contexts':[]}}


def roster(provider='fixture',pipeline=None):
    return {'source_state':'observed','migration_complete':True,
        'rows':[{'slug':'fixture','active':True,'default':True,'provider':provider,'pipeline':pipeline}]}


def test_only_required_active_route_selects_environment_names():
    inputs=source('providers: {fixture: {type: openai_realtime}, unused: {type: google_live, api_key_env: UNUSED_KEY}}')
    agents=roster();agents['rows'].append({'slug':'unused','active':False,'default':False,'provider':'unused','pipeline':None})
    result=report.configuration_requirements(inputs,agents)
    assert result['source_state']=='observed'
    assert result['environment_names']==['OPENAI_API_KEY']


def test_all_required_stages_are_selected_before_any_missing_key_stops_assessment():
    inputs=source('''providers:
  openai_stt: {type: openai}
  cloud_llm: {type: openai, api_key_env: SELECTED_KEY}
  local_tts: {type: local}
pipelines: {fixture: {stt: openai_stt, llm: cloud_llm, tts: local_tts}}
''')
    result=report.configuration_requirements(inputs,roster(provider='',pipeline='fixture'))
    assert result['source_state']=='observed'
    assert result['environment_names']==['OPENAI_API_KEY','SELECTED_KEY']


def test_local_route_never_selects_unneeded_secret_fields_or_environment():
    inputs=source('providers: {fixture: {type: local, api_key_env: UNUSED_KEY, api_key_file: /synthetic/unneeded}}')
    result=report.configuration_requirements(inputs,roster())
    assert result['source_state']=='observed'
    assert result['environment_names']==[]


@pytest.mark.parametrize('later',['null','on'])
def test_shared_selection_extraction_preserves_existing_first_stage_failure_priority(later):
    inputs=source('providers: {openai_stt: {type: openai}}\npipelines: {fixture: {stt: openai_stt, llm: '+later+', tts: null}}')
    model=report.combine_config_metadata(inputs['main'],inputs['local'])['model']
    row=roster(provider='',pipeline='fixture')['rows'][0]
    assert report._required_route(model,row,{'OPENAI_API_KEY':False})=='config_credentials_missing'


def test_native_projection_associates_private_file_references_without_reading_or_forwarding_them(monkeypatch):
    import builtins
    import json
    def forbidden(*args,**kwargs):raise AssertionError('projection must not read credentials')
    monkeypatch.setattr(builtins,'open',forbidden)
    captured=[]
    result=parse_metadata('providers: {fixture: {type: openai_realtime, api_key_file: /synthetic/private/fixture}}',
        file_reference=lambda section,owner,field,path:captured.append((section,owner,field,path)))
    assert captured==[('providers','fixture','api_key_file','/synthetic/private/fixture')]
    assert result['source_state']=='observed' and '/synthetic/private' not in json.dumps(result)


def test_native_projection_never_registers_unproved_file_expansion_as_a_literal_path():
    captured=[]
    result=parse_metadata('providers: {fixture: {api_key_file: "${SOURCE}"}}',
        file_reference=lambda *args:captured.append(args))
    assert captured==[]
    assert result['providers'][0]['fields']['api_key_file']=={'typing':'ambiguous'}


def test_selected_environment_set_is_refused_not_truncated_at_its_bound():
    inputs=source('providers:\n'+''.join('  fixture_'+str(i)+': {type: openai_realtime, api_key_env: KEY_'+str(i)+'}\n' for i in range(260)))
    agents={'source_state':'observed','migration_complete':True,'rows':[
        {'slug':'fixture_'+str(i),'active':True,'default':i==0,'provider':'fixture_'+str(i),'pipeline':None} for i in range(260)]}
    assert report.configuration_requirements(inputs,agents)=={'schema_version':1,'source_state':'too_large'}


def test_shared_openai_base_file_keeps_its_actual_source_owner():
    inputs=source('''providers:
  openai: {enabled: true, api_key_file: /synthetic/base, api_key_env: BASE_KEY}
  openai_stt: {type: openai}
  local_llm: {type: local}
  local_tts: {type: local}
pipelines: {fixture: {stt: openai_stt, llm: local_llm, tts: local_tts}}
''')
    result=report.configuration_requirements(inputs,roster(provider='',pipeline='fixture'))
    assert result['source_state']=='observed'
    assert result['environment_names']==['BASE_KEY','OPENAI_API_KEY']
    assert result['file_fields']==[{'provider':'openai','field':'api_key_file'}]


def test_component_null_file_override_does_not_resurrect_the_base_file():
    inputs=source('''providers:
  openai: {enabled: true, api_key_file: /synthetic/base, api_key_env: BASE_KEY}
  openai_stt: {type: openai, api_key_file: null}
  local_llm: {type: local}
  local_tts: {type: local}
pipelines: {fixture: {stt: openai_stt, llm: local_llm, tts: local_tts}}
''')
    result=report.configuration_requirements(inputs,roster(provider='',pipeline='fixture'))
    assert result['source_state']=='observed' and result['file_fields']==[]
