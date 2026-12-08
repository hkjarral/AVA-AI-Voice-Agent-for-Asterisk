"""Closed presence observations preserve definition/truthiness without values."""
import json
import os

import pytest


def presence():
    from services import upgrade_prep_presence
    return upgrade_prep_presence


@pytest.mark.parametrize('defined,value,expected',[
    (False,None,{'state':'unset'}),
    (True,'',{'state':'empty'}),
    (True,' ',{'state':'nonempty','nonblank':False,'yaml_value':'null','yaml_null':True,'yaml_quoted_safe':True}),
    (True,'\t\r\n',{'state':'nonempty','nonblank':False,'yaml_value':'unknown','yaml_quoted_safe':False}),
    (True,'synthetic-private-key',{'state':'nonempty','nonblank':True,'yaml_value':'truthy','yaml_quoted_safe':True}),
    (False,'synthetic-private-inconsistent',{'state':'unavailable'}),
    (True,None,{'state':'unavailable'}),
    ('true','synthetic-private-inconsistent',{'state':'unavailable'}),
])
def test_raw_empty_and_nonempty_whitespace_are_distinct_closed_facts(defined,value,expected):
    result=presence().binding_fact(value,defined=defined)
    assert result==expected and 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('fact',[
    {'state':'unset','nonblank':False}, {'state':'empty','nonblank':True},
    {'state':'nonempty'}, {'state':'nonempty','nonblank':1},
    {'state':'synthetic-private-value'}, {'state':'nonempty','nonblank':True,'value':'synthetic-private-value'},
])
def test_inconsistent_or_extra_fields_never_become_presence(fact):
    assert presence().valid_fact(fact) is False


@pytest.mark.parametrize('source,state,nonblank',[
    ('KEY=','empty',None), ('KEY=""','empty',None), ("KEY=''",'empty',None),
    ('KEY=" "','nonempty',False), ('KEY=synthetic-private-key','nonempty',True),
    ('KEY="synthetic-private-key"','nonempty',True), ("KEY='synthetic-private-key'",'nonempty',True),
    ('export KEY=synthetic-private-key','nonempty',True), ('KEY','unset',None),
    ('# no binding','unset',None),
])
def test_native_dotenv_qualified_common_forms(source,state,nonblank):
    result=presence().parse_env_presence_metadata(source,['KEY'])
    assert result['source_state']=='observed' and result['parser_profile']=='python_dotenv_last_binding'
    assert result['values']['KEY']==({'state':state,'nonblank':nonblank, **({'yaml_value':'truthy','yaml_quoted_safe':True} if nonblank else {'yaml_value':'null','yaml_null':True,'yaml_quoted_safe':True})} if state=='nonempty' else {'state':state})
    assert 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('source',[
    'KEY=first\nKEY=second', 'KEY=${SOURCE}', 'KEY="${SOURCE:-fallback}"',
])
def test_unqualified_selected_source_semantics_remain_unknown(source):
    result=presence().parse_env_presence_metadata(source,['KEY'])
    assert result['source_state']=='observed' and result['values']['KEY']=={'state':'unavailable'}


def test_multiline_fake_binding_is_not_reported_as_a_real_credential():
    source='PROMPT="first\nKEY=synthetic-private-key\nlast"\n'
    result=presence().parse_env_presence_metadata(source,['KEY'])
    assert result['source_state']=='unavailable' and 'values' not in result
    assert 'synthetic-private' not in json.dumps(result)


def test_existing_expansion_and_secret_resolution_really_distinguish_empty_from_whitespace(monkeypatch):
    from src.config.loaders import _expand_env_vars_with_defaults
    from src.config.provider_instances import resolve_secret_value
    monkeypatch.setenv('LEGACY_KEY','synthetic-private-fallback')
    for raw,expected in [('',True),(' ',False)]:
        monkeypatch.setenv('SOURCE',raw)
        expanded=_expand_env_vars_with_defaults('${SOURCE}')
        resolved=resolve_secret_value({'api_key':expanded},file_field='api_key_file',env_field='api_key_env',inline_field='api_key',legacy_env_names=('LEGACY_KEY',))
        assert bool(resolved) is expected
        fact=presence().binding_fact(raw,defined=True)
        assert fact['state']==('empty' if raw=='' else 'nonempty')


def test_actual_env_only_injection_removes_inline_secret_but_preserves_selectors(monkeypatch):
    from src.config.security import inject_provider_api_keys
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    config={'providers':{'fixture':{'type':'openai_realtime','api_key':'synthetic-private-inline','api_key_env':'SELECTED_KEY','api_key_file':'/synthetic/fixture'}}}
    inject_provider_api_keys(config)
    assert 'api_key' not in config['providers']['fixture']
    assert config['providers']['fixture']['api_key_env']=='SELECTED_KEY'
    assert config['providers']['fixture']['api_key_file']=='/synthetic/fixture'


@pytest.mark.parametrize('source',[
    'KEY="fixture\\n"', 'KEY=one\nKEY',
])
def test_selected_escape_or_bare_duplicate_cannot_be_silently_reinterpreted(source):
    result=presence().parse_env_presence_metadata(source,['KEY'])
    assert result['values']['KEY']=={'state':'unavailable'}


@pytest.mark.parametrize('source,names',[
    ('KEY=fixture',['KEY','KEY']), ('KEY=fixture',['bad key']),
    ('KEY=fixture',['KEY']*257), ('x'*(256*1024+1),['KEY']),
    ('KEY=\x00fixture',['KEY']), ('KEY=\ud800',['KEY']),
    ('KEY="unfinished',['KEY']),
])
def test_invalid_selection_or_source_is_fixed_unavailable_without_diagnostics(source,names):
    result=presence().parse_env_presence_metadata(source,names)
    assert result['source_state']=='unavailable' and 'values' not in result
    assert set(result)=={'schema_version','source_state','parser_profile'}


def test_actual_parser_does_not_mutate_environment_and_only_selected_names_escape(monkeypatch):
    from dotenv import dotenv_values
    import io
    source='OTHER=synthetic-private-unselected\nKEY=" "\n'
    monkeypatch.setenv('KEY','synthetic-private-process')
    before=dict(os.environ)
    actual=dotenv_values(stream=io.StringIO(source),interpolate=False)
    result=presence().parse_env_presence_metadata(source,['KEY'])
    assert result['values']=={'KEY':presence().binding_fact(actual['KEY'],defined=True)}
    assert dict(os.environ)==before and 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('name,url,env,inline_survives,admitted',[
    ('cloud_llm','https://api.openai.com/v1',None,False,False),
    ('cloud_llm','https://api.openai.com/v1','',False,False),
    ('cloud_llm','https://api.openai.com/v1',' ',True,False),
    ('cloud_llm','https://api.openai.com/v1','synthetic-private-env',True,True),
    ('cloud_llm','https://compatible.invalid/v1',None,True,True),
    ('openai_custom_llm','https://compatible.invalid/v1',None,False,False),
])
def test_actual_load_config_injects_before_inert_factory_admission(tmp_path,monkeypatch,name,url,env,inline_survives,admitted):
    """Actual load/expansion/injection/normalization; no provider is constructed."""
    import src.config as config
    import src.config.loaders as loaders
    from src.pipelines.orchestrator import PipelineOrchestrator
    from types import SimpleNamespace
    monkeypatch.setattr(os,'environ',{})
    monkeypatch.setenv('ASTERISK_ARI_USERNAME','fixture')
    monkeypatch.setenv('ASTERISK_ARI_PASSWORD','synthetic-private-fixture')
    if env is not None:
        monkeypatch.setenv('OPENAI_API_KEY',env)
    monkeypatch.setattr(config._parent_config,'_PROJ_DIR',str(tmp_path))
    monkeypatch.setattr(loaders,'_PROJ_DIR',str(tmp_path))
    path=tmp_path/'fixture.yaml'
    path.write_text('default_provider: local\nproviders:\n  local: {type: local}\n  '+name+':\n    type: openai\n    capabilities: [llm]\n    chat_base_url: '+url+'\n    api_key: synthetic-private-inline\n')
    loaded=config.load_config(str(path))
    declaration=loaded.providers[name]
    assert bool(declaration.get('api_key')) is inline_survives
    built=[]
    fake=SimpleNamespace(config=loaded,register_factory=lambda *args:None,
        _make_openai_llm_factory=lambda *args:(built.append(True) or (lambda *args:None)))
    PipelineOrchestrator._register_configured_llm_factories(fake)
    assert bool(built) is admitted


def selection():
    return {'names':['KEY'],'process':{'KEY':{'state':'empty'}}}


def test_real_fixed_child_reads_only_selected_file_facts_without_inheriting_values(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    path=tmp_path/'.env'
    path.write_text('KEY=" "\nOTHER=synthetic-private-file\n')
    before=path.read_bytes()
    identity=presence()._identity(path.stat())
    backend=Path(__file__).resolve().parents[1]/'admin_ui/backend'
    code='import sys;sys.path.insert(0,sys.argv[1]);from services.upgrade_prep_presence import _presence_main;raise SystemExit(_presence_main(sys.argv[2:]))'
    child=subprocess.run([sys.executable,'-I','-B','-c',code,str(backend),str(tmp_path)],
        input=json.dumps(selection()),text=True,capture_output=True,timeout=3,
        env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True,start_new_session=True)
    assert child.returncode==0 and child.stderr==''
    result=json.loads(child.stdout)
    assert result['source_state']=='observed' and result['schema_version']==2
    assert result['process_profile']=='caller_process' and result['process']==selection()['process']
    assert result['file']['values']=={'KEY':{'state':'nonempty','nonblank':False,'yaml_value':'null','yaml_null':True,'yaml_quoted_safe':True}}
    assert result['file']['parser_profile']=='python_dotenv_last_binding'
    assert path.read_bytes()==before and presence()._identity(path.stat())==identity
    assert set(tmp_path.iterdir())=={path}
    assert 'synthetic-private' not in child.stdout and str(tmp_path) not in child.stdout


@pytest.mark.parametrize('mode,state',[
    ('missing','observed'),('symlink','unavailable'),('oversized','too_large'),
])
def test_file_unobserved_or_oversized_cannot_be_masked_by_process_presence(tmp_path,mode,state):
    path=tmp_path/'.env'
    if mode=='symlink':
        target=tmp_path/'target';target.write_text('KEY=synthetic-private-value');path.symlink_to(target)
    elif mode=='oversized':
        path.write_text('x'*(256*1024+1))
    request=selection();request['process']['KEY']={'state':'nonempty','nonblank':True}
    result=presence().collect_env_presence(tmp_path,request)
    assert result['source_state']==state
    if mode=='missing':
        assert result['file']['values']['KEY']=={'state':'unset'}
        assert not path.exists()
    else:
        assert 'process' not in result and 'file' not in result
    assert 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('change',['contents','replacement','delete','mode'])
def test_file_generation_change_is_not_a_partial_observation(tmp_path,monkeypatch,change):
    path=tmp_path/'.env';path.write_text('KEY=fixture')
    original=presence().parse_env_presence_metadata
    def changed(text,names):
        if change=='contents':path.write_text('KEY=changed')
        elif change=='replacement':
            replacement=tmp_path/'replacement';replacement.write_text('KEY=fixture');replacement.replace(path)
        elif change=='delete':path.unlink()
        else:path.chmod(0o400)
        return original(text,names)
    monkeypatch.setattr(presence(),'parse_env_presence_metadata',changed)
    result=presence().collect_env_presence(tmp_path,selection())
    assert result=={'schema_version':2,'source_state':'changed'}


@pytest.mark.parametrize('selected',[
    {'names':['KEY'],'process':{'KEY':{'state':'empty','nonblank':False}}},
    {'names':['KEY'],'process':{}},
    {'names':['KEY'],'process':{'KEY':{'state':'unset'},'OTHER':{'state':'unset'}}},
    {'names':['KEY'],'process':{'KEY':{'state':'unset'}},'value':'synthetic-private'},
])
def test_child_selection_is_strict_metadata_only(tmp_path,selected):
    assert presence().collect_env_presence(tmp_path,selected)=={'schema_version':2,'source_state':'unavailable'}


def test_fixed_child_stalled_input_has_a_whole_operation_deadline(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    backend=Path(__file__).resolve().parents[1]/'admin_ui/backend'
    code='import sys;sys.path.insert(0,sys.argv[1]);from services.upgrade_prep_presence import _presence_main;raise SystemExit(_presence_main(sys.argv[2:]))'
    child=subprocess.Popen([sys.executable,'-I','-B','-c',code,str(backend),str(tmp_path)],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True,start_new_session=True)
    try:
        assert child.wait(timeout=3)==0
        assert json.loads(child.stdout.read())=={'schema_version':2,'source_state':'unavailable'}
        assert child.stderr.read()==b''
    finally:
        if child.poll() is None:
            os.killpg(child.pid,9)
            child.wait(timeout=2)
        for stream in (child.stdin,child.stdout,child.stderr):stream.close()


@pytest.mark.parametrize('payload',[
    b'{"private":"synthetic-private-malformed"', b'x'*65537,
    b'{"names":["KEY"],"process":{"KEY":{"state":"unset","value":"synthetic-private"}}}',
])
def test_fixed_child_bad_stdin_never_emits_source_or_parser_diagnostics(tmp_path,payload):
    import subprocess
    import sys
    from pathlib import Path
    backend=Path(__file__).resolve().parents[1]/'admin_ui/backend'
    code='import sys;sys.path.insert(0,sys.argv[1]);from services.upgrade_prep_presence import _presence_main;raise SystemExit(_presence_main(sys.argv[2:]))'
    child=subprocess.run([sys.executable,'-I','-B','-c',code,str(backend),str(tmp_path)],
        input=payload,capture_output=True,timeout=3,env={'PATH':os.defpath,'LC_ALL':'C'},
        close_fds=True,start_new_session=True)
    assert child.returncode==0 and child.stderr==b''
    assert json.loads(child.stdout)=={'schema_version':2,'source_state':'unavailable'}
