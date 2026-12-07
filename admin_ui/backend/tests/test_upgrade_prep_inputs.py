"""The existing YAML parser emits typed, secret-free metadata only."""
import json
import pytest

from services import upgrade_prep_inputs as inputs


@pytest.mark.parametrize('text,ambiguous',[
    ('providers: {fixture: {type: local, enabled: true}}',False),
    ('providers: {fixture: {type: local, enabled: on}}',True),
    ('providers: {"on": {type: local, enabled: false}}',False),
    ('providers: {on: {type: local, enabled: false}}',True),
    ('providers: {fixture: {type: local, enabled: "true"}}',True),
    ('defaults: &base {enabled: on}\nproviders: {fixture: {<<: *base, type: local, enabled: true}}',False),
    ('defaults: &base {enabled: true}\nproviders: {fixture: {<<: *base, type: local}}',False),
    ('prompt: "yes on off no"\nproviders: {fixture: {type: local, enabled: true, prompt: "on no yes"}}',False),
])
def test_typed_metadata_preserves_only_relevant_parity_uncertainty(text,ambiguous):
    result=inputs.parse_metadata(text)
    assert result['source_state']=='observed'
    assert ('ambiguous' in json.dumps(result)) is ambiguous
    assert 'prompt' not in json.dumps(result) and 'defaults' not in json.dumps(result)


def test_credential_metadata_never_forwards_literal_or_default_values():
    sentinel='synthetic-private-credential'
    result=inputs.parse_metadata('providers:\n  fixture:\n    type: openai_realtime\n    api_key: '+sentinel+'\n    agent_id: ${FIXTURE_AGENT:-'+sentinel+'}\n    api_key_env: FIXTURE_KEY\n    api_key_file: /synthetic/private/path\n    instructions: '+sentinel+'\n')
    encoded=json.dumps(result)
    assert sentinel not in encoded and '/synthetic/private/path' not in encoded and 'instructions' not in encoded
    fields=result['providers'][0]['fields']
    assert fields['api_key']=={'literal_present':True}
    assert fields['agent_id']=={'environment':'FIXTURE_AGENT','default_present':True,
        'reference_kind':'default','quoted':False,'default_raw_nonempty':True,'default_safe':True}
    assert fields['api_key_file']=={'file_state':'unknown'}


@pytest.mark.parametrize('text',[
    'providers: [', 'providers: {fixture: {type: local, type: other}}',
    'providers: &cycle {fixture: *cycle}', '!!python/object:synthetic {}',
])
def test_invalid_yaml_is_fixed_not_a_source_exception(text):
    result=inputs.parse_metadata(text)
    assert result=={'schema_version':1,'source_state':'invalid'}
    assert 'synthetic' not in json.dumps(result)


def test_metadata_preserves_explicit_null_deletions_without_merging_sources():
    result=inputs.parse_metadata('default_provider: null\nproviders: {fixture: null}\ncontexts: {old: null}\n')
    assert result['default_provider'] is None
    assert result['providers']==[{'name':{'value':'fixture'},'fields':None}]
    assert result['contexts']==[{'name':{'value':'old'},'fields':None}]


def test_size_budget_is_not_checked_without_parsing_or_echo():
    assert inputs.parse_metadata('x'*(1024*1024+1))=={'schema_version':1,'source_state':'too_large'}


def test_identifier_fields_cannot_forward_urls_or_arbitrary_non_identifier_text():
    result=inputs.parse_metadata('providers: {fixture: {type: "https://synthetic:private@invalid", api_key_env: "not an env name"}}')
    assert result['providers'][0]['fields']=={'type':{'typing':'ambiguous'},'api_key_env':{'typing':'ambiguous'}}
    assert 'private' not in json.dumps(result)


def test_unreadable_credential_file_metadata_stays_unknown_not_invalid_config():
    def unavailable(path):raise PermissionError('synthetic-private-value')
    result=inputs.parse_metadata('providers: {fixture: {type: local, api_key_file: /synthetic/path}}',file_presence=unavailable)
    assert result['source_state']=='observed'
    assert result['providers'][0]['fields']['api_key_file']=={'file_state':'unknown'}


def test_normal_pipeline_options_and_scalar_refs_are_selected_without_text_or_urls():
    result=inputs.parse_metadata('pipelines:\n  fixture:\n    provider: openai\n    stt: local_stt\n    llm: openai_llm\n    tts: local_tts\n    options:\n      llm:\n        model: synthetic-private-model\n        base_url: https://synthetic.invalid/v1\n        api_key: synthetic-private-key\n')
    fields=result['pipelines'][0]['fields']
    assert fields['provider']=={'value':'openai'}
    assert fields['llm']=={'value':'openai_llm'}
    assert fields['options']=={'llm':{'base_url':{'endpoint_configured':True,'host_membership':dict.fromkeys(('openai','groq','minimax','telnyx'),False)},'api_key':{'literal_present':True}}}
    assert 'synthetic' not in json.dumps(result)


def test_nested_stage_mapping_remains_explicitly_unobserved_not_silently_omitted():
    result=inputs.parse_metadata('pipelines: {fixture: {stt: {provider: local_stt}, llm: openai_llm, tts: local_tts}}')
    assert result['pipelines'][0]['fields']['stt']=={'typing':'ambiguous'}


def test_supported_provider_backed_pipeline_shorthand_is_preserved():
    result=inputs.parse_metadata('pipelines: {fixture: openai}')
    assert result['source_state']=='observed'
    assert result['pipelines'][0]['fields']=={'provider_shorthand':{'value':'openai'}}


def test_missing_and_explicit_null_local_fields_remain_distinct():
    missing=inputs.parse_metadata('providers: {fixture: {type: local}}')
    explicit=inputs.parse_metadata('providers: {fixture: {type: local, enabled: null}}')
    assert 'enabled' not in missing['providers'][0]['fields']
    assert explicit['providers'][0]['fields']['enabled'] is None


def test_excessive_native_node_depth_is_too_large_not_invalid_configuration():
    text='prompt: '+'['*40+'value'+']'*40
    assert inputs.parse_metadata(text)=={'schema_version':1,'source_state':'too_large'}


def test_explicit_null_document_is_preserved_for_role_specific_override_rules():
    assert inputs.parse_metadata('null')=={'schema_version':1,'source_state':'observed','document_null':True}
    assert inputs.parse_metadata('# no override')=={'schema_version':1,'source_state':'observed'}


def canonical():
    import importlib.util
    from pathlib import Path
    path=Path(__file__).resolve().parents[3]/'cli/internal/prepare8/report.py'
    spec=importlib.util.spec_from_file_location('canonical_preparation',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def test_main_local_precedence_clears_only_overridden_scalar_ambiguity():
    main=inputs.parse_metadata('providers: {fixture: {type: local, enabled: on}}')
    local=inputs.parse_metadata('providers: {fixture: {enabled: true}}')
    result=canonical().combine_config_metadata(main,local)
    assert result=={'source_state':'observed','model':{'providers':{'fixture':{'type':{'value':'local'},'enabled':{'value':True}}}}}


def test_local_null_deletion_differs_from_missing_and_main_null_definition():
    main=inputs.parse_metadata('pipelines: {fixture: null}\nproviders: {fixture: {type: local, enabled: false}}')
    absent={'schema_version':1,'source_state':'missing'}
    kept=canonical().combine_config_metadata(main,absent)
    assert kept['model']['pipelines']=={'fixture':None}
    local=inputs.parse_metadata('pipelines: {fixture: null}\nproviders: {fixture: {enabled: null}}')
    deleted=canonical().combine_config_metadata(main,local)
    assert deleted['model']['pipelines']=={}
    assert deleted['model']['providers']['fixture']=={'type':{'value':'local'}}
    assert canonical().combine_config_metadata(main,inputs.parse_metadata('null'))==kept


def test_unknown_local_observation_cannot_be_assumed_absent():
    main=inputs.parse_metadata('providers: {fixture: {type: local}}')
    assert canonical().combine_config_metadata(main,None)=={'source_state':'unavailable'}
    assert canonical().combine_config_metadata(main,{'schema_version':1,'source_state':'unavailable'})=={'source_state':'unavailable'}


def test_unknown_metadata_fields_are_protocol_unavailable_not_known_invalid_config():
    main=inputs.parse_metadata('providers: {fixture: {type: local}}')
    main['providers'][0]['fields']['private_token']='synthetic-private-value'
    assert canonical().combine_config_metadata(main,{'schema_version':1,'source_state':'missing'})=={'source_state':'unavailable'}


def test_unresolved_declaration_keys_remain_ambiguous_after_partial_local_override():
    main=inputs.parse_metadata('providers: {on: {type: local}}')
    local=inputs.parse_metadata('providers: {fixture: {enabled: true}}')
    assert canonical().combine_config_metadata(main,local)['model']['providers']=={'typing':'ambiguous'}


def test_provider_names_that_match_wrapper_keys_do_not_drop_unrelated_declarations():
    main=inputs.parse_metadata('providers: {value: {type: local}, fixture: {type: local, enabled: false}}')
    local=inputs.parse_metadata('providers: {fixture: {enabled: true}}')
    model=canonical().combine_config_metadata(main,local)['model']
    assert set(model['providers'])=={'value','fixture'}
    assert model['providers']['fixture']=={'type':{'value':'local'},'enabled':{'value':True}}


def test_active_pipeline_is_preserved_in_typed_metadata_and_local_precedence():
    main=inputs.parse_metadata('active_pipeline: fixture\nproviders: {fixture: {type: local}}')
    local=inputs.parse_metadata('active_pipeline: null')
    assert main['active_pipeline']=={'value':'fixture'}
    assert 'active_pipeline' not in canonical().combine_config_metadata(main,local)['model']


def test_invalid_metadata_schema_never_becomes_a_known_config_failure():
    main={'schema_version':True,'source_state':'invalid'}
    local={'schema_version':1,'source_state':'missing'}
    assert canonical().combine_config_metadata(main,local)=={'source_state':'unavailable'}


@pytest.mark.parametrize('text',[
    'default_provider: local\n---\ndefault_provider: openai',
    'default_provider: local\n---',
    '---\n---\ndefault_provider: local',
])
def test_all_additional_yaml_documents_are_invalid_including_an_empty_second(text):
    assert inputs.parse_metadata(text)=={'schema_version':1,'source_state':'invalid'}


@pytest.mark.parametrize('field', ['base_url','ws_url','chat_base_url','tts_base_url','realtime_base_url'])
@pytest.mark.parametrize('quoted', [True,False])
def test_exact_endpoint_default_is_presence_only_and_never_forwards_its_value(field,quoted):
    endpoint='${FIXTURE_ENDPOINT:-https://synthetic-private.example.test/v1}'
    scalar=json.dumps(endpoint) if quoted else endpoint
    source=inputs.parse_metadata('providers:\n  fixture:\n    '+field+': '+scalar+'\n')
    assert source['source_state']=='observed'
    assert source['providers'][0]['fields'][field]=={'endpoint_configured':True}
    encoded=json.dumps(source)
    assert 'synthetic-private' not in encoded and 'FIXTURE_ENDPOINT' not in encoded
    canonical()._config_metadata_model(source)


@pytest.mark.parametrize('endpoint', [
    '${FIXTURE_ENDPOINT}', '${FIXTURE_ENDPOINT:=https://example.test}',
    'prefix-${FIXTURE_ENDPOINT:-https://example.test}', '${FIXTURE_ENDPOINT:-https://example.test}/suffix',
    '${FIXTURE_ENDPOINT:-${OTHER_ENDPOINT}}', '${FIXTURE_ENDPOINT:-https://example.test/$OTHER_ENDPOINT}',
    '${FIXTURE_ENDPOINT:-https://example.test/#fragment}', '${FIXTURE_ENDPOINT:-https://example.test/ bad}',
    '${FIXTURE_ENDPOINT:-https://example.test/"quoted"}', '${FIXTURE_ENDPOINT:-https://example.test/\\path}',
])
def test_unproved_or_unsafe_endpoint_expressions_remain_ambiguous(endpoint):
    source=inputs.parse_metadata('providers: {fixture: {ws_url: '+json.dumps(endpoint)+'}}')
    assert source['providers'][0]['fields']['ws_url']=={'typing':'ambiguous'}


@pytest.mark.parametrize('value', [True,123,[],{}])
def test_endpoint_default_does_not_relax_scalar_type_validation(value):
    source=inputs.parse_metadata('providers: {fixture: {ws_url: '+json.dumps(value)+'}}')
    assert source['providers'][0]['fields']['ws_url']=={'typing':'ambiguous'}


@pytest.mark.parametrize('host,family', [('api.openai.com','openai'),('api.groq.com','groq'),('api.minimax.io','minimax'),('api.minimaxi.com','minimax'),('api.telnyx.com','telnyx'),('synthetic-private.example.test',None)])
def test_endpoint_host_witness_is_boolean_only(host,family):
    source=inputs.parse_metadata('providers: {fixture: {chat_base_url: "https://'+host+'/secret-path"}}')
    token=source['providers'][0]['fields']['chat_base_url']
    assert token=={'endpoint_configured':True,'host_membership':{name:name==family for name in ('openai','groq','minimax','telnyx')}}
    assert host not in json.dumps(source) and 'secret-path' not in json.dumps(source)
    canonical()._config_metadata_model(source)


@pytest.mark.parametrize('text,order',[
    ('pipelines: {zeta: {}, alpha: {}}',['zeta','alpha']),
    ('base: &base {zeta: {}, alpha: {}}\npipelines: {<<: *base, zeta: null, last: {}}',['zeta','alpha','last']),
    ('pipelines: {}',[]),
    ('pipelines: null',None),
    ('providers: {}',None),
    ('pipelines: {"https://synthetic.invalid": {}}',None),
])
def test_pipeline_order_projects_native_declaration_order_without_values(text,order):
    result=inputs.parse_metadata(text)
    assert result['source_state']=='observed'
    if order is None:assert 'pipeline_order' not in result
    else:assert result['pipeline_order']==order
    assert 'https:' not in json.dumps(result)


def test_pipeline_order_overlay_matches_runtime_dictionary_merge():
    import importlib.util
    from pathlib import Path
    import yaml
    from src.config.loaders import deep_merge_dicts
    spec=importlib.util.spec_from_file_location('admin_order_report',Path(__file__).resolve().parents[3]/'cli/internal/prepare8/report.py')
    report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
    main='pipelines: {a: {}, b: {}, c: {}}\n'
    local='pipelines: {b: {llm: local_llm}, a: null, d: {}}\n'
    native=deep_merge_dicts(yaml.safe_load(main),yaml.safe_load(local))
    combined=report.combine_config_metadata(inputs.parse_metadata(main),inputs.parse_metadata(local))
    assert combined['source_state']=='observed'
    assert combined['model']['pipeline_order']==list(native['pipelines'])==['b','c','d']


def test_deleting_first_pipeline_moves_absent_active_pin_to_next_declaration():
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('admin_pin_report',Path(__file__).resolve().parents[3]/'cli/internal/prepare8/report.py')
    report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
    main=inputs.parse_metadata('providers: {local: {type: local}}\npipelines: {a: {stt: missing_stt, llm: missing_llm, tts: missing_tts}, b: {stt: local_stt, llm: local_llm, tts: local_tts}}\n')
    local=inputs.parse_metadata('pipelines: {a: null}\n')
    combined=report.combine_config_metadata(main,local)
    assert combined['model']['pipeline_order']==['b']
    assert 'active_pipeline' not in combined['model']
    source=dict(schema_version=2,main=main,local=local,external=dict(schema_version=1,source_state='observed',contexts=[]),environment=dict(schema_version=2,source_state='observed',process_profile='engine_container',process={},file=dict(schema_version=1,source_state='observed',parser_profile='python_dotenv_last_binding',values={})))
    agents=dict(source_state='observed',migration_complete=True,rows=[dict(slug='fixture',active=True,default=True,provider=None,pipeline=None)])
    assert report.assess_configuration(source,agents,checked_at='2026-12-01T00:00:00Z')['reason']=='config_agents_compatible'


@pytest.mark.parametrize('field', ['base_url','ws_url','chat_base_url','tts_base_url','realtime_base_url'])
@pytest.mark.parametrize('quoted', [False, True])
def test_empty_endpoint_default_has_no_absence_proof(tmp_path,monkeypatch,field,quoted):
    from src.config.loaders import load_yaml_with_env_expansion
    endpoint='${FIXTURE_ENDPOINT:-}'
    scalar=json.dumps(endpoint) if quoted else endpoint
    text='providers:\n  fixture:\n    '+field+': '+scalar+'\n'
    path=tmp_path/'ai-agent.yaml';path.write_text(text)
    metadata=[]
    for value in (None,'https://synthetic-private.example.test/v1'):
        if value is None:monkeypatch.delenv('FIXTURE_ENDPOINT',raising=False)
        else:monkeypatch.setenv('FIXTURE_ENDPOINT',value)
        actual=load_yaml_with_env_expansion(str(path))
        assert bool(actual['providers']['fixture'][field]) == (value is not None)
        metadata.append(inputs.parse_metadata(text))
    assert metadata[0]==metadata[1]
    assert metadata[0]['providers'][0]['fields'][field]=={'typing':'ambiguous'}
    assert 'FIXTURE_ENDPOINT' not in json.dumps(metadata) and 'synthetic-private' not in json.dumps(metadata)
    canonical()._config_metadata_model(metadata[0])


@pytest.mark.parametrize('style',['|','>','|-','>-'])
@pytest.mark.parametrize('reference',['${CUSTOM_KEY}','${CUSTOM_KEY:-fallback}'])
@pytest.mark.parametrize('raw',['false','null','0'])
def test_block_reference_cannot_use_plain_yaml_facts(tmp_path,monkeypatch,style,reference,raw):
    from src.config import load_config
    from src.pipelines.orchestrator import PipelineOrchestrator
    from services.upgrade_prep_presence import binding_fact
    monkeypatch.setenv('ASTERISK_ARI_USERNAME','synthetic');monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic')
    monkeypatch.setenv('CUSTOM_KEY',raw)
    for name in ('CUSTOM_API_KEY','OPENAI_API_KEY'):monkeypatch.delenv(name,raising=False)
    text='default_provider: fixture\nproviders:\n local: {type: local}\n custom_llm:\n  type: openai\n  chat_base_url: https://synthetic.invalid\n  api_key: '+style+'\n    '+reference+'\npipelines: {fixture: {stt: local_stt, llm: custom_llm, tts: local_tts}}'
    path=tmp_path/'agent.yaml';path.write_text(text)
    config=load_config(str(path))
    assert config.providers['custom_llm']['api_key'].strip()==raw
    runtime=PipelineOrchestrator(config,registry={name:lambda:None for name in ('local_stt','local_tts')})
    runtime._validate_pipeline_entry('fixture',config.pipelines['fixture'])
    metadata=inputs.parse_metadata(text)
    fields=next(p['fields'] for p in metadata['providers'] if p['name']=={'value':'custom_llm'})
    report=canonical()
    env=report._EngineEnvironment(CUSTOM_KEY=binding_fact(raw,defined=True),CUSTOM_API_KEY={'state':'unset'},OPENAI_API_KEY={'state':'unset'})
    assert report.credential_presence('openai',fields,env,api_key_legacy_names=('CUSTOM_API_KEY',))=='unknown'
    assert fields['api_key']=={'typing':'ambiguous'}


@pytest.mark.parametrize('style',['|','>','|-','>-'])
def test_literal_block_credentials_stay_present(style):
    fields=inputs.parse_metadata('providers:\n fixture:\n  api_key: '+style+'\n    synthetic-literal\n')['providers'][0]['fields']
    assert fields['api_key']=={'literal_present':True}


@pytest.mark.parametrize('quoted',[False,True])
def test_plain_falsy_and_quoted_string_credential_controls(monkeypatch,tmp_path,quoted):
    from src.config.loaders import load_yaml_with_env_expansion
    from services.upgrade_prep_presence import binding_fact
    monkeypatch.setenv('CUSTOM_KEY','false')
    ref='"${CUSTOM_KEY}"' if quoted else '${CUSTOM_KEY}'
    text='providers:\n fixture:\n  api_key: '+ref+'\n'
    path=tmp_path/'control.yaml';path.write_text(text)
    actual=load_yaml_with_env_expansion(str(path))['providers']['fixture']['api_key']
    assert actual==('false' if quoted else False)
    fields=inputs.parse_metadata(text)['providers'][0]['fields']
    report=canonical()
    env=report._EngineEnvironment(CUSTOM_KEY=binding_fact('false',defined=True),OPENAI_API_KEY={'state':'unset'})
    assert report.credential_presence('openai',fields,env)==('present' if quoted else 'missing')
