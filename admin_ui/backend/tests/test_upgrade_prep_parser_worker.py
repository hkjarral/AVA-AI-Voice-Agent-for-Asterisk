"""The prep parser shares runtime syntax without importing the Admin app graph."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_configuration_api_reexports_the_exact_shared_strict_parser():
    from api import config
    from services import yaml_syntax
    assert config._safe_load_no_duplicates is yaml_syntax._safe_load_no_duplicates
    assert config._assert_no_duplicate_yaml_keys is yaml_syntax._assert_no_duplicate_yaml_keys
    assert config._RecursiveYamlAliasError is yaml_syntax._RecursiveYamlAliasError
    assert config._NonFiniteYamlKeyError is yaml_syntax._NonFiniteYamlKeyError


def test_shared_parser_import_has_no_auth_store_docker_or_engine_initialization():
    backend=Path(__file__).resolve().parents[1]
    script="""import json,sys
sys.path.insert(0,sys.argv[1])
from services.yaml_syntax import _safe_load_no_duplicates
assert _safe_load_no_duplicates('fixture: true')=={'fixture':True}
assert not any(name in sys.modules for name in ('auth','api.config','sqlite3','docker','src.config'))
print(json.dumps({'pure_import':True}))
"""
    result=subprocess.run([sys.executable,'-I','-B','-c',script,str(backend)],capture_output=True,text=True,timeout=2,
        env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True)
    assert result.returncode==0 and json.loads(result.stdout)=={'pure_import':True}


@pytest.mark.parametrize('source',[
    'fixture: 1\nfixture: 2','fixture: &cycle [*cycle]',
    'fixture: 1\n---\nfixture: 2','.nan: fixture',
])
def test_shared_parser_preserves_current_runtime_refusals(source):
    import yaml
    from services.yaml_syntax import _safe_load_no_duplicates
    with pytest.raises(yaml.YAMLError):_safe_load_no_duplicates(source)


def config_project(tmp_path,main='providers: {fixture: {type: local}}',local=None):
    directory=tmp_path/'config';directory.mkdir()
    (directory/'ai-agent.yaml').write_text(main)
    if local is not None:(directory/'ai-agent.local.yaml').write_text(local)
    return tmp_path


def unavailable_sources(result):
    return result['main']['source_state']=='unavailable' and result['local']['source_state']=='unavailable'


@pytest.mark.asyncio
async def test_real_parser_child_uses_fixed_source_and_returns_only_whitelisted_metadata(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path,'providers: {fixture: {type: local, api_key: synthetic-private-value, prompt: synthetic-private-prompt}}')
    before={p.name:p.read_bytes() for p in (root/'config').iterdir()}
    create=asyncio.create_subprocess_exec;calls=[]
    async def tracked(*argv,**kwargs):
        calls.append((argv,kwargs));return await create(*argv,**kwargs)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',tracked)
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-environment')
    result=await upgrade_prep.read_config_inputs(root)
    assert result['schema_version']==1 and result['main']['source_state']=='observed'
    assert result['local']['source_state']=='missing' and result['external_state']=='not_checked'
    assert 'synthetic-private' not in json.dumps(result)
    argv,kwargs=calls[0]
    assert argv[0]==sys.executable and argv[1:4]==('-I','-B','-c')
    assert argv[4]==upgrade_prep._PARSER_BOOTSTRAP and Path(argv[5])==Path(upgrade_prep.__file__).resolve().parents[1]
    assert set(kwargs['env'])=={'PATH','LC_ALL'} and kwargs['close_fds'] is True and kwargs['start_new_session'] is True
    assert kwargs['stdin']==asyncio.subprocess.DEVNULL and kwargs['stderr']==asyncio.subprocess.DEVNULL
    assert {p.name:p.read_bytes() for p in (root/'config').iterdir()}==before
    assert not (root/'data').exists() and not (root/'.env').exists()


@pytest.mark.asyncio
async def test_parser_child_accepts_metadata_above_public_report_size_but_below_input_cap(tmp_path):
    from services import upgrade_prep
    text='providers:\n'+''.join('  fixture_'+str(i)+': {type: local, enabled: true}\n' for i in range(200))
    result=await upgrade_prep.read_config_inputs(config_project(tmp_path,text))
    assert result['main']['source_state']=='observed' and len(result['main']['providers'])==200
    assert len(json.dumps(result).encode())>16384


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['symlink_file','symlink_directory','oversized','malformed'])
async def test_parser_child_refuses_unsafe_or_invalid_inputs_without_bootstrap_or_source_text(tmp_path,kind):
    from services import upgrade_prep
    root=config_project(tmp_path)
    target=root/'config/ai-agent.yaml'
    if kind=='symlink_file':
        saved=root/'saved.yaml';target.rename(saved);target.symlink_to(saved)
    elif kind=='symlink_directory':
        directory=root/'config';saved=root/'saved-config';directory.rename(saved);directory.symlink_to(saved,target_is_directory=True)
    elif kind=='oversized':target.write_bytes(b'x'*(1024*1024+1))
    else:target.write_text('{synthetic-private-input')
    result=await upgrade_prep.read_config_inputs(root)
    expected='too_large' if kind=='oversized' else 'invalid' if kind=='malformed' else 'unavailable'
    assert result['main']['source_state']==expected
    assert 'synthetic-private' not in json.dumps(result)
    assert not (root/'data').exists()


@pytest.mark.asyncio
async def test_parser_timeout_reaps_actual_owned_child_without_stderr_or_source_leak(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path);create=asyncio.create_subprocess_exec;children=[]
    async def stalled(*argv,**kwargs):
        assert argv[4]==upgrade_prep._PARSER_BOOTSTRAP
        replacement=[*argv];replacement[4]="import sys,time;sys.stderr.write('synthetic-private-error');time.sleep(10)"
        child=await create(*replacement,**kwargs);children.append(child);return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',stalled)
    monkeypatch.setattr(upgrade_prep,'READ_BUDGET_SECONDS',.15)
    result=await upgrade_prep.read_config_inputs(root)
    assert unavailable_sources(result) and 'private' not in json.dumps(result)
    assert len(children)==1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_cancellation_drains_reaping_before_releasing_the_read_slot(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path);create=asyncio.create_subprocess_exec
    spawned=asyncio.Event();reaping=asyncio.Event();release=asyncio.Event();children=[]
    async def tracked(*argv,**kwargs):
        replacement=[*argv]
        if not children:replacement[4]='import time;time.sleep(10)'
        child=await create(*replacement,**kwargs);children.append(child)
        if len(children)==1:
            wait=child.wait
            async def held_wait():
                reaping.set();await release.wait();return await wait()
            child.wait=held_wait
        spawned.set();return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',tracked)
    request=asyncio.create_task(upgrade_prep.read_config_inputs(root))
    try:
        await asyncio.wait_for(spawned.wait(),1)
        await asyncio.sleep(0)  # The event loop remains available while parsing.
        request.cancel();await asyncio.wait_for(reaping.wait(),1)
        assert not request.done()
        assert unavailable_sources(await upgrade_prep.read_config_inputs(root))
        assert len(children)==1
        request.cancel();release.set()
        with pytest.raises(asyncio.CancelledError):await request
        assert children[0].returncode is not None
        assert (await upgrade_prep.read_config_inputs(root))['main']['source_state']=='observed'
        assert len(children)==2 and all(child.returncode is not None for child in children)
    finally:
        release.set();await asyncio.gather(request,return_exceptions=True)
        for child in children:
            if child.returncode is None:child.kill();await child.wait()


def test_main_changed_after_its_read_is_not_combined_with_later_local_input(tmp_path,monkeypatch):
    from services import upgrade_prep_inputs as inputs
    root=config_project(tmp_path,local='providers: {fixture: {enabled: true}}')
    read=inputs._read_config_document
    def changed(path):
        result=read(path)
        if path.name=='ai-agent.yaml':path.write_text('providers: {other: {type: local}}')
        return result
    monkeypatch.setattr(inputs,'_read_config_document',changed)
    result=inputs.collect_config_documents(root)
    assert result['main']['source_state']=='changed' and result['local']['source_state']=='changed'


def test_changed_invalid_encoding_does_not_become_a_known_invalid_configuration(tmp_path,monkeypatch):
    from services import upgrade_prep_inputs as inputs
    root=config_project(tmp_path);path=root/'config/ai-agent.yaml';path.write_bytes(b'\xff')
    read=inputs.os.read if hasattr(inputs,'os') else os.read
    def changed(fd,size):
        data=read(fd,size)
        if not data:path.write_text('providers: {fixture: {type: local}}')
        return data
    monkeypatch.setattr(os,'read',changed)
    assert inputs._read_config_document(path)['source_state']=='changed'


def test_parser_process_self_deadline_bounds_orphan_lifetime(tmp_path):
    root=config_project(tmp_path);backend=Path(__file__).resolve().parents[1]
    script="""import sys,time
sys.path.insert(0,sys.argv[1])
from services import upgrade_prep_inputs as inputs
def blocked(text):time.sleep(10)
inputs.parse_metadata=blocked
raise SystemExit(inputs._parser_main([sys.argv[2]]))
"""
    import signal
    import time
    started=time.monotonic()
    result=subprocess.run([sys.executable,'-I','-B','-c',script,str(backend),str(root)],capture_output=True,timeout=3,
        env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True,start_new_session=True)
    assert result.returncode==-signal.SIGALRM and time.monotonic()-started<3
    assert result.stdout==b'' and result.stderr==b''


@pytest.mark.asyncio
async def test_parser_spawn_failure_releases_admission_without_exception_text(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path);create=asyncio.create_subprocess_exec
    async def unavailable(*argv,**kwargs):raise OSError('synthetic-private-spawn')
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',unavailable)
    result=await upgrade_prep.read_config_inputs(root)
    assert unavailable_sources(result) and 'private' not in json.dumps(result)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',create)
    assert (await upgrade_prep.read_config_inputs(root))['main']['source_state']=='observed'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['nonzero','malformed_protocol'])
async def test_failed_or_malformed_child_output_is_not_a_known_invalid_source(tmp_path,monkeypatch,kind):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path);create=asyncio.create_subprocess_exec;children=[]
    async def invalid(*argv,**kwargs):
        replacement=[*argv]
        replacement[4]=("import sys;sys.stderr.write('synthetic-private-error');sys.exit(2)" if kind=='nonzero' else
            "import json;print(json.dumps({'schema_version':1,'main':{'schema_version':1,'source_state':'invalid','error':'synthetic-private-value'},'local':{'schema_version':1,'source_state':'missing'},'external_state':'not_checked'}))")
        process=await create(*replacement,**kwargs);children.append(process);return process
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',invalid)
    result=await upgrade_prep.read_config_inputs(root)
    assert unavailable_sources(result) and 'private' not in json.dumps(result)
    assert all(child.returncode is not None for child in children)


@pytest.mark.asyncio
async def test_parser_excess_output_is_bounded_and_owned_child_is_reaped(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    root=config_project(tmp_path);create=asyncio.create_subprocess_exec;children=[]
    async def excessive(*argv,**kwargs):
        replacement=[*argv]
        replacement[4]="import sys,time;sys.stdout.buffer.write(b'x'*262145);sys.stdout.flush();time.sleep(10)"
        child=await create(*replacement,**kwargs);children.append(child);return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',excessive)
    result=await upgrade_prep.read_config_inputs(root)
    assert unavailable_sources(result)
    assert len(children)==1 and children[0].returncode is not None
