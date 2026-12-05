"""Fixed Context observation preserves source truth without forwarding persona text."""
import importlib.util
import json
from pathlib import Path

import pytest
from services import upgrade_prep_inputs as inputs

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('context_report',ROOT/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
DEMO='AI agent that answers questions about the Asterisk AI Voice Agent project'
STAMP='2026-11-27T12:00:00Z'


def context_fields(metadata):return metadata['contexts'][0]['fields']


def test_retired_demo_description_becomes_only_a_fixed_internal_boolean():
    result=inputs.parse_metadata('contexts:\n  demo_project_expert:\n    description: '+DEMO+'\n    provider: local\n    prompt: synthetic-private-prompt\n')
    assert context_fields(result)['_retired_demo']=={'value':True}
    assert DEMO not in json.dumps(result) and 'synthetic-private' not in json.dumps(result)
    ordinary=inputs.parse_metadata('contexts: {Other: {description: synthetic-private-description, provider: local}}')
    assert '_retired_demo' not in context_fields(ordinary)


def test_yaml_cannot_spoof_the_internal_retired_demo_marker():
    result=inputs.parse_metadata('contexts: {Other: {provider: local, _retired_demo: true}}')
    assert context_fields(result)=={'provider':{'value':'local'}}


def test_retired_demo_marker_preserves_partial_override_but_tracks_explicit_description_change():
    main=inputs.parse_metadata('contexts: {demo_project_expert: {description: "'+DEMO+'", provider: local}}')
    partial=inputs.parse_metadata('contexts: {demo_project_expert: {provider: other}}')
    merged=report.combine_config_metadata(main,partial)['model']['contexts']['demo_project_expert']
    assert merged['_retired_demo']=={'value':True}
    custom=inputs.parse_metadata('contexts: {demo_project_expert: {description: custom operator description}}')
    assert report.combine_config_metadata(main,custom)['model']['contexts']['demo_project_expert']['_retired_demo']=={'value':False}


@pytest.mark.parametrize('source,expected',[
    ('name: Sales\nprovider: local\nprompt: synthetic-private-prompt','observed'),
    ('name: "on"\npipeline: fixture','observed'),
    ('name: on\nprovider: local','unavailable'),
    ('name: "  "\nprovider: local','unavailable'),
    ('provider: local','unavailable'),
    ('[synthetic-private-source]','unavailable'),
    ('name: [','invalid'),
    ('name: Sales\nprovider: local\nprovider: other','invalid'),
    ('','observed'),
    ('null','observed'),
])
def test_external_context_parser_uses_native_syntax_and_a_fixed_metadata_shape(source,expected):
    result=inputs.parse_external_context_metadata(source)
    assert result['schema_version']==1 and result['source_state']==expected
    assert 'synthetic-private' not in json.dumps(result)
    if expected=='observed':
        assert set(result)=={'schema_version','source_state','context'}
        if source in ('','null'):assert result['context'] is None


def context_project(tmp_path):
    (tmp_path/'config/contexts').mkdir(parents=True)
    (tmp_path/'config/ai-agent.yaml').write_text('providers: {local: {type: local}}')
    return tmp_path


def test_fixed_context_discovery_reads_both_extensions_in_order_without_persona_text(tmp_path):
    root=context_project(tmp_path);directory=root/'config/contexts'
    (directory/'z.yaml').write_text('name: Sales\nprovider: local\nprompt: synthetic-private-prompt')
    (directory/'a.yml').write_text('name: Support\npipeline: fixture')
    (directory/'ignored.txt').write_text('synthetic-private-other')
    result=inputs.collect_external_contexts(root)
    assert result['source_state']=='observed'
    assert [entry['name']['value'] for entry in result['contexts']]==['Support','Sales']
    assert 'synthetic-private' not in json.dumps(result)


@pytest.mark.parametrize('kind',['symlink_directory','symlink_file','malformed','oversized','duplicate_name'])
def test_unproved_external_input_is_not_an_observed_empty_set(tmp_path,kind):
    root=context_project(tmp_path);directory=root/'config/contexts'
    if kind=='symlink_directory':
        directory.rename(root/'saved-contexts');directory.symlink_to(root/'saved-contexts',target_is_directory=True)
    elif kind=='symlink_file':
        outside=root/'saved.yaml';outside.write_text('name: Sales');(directory/'fixture.yaml').symlink_to(outside)
    elif kind=='malformed':(directory/'fixture.yaml').write_text('name: [synthetic-private-source')
    elif kind=='oversized':(directory/'fixture.yaml').write_bytes(b'x'*(1024*1024+1))
    else:
        for name in ('first.yaml','second.yml'):(directory/name).write_text('name: Sales\nprovider: local')
    result=inputs.collect_external_contexts(root)
    assert result['source_state']!='observed' and 'synthetic-private' not in json.dumps(result)


def test_missing_context_directory_is_an_explicit_observed_empty_set(tmp_path):
    (tmp_path/'config').mkdir()
    assert inputs.collect_external_contexts(tmp_path)=={'schema_version':1,'source_state':'observed','contexts':[]}


def test_retired_demo_is_removed_only_after_effective_context_override_selection():
    main=inputs.parse_metadata('providers: {local: {type: local}}\ncontexts: {demo_project_expert: {description: "'+DEMO+'", provider: local}}')
    bundle={'schema_version':1,'main':main,'local':{'schema_version':1,'source_state':'missing'},
        'external':{'schema_version':1,'source_state':'observed','contexts':[]},
        'environment':{'schema_version':1,'source_state':'observed','values':{}}}
    empty={'source_state':'observed','migration_complete':False,'rows':[]}
    result=report.assess_configuration(bundle,empty,checked_at=STAMP)
    assert result['reason']=='agents_missing' and result['counts']['legacy_contexts']==0


def test_retired_demo_classification_uses_actual_merge_override_precedence():
    from agents_migration import _is_bundled_demo_context
    from services.yaml_syntax import _safe_load_no_duplicates
    text='defaults: &retired {description: "'+DEMO+'"}\ncontexts:\n  demo_project_expert:\n    <<: *retired\n    description: operator description\n    provider: local\n'
    actual=_safe_load_no_duplicates(text)['contexts']['demo_project_expert']
    assert _is_bundled_demo_context('demo_project_expert',actual) is False
    assert context_fields(inputs.parse_metadata(text))['_retired_demo']=={'value':False}


def test_disappearing_context_generation_is_changed_not_an_unobserved_empty_set(tmp_path,monkeypatch):
    root=context_project(tmp_path);directory=root/'config/contexts'
    (directory/'fixture.yaml').write_text('name: Sales\nprovider: local')
    read=inputs._read_config_document
    def moved(path,*args,**kwargs):
        result=read(path,*args,**kwargs);directory.rename(root/'moved-contexts');return result
    monkeypatch.setattr(inputs,'_read_config_document',moved)
    assert inputs.collect_external_contexts(root)['source_state']=='changed'


def test_actual_context_child_produces_only_metadata_and_canonical_child_consumes_it(tmp_path):
    import ast
    import os
    import sqlite3
    import subprocess
    import sys
    root=context_project(tmp_path);(root/'config/contexts/fixture.yaml').write_text('name: Sales\nprovider: local\nprompt: synthetic-private-prompt')
    backend=ROOT/'admin_ui/backend'
    bootstrap="import sys;sys.path.insert(0,sys.argv[1]);from services.upgrade_prep_inputs import _context_main;raise SystemExit(_context_main(sys.argv[2:]))"
    response=subprocess.run([sys.executable,'-I','-B','-c',bootstrap,str(backend),str(root)],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=3,close_fds=True,start_new_session=True,
        env={'PATH':os.defpath,'LC_ALL':'C'})
    assert response.returncode==0 and response.stderr==b'' and 'synthetic-private' not in response.stdout.decode()
    external=json.loads(response.stdout);assert external['source_state']=='observed'
    schema=next(ast.literal_eval(node.value) for node in ast.parse((ROOT/'admin_ui/backend/agents_store.py').read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    path=root/'agents.db';connection=sqlite3.connect(path);connection.executescript(schema);connection.close()
    main=inputs.parse_metadata((root/'config/ai-agent.yaml').read_text())
    facts={'schema_version':1,'main':main,'local':{'schema_version':1,'source_state':'missing'},
        'external':external,'environment':{'schema_version':1,'source_state':'observed','values':{}}}
    result=report.observe_configuration(path,facts,checked_at=STAMP)
    assert result['reason']=='legacy_import_pending' and result['counts']['legacy_contexts']==1
    assert 'Sales' not in json.dumps(result)


@pytest.mark.parametrize('limit',['MAX_EXTERNAL_FILES','MAX_DIRECTORY_ENTRIES','MAX_EXTERNAL_BYTES','MAX_METADATA_BYTES'])
def test_context_budgets_refuse_instead_of_returning_a_truncated_observation(tmp_path,monkeypatch,limit):
    root=context_project(tmp_path);directory=root/'config/contexts'
    (directory/'first.yaml').write_text('name: Sales\nprovider: local')
    (directory/'second.yml').write_text('name: Support\nprovider: local')
    monkeypatch.setattr(inputs,limit,1)
    result=inputs.collect_external_contexts(root)
    assert result=={'schema_version':1,'source_state':'too_large'}


def test_context_file_changed_after_its_read_invalidates_the_generation(tmp_path,monkeypatch):
    root=context_project(tmp_path);directory=root/'config/contexts'
    path=directory/'fixture.yaml';path.write_text('name: Sales\nprovider: local')
    read=inputs._read_config_document
    def changed(path,*args,**kwargs):
        result=read(path,*args,**kwargs);path.write_text('name: Support\nprovider: local');return result
    monkeypatch.setattr(inputs,'_read_config_document',changed)
    assert inputs.collect_external_contexts(root)['source_state']=='changed'


def test_context_directory_arriving_during_absence_check_is_changed(tmp_path,monkeypatch):
    import os
    config=tmp_path/'config';config.mkdir();directory=config/'contexts'
    exists=os.path.lexists
    def arriving(path):
        result=exists(path)
        if Path(path)==directory:directory.mkdir()
        return result
    monkeypatch.setattr(os.path,'lexists',arriving)
    assert inputs.collect_external_contexts(tmp_path)['source_state']=='changed'


def test_context_child_has_a_real_self_deadline_with_no_raw_stderr(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    root=context_project(tmp_path);backend=ROOT/'admin_ui/backend'
    code="""import sys,time
sys.path.insert(0,sys.argv[1])
from services import upgrade_prep_inputs as inputs
inputs.collect_external_contexts=lambda root:time.sleep(10)
raise SystemExit(inputs._context_main(sys.argv[2:]))
"""
    result=subprocess.run([sys.executable,'-I','-B','-c',code,str(backend),str(root)],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=3,close_fds=True,start_new_session=True,
        env={'PATH':os.defpath,'LC_ALL':'C'})
    assert result.returncode==-signal.SIGALRM and result.stdout==b'' and result.stderr==b''


def test_inline_context_wins_before_external_retired_demo_is_considered():
    main=inputs.parse_metadata('providers: {local: {type: local}}\ncontexts: {demo_project_expert: {description: operator description, provider: local}}')
    external=inputs.parse_external_context_metadata('name: demo_project_expert\ndescription: '+DEMO+'\nprovider: local')
    facts={'schema_version':1,'main':main,'local':{'schema_version':1,'source_state':'missing'},
        'external':{'schema_version':1,'source_state':'observed','contexts':[external['context']]},
        'environment':{'schema_version':1,'source_state':'observed','values':{}}}
    result=report.assess_configuration(facts,{'source_state':'observed','migration_complete':False,'rows':[]},checked_at=STAMP)
    assert result['reason']=='legacy_import_pending' and result['counts']['legacy_contexts']==1
