"""Qualified source facts must preserve actual secret-resolution decisions."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('precise_presence_report',ROOT/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)


def facts(**values):
    from services.upgrade_prep_presence import binding_fact
    return {name:binding_fact(value,defined=value is not None) for name,value in values.items()}


@pytest.mark.parametrize('raw,expected',[(None,'missing'),('','missing'),(' ','missing'),('synthetic-private','present')])
def test_explicit_environment_selector_matches_actual_terminal_resolution(raw,expected,monkeypatch):
    from src.config.provider_instances import resolve_secret_value
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-fallback')
    if raw is None:monkeypatch.delenv('SELECTED_KEY',raising=False)
    else:monkeypatch.setenv('SELECTED_KEY',raw)
    actual=resolve_secret_value({'api_key_env':'SELECTED_KEY'},file_field='api_key_file',env_field='api_key_env',inline_field='api_key',legacy_env_names=('OPENAI_API_KEY',))
    assert ('present' if actual else 'missing')==expected
    result=report.credential_presence('openai',{'api_key_env':{'value':'SELECTED_KEY'}},facts(SELECTED_KEY=raw,OPENAI_API_KEY='synthetic-private-fallback'))
    assert result==expected


def test_native_whitespace_literal_is_terminal_empty_not_permission_for_legacy_fallback(monkeypatch):
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.provider_instances import resolve_secret_value
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-fallback')
    actual=resolve_secret_value({'api_key':' '},file_field='api_key_file',env_field='api_key_env',inline_field='api_key',legacy_env_names=('OPENAI_API_KEY',))
    assert actual==''
    fields=parse_metadata('providers: {fixture: {type: openai, api_key: " "}}')['providers'][0]['fields']
    assert fields['api_key']=={'literal_present':False,'raw_nonempty':True}
    assert report.credential_presence('openai',fields,facts(OPENAI_API_KEY='synthetic-private-fallback'))=='missing'


@pytest.mark.parametrize('raw,expected',[('', 'present'),(' ', 'missing'),('synthetic-private', 'present')])
def test_inline_presence_preserves_actual_truthiness_before_strip(raw,expected,monkeypatch):
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.provider_instances import resolve_secret_value
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-fallback')
    actual=resolve_secret_value({'api_key':raw},file_field='api_key_file',env_field='api_key_env',inline_field='api_key',legacy_env_names=('OPENAI_API_KEY',))
    assert ('present' if actual else 'missing')==expected
    fields=parse_metadata('providers: {fixture: {type: openai, api_key: '+json.dumps(raw)+'}}')['providers'][0]['fields']
    assert report.credential_presence('openai',fields,facts(OPENAI_API_KEY='synthetic-private-fallback'))==expected


@pytest.mark.parametrize('invalid',[
    {'state':'empty','nonblank':False},{'state':'nonempty','nonblank':1},
    {'state':'unset','value':'synthetic-private'},{'state':'unavailable'},
])
def test_unqualified_or_inconsistent_source_fact_cannot_be_called_missing(invalid):
    assert report.credential_presence('openai',{}, {'OPENAI_API_KEY':invalid})=='unknown'


@pytest.mark.parametrize('base,local,expected',[
    ('synthetic-private',' ',{'literal_present':False,'raw_nonempty':True}),
    (' ','',{'literal_present':False}),(' ','synthetic-private',{'literal_present':True}),
])
def test_whitespace_metadata_replaces_whole_token_across_main_local_override(base,local,expected):
    from services.upgrade_prep_inputs import parse_metadata
    def document(value):return parse_metadata('providers: {fixture: {api_key: '+json.dumps(value)+'}}')
    combined=report.combine_config_metadata(document(base),document(local))
    assert combined['source_state']=='observed'
    assert combined['model']['providers']['fixture']['api_key']==expected


@pytest.mark.parametrize('token',[
    {'literal_present':True,'raw_nonempty':True},
    {'literal_present':False,'raw_nonempty':False},
    {'literal_present':0,'raw_nonempty':True},
    {'literal_present':False,'raw_nonempty':1},
])
def test_whitespace_token_only_accepts_the_closed_nonempty_but_blank_case(token):
    assert report._valid_metadata_token(token,'credential') is False


@pytest.mark.parametrize('reference,raw,quoted,expected',[
    ('${SOURCE}','',True,'present'),
    ('${SOURCE}',None,True,'unknown'),
    ('${SOURCE}',' ',True,'unknown'),
    ('${SOURCE}','synthetic-private-value',True,'unknown'),
    ('${SOURCE:-}',None,True,'present'),
    ('${SOURCE:- }',None,True,'missing'),
    ('${SOURCE:-fixture}',None,True,'present'),
    ('${SOURCE:=fixture}','',True,'present'),
    ('${SOURCE:-true}',None,False,'unknown'),
    (' ${SOURCE} ','',True,'unknown'),
])
def test_reference_resolution_keeps_proved_empty_defaults_and_unproved_expansion_separate(reference,raw,quoted,expected,monkeypatch):
    import yaml
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.loaders import _expand_env_vars_with_defaults
    from src.config.provider_instances import resolve_secret_value
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-fallback')
    if raw is None:monkeypatch.delenv('SOURCE',raising=False)
    else:monkeypatch.setenv('SOURCE',raw)
    scalar=json.dumps(reference) if quoted else reference
    text='providers:\n  fixture:\n    type: openai\n    api_key: '+scalar+'\n'
    expanded=yaml.safe_load(_expand_env_vars_with_defaults(text))['providers']['fixture']
    actual=resolve_secret_value(expanded,file_field='api_key_file',env_field='api_key_env',inline_field='api_key',legacy_env_names=('OPENAI_API_KEY',))
    if expected!='unknown':assert ('present' if actual else 'missing')==expected
    fields=parse_metadata(text)['providers'][0]['fields']
    assert report.credential_presence('openai',fields,facts(SOURCE=raw,OPENAI_API_KEY='synthetic-private-fallback'))==expected


def test_native_reference_provenance_contains_no_default_value():
    from services.upgrade_prep_inputs import parse_metadata
    fields=parse_metadata('providers: {fixture: {api_key: "${SOURCE:-synthetic-private-default}"}}')['providers'][0]['fields']
    assert fields['api_key']=={'environment':'SOURCE','default_present':True,
        'reference_kind':'default','quoted':True,'default_raw_nonempty':True,'default_safe':True}
    assert 'synthetic-private' not in json.dumps(fields)


@pytest.mark.parametrize('changes',[
    {'reference_kind':'synthetic-private'}, {'default_present':True,'default_raw_nonempty':False},
    {'default_safe':1}, {'quoted':0}, {'reference_kind':'bare','default_raw_nonempty':True},
    {'value':'synthetic-private'},
])
def test_reference_provenance_rejects_inconsistent_or_extra_metadata(changes):
    token={'environment':'SOURCE','default_present':False,'reference_kind':'bare',
        'quoted':True,'default_raw_nonempty':False,'default_safe':True,**changes}
    assert report._valid_metadata_token(token,'credential') is False


def test_expanded_empty_reference_uses_actual_custom_llm_legacy_prefix_without_overwriting_reference(monkeypatch):
    import yaml
    from types import SimpleNamespace
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.loaders import _expand_env_vars_with_defaults
    from src.pipelines.orchestrator import PipelineOrchestrator
    monkeypatch.setenv('OPENAI_API_KEY','')
    monkeypatch.setenv('CLOUD_API_KEY','synthetic-private-fallback')
    text='providers: {cloud_llm: {type: openai, api_key: "${OPENAI_API_KEY}"}}'
    runtime=yaml.safe_load(_expand_env_vars_with_defaults(text))
    built=[]
    fake=SimpleNamespace(config=SimpleNamespace(providers=runtime['providers']),
        register_factory=lambda *args:None,
        _make_openai_llm_factory=lambda *args:(built.append(True) or (lambda *args:None)))
    PipelineOrchestrator._register_configured_llm_factories(fake)
    assert built==[True]
    fields=parse_metadata(text)['providers'][0]['fields']
    result=report._provider_credential_presence('openai',fields,
        facts(OPENAI_API_KEY='',CLOUD_API_KEY='synthetic-private-fallback'),role='llm',name='cloud_llm')
    assert result=='present'


def test_unused_unqualified_legacy_name_does_not_override_a_valid_explicit_selector(monkeypatch):
    from types import SimpleNamespace
    from services.upgrade_prep_inputs import parse_metadata
    from src.pipelines.orchestrator import PipelineOrchestrator
    monkeypatch.setenv('SELECTED_KEY','synthetic-private-value')
    provider={'type':'openai','api_key_env':'SELECTED_KEY'}
    built=[]
    fake=SimpleNamespace(config=SimpleNamespace(providers={'cloud-foo_llm':provider}),
        register_factory=lambda *args:None,
        _make_openai_llm_factory=lambda *args:(built.append(True) or (lambda *args:None)))
    PipelineOrchestrator._register_configured_llm_factories(fake)
    assert built==[True]
    fields=parse_metadata('providers: '+json.dumps({'cloud-foo_llm':provider}))['providers'][0]['fields']
    assert report._provider_credential_presence('openai',fields,facts(SELECTED_KEY='synthetic-private-value'),role='llm',name='cloud-foo_llm')=='present'


@pytest.mark.parametrize('name,kind,envname',[
    ('fixture','openai_realtime','OPENAI_API_KEY'),('openai_custom_llm','openai','OPENAI_API_KEY'),
    ('fixture','groq','GROQ_API_KEY'),('fixture','minimax','MINIMAX_API_KEY'),
    ('fixture','telnyx','TELNYX_API_KEY'),('azure_stt','azure','AZURE_SPEECH_KEY'),
    ('fixture','grok','XAI_API_KEY'),('fixture','elevenlabs_agent','ELEVENLABS_API_KEY'),
    ('fixture','deepgram','DEEPGRAM_API_KEY'),('fixture','google_live','GOOGLE_API_KEY'),
])
@pytest.mark.parametrize('raw',[None,'',' ','synthetic-private-value'])
def test_metadata_injection_matches_actual_env_only_family_sequence(name,kind,envname,raw,monkeypatch):
    import os
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.security import inject_provider_api_keys
    monkeypatch.setattr(os,'environ',{})
    if raw is not None:monkeypatch.setenv(envname,raw)
    provider={'type':kind,'api_key':'synthetic-private-inline','api_key_env':'SELECTED_KEY'}
    runtime={'providers':{name:dict(provider)}}
    inject_provider_api_keys(runtime)
    text='providers: '+json.dumps({name:provider})
    fields=parse_metadata(text)['providers'][0]['fields']
    environment=facts(**{envname:raw,'ELEVENLABS_AGENT_ID':None})
    actual=report.apply_provider_injection_metadata(name,fields,environment)
    assert actual['api_key_env']=={'value':'SELECTED_KEY'}
    key=runtime['providers'][name].get('api_key')
    if key is None:assert 'api_key' not in actual
    elif key.strip():assert actual['api_key']=={'literal_present':True}
    else:assert actual['api_key']=={'literal_present':False,'raw_nonempty':True}
    assert 'synthetic-private' not in json.dumps(actual)


def test_unclassified_compatible_host_is_unknown_without_exporting_its_url(monkeypatch):
    import os
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.security import inject_provider_api_keys
    monkeypatch.setattr(os,'environ',{})
    provider={'type':'openai','chat_base_url':'https://api.openai.com/v1','api_key':'synthetic-private-inline'}
    runtime={'providers':{'cloud_llm':dict(provider)}};inject_provider_api_keys(runtime)
    assert 'api_key' not in runtime['providers']['cloud_llm']
    fields=parse_metadata('providers: '+json.dumps({'cloud_llm':provider}))['providers'][0]['fields']
    assert fields['chat_base_url']=={'endpoint_configured':True,'host_membership':{'openai':True,'groq':False,'minimax':False,'telnyx':False}}
    result=report.apply_provider_injection_metadata('cloud_llm',fields,facts(OPENAI_API_KEY=None))
    assert 'api_key' not in result
    assert 'https:' not in json.dumps(result) and 'synthetic-private' not in json.dumps(result)


def test_injection_registry_projection_is_bound_to_actual_runtime_order_and_matchers():
    from src.config.security import PROVIDER_KEY_FAMILIES
    projected=[]
    for spec in PROVIDER_KEY_FAMILIES:
        projected.append({'name':spec['name'],'secret_fields':spec['secret_fields'],
            'types':tuple(sorted(spec['types'])),'gated_types':tuple(sorted(spec.get('gated_types',()))),
            'prefixes':spec.get('name_prefixes',()),'exact':spec.get('name_exact',()),
            'suffixes':spec.get('name_suffixes',()),'url_fields':spec['url_fields'],'has_hosts':bool(spec['hosts'])})
    assert list(report._INJECTION_FAMILIES)==projected


@pytest.mark.parametrize('process_value,file_value,expected',[
    (None,None,'missing'),('','','missing'),(' ',' ','missing'),
    ('synthetic-private','synthetic-private-other','present'),
    (None,'synthetic-private','unknown'),('',' ','unknown'),
])
def test_qualified_source_projection_does_not_guess_precedence_or_secret_identity(process_value,file_value,expected):
    observation={'schema_version':2,'source_state':'observed','process_profile':'caller_process',
        'process':facts(OPENAI_API_KEY=process_value),
        'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding',
                'values':facts(OPENAI_API_KEY=file_value)}}
    selected=report.qualified_environment_facts(observation)
    assert report.credential_presence('openai',{},selected)==expected


def test_source_projection_refuses_whole_generation_failure_even_with_known_process_presence():
    for state in ('changed','unavailable','too_large'):
        observation={'schema_version':2,'source_state':state,'process_profile':'caller_process',
            'process':facts(OPENAI_API_KEY='synthetic-private')}
        with pytest.raises((report._UnavailableInput,report._ChangedInput,report._OversizedInput)):
            report.qualified_environment_facts(observation)


def test_injection_cannot_hide_an_unproved_yaml_splice_that_happens_before_it(monkeypatch):
    import yaml
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.loaders import _expand_env_vars_with_defaults
    monkeypatch.setenv('SOURCE','synthetic-private-"broken')
    text='providers:\n  fixture:\n    type: openai_realtime\n    api_key: "${SOURCE}"\n'
    with pytest.raises(yaml.YAMLError):yaml.safe_load(_expand_env_vars_with_defaults(text))
    observed=facts(SOURCE='synthetic-private-"broken',OPENAI_API_KEY='synthetic-private-env')
    inputs={'schema_version':2,'main':parse_metadata(text),'local':{'schema_version':1,'source_state':'missing'},
        'external':{'schema_version':1,'source_state':'observed','contexts':[]},
        'environment':{'schema_version':2,'source_state':'observed','process_profile':'caller_process','process':observed,
            'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding','values':observed}}}
    roster={'source_state':'observed','migration_complete':True,
        'rows':[{'slug':'fixture','active':True,'default':True,'provider':'fixture','pipeline':None}]}
    result=report.assess_configuration(inputs,roster,checked_at='2026-11-27T12:00:00Z')
    assert result['reason']=='config_metadata_ambiguous'
    assert 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('field',['base_url','api_key_env','api_key_file'])
def test_unproved_relevant_noncredential_splices_cannot_be_erased_by_injection(field):
    from services.upgrade_prep_inputs import parse_metadata
    fields=parse_metadata('providers: {fixture: {type: openai_realtime, '+field+': "${SOURCE}"}}')['providers'][0]['fields']
    assert fields[field]=={'typing':'ambiguous'}
    with pytest.raises(report._AmbiguousMetadata):
        report.apply_provider_injection_metadata('fixture',fields,facts(OPENAI_API_KEY='synthetic-private'))


@pytest.mark.parametrize('process_value,file_value,reason',[
    (None,None,'config_credentials_missing'),('','','config_credentials_missing'),
    (' ',' ','config_credentials_missing'),
    ('synthetic-private','synthetic-private-other','config_agents_compatible'),
    (None,'synthetic-private','config_credentials_unavailable'),
])
def test_actual_owned_canonical_child_consumes_schema2_and_applies_injection_before_admission(tmp_path,process_value,file_value,reason):
    import ast
    import sqlite3
    from services.upgrade_prep_inputs import parse_metadata
    schema=next(ast.literal_eval(node.value) for node in ast.parse((ROOT/'admin_ui/backend/agents_store.py').read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    path=tmp_path/'agents.db';connection=sqlite3.connect(path);connection.executescript(schema)
    connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        ('fixture','fixture','synthetic-private-name','fixture','synthetic-private-prompt',1,1,'fixture','fixture'))
    connection.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'fixture')")
    connection.commit();connection.close();before=path.read_bytes()
    inputs={'schema_version':2,
        'main':parse_metadata('providers: {fixture: {type: openai_realtime, api_key: synthetic-private-inline}}'),
        'local':{'schema_version':1,'source_state':'missing'},
        'external':{'schema_version':1,'source_state':'observed','contexts':[]},
        'environment':{'schema_version':2,'source_state':'observed','process_profile':'caller_process',
            'process':facts(OPENAI_API_KEY=process_value),
            'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding',
                    'values':facts(OPENAI_API_KEY=file_value)}}}
    result=report.observe_configuration(path,inputs,checked_at='2026-11-27T12:00:00Z')
    assert result['reason']==reason
    assert path.read_bytes()==before and 'synthetic-private' not in json.dumps(result)
    assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize('main_host,local_host', [('api.openai.com','private.example.test'),('private.example.test','api.openai.com')])
def test_endpoint_override_replaces_the_whole_host_witness(main_host,local_host):
    from services.upgrade_prep_inputs import parse_metadata
    def document(host): return parse_metadata('providers: {fixture: {type: openai, base_url: "https://'+host+'/v1"}}')
    model=report.combine_config_metadata(document(main_host),document(local_host))['model']
    family,_=report._injection_candidates('fixture',model['providers']['fixture'])
    assert (family['name'] if family else None)==('openai' if local_host=='api.openai.com' else None)


def test_endpoint_null_deletion_discards_earlier_host_witness():
    from services.upgrade_prep_inputs import parse_metadata
    main=parse_metadata('providers: {fixture: {type: openai, base_url: "https://api.openai.com/v1"}}')
    local=parse_metadata('providers: {fixture: {base_url: null}}')
    fields=report.combine_config_metadata(main,local)['model']['providers']['fixture']
    assert report._injection_candidates('fixture',fields)==(None,())

@pytest.mark.parametrize('name,kind,url_field,url', [
    ('fixture','openai','base_url','https://api.openai.com/v1'),
    ('fixture','openai','base_url','https://private.example.test/v1'),
    ('openai_custom','openai','base_url','https://private.example.test/v1'),
    ('fixture','minimax','chat_base_url','https://api.openai.com/v1'),
    ('groq_custom','minimax','base_url','https://api.openai.com/v1'),
    ('fixture','deepgram','chat_base_url','https://api.groq.com/v1'),
    ('fixture','deepgram','base_url','https://api.groq.com/v1'),
    ('fixture','grok','base_url','https://api.minimaxi.com/v1'),
    ('fixture','azure','base_url','https://api.telnyx.com/v1'),
    ('azure_tts','google_live','base_url','https://private.example.test'),
    ('custom_google_live','modular','base_url','https://private.example.test'),
    ('native_llm','openai','base_url','http://127.0.0.1:8080/v1'),
])
def test_ordered_family_match_is_identical_to_runtime(name,kind,url_field,url):
    from services.upgrade_prep_inputs import parse_metadata
    from src.config.security import PROVIDER_KEY_FAMILIES,_matches_provider_family
    block={'type':kind,url_field:url}
    expected=next((spec['name'] for spec in PROVIDER_KEY_FAMILIES if _matches_provider_family(name.lower(),kind.lower(),block,spec)),None)
    fields=parse_metadata('providers: '+json.dumps({name:block}))['providers'][0]['fields']
    family,candidates=report._injection_candidates(name,fields)
    assert (family['name'] if family else None)==expected
    assert bool(candidates)==bool(expected)


@pytest.mark.parametrize('raw,expected',[
    ('null',True),('Null',True),('NULL',True),('~',True),(' \tNull\n',False),
    ('nUlL',False),('null-value',False),('true',False),('0',False),('synthetic-private-key',False),(' ',True),('',False),
])
def test_admin_presence_producer_projects_only_exact_yaml_null_literals(raw,expected):
    from services.upgrade_prep_presence import binding_fact,parse_env_presence_metadata,valid_fact
    fact=binding_fact(raw,defined=True)
    assert fact.get('yaml_null',False) is expected
    assert valid_fact(fact)
    if raw.strip() and '\n' not in raw:
        file=parse_env_presence_metadata('CUSTOM_KEY='+json.dumps(raw)+'\n',['CUSTOM_KEY'])
        assert file['values']['CUSTOM_KEY'].get('yaml_null',False) is expected
    assert 'synthetic-private-key' not in json.dumps(fact)


@pytest.mark.parametrize('flag',[True,False])
def test_optional_yaml_null_fact_accepts_only_boolean_nonempty_shape(flag):
    from services.upgrade_prep_presence import valid_fact
    assert valid_fact({'state':'nonempty','nonblank':True,'yaml_null':flag})
    assert valid_fact({'state':'nonempty','nonblank':True})
    assert not valid_fact({'state':'unset','yaml_null':flag})


@pytest.mark.parametrize('flag',[0,1,'true',None,[],{}])
def test_optional_yaml_null_fact_refuses_nonboolean_values(flag):
    from services.upgrade_prep_presence import valid_fact
    assert not valid_fact({'state':'nonempty','nonblank':True,'yaml_null':flag})


@pytest.mark.parametrize('raw,witness',[("null","null"),("false","falsy"),("0","falsy"),
    ("[]","falsy"),("{}","falsy"),(" ","null"),("\u00a0null\u00a0","truthy"),
    ("' '","blank"),("''","falsy"),("synthetic-private-key","truthy"),("1:20","unknown")])
@pytest.mark.parametrize('quoted',[False,True])
@pytest.mark.parametrize('default',[False,True])
def test_produced_yaml_value_drives_reference_resolution(raw,witness,quoted,default):
    from services.upgrade_prep_presence import binding_fact
    fact=binding_fact(raw,defined=True)
    assert fact['yaml_value']==witness
    token=dict(environment='SOURCE',reference_kind='default' if default else 'bare',quoted=quoted,
               default_present=default,default_raw_nonempty=default,default_safe=True)
    environment=report._EngineEnvironment(SOURCE=fact)
    expected=(('present' if raw.strip() else 'blank') if fact.get('yaml_quoted_safe') else 'unknown') if quoted else {
        'null':'empty','falsy':'empty','blank':'blank','truthy':'present','unknown':'unknown'}[witness]
    assert report._reference_resolution(token,environment)==expected
