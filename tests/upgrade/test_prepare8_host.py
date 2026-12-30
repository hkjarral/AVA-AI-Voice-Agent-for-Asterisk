import importlib.util
import os
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('prep_host',Path(__file__).parents[2]/'cli/internal/prepare8/host.py')
host=importlib.util.module_from_spec(spec); spec.loader.exec_module(host)


@pytest.mark.parametrize("uid,gid,mode,asterisk_gid,admin,allowed", [
    (1000, 995, 0o2775, 995, [1000, 1000], True),
    (1000, 996, 0o2775, 996, [1000, 1000], True),
    (101000, 101000, 0o700, None, [101000, 101000], True),
    (1000, 995, 0o2775, None, [1000, 1000], False),
    (1000, 995, 0o2775, 996, [1000, 1000], False),
    (1001, 995, 0o2775, 995, [1000, 1000], False),
    (1000, 995, 0o2775, 995, [1000, 1001], False),
    (1000, 995, 0o775, 995, [1000, 1000], False),
    (1000, 995, 0o2777, 995, [1000, 1000], False),
    (1000, 0, 0o2775, 0, [1000, 1000], False),
])
def test_installer_data_group(monkeypatch,uid,gid,mode,asterisk_gid,admin,allowed):
    from types import SimpleNamespace
    def account(name):
        assert name == 'asterisk'
        if asterisk_gid is None:
            raise KeyError(name)
        return SimpleNamespace(pw_gid=asterisk_gid)
    monkeypatch.setattr(host.pwd, 'getpwnam', account)
    info = SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=host.stat.S_IFDIR | mode)
    if allowed:
        host.check_data_owner(info, admin)
    else:
        with pytest.raises(host.Refused, match="data/ ownership"):
            host.check_data_owner(info, admin)


@pytest.mark.skipif(os.geteuid() != 0, reason='requires ownership changes in a temporary fixture')
def test_root_installer_admits_existing_admin_lock(monkeypatch,tmp_path):
    from types import SimpleNamespace
    _,runtime,tool = real_collect_project(monkeypatch,tmp_path)
    runtime['admin_host_ids'] = [1000,1000]
    monkeypatch.setattr(host.pwd,'getpwnam',lambda name: SimpleNamespace(pw_gid=996))
    data = tmp_path/'data'
    os.chown(data,1000,996)
    data.chmod(0o2775)
    directory = host.state_directory(tmp_path,'.agent/updates',1000,create=True)
    lock = directory/'control.lock'
    lock.touch()
    os.chown(lock,1000,1000)
    options = dict(target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert host.collect(tmp_path,**options)['report']['can_record']
    assert host.admit(tmp_path,**options)['source_commit']==SOURCE
    for path in (data, data/'upgrade-prep'):
        assert (path.stat().st_uid,path.stat().st_gid) == (1000,996)
    assert lock.stat().st_gid == 1000
    os.chown(lock,1000,997)
    with pytest.raises(host.Refused):
        host.control(tmp_path,1000)


def test_collect_names_data_mismatch_before_reservation(monkeypatch,tmp_path):
    _,runtime,_=real_collect_project(monkeypatch,tmp_path)
    runtime['admin_host_ids'][0] += 1
    with pytest.raises(host.Refused,match='data/ ownership'):
        call_admit(tmp_path,skip_prepare=True)
    assert not list((tmp_path/'.agent/updates/jobs').iterdir())


def test_existing_prep_group_mismatch_is_never_repaired(tmp_path):
    prep = tmp_path/'data/upgrade-prep'
    prep.mkdir(parents=True, mode=0o700)
    before = prep.stat()
    with pytest.raises(host.Refused, match='data/upgrade-prep ownership'):
        host.state_directory(tmp_path,'data/upgrade-prep',before.st_uid,create=True,leaf_gid=before.st_gid+1)
    assert prep.stat().st_gid == before.st_gid


def test_real_cli_version_is_required():
    assert host.cli_meets_floor('7.7.7','7.7.7')
    assert not host.cli_meets_floor('7.1.1-dev','7.7.7')
    assert not host.cli_meets_floor('7.7.5','7.7.7')


def test_cli_projects_included_account_state_without_changing_manifest_notes(monkeypatch, tmp_path):
    monkeypatch.setattr(host, 'git', lambda root, *args, **kw: b'v8.0.0\n' if args[0]=='tag' else b'a'*40)
    monkeypatch.setattr(host, 'tree_version', lambda root, commit: '7.7.7' if commit=='a'*40 else '8.0.0')
    monkeypatch.setattr(host, 'Sources', lambda root: (_ for _ in ()).throw(OSError('synthetic unavailable census')))
    monkeypatch.setattr(host, 'read_tree', lambda *args: b'{}')
    monkeypatch.setattr(host, 'command', lambda *args, **kw: b'2.0.0')
    readiness = dict(state='pass', reason='target_readiness_available', evidence_sha256='c'*64,
                     account_migration='included', note_ids=[])
    monkeypatch.setattr(host.readiness, 'parse_readiness', lambda *args, **kw: readiness)
    result = host.collect(tmp_path, target_ref='v8.0.0', target_commit='b'*40, cli_version='7.7.7', selection={})
    target = next(item for item in result['report']['items'] if item['id']=='target')
    assert 'account_migration_included' in target['actions']
    assert readiness['note_ids']==[]


def test_skip_only_waives_target_readiness():
    observed={name:{'state':'pass'} for name in ('server','ownership','accounts','config_agents','active_calls')}
    assert host.can_admit(observed,'unknown',skip_prepare=True)
    for name in ('server','ownership','accounts','active_calls'):
        changed={**observed,name:{'state':'not_observed'}}
        assert not host.can_admit(changed,'unknown',skip_prepare=True)
    assert not host.can_admit(observed,'unknown',skip_prepare=False)


def test_source_floor_cannot_be_skipped():
    with pytest.raises(host.Refused,match='Update to 7.7.7 first'):
        host.require_source('7.7.6')
    host.require_source('7.7.7')


def test_read_tree_is_bound_to_exact_sha(monkeypatch,tmp_path):
    calls=[]
    def command(args,**kwargs):
        calls.append(args)
        return b'2' if 'cat-file' in args else b'{}'
    monkeypatch.setattr(host,'command',command)
    assert host.read_tree(tmp_path,'a'*40,'updater/upgrade-readiness.json',32768)==b'{}'
    assert all('a'*40+':updater/upgrade-readiness.json' in call for call in calls)
    with pytest.raises(host.Refused): host.read_tree(tmp_path,'main','updater/upgrade-readiness.json',32768)


import copy
import fcntl
import json

NOW='2026-12-03T12:00:00Z'
SOURCE='a'*40
TARGET='b'*40


def context(root,source=SOURCE):
    binding=dict(install_path=str(root),source_commit=source,target_ref='main',target_commit=TARGET,
        daemon_id='daemon',project='ava',selection_sha256='c'*64,prior_runtime_sha256='d'*64,
        configuration=dict(profile='prep_config_generation_v1',files_count=2,sha256='e'*64),
        tool_sha256='f'*64,readiness_evidence_sha256='0'*64)
    reasons=dict(server='server_available',ownership='ownership_matches',accounts='accounts_readable',
        config_agents='config_agents_compatible',active_calls='calls_idle',backup='backup_unavailable',target='target_readiness_available')
    observations={name:dict(state='pass' if name!='backup' else 'not_observed',reason=reason,checked_at=NOW) for name,reason in reasons.items()}
    return dict(binding=binding,observations=observations,backup=host.receipt.unavailable('not_found'),
        readiness=dict(state='pass'),readiness_raw=None,source_version='7.7.7' if source==SOURCE else '8.0.0',report=dict(checked_at=NOW))


def setup_admission(monkeypatch,tmp_path):
    (tmp_path/'data').mkdir(mode=0o755)
    current=[SOURCE]
    monkeypatch.setattr(host,'stamp',lambda:NOW)
    monkeypatch.setattr(host,'git',lambda *a,**k:current[0].encode())
    monkeypatch.setattr(host,'tree_version',lambda r,sha:'7.7.7' if sha==SOURCE else '8.0.0')
    monkeypatch.setattr(host,'collect',lambda root,**kw:context(root,current[0]))
    def handshake(kind,**kw):
        assert kind=='acquire_update_lock'
        fd=os.open(tmp_path/'.agent/updates/control.lock',os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError): fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        finally: os.close(fd)
        return dict(ok=True)
    monkeypatch.setattr(host,'adapter',handshake)
    return current


def call_admit(root,**kwargs):
    return host.admit(root,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=None,**kwargs)


def test_admission_uses_existing_spool_and_control_before_lease(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    admission=call_admit(tmp_path,skip_prepare=True)
    job=json.loads((tmp_path/'.agent/updates/jobs'/ (admission['job_id']+'.json')).read_text())
    assert job['preparation_skipped'] is True and job['status']=='starting'
    assert job['source_commit']==SOURCE and job['target_commit']==TARGET
    with pytest.raises(host.Refused,match='pending'): call_admit(tmp_path)
    host.finish(tmp_path,admission['job_id'],TARGET,1)
    assert call_admit(tmp_path)['record_id']!=admission['record_id']


def test_changed_runtime_during_handoff_fails_reserved_job_before_apply(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    count=[0]
    def changing(root,**kw):
        count[0]+=1
        value=context(root)
        if count[0]>1: value['binding']['prior_runtime_sha256']='9'*64
        return value
    monkeypatch.setattr(host,'collect',changing)
    with pytest.raises(host.Refused,match='Something changed'): call_admit(tmp_path)
    jobs=list((tmp_path/'.agent/updates/jobs').glob('*.json'))
    assert len(jobs)==1
    failed=json.loads(jobs[0].read_text())
    assert failed['status']=='failed' and failed['exit_code']==2 and failed['finished_at']==NOW
    assert failed['failed_stage']=='preparation_admission'
    assert failed['source_commit']==SOURCE and failed['target_commit']==TARGET
    monkeypatch.setattr(host,'collect',lambda root,**kw:context(root))
    assert call_admit(tmp_path)['job_id']!=failed['job_id']


def runner_fixture(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    (tmp_path/'config').mkdir()
    (tmp_path/'config/ai-agent.yaml').write_text('default_provider: openai_realtime\n')
    (tmp_path/'.env').write_text('OPENAI_API_KEY=fixture-only\n')
    (tmp_path/'docker-compose.yml').write_text('services: {}\n')
    selection=dict(daemon_id='daemon',project='ava',ordered_compose_files=['docker-compose.yml'],ordered_environment_files=['.env'])
    selection['selection_sha256']=host.receipt.binding.digest_json(dict(selection,compose_environment={}))
    selection['prior_runtime_sha256']='d'*64
    runtime=dict(selection=selection,services={},maps={},docker_version='24.0.0')
    tool=dict(release='v7.7.7',commit=SOURCE,modules_sha256={name:'f'*64 for name in host.receipt.binding.TOOL_FILES})
    sources=host.Sources(tmp_path)
    try:
        inventory=sources.inventory(['docker-compose.yml','.env','config/ai-agent.yaml','config/ai-agent.local.yaml'])
        config=host.receipt.binding.configuration_binding(inventory,selection)
    finally:sources.close()
    updates=dict(schema_version=1,mode='stable',ref='v8.0.0')
    binding=context(tmp_path)['binding']
    binding.update(target_ref='v8.0.0',configuration=config,
        selection_sha256=host.receipt.binding.digest_json(dict(schema_version=1,updates=updates,compose_selection_sha256=selection['selection_sha256'])),
        tool_sha256=host.receipt.binding.digest_json(tool),readiness_evidence_sha256=host.hashlib.sha256(b'{}').hexdigest())
    value=host.record.make_record(dict(schema_version=1,generation=host.record.generation(binding),
        own_backup_acknowledged=False,request_id='1'*32),binding,{},dict(state='none'),now=NOW)
    prep=tmp_path/'data/upgrade-prep';prep.mkdir(mode=0o755)
    host.record.write_record(prep,value,owner_uid=os.geteuid(),now=NOW)
    directory=host.state_directory(tmp_path,'.agent/updates/jobs',os.geteuid(),create=True)
    job=dict(job_id='2'*32,status='running',prep_record_id=value['record_id'],prep_request_id=value['request_id'],
        source_commit=SOURCE,target_commit=TARGET,prep_mode='stable',ref='v8.0.0')
    host.write_job(directory,job,os.geteuid())
    modes=[]
    def snapshot(root,*,host_processes=True):
        modes.append(host_processes)
        return copy.deepcopy(runtime)
    monkeypatch.setattr(host,'snapshot',snapshot)
    monkeypatch.setattr(host,'read_tree',lambda *a,**k:b'{}')
    return tool,updates,value,job,modes


def test_runner_uses_consumed_source_tool_and_no_host_namespace(monkeypatch,tmp_path):
    tool,selection,value,job,modes=runner_fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'stamp',lambda:'2026-12-03T12:20:00Z')
    result=host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
        selection=selection,tool_identity=tool,job_id=job['job_id'],record_id=value['record_id'])
    assert result['source_commit']==SOURCE and modes==[False,False]
    wrong=copy.deepcopy(tool);wrong['commit']=TARGET
    wrong['modules_sha256']['scripts/ava-upgrade-backup.sh']='9'*64
    with pytest.raises(host.Refused,match='Something changed'):
        host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='8.0.0',
            selection=selection,tool_identity=wrong,job_id=job['job_id'],record_id=value['record_id'])


def test_runner_mode_bound_to_durable_job_not_new_ui_selection(monkeypatch,tmp_path):
    tool,selection,value,job,_=runner_fixture(monkeypatch,tmp_path)
    # A subsequent page selection is deliberately irrelevant to consumed authority.
    (tmp_path/'.agent/updates/preparation-selection.json').write_text('{"mode":"main"}')
    assert host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
        selection=selection,tool_identity=tool,job_id=job['job_id'],record_id=value['record_id'])['job_id']==job['job_id']
    with pytest.raises(host.Refused):
        host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
            selection={**selection,'mode':'advanced'},tool_identity=tool,job_id=job['job_id'],record_id=value['record_id'])


def test_control_adopts_valid_shared_group_lease(monkeypatch,tmp_path):
    (tmp_path/'data').mkdir(mode=0o755)
    directory=host.state_directory(tmp_path,'.agent/updates',os.geteuid(),create=True)
    fd=os.open(directory/'control.lock',os.O_CREAT|os.O_RDWR,0o660)
    os.fchmod(fd,0o660)
    fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    monkeypatch.setattr(host,'CONTROL_FD',fd)
    try:
        adopted=host.control(tmp_path,os.geteuid())
        os.close(adopted)
        assert (directory/'control.lock').stat().st_mode&0o777==0o660
    finally:os.close(fd)


def test_runner_post_migration_checks_job_transition_without_old_config(monkeypatch,tmp_path):
    tool,selection,value,job,modes=runner_fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'git',lambda *a,**k:TARGET.encode())
    (tmp_path/'config/ai-agent.yaml').write_text('changed_by_8_migration: true\n')
    assert host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
        selection=selection,tool_identity=tool,job_id=job['job_id'],record_id=value['record_id'])['source_commit']==SOURCE
    for bad_job,bad_record in [('0'*32,value['record_id']),(job['job_id'],'0'*32)]:
        with pytest.raises(host.Refused):
            host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
                selection=selection,tool_identity=tool,job_id=bad_job,record_id=bad_record)


def test_web_and_host_share_exact_configuration_runtime_projection(monkeypatch,tmp_path):
    tool,updates,value,job,_=runner_fixture(monkeypatch,tmp_path)
    # Compare actual Web current-binding collection to the host runner fixture,
    # including files not interpreted by either YAML parser and growth exclusions.
    (tmp_path/'config/private-setting.txt').write_text('fixture-value')
    (tmp_path/'config/calls.db').write_bytes(b'ignored-growing-history')
    selection=dict(daemon_id='daemon',project='ava',ordered_compose_files=['docker-compose.yml'],ordered_environment_files=['.env'])
    selection['selection_sha256']=host.receipt.binding.digest_json(dict(selection,compose_environment={}))
    runtime=dict(admin_ui=['a'*64,'sha256:'+'c'*64,True],ai_engine=['b'*64,'sha256:'+'d'*64,True])
    selection['prior_runtime_sha256']=host.receipt.binding.digest_json(dict(services=runtime,preserved_stopped=[]))
    selected=[selection['ordered_compose_files'],selection['ordered_environment_files']]
    class Observer:
        initial=dict(daemon='daemon',project='ava',host_root=str(tmp_path),
            siblings=[[row[0],name,selected] for name,row in runtime.items()],
            admin=runtime['admin_ui'],engine=runtime['ai_engine'],
            receipt_runtime=[[row[0],row[1],'running',name,'False'] for name,row in runtime.items()])
    path=Path(__file__).parents[2]/'admin_ui/backend/services/upgrade_prep_receipt.py'
    spec=importlib.util.spec_from_file_location('web_receipt_parity',path)
    web=importlib.util.module_from_spec(spec);spec.loader.exec_module(web)
    monkeypatch.setattr(web.os if hasattr(web,'os') else os,'geteuid',lambda:1000)
    monkeypatch.setattr(os,'getegid',lambda:1000)
    monkeypatch.setattr(web,'_proc_map',lambda _: (_ for _ in ()).throw(OSError('unavailable fixture mapping')))
    sources=host.Sources(tmp_path)
    try:
        result=web.collect_current(sources,Observer(),SOURCE,tool,now=host.datetime.now(host.timezone.utc))
        inventory=sources.inventory(selection['ordered_compose_files']+selection['ordered_environment_files']+['.env','config/ai-agent.yaml','config/ai-agent.local.yaml'])
        expected=dict(install_path=str(tmp_path),source_commit=SOURCE,daemon_id='daemon',project='ava',
            selection_sha256=selection['selection_sha256'],prior_runtime_sha256=selection['prior_runtime_sha256'],
            configuration=host.receipt.binding.configuration_binding(inventory,selection),tool_sha256=host.receipt.binding.digest_json(tool))
        assert result['receipt_binding']==expected
        assert result['backup']['state']=='not_verified'
        sources.check()
    finally:sources.close()


def test_host_file_credentials_use_same_fixed_secret_mount_profile(tmp_path):
    (tmp_path/'secrets').mkdir()
    secret=tmp_path/'secrets/key.txt';secret.write_text('fixture-key')
    fields={'api_key_file':{'file_state':'unknown'}}
    inputs={'main':{'providers':[{'name':{'value':'openai'},'fields':fields}]}}
    sources=host.Sources(tmp_path)
    try:
        required=[{'provider':'openai','field':'api_key_file'}]
        host.credential_files(sources,inputs,{('openai','api_key_file'):('main','/app/project/secrets/key.txt')},required)
        assert fields['api_key_file']=={'file_state':'present'}
        with pytest.raises(host.Refused):
            host.credential_files(sources,inputs,{('openai','api_key_file'):('main','/etc/passwd')},required)
        assert 'fixture-key' not in json.dumps(inputs)
        sources.check()
    finally:sources.close()


def test_known_lease_denial_retains_failed_evidence_and_allows_fresh_admission(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'adapter',lambda *a,**k:dict(ok=False))
    with pytest.raises(host.Refused,match='Another update is running'):
        call_admit(tmp_path)
    jobs=list((tmp_path/'.agent/updates/jobs').glob('*.json'))
    assert len(jobs)==1
    failed=json.loads(jobs[0].read_text())
    assert failed['status']=='failed' and failed['finished_at']==NOW and failed['exit_code']==2
    assert failed['failed_stage']=='preparation_admission'
    assert failed['prep_record_id'] and failed['prep_request_id']
    assert failed['source_commit']==SOURCE and failed['target_commit']==TARGET
    monkeypatch.setattr(host,'adapter',lambda *a,**k:dict(ok=True))
    assert call_admit(tmp_path)['record_id']!=failed['prep_record_id']


@pytest.mark.parametrize('failure',[KeyboardInterrupt,EOFError])
def test_interrupted_or_lost_handoff_keeps_fail_closed_reservation(monkeypatch,tmp_path,failure):
    setup_admission(monkeypatch,tmp_path)
    def lost(*a,**k):raise failure()
    monkeypatch.setattr(host,'adapter',lost)
    with pytest.raises((KeyboardInterrupt,ValueError,EOFError)):
        call_admit(tmp_path)
    jobs=list((tmp_path/'.agent/updates/jobs').glob('*.json'))
    assert len(jobs)==1 and json.loads(jobs[0].read_text())['status']=='starting'
    monkeypatch.setattr(host,'adapter',lambda *a,**k:dict(ok=True))
    with pytest.raises(host.Refused,match='pending'):call_admit(tmp_path)


def real_collect_project(monkeypatch,tmp_path,relative='operator/agents.db',configured=None):
    import ast
    import base64
    import sqlite3
    root=Path(__file__).parents[2]
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir(mode=0o755)
    (tmp_path/'config/ai-agent.yaml').write_text('providers: {fixture: {type: local}}\n')
    account=dict(username='fixture',hashed_password='$pbkdf2-sha256$29000$c2FsdA$'+base64.b64encode(bytes(32)).decode().rstrip('='),disabled=False,must_change_password=False)
    (tmp_path/'config/users.json').write_text(json.dumps({'fixture':account}))
    (tmp_path/'.env').write_text('')
    (tmp_path/'docker-compose.yml').write_text('services: {}\n')
    database=tmp_path/'data'/relative;database.parent.mkdir(parents=True,exist_ok=True)
    schema=next(ast.literal_eval(node.value) for node in ast.parse((root/'admin_ui/backend/agents_store.py').read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    connection=sqlite3.connect(database);connection.executescript(schema)
    connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        ('fixture','fixture','private-name','fixture','private-prompt',1,1,'fixture','fixture'))
    connection.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'fixture')")
    connection.commit();connection.close()
    selected=dict(daemon_id='daemon',project='ava',ordered_compose_files=['docker-compose.yml'],ordered_environment_files=['.env'])
    selected['selection_sha256']=host.receipt.binding.digest_json(dict(selected,compose_environment={}))
    selected['prior_runtime_sha256']='d'*64
    env=[] if configured is None else ['AGENTS_DB_PATH='+configured]
    services={name:dict(Config={'Env':list(env)},Mounts=[dict(Type='bind',Source=str(tmp_path/'data'),Destination='/app/data',RW=True)]) for name in ('admin_ui','ai_engine')}
    runtime=dict(selection=selected,services=services,maps={},admin_host_ids=[(tmp_path/'data').stat().st_uid,(tmp_path/'data').stat().st_gid],docker_version='24.0.0')
    monkeypatch.setattr(host,'snapshot',lambda *a,**k:copy.deepcopy(runtime))
    monkeypatch.setattr(host,'stamp',lambda:NOW)
    monkeypatch.setattr(host,'git',lambda root,*args,**kw:b'v8.0.0\n' if args[0]=='tag' else SOURCE.encode())
    monkeypatch.setattr(host,'tree_version',lambda root,commit:'7.7.7' if commit==SOURCE else '8.0.0')
    evidence=json.loads((root/'cli/internal/prepare8/testdata/readiness_v1.json').read_text())['example']
    monkeypatch.setattr(host,'read_tree',lambda *a,**k:json.dumps(evidence).encode())
    monkeypatch.setattr(host,'command',lambda *a,**k:b'2.20.0')
    def native_facts(kind,**kw):
        if kind=='yaml_metadata':return dict(schema_version=1,source_state='observed',providers=[dict(name={'value':'fixture'},fields={'type':{'value':'local'}})])
        if kind in ('credential_paths','process_presence'):return {}
        if kind=='env_metadata':return dict(schema_version=1,source_state='observed',parser_profile='go_cli_first_binding',values={})
        if kind=='health_listener':return dict(port=15000)
        if kind=='acquire_update_lock':return dict(ok=True)
        raise AssertionError(kind)
    monkeypatch.setattr(host,'adapter',native_facts)
    class Stats:
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def read(self,limit):return b'{"active_calls":0,"active_playbacks":0,"provider_sessions":0,"sessions":[]}'
    class Opener:
        def open(self,*a,**k):return Stats()
    monkeypatch.setattr(host.urllib.request,'build_opener',lambda *a:Opener())
    tool=dict(release='v7.7.7',commit=SOURCE,modules_sha256={name:'f'*64 for name in host.receipt.binding.TOOL_FILES})
    return database,runtime,tool


@pytest.mark.parametrize('relative,configured',[
    ('operator/agents.db',None),('custom/relocated.sqlite','/app/data/custom/relocated.sqlite')])
def test_normal_collect_and_admit_use_real_runtime_agents_database(monkeypatch,tmp_path,relative,configured):
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path,relative,configured)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert value['observations']['config_agents']['reason']=='config_agents_compatible'
    assert value['observations']['config_agents']['counts']['agents']==1
    assert value['report']['can_record'] is True
    assert value['binding'] is not None and not (tmp_path/'data/agents.db').exists()
    assert 'private-prompt' not in json.dumps(value['report'])
    admission=host.admit(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert admission['source_commit']==SOURCE
    assert database.is_file()


@pytest.mark.parametrize('problem',['relative','traversal','disagreement','shadow_mount','duplicate_mount','symlink_file','symlink_parent'])
def test_runtime_database_translation_refuses_unsafe_or_ambiguous_sources(monkeypatch,tmp_path,problem):
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    if problem=='relative':
        for row in runtime['services'].values():row['Config']['Env']=['AGENTS_DB_PATH=relative.db']
    elif problem=='traversal':
        for row in runtime['services'].values():row['Config']['Env']=['AGENTS_DB_PATH=/app/data/../outside.db']
    elif problem=='disagreement':runtime['services']['ai_engine']['Config']['Env']=['AGENTS_DB_PATH=/app/data/other.db']
    elif problem=='shadow_mount':runtime['services']['ai_engine']['Mounts'].append(dict(Type='volume',Source='unqualified',Destination='/app/data/operator',RW=True))
    elif problem=='duplicate_mount':runtime['services']['ai_engine']['Mounts']*=2
    elif problem=='symlink_file':
        saved=database.with_name('saved.db');database.rename(saved);database.symlink_to(saved)
    elif problem=='symlink_parent':
        saved=database.parent.with_name('saved');database.parent.rename(saved);database.parent.symlink_to(saved,target_is_directory=True)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert value['binding'] is None and value['report']['can_record'] is False
    assert not (tmp_path/'data/agents.db').exists()


def test_normal_database_collection_keeps_canonical_wal_housekeeping_profile(monkeypatch,tmp_path):
    import sqlite3
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    connection=sqlite3.connect(database);connection.execute('PRAGMA journal_mode=WAL');connection.close()
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert value['observations']['config_agents']['reason']=='config_agents_compatible'
    assert value['report']['can_record'] is True


def test_normal_host_main_report_and_admit_observe_production_database(monkeypatch,tmp_path):
    import io
    from types import SimpleNamespace
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    bundle=tmp_path.parent/(tmp_path.name+'-immutable-bundle');bundle.mkdir()
    (bundle/'tool-identity.json').write_text(json.dumps(dict(schema_version=1,**tool)))
    monkeypatch.setattr(host,'__file__',str(bundle/'host.py'))
    for operation in ('report','admit'):
        output=io.BytesIO()
        with monkeypatch.context() as scoped:
            scoped.setattr(host.sys,'argv',['host.py','--project',str(tmp_path),'--operation',operation,
                '--target-ref','main','--target-sha',TARGET,'--cli-version','7.7.7','--mode','main'])
            scoped.setattr(host.sys,'stdout',SimpleNamespace(buffer=output))
            assert host.main()==0
        response=json.loads(output.getvalue())
        assert response['kind']=='result' and response['ok'] is True
        assert 'private-prompt' not in output.getvalue().decode()
        if operation=='report':
            assert response['value']['can_record'] is True and response['value']['schema_version']==2
            assert (tmp_path/'data/upgrade-prep').is_dir()
        else:
            ident=response['value']['job_id']
            assert json.loads((tmp_path/'.agent/updates/jobs'/(ident+'.json')).read_text())['status']=='starting'
    assert database.is_file()


@pytest.mark.parametrize('reply',[{}, {'ok':'false'}, {'ok':False,'extra':True}])
def test_invalid_handoff_keeps_uncertain_reservation(monkeypatch,tmp_path,reply):
    setup_admission(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'adapter',lambda *a,**k:reply)
    with pytest.raises(host.AdmissionUncertain):call_admit(tmp_path)
    job=json.loads(next((tmp_path/'.agent/updates/jobs').glob('*.json')).read_text())
    assert job['status']=='starting'


def test_refusal_cleanup_durability_failure_stays_unconfirmed(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'adapter',lambda *a,**k:dict(ok=False))
    original=host.write_job
    def writer(directory,value,owner_uid):
        if value['status']=='failed':raise OSError('synthetic fsync failure')
        return original(directory,value,owner_uid)
    monkeypatch.setattr(host,'write_job',writer)
    with pytest.raises(host.AdmissionUncertain):call_admit(tmp_path)
    job=json.loads(next((tmp_path/'.agent/updates/jobs').glob('*.json')).read_text())
    assert job['status']=='starting'


def test_actual_wal_change_during_observation_cannot_authorize_preparation(monkeypatch,tmp_path):
    import sqlite3
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    connection=sqlite3.connect(database);connection.execute('PRAGMA journal_mode=WAL');connection.close()
    original=host.adapter
    def changing(kind,**kwargs):
        if kind=='process_presence':
            writer=sqlite3.connect(database)
            writer.execute("UPDATE agents SET prompt='changed-private-prompt'")
            writer.commit();writer.close()
        return original(kind,**kwargs)
    monkeypatch.setattr(host,'adapter',changing)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert value['binding'] is None and value['report']['can_record'] is False
    assert 'changed-private-prompt' not in json.dumps(value['report'])


def test_source_floor_blocks_admission_before_reservation_even_with_skip(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'tree_version',lambda root,commit:'7.7.6' if commit==SOURCE else '8.0.0')
    monkeypatch.setattr(host,'control',lambda *a:pytest.fail('source floor must precede reservation'))
    with pytest.raises(host.Refused,match='agent update --ref v7.7.7'):
        call_admit(tmp_path,skip_prepare=True)


def test_source_floor_blocks_consumed_runner_before_update_lease(monkeypatch,tmp_path):
    tool,selection,value,job,modes=runner_fixture(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'tree_version',lambda root,commit:'7.7.6' if commit==SOURCE else '8.0.0')
    monkeypatch.setattr(host,'adapter',lambda *a,**kw:pytest.fail('source floor must precede update lease'))
    with pytest.raises(host.Refused,match='Update to 7.7.7 first'):
        host.runner(tmp_path,target_ref='v8.0.0',target_commit=TARGET,cli_version='7.7.7',
            selection=selection,tool_identity=tool,job_id=job['job_id'],record_id=value['record_id'])
    assert modes==[]


def test_future_major_cannot_use_skip_prepare_before_reservation(monkeypatch,tmp_path):
    setup_admission(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'tree_version',lambda root,commit:'7.7.7' if commit==SOURCE else '9.0.0')
    monkeypatch.setattr(host,'control',lambda *a:pytest.fail('future major must not reserve a job'))
    with pytest.raises(host.Refused,match='future major'):
        call_admit(tmp_path,skip_prepare=True)


@pytest.mark.parametrize('actual,expected',[('8.0.0-rc1',True),('8.0.0-beta1',True),('8.0.0-alpha1',True),('7.7.6-rc1',False),('7.7.5',False),('8.0.0-dev',False),('8.0.0-rc01',False),('8.0.0-rc1+build',False)])
def test_observed_cli_prerelease_floor(actual,expected):
    assert host.cli_meets_floor(actual,'7.7.6') is expected
    assert not host.cli_meets_floor(actual,'7.7.6-rc1')


@pytest.mark.parametrize('state', ['not_observed', 'attention', 'fail'])
def test_configuration_is_observed_but_advisory_for_admission(state):
    observations = {name: {'state': 'pass'} for name in host.SAFE_ITEMS}
    observations['config_agents']['state'] = state
    assert host.can_admit(observations, 'pass')
    assert not host.can_admit(observations, 'unknown')
    assert host.can_admit(observations, 'unknown', skip_prepare=True)
    for name in ('server', 'ownership', 'accounts', 'active_calls'):
        blocked = dict(observations, **{name: {'state': state}})
        assert not host.can_admit(blocked, 'pass')
        assert not host.can_admit(blocked, 'unknown', skip_prepare=True)


def report_command(monkeypatch, root):
    import io
    from types import SimpleNamespace
    output = io.BytesIO()
    monkeypatch.setattr(host.sys, 'argv', ['host.py', '--project', str(root), '--operation', 'report', '--cli-version', '8.0.0'])
    monkeypatch.setattr(host.sys, 'stdout', SimpleNamespace(buffer=output))
    return output


def test_report_initializes_receipt_directory_before_collection_once(monkeypatch, tmp_path):
    (tmp_path/'data').mkdir()
    calls = []
    def collect(root, **kwargs):
        directory = root/'data/upgrade-prep'
        assert directory.is_dir()
        assert directory.stat().st_mode & 0o777 == 0o700
        data = (root/'data').stat()
        assert (directory.stat().st_uid, directory.stat().st_gid) == (data.st_uid, data.st_gid)
        calls.append(directory.stat().st_ino)
        return {'report': {'synthetic': True}}
    monkeypatch.setattr(host, 'collect', collect)
    for _ in range(2):
        output = report_command(monkeypatch, tmp_path)
        assert host.main() == 0
        assert json.loads(output.getvalue())['ok']
    assert len(calls) == 2 and calls[0] == calls[1]


@pytest.mark.parametrize('unsafe', ['symlink', 'foreign_owner', 'foreign_group', 'world_writable'])
def test_report_refuses_unsafe_receipt_directory_before_collection(monkeypatch, tmp_path, unsafe):
    import stat
    from types import SimpleNamespace
    (tmp_path/'data').mkdir()
    directory = tmp_path/'data/upgrade-prep'
    outside = tmp_path/'outside'; outside.mkdir()
    if unsafe == 'symlink':
        directory.symlink_to(outside, target_is_directory=True)
    else:
        directory.mkdir()
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path == directory:
                return SimpleNamespace(st_mode=stat.S_IFDIR|(0o777 if unsafe=='world_writable' else 0o755),
                    st_uid=os.geteuid()+10001 if unsafe=='foreign_owner' else info.st_uid,
                    st_gid=info.st_gid+10001 if unsafe=='foreign_group' else info.st_gid)
            return info
        monkeypatch.setattr(Path, 'lstat', lstat)
    monkeypatch.setattr(host, 'collect', lambda *a, **k: pytest.fail('unsafe path reached collection'))
    output = report_command(monkeypatch, tmp_path)
    assert host.main() == 1
    assert not json.loads(output.getvalue())['ok']
    assert list(outside.iterdir()) == []


def test_report_preserves_existing_receipt_directory_mode(monkeypatch, tmp_path):
    (tmp_path/'data').mkdir()
    directory = tmp_path/'data/upgrade-prep'; directory.mkdir(mode=0o755)
    before = directory.stat()
    monkeypatch.setattr(host.os, 'chown', lambda *a, **k: pytest.fail('existing directory chown'))
    monkeypatch.setattr(host.os, 'chmod', lambda *a, **k: pytest.fail('existing directory chmod'))
    monkeypatch.setattr(host, 'collect', lambda *a, **k: {'report': {}})
    report_command(monkeypatch, tmp_path)
    assert host.main() == 0
    after = directory.stat()
    assert (after.st_ino, after.st_uid, after.st_mode) == (before.st_ino, before.st_uid, before.st_mode)


def test_root_report_chowns_only_new_prep_leaf_to_data_uid_and_gid(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import stat
    (tmp_path/'data').mkdir()
    data = tmp_path/'data'
    directory = data/'upgrade-prep'
    original = Path.lstat
    changed = []
    def lstat(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == data:
            return SimpleNamespace(st_mode=info.st_mode, st_uid=1000, st_gid=2000)
        if path == directory:
            uid, gid = (1000,2000) if changed else (0,0)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=uid, st_gid=gid)
        return info
    def chown(path, uid, gid, **kwargs):
        changed.append((path, uid, gid, kwargs))
    monkeypatch.setattr(Path, 'lstat', lstat)
    monkeypatch.setattr(host.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(host.os, 'chown', chown)
    monkeypatch.setattr(host.os, 'chmod', lambda *a, **k: pytest.fail('no chmod'))
    def collect(root, **kwargs):
        info = directory.lstat()
        assert stat.S_IMODE(info.st_mode) == 0o700
        assert (info.st_uid, info.st_gid) == (1000,2000)
        return {'report': {}}
    monkeypatch.setattr(host, 'collect', collect)
    output = report_command(monkeypatch, tmp_path)
    assert host.main() == 0
    assert json.loads(output.getvalue())['ok']
    assert changed == [(directory,1000,2000,{'follow_symlinks':False})]


@pytest.mark.parametrize('engine_env,shell_value,file_value',[
    (['PRIVATE_TEST_KEY=engine-only-secret'],None,''),
    ([], 'caller-only-secret',''),
    ([], None,'PRIVATE_TEST_KEY=file-only-secret\n'),
])
def test_collect_credential_presence_uses_engine_environment(monkeypatch,tmp_path,engine_env,shell_value,file_value):
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    runtime['services']['ai_engine']['Config']['Env']=engine_env
    (tmp_path/'.env').write_text(file_value)
    if shell_value is None:monkeypatch.delenv('PRIVATE_TEST_KEY',raising=False)
    else:monkeypatch.setenv('PRIVATE_TEST_KEY',shell_value)
    original=host.adapter
    captured={}
    def adapter(kind,**kwargs):
        if kind=='process_presence':
            assert kwargs['environment']=={'PRIVATE_TEST_KEY': 'engine-only-secret' if engine_env else None}
            return {'PRIVATE_TEST_KEY':dict(state='nonempty',nonblank=True) if engine_env else dict(state='unset')}
        if kind=='env_metadata':
            import base64
            assert base64.b64decode(kwargs['source']).decode()==file_value
        return original(kind,**kwargs)
    monkeypatch.setattr(host,'adapter',adapter)
    monkeypatch.setattr(host.report,'configuration_requirements',lambda *a:dict(source_state='observed',environment_names=['PRIVATE_TEST_KEY'],file_fields=[]))
    def assess(inputs,*args,**kwargs):
        captured.update(inputs['environment'])
        return dict(state='pass',reason='config_agents_compatible',checked_at=NOW)
    monkeypatch.setattr(host.report,'assess_configuration',assess)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert captured['process_profile']=='engine_container'
    assert value['observations']['config_agents']['reason']=='config_agents_compatible'
    assert 'secret' not in json.dumps(value['report'])


@pytest.mark.parametrize('independent',['config_agents_compatible','agents_missing','legacy_import_pending','config_invalid','config_route_unresolved',None])
@pytest.mark.parametrize('fault',['restart','environment','unavailable'])
def test_configuration_engine_lifetime_matches_admin_policy(monkeypatch,tmp_path,independent,fault):
    import base64
    import sqlite3
    from services.upgrade_prep_inputs import parse_metadata
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    text='providers: {fixture: {type: local}}\n'
    connection=sqlite3.connect(database)
    if independent in ('agents_missing','legacy_import_pending'):connection.execute('DELETE FROM agents')
    if independent=='legacy_import_pending':
        connection.execute('DELETE FROM schema_migrations')
        text+='contexts: {legacy: {provider: fixture}}\n'
    elif independent=='config_invalid':connection.execute('UPDATE agents SET is_default=0')
    elif independent=='config_route_unresolved':connection.execute("UPDATE agents SET provider='missing'")
    elif independent is None:text='providers: {fixture: {type: openai_realtime, api_key_env: PRIVATE_TEST_KEY}}\n'
    connection.commit();connection.close()
    (tmp_path/'config/ai-agent.yaml').write_text(text)
    runtime['services']['ai_engine']['Config']['Env']=['PRIVATE_TEST_KEY=synthetic-key']
    original_adapter=host.adapter
    def metadata(kind,**values):
        if kind=='yaml_metadata':return parse_metadata(base64.b64decode(values['source']).decode())
        if kind=='process_presence':return {name:({'state':'nonempty','nonblank':True} if values['environment'].get(name) else {'state':'unset'}) for name in values['names']}
        if kind=='env_metadata':return dict(schema_version=1,source_state='observed',parser_profile='go_cli_first_binding',values={name:{'state':'unset'} for name in values['names']})
        return original_adapter(kind,**values)
    monkeypatch.setattr(host,'adapter',metadata)
    inspections=[]
    def inspect(*args,**kwargs):
        inspections.append(True)
        if len(inspections)>1:
            if fault=='unavailable':raise OSError('synthetic unavailable engine')
            changed=copy.deepcopy(runtime)
            if fault=='restart':changed['services']['ai_engine']['RestartCount']=1
            else:changed['services']['ai_engine']['Config']['Env'].append('UNRELATED=changed')
            return changed
        return copy.deepcopy(runtime)
    monkeypatch.setattr(host,'snapshot',inspect)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    expected=independent or ('config_inputs_unavailable' if fault=='unavailable' else 'input_changed')
    assert value['observations']['config_agents']['reason']==expected
    assert value['observations']['active_calls']['reason']=='calls_unavailable'
    assert value['binding'] is None
    assert 'synthetic-key' not in json.dumps(value['report'])


@pytest.mark.parametrize('changed',['source','database'])
def test_early_static_configuration_requires_source_and_database_bracket(monkeypatch,tmp_path,changed):
    import base64
    import sqlite3
    from services.upgrade_prep_inputs import parse_metadata
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    connection=sqlite3.connect(database);connection.execute("UPDATE agents SET provider='missing'");connection.commit();connection.close()
    adapter=host.adapter
    monkeypatch.setattr(host,'adapter',lambda kind,**values:parse_metadata(base64.b64decode(values['source']).decode()) if kind=='yaml_metadata' else adapter(kind,**values))
    requirements=host.report.configuration_requirements
    def discover(*args,**kwargs):
        result=requirements(*args,**kwargs)
        assert result['source_state']=='unavailable'
        path=tmp_path/'config/ai-agent.yaml' if changed=='source' else database
        path.write_bytes(path.read_bytes()+ (b'\n' if changed=='source' else b''))
        return result
    monkeypatch.setattr(host.report,'configuration_requirements',discover)
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    assert value['observations']['config_agents']['reason']=='input_changed'
    assert value['binding'] is None


@pytest.mark.parametrize('empty',[False,True])
@pytest.mark.parametrize('changed',['source','database'])
def test_static_configuration_rejects_final_source_or_database_change(monkeypatch,tmp_path,empty,changed):
    import sqlite3
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    if empty:
        connection=sqlite3.connect(database);connection.execute('DELETE FROM agents');connection.commit();connection.close()
    class Stats:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self,limit):
            path=tmp_path/'config/ai-agent.yaml' if changed=='source' else database
            path.write_bytes(path.read_bytes()+ (b'\n' if changed=='source' else b''))
            return b'{"active_calls":0,"active_playbacks":0,"provider_sessions":0,"sessions":[]}'
    class Opener:
        def open(self,*args,**kwargs):return Stats()
    monkeypatch.setattr(host.urllib.request,'build_opener',lambda *args:Opener())
    value=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    assert value['observations']['config_agents']['reason']=='input_changed'
    assert value['binding'] is None


from tests.test_upgrade_prep_engine import installed, installed_read


def _configuration_adapter(monkeypatch):
    import base64
    import yaml
    from services.upgrade_prep_inputs import parse_metadata
    from services.upgrade_prep_presence import binding_fact, parse_env_presence_metadata
    original=host.adapter
    def project(kind,**values):
        if kind=='yaml_metadata':return parse_metadata(base64.b64decode(values['source']).decode())
        if kind=='credential_paths':
            document=yaml.safe_load(base64.b64decode(values['source'])) or {}
            return {name:{field:value for field,value in fields.items() if field in ('api_key_file','agent_id_file','credentials_path')} for name,fields in document.get('providers',{}).items() if isinstance(fields,dict)}
        if kind=='process_presence':return {name:binding_fact(values['environment'].get(name),defined=values['environment'].get(name) is not None) for name in values['names']}
        if kind=='env_metadata':return parse_env_presence_metadata(base64.b64decode(values['source']).decode(),values['names'])
        return original(kind,**values)
    monkeypatch.setattr(host,'adapter',project)


@pytest.mark.asyncio
@pytest.mark.parametrize('dependent',[False,True])
@pytest.mark.parametrize('failure',['health','receipt'])
@pytest.mark.parametrize('drift',[None,'source','database','engine'])
async def test_calls_and_receipt_failures_preserve_only_bracketed_configuration(monkeypatch,installed,dependent,failure,drift):
    cli_root=installed['root']/'cli';cli_root.mkdir()
    database,runtime,tool=real_collect_project(monkeypatch,cli_root)
    _configuration_adapter(monkeypatch)
    text='providers: {fixture: {type: openai_realtime, api_key_env: PRIVATE_TEST_KEY}}\n' if dependent else 'providers: {fixture: {type: local}}\n'
    for root in (cli_root,installed['root']):(root/'config/ai-agent.yaml').write_text(text)
    runtime['services']['ai_engine']['Config']['Env']=['PRIVATE_TEST_KEY=synthetic-key']
    installed['engine']['Config']['Env'].append('PRIVATE_TEST_KEY=synthetic-key')
    def change(root,db,engine):
        if drift=='source':
            path=root/'config/ai-agent.yaml';path.write_bytes(path.read_bytes()+b'\n')
        elif drift=='database':db.write_bytes(db.read_bytes())
        elif drift=='engine':engine['RestartCount']=1
    installed['mutate']=lambda:change(installed['root'],installed['database'],installed['engine'])
    if failure=='health':installed['status']=503
    from services import upgrade_prep
    admin=await upgrade_prep.read_installed_preparation_observations(installed['root'],installed['database'],installed['source'],engine_profile=installed['profile'],checked_at=NOW,source_commit=SOURCE,tool_identity={})
    def fail(*args,**kwargs):
        change(cli_root,database,runtime['services']['ai_engine'])
        raise OSError('synthetic observation unavailable')
    if failure=='health':
        class Opener:
            open=staticmethod(fail)
        monkeypatch.setattr(host.urllib.request,'build_opener',lambda *args:Opener())
    else:
        runtime['maps']={'uid_map':'0 0 1\n','gid_map':'0 0 1\n'}
        monkeypatch.setattr(host.receipt,'read_receipts',fail)
    cli=host.collect(cli_root,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    expected='input_changed' if drift in ('source','database') or drift=='engine' and dependent else 'config_agents_compatible'
    assert admin['observations']['config_agents']['reason']==expected
    assert cli['observations']['config_agents']['reason']==expected
    assert cli['binding'] is None and cli['backup']['state']!='verified'
    assert not cli['report']['can_record']
    assert 'synthetic-key' not in json.dumps(cli['report'])


@pytest.mark.asyncio
async def test_unused_candidate_file_failure_preserves_independent_baseline(monkeypatch,installed):
    cli_root=installed['root']/'cli';cli_root.mkdir()
    database,runtime,tool=real_collect_project(monkeypatch,cli_root)
    _configuration_adapter(monkeypatch)
    text='active_pipeline: null\nproviders: {local: {type: local}, cloud_llm: {type: openai, chat_base_url: http://127.0.0.1:8080/v1, api_key_file: relative-synthetic-key}}\npipelines: {first: {stt: local_stt, llm: local_llm, tts: local_tts}, unused: {stt: local_stt, llm: cloud_llm, tts: local_tts}}\n'
    for root in (cli_root,installed['root']):(root/'config/ai-agent.yaml').write_text(text)
    admin=await installed_read(installed)
    cli=host.collect(cli_root,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    assert admin['observations']['config_agents']['reason']=='config_agents_compatible'
    assert cli['observations']['config_agents']['reason']=='config_agents_compatible'


@pytest.mark.parametrize('state,expected',[('too_large','input_too_large'),('changed','input_changed')])
def test_requirement_source_failure_matches_admin_unchecked_result(monkeypatch,tmp_path,state,expected):
    from services import upgrade_prep_collection as collection
    database,runtime,tool=real_collect_project(monkeypatch,tmp_path)
    _configuration_adapter(monkeypatch)
    monkeypatch.setattr(host.report,'configuration_requirements',lambda *args:dict(schema_version=1,source_state=state))
    monkeypatch.setattr(collection,'_canonical',lambda:host.report)
    admin=collection._collect_observations(tmp_path,database,lambda names:{},checked_at=NOW,configured_source=tmp_path/'config/users.json',engine_profile={})
    cli=host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version='7.7.7',selection={},tool_identity=tool)
    assert admin['observations']['config_agents']['reason']==expected
    assert cli['observations']['config_agents']['reason']==expected


@pytest.mark.parametrize('patch', ['8.0.2', '8.0.3', '8.0.4', '8.0.5'])
@pytest.mark.parametrize('state', ['pass', 'unknown'])
def test_cli_checks_manifest_against_patch_tree(monkeypatch,tmp_path,patch,state):
    manifest = patch if state == 'pass' else '8.0.0'
    _,_,tool = real_collect_project(monkeypatch,tmp_path)
    monkeypatch.setattr(host,'tree_version',lambda root,sha:'7.7.7' if sha==SOURCE else patch)
    evidence = json.loads(host.read_tree())
    evidence['target_version'] = manifest
    monkeypatch.setattr(host,'read_tree',lambda *a,**kw:json.dumps(evidence).encode())
    result = host.collect(tmp_path,target_ref='main',target_commit=TARGET,cli_version=patch,
        selection=dict(schema_version=1,mode='main',ref='main'),tool_identity=tool)
    assert result['readiness']['state'] == state


def test_snapshot_compares_mount_contents_not_inspect_order(monkeypatch, tmp_path):
    import copy
    from types import SimpleNamespace

    # Exercise the shared snapshot used by both prepare-8 and updater admission.
    monkeypatch.setenv("DOCKER_HOST", "unix:///fixture/docker.sock")
    monkeypatch.setattr(host, "os", SimpleNamespace(
        environ=os.environ, path=os.path,
        stat=lambda _: SimpleNamespace(st_mode=host.stat.S_IFSOCK),
    ))
    monkeypatch.setattr(host, "command", lambda *a, **kw: b"aaaaaaaaaaaa\nbbbbbbbbbbbb\n")

    def service(name, digit, source, destination):
        labels = {
            host.PREFIX + "project": "fixture",
            host.PREFIX + "project.working_dir": str(tmp_path),
            host.PREFIX + "project.config_files": f"{tmp_path}/compose.yml,{tmp_path}/override.yml",
            host.PREFIX + "service": name,
        }
        return dict(Name="/" + name, Id=digit * 64, Image="sha256:" + digit * 64,
                    State=dict(Status="running", Running=True, Pid=12),
                    Config=dict(Labels=labels), HostConfig=dict(NetworkMode="host"),
                    Mounts=[dict(Type="bind", Source=str(source), Destination=destination, RW=True),
                            dict(Type="bind", Source=str(tmp_path / "data"), Destination="/app/data", RW=True)])

    rows = [service("admin_ui", "a", tmp_path, "/app/project"),
            service("ai_engine", "b", tmp_path / "config", "/app/config")]

    def docker(command, *args):
        if command == "info":
            return dict(ID="fixture", OSType="linux", ServerVersion="29.5.2")
        assert command == "inspect"
        return copy.deepcopy(rows)

    monkeypatch.setattr(host, "docker", docker)

    def inspect():
        return host.snapshot(tmp_path, host_processes=False)

    before = inspect()
    for row in rows:
        row["Mounts"].reverse()
        assert inspect() == before

    mounts = rows[1]["Mounts"]
    for field, value in (("Source", "/other"), ("RW", False), ("Propagation", "shared")):
        original = mounts[0]
        mounts[0] = {**original, field: value}
        assert inspect() != before
        mounts[0] = original
    mounts.append(copy.deepcopy(mounts[0]))
    assert inspect() != before
    mounts.pop()
    saved = mounts.pop(0)
    assert inspect() != before
    mounts.insert(0, saved)
    rows[1]["State"]["Pid"] += 1
    assert inspect() != before
    rows[1]["State"]["Pid"] -= 1
    for row in rows:
        row["Config"]["Labels"][host.PREFIX + "project.config_files"] = f"{tmp_path}/override.yml,{tmp_path}/compose.yml"
    assert inspect() != before
