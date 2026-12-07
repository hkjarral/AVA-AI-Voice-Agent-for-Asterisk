"""Actual fixed-child collection binds sources without importing a store writer."""
import ast
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
STAMP='2026-11-27T12:00:00Z'


def project(tmp_path,provider='local',file_key=False):
    config=tmp_path/'config';config.mkdir()
    secret=tmp_path/'secrets'/'fixture'
    if file_key:
        secret.parent.mkdir();secret.write_text('synthetic-private-file')
    text='providers:\n  fixture:\n    type: '+provider+'\n'
    if file_key:text+='    api_key_file: '+str(secret)+'\n'
    (config/'ai-agent.yaml').write_text(text)
    schema=next(ast.literal_eval(node.value) for node in ast.parse((ROOT/'admin_ui/backend/agents_store.py').read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    database=tmp_path/'agents.db';connection=sqlite3.connect(database);connection.executescript(schema)
    connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        ('fixture','fixture','synthetic-private-name','fixture','synthetic-private-prompt',1,1,'fixture','fixture'))
    connection.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'fixture')")
    connection.commit();connection.close()
    return database


def run_child(root,database,reply=None,mutate=None):
    from services.upgrade_prep_presence import binding_fact
    backend=ROOT/'admin_ui/backend'
    code='import sys;sys.path.insert(0,sys.argv[1]);from services.upgrade_prep_collection import _collection_main;raise SystemExit(_collection_main(sys.argv[2:]))'
    child=subprocess.Popen([sys.executable,'-I','-B','-c',code,str(backend),str(root),str(database),STAMP],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True,start_new_session=True)
    try:
        first=json.loads(child.stdout.readline())
        if first.get('kind')=='environment_request':
            assert set(first)=={'schema_version','kind','names'}
            assert first['names']==sorted(set(first['names']))
            assert len(first['names'])<=256
            if mutate:mutate()
            values={name:binding_fact((reply or {}).get(name),defined=(reply or {}).get(name) is not None) for name in first['names']}
            child.stdin.write((json.dumps({'schema_version':1,'kind':'environment_facts','values':values})+'\n').encode());child.stdin.flush()
            result=json.loads(child.stdout.readline())
        else:result=first
        assert child.wait(timeout=3)==0
        assert child.stdout.read()==b'' and child.stderr.read()==b''
        assert set(result)=={'schema_version','kind','observation'} and result['kind']=='observation'
        assert 'synthetic-private' not in json.dumps(result) and str(root) not in json.dumps(result)
        return result['observation']
    finally:
        if child.poll() is None:os.killpg(child.pid,9);child.wait(timeout=2)
        for stream in (child.stdin,child.stdout,child.stderr):stream.close()


def test_real_owned_child_returns_bounded_local_compatibility_without_creating_sources(tmp_path):
    database=project(tmp_path);before={str(path.relative_to(tmp_path)):path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    result=run_child(tmp_path,database)
    assert result['reason']=='config_agents_compatible' and result['counts']['agents']==1
    assert before=={str(path.relative_to(tmp_path)):path.read_bytes() for path in tmp_path.rglob('*') if path.is_file()}
    assert not (tmp_path/'.env').exists()


def test_real_owned_child_observes_required_literal_secret_file_only(tmp_path):
    database=project(tmp_path,'openai_realtime',file_key=True)
    result=run_child(tmp_path,database)
    assert result['reason']=='config_agents_compatible'


@pytest.mark.parametrize('family',['main','environment','credential'])
def test_changed_source_during_fact_reply_never_produces_mixed_pass(tmp_path,family):
    database=project(tmp_path,'openai_realtime',file_key=True)
    env=tmp_path/'.env';env.write_text('OPENAI_API_KEY=synthetic-private-file\n')
    def mutate():
        target={'main':tmp_path/'config/ai-agent.yaml','environment':env,'credential':tmp_path/'secrets/fixture'}[family]
        target.write_text(target.read_text()+'\n')
    result=run_child(tmp_path,database,reply={'OPENAI_API_KEY':'synthetic-private-process'},mutate=mutate)
    assert result=={'state':'not_checked','reason':'input_changed','checked_at':None}


def test_agent_transaction_stays_open_during_parent_fact_exchange(tmp_path):
    database=project(tmp_path)
    writer=sqlite3.connect(database,timeout=0)
    observed=[]
    def inspect_lock():
        with pytest.raises(sqlite3.OperationalError,match='locked'):
            writer.execute('BEGIN EXCLUSIVE')
        observed.append(True)
    try:
        result=run_child(tmp_path,database,mutate=inspect_lock)
        assert observed==[True] and result['reason']=='config_agents_compatible'
        writer.execute('BEGIN EXCLUSIVE');writer.rollback()
    finally:writer.close()


def test_committed_wal_change_during_fact_exchange_is_not_hidden_by_older_snapshot(tmp_path):
    database=project(tmp_path);writer=sqlite3.connect(database)
    writer.execute('PRAGMA journal_mode=WAL')
    writer.execute("UPDATE agents SET updated_at='before'");writer.commit()
    def changed():
        writer.execute("UPDATE agents SET updated_at='after'");writer.commit()
    try:
        result=run_child(tmp_path,database,mutate=changed)
        assert result['reason']=='input_changed' and result['state']=='not_checked'
    finally:writer.close()


def test_arriving_context_namespace_is_not_combined_with_earlier_sources(tmp_path):
    database=project(tmp_path)
    def changed():
        directory=tmp_path/'config/contexts';directory.mkdir()
        (directory/'fixture.yaml').write_text('name: fixture\nprovider: fixture\n')
    result=run_child(tmp_path,database,mutate=changed)
    assert result['reason']=='input_changed'


@pytest.mark.parametrize('kind',['file_count','node_count'])
def test_actual_owned_child_preserves_context_bound_classification(tmp_path,kind):
    database=project(tmp_path);directory=tmp_path/'config/contexts';directory.mkdir()
    if kind=='file_count':
        for index in range(129):
            (directory/('fixture_'+str(index)+'.yaml')).write_text('name: Fixture '+str(index)+'\nprovider: fixture\n')
    else:
        (directory/'fixture.yaml').write_text('name: Fixture\nprovider: fixture\nignored:\n'+'- item\n'*10010)
    result=run_child(tmp_path,database)
    assert result=={'state':'not_checked','reason':'input_too_large','checked_at':None}


@pytest.mark.parametrize('kind',['relative','outside','symlink','oversized'])
def test_required_credential_observation_never_guesses_paths_or_follows_links(tmp_path,kind):
    database=project(tmp_path,'openai_realtime',file_key=True)
    secret=tmp_path/'secrets/fixture'
    if kind=='oversized':secret.write_bytes(b'x'*(64*1024+1))
    elif kind=='symlink':
        target=tmp_path/'outside';secret.rename(target);secret.symlink_to(target)
    else:
        value='secrets/fixture' if kind=='relative' else str(tmp_path/'outside')
        (tmp_path/'config/ai-agent.yaml').write_text('providers: {fixture: {type: openai_realtime, api_key_file: '+value+'}}')
    result=run_child(tmp_path,database)
    assert result['state']==('not_checked' if kind=='oversized' else 'not_observed')
    assert result['reason']==('input_too_large' if kind=='oversized' else 'config_inputs_unavailable')


@pytest.mark.asyncio
async def test_parent_facade_runs_one_fixed_child_without_credential_inheritance(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec;calls=[]
    async def tracked(*argv,**kwargs):
        calls.append((argv,kwargs))
        return await spawn(*argv,**kwargs)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',tracked)
    result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['reason']=='config_agents_compatible'
    assert len(calls)==1
    argv,options=calls[0]
    assert argv[:4]==(sys.executable,'-I','-B','-c')
    assert argv[4]==upgrade_prep._COLLECTION_BOOTSTRAP
    assert options['env']=={'PATH':os.defpath,'LC_ALL':'C'}
    assert options['close_fds'] is True and options['start_new_session'] is True


@pytest.mark.asyncio
async def test_parent_detects_same_fact_process_value_change_after_sampling(tmp_path,monkeypatch):
    from services import upgrade_prep
    database=project(tmp_path,'openai_realtime')
    (tmp_path/'.env').write_text('OPENAI_API_KEY=synthetic-private-file\n')
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-before')
    sample=upgrade_prep._sample_environment
    def changed(names):
        result=sample(names)
        monkeypatch.setenv('OPENAI_API_KEY','synthetic-private-after')
        return result
    monkeypatch.setattr(upgrade_prep,'_sample_environment',changed)
    result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['state']=='not_checked' and result['reason']=='input_changed'


@pytest.mark.asyncio
async def test_parent_timeout_reaps_child_and_releases_admission(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec;children=[]
    async def stalled(*argv,**kwargs):
        actual=list(argv);actual[4]='import time;time.sleep(10)'
        child=await spawn(*actual,**kwargs);children.append(child);return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',stalled)
    monkeypatch.setattr(upgrade_prep,'READ_BUDGET_SECONDS',.15)
    result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['reason']=='config_inputs_unavailable'
    assert len(children)==1 and children[0].returncode is not None
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',spawn)
    monkeypatch.setattr(upgrade_prep,'READ_BUDGET_SECONDS',2)
    assert (await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP))['reason']=='config_agents_compatible'


@pytest.mark.asyncio
async def test_slow_child_phase_beyond_two_seconds_still_returns_observations(tmp_path,monkeypatch,caplog):
    import asyncio
    import logging
    import time
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec
    # The delay runs inside the child's own collection, after its alarm is armed.
    prefix=('import sys,time;sys.path.insert(0,sys.argv[1])\n'
            'from services import upgrade_prep_collection as collection\n'
            'original=collection._Sources.__init__\n'
            'def slow(self,root):time.sleep(2.2);original(self,root)\n'
            'collection._Sources.__init__=slow\n')
    async def slowed(*argv,**kwargs):
        actual=list(argv);actual[4]=prefix+actual[4]
        return await spawn(*actual,**kwargs)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',slowed)
    started=time.monotonic()
    with caplog.at_level(logging.INFO,logger=upgrade_prep.__name__):
        result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert time.monotonic()-started>=2.2
    assert result['reason']=='config_agents_compatible'
    assert 'prepare8_result=child_incomplete' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('size',[3,12000])
async def test_incomplete_child_logs_phase_codes_and_a_bounded_single_line_stderr_tail(tmp_path,monkeypatch,caplog,size):
    import asyncio
    import logging
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec
    failure='synthetic-child-failure-'+'x'*size
    async def failing(*argv,**kwargs):
        actual=list(argv)
        actual[4]='import sys;sys.stderr.write("sources\\nTraceback (most recent call last):\\n  '+failure+'\\n");sys.stderr.flush();sys.exit(3)'
        return await spawn(*actual,**kwargs)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',failing)
    with caplog.at_level(logging.INFO,logger=upgrade_prep.__name__):
        result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['reason']=='config_inputs_unavailable'
    messages={record.getMessage():record.levelno for record in caplog.records if record.name==upgrade_prep.__name__}
    assert messages['prepare8_phase=sources']==logging.INFO
    assert messages['prepare8_result=child_incomplete']==logging.INFO
    tail=next(message for message in messages if message.startswith('prepare8_child_stderr='))
    assert messages[tail]==logging.WARNING and '\n' not in tail and 'sources' not in tail.split('=',1)[1].split(' | ')
    assert len(tail)<=len('prepare8_child_stderr=')+2048 and tail.endswith(failure[-64:])
    if size==3:assert tail=='prepare8_child_stderr=Traceback (most recent call last): |   '+failure


@pytest.mark.asyncio
async def test_repeated_cancellation_retains_shared_admission_until_child_reaped(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec
    started=asyncio.Event();reaping=asyncio.Event();release=asyncio.Event();children=[]
    async def tracked(*argv,**kwargs):
        actual=list(argv)
        if not children:actual[4]='import time;time.sleep(10)'
        child=await spawn(*actual,**kwargs);children.append(child)
        if len(children)==1:
            wait=child.wait
            async def held():reaping.set();await release.wait();return await wait()
            child.wait=held
        started.set();return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',tracked)
    task=asyncio.create_task(upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP))
    try:
        await asyncio.wait_for(started.wait(),1)
        task.cancel();await asyncio.wait_for(reaping.wait(),1)
        assert not task.done()
        assert (await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP))['reason']=='config_inputs_unavailable'
        assert len(children)==1
        task.cancel();release.set()
        with pytest.raises(asyncio.CancelledError):await task
        assert children[0].returncode is not None
        assert (await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP))['reason']=='config_agents_compatible'
        assert len(children)==2 and all(child.returncode is not None for child in children)
    finally:
        release.set();await asyncio.gather(task,return_exceptions=True)
        for child in children:
            if child.returncode is None:child.kill();await child.wait()


@pytest.mark.asyncio
async def test_bad_child_request_is_refused_before_sampling_unselected_process_names(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec;children=[];sampled=[]
    async def invalid(*argv,**kwargs):
        payload=json.dumps({'schema_version':1,'kind':'environment_request','names':['bad name']})
        actual=list(argv);actual[4]='import time;print('+repr(payload)+',flush=True);time.sleep(10)'
        compile(actual[4],'<controlled-request-fixture>','exec')
        child=await spawn(*actual,**kwargs);children.append(child);return child
    def forbidden(names):sampled.append(names);return {},{}
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',invalid)
    monkeypatch.setattr(upgrade_prep,'_sample_environment',forbidden)
    result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['reason']=='config_inputs_unavailable'
    assert sampled==[]
    assert len(children)==1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_collection_spawn_failure_releases_the_shared_slot(tmp_path,monkeypatch):
    import asyncio
    from services import upgrade_prep
    database=project(tmp_path);spawn=asyncio.create_subprocess_exec
    async def refused(*argv,**kwargs):raise OSError('synthetic-private-spawn')
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',refused)
    result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
    assert result['reason']=='config_inputs_unavailable' and 'synthetic-private' not in json.dumps(result)
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',spawn)
    assert (await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP))['reason']=='config_agents_compatible'


def test_local_override_reads_only_the_effective_credential_file(tmp_path):
    database=project(tmp_path,'openai_realtime',file_key=True)
    old=tmp_path/'secrets/fixture';outside=tmp_path/'outside';old.rename(outside);old.symlink_to(outside)
    selected=tmp_path/'secrets/selected';selected.write_text('synthetic-private-selected')
    (tmp_path/'config/ai-agent.local.yaml').write_text('providers: {fixture: {api_key_file: '+str(selected)+'}}')
    result=run_child(tmp_path,database,mutate=lambda:outside.write_text('synthetic-private-ignored-change'))
    assert result['reason']=='config_agents_compatible'


def test_local_null_removes_unneeded_credential_file_without_probing_old_path(tmp_path):
    database=project(tmp_path,'openai_realtime')
    (tmp_path/'config/ai-agent.yaml').write_text('providers: {fixture: {type: openai_realtime, api_key_file: /synthetic/outside}}')
    (tmp_path/'config/ai-agent.local.yaml').write_text('providers: {fixture: {api_key_file: null}}')
    (tmp_path/'.env').write_text('OPENAI_API_KEY=synthetic-private-file\n')
    result=run_child(tmp_path,database,reply={'OPENAI_API_KEY':'synthetic-private-process'})
    assert result['reason']=='config_agents_compatible'


def test_repeated_private_bytes_witness_detects_same_size_change_without_timestamp_comparison(tmp_path,monkeypatch):
    from services import upgrade_prep_collection as collection
    database=project(tmp_path,'openai_realtime',file_key=True)
    identity=collection._file_identity
    monkeypatch.setattr(collection,'_file_identity',lambda metadata:identity(metadata)[:6])
    def changed(names):
        path=tmp_path/'secrets/fixture';before=path.read_bytes();after=before.replace(b'file',b'edit')
        assert len(before)==len(after) and before!=after;path.write_bytes(after)
        return {name:{'state':'unset'} for name in names}
    result=collection.collect_configuration_observation(tmp_path,database,changed,checked_at=STAMP)
    assert result['reason']=='input_changed'


@pytest.mark.asyncio
async def test_source_descriptor_lifecycle_does_not_release_serving_process_sqlite_lock(tmp_path):
    from services import upgrade_prep
    database=project(tmp_path);serving=sqlite3.connect(database,isolation_level=None)
    serving.execute('BEGIN IMMEDIATE')
    code='import sqlite3,sys;c=sqlite3.connect(sys.argv[1],timeout=0);\ntry:c.execute("BEGIN IMMEDIATE")\nexcept sqlite3.OperationalError:raise SystemExit(0)\nraise SystemExit(1)'
    try:
        result=await upgrade_prep.read_configuration_observation(tmp_path,database,checked_at=STAMP)
        assert result['reason']=='config_agents_compatible'
        probe=subprocess.run([sys.executable,'-I','-B','-c',code,str(database)],capture_output=True,timeout=2,
            env={'PATH':os.defpath,'LC_ALL':'C'},close_fds=True)
        assert probe.returncode==0 and probe.stdout==probe.stderr==b''
        assert serving.in_transaction
    finally:serving.rollback();serving.close()
