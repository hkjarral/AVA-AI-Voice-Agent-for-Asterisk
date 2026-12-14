"""Recovery qualification must start with one coherent released source/image pair."""
import importlib.util
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('recovery_rig', ROOT/'tests/rigs/update_recover_identity.py')
rig = importlib.util.module_from_spec(spec); spec.loader.exec_module(rig)


def test_baseline_is_pinned_released_777_below_incoming_main(tmp_path):
    calls=[]
    def git(root,*args):
        calls.append(args)
        return rig.BASELINE_COMMIT if args[0]=='rev-parse' else ''
    assert rig.select_baseline(git,tmp_path)==rig.BASELINE_COMMIT
    assert rig.BASELINE_REF=='v7.7.7'
    assert rig.BASELINE_COMMIT=='f9fe1ff72e965af9d472dc8c9d1091a41bbb599a'
    assert ('merge-base','--is-ancestor',rig.BASELINE_COMMIT,rig.INCOMING_MAIN_COMMIT) in calls


def test_wrong_released_tag_cannot_select_a_different_baseline(tmp_path):
    calls=[]
    def git(root,*args):calls.append(args);return 'a'*40
    with pytest.raises(RuntimeError,match='pinned'):
        rig.select_baseline(git,tmp_path)
    assert not any(args[0]=='fetch' for args in calls)


def test_baseline_admin_build_uses_the_selected_checkout_and_dockerfile(tmp_path):
    calls=[]
    rig.build_baseline_admin(lambda *a,**kw:calls.append((a,kw)),tmp_path,'synthetic-admin')
    command,options=calls[0]
    assert command[-1]==str(tmp_path)
    assert command[command.index('-f')+1]==str(tmp_path/'admin_ui/Dockerfile')
    assert 'AAVA_BUILD_COMMIT=' in command and 'AAVA_BUILD_VERSION=' in command
    assert options['timeout']==1800


def test_startup_diagnostic_capture_is_bounded_and_captures_stderr(monkeypatch):
    import subprocess
    import sys
    real = subprocess.Popen
    def process(*args,**kwargs):
        return real([sys.executable,'-c','import sys,time;sys.stderr.write("X"*100000);sys.stderr.flush();time.sleep(10)'],**kwargs)
    monkeypatch.setattr(rig.subprocess,'Popen',process)
    assert rig.bounded_docker_evidence('logs','synthetic-container',limit=128,seconds=1)=='X'*128



def test_startup_diagnostics_never_read_foreign_admin_logs():
    calls=[]
    def read(*args,**kwargs):calls.append(args);return 'a'*64+' unrelated-project'
    result=rig.admin_failure_diagnostics('synthetic-fixture',True,read)
    assert result=={'ownership':'unconfirmed; startup diagnostics not collected'}
    assert len(calls)==1 and calls[0][0]=='inspect' and '.Config.Labels' in calls[0][2]


def test_preexisting_admin_guard_collects_no_diagnostics():
    def read(*args,**kwargs):pytest.fail('Pre-existing Admin must not be inspected for failure diagnostics')
    assert rig.admin_failure_diagnostics('synthetic-fixture',False,read)['ownership'].startswith('unconfirmed')


def test_startup_diagnostics_read_only_owned_container_id_state_and_logs():
    calls=[];container_id='a'*64
    def read(*args,**kwargs):calls.append((args,kwargs));return container_id+' synthetic-fixture' if '.Config.Labels' in args[2] else 'bounded fixture output'
    result=rig.admin_failure_diagnostics('synthetic-fixture',True,read)
    assert result['ownership']=='fixture_project' and result['container_id']==container_id
    assert result['state']==result['logs']=='bounded fixture output'
    assert len(calls)==3 and calls[1][0][2]=='{{json .State}}' and calls[1][1]['limit']==4096
    assert all(call[0][-1]==container_id for call in calls[1:])


def test_diagnostic_proof_failure_does_not_replace_original_failure():
    def read(*args,**kwargs):raise RuntimeError('Synthetic diagnostic refusal')
    assert rig.admin_failure_diagnostics('synthetic-fixture',True,read)['ownership'].startswith('unconfirmed')


def test_identical_baseline_helper_is_allowed_with_exact_external_target_bytes(tmp_path):
    import hashlib
    import subprocess
    install=tmp_path/'installation';(install/'scripts').mkdir(parents=True)
    expected=b'#!/bin/sh\nprintf fixture\n\n'
    (install/'scripts/update-recover.sh').write_bytes(expected)
    subprocess.run(['git','init','-q',str(install)],check=True)
    subprocess.run(['git','-C',str(install),'add','.'],check=True)
    subprocess.run(['git','-C',str(install),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Fixture'],check=True)
    commit=subprocess.check_output(['git','-C',str(install),'rev-parse','HEAD'],text=True).strip()
    actual=rig.target_recovery_script_bytes(install,commit)
    assert actual==expected
    external=tmp_path/'target-recovery.sh';external.write_bytes(actual)
    facts=rig.verify_external_target_script(external,install,actual)
    assert facts['baseline_content_identical'] is True and facts['target_script_external'] is True
    assert facts['target_script_sha256']==hashlib.sha256(expected).hexdigest()


def test_stale_external_or_checkout_helper_cannot_qualify(tmp_path):
    install=tmp_path/'installation';(install/'scripts').mkdir(parents=True)
    baseline=install/'scripts/update-recover.sh';baseline.write_bytes(b'expected target bytes\n')
    external=tmp_path/'target-recovery.sh';external.write_bytes(b'stale external bytes\n')
    with pytest.raises(RuntimeError,match='target Git tree'):
        rig.verify_external_target_script(external,install,baseline.read_bytes())
    with pytest.raises(RuntimeError,match='outside'):
        rig.verify_external_target_script(baseline,install,baseline.read_bytes())


def test_positive_baseline_is_public_truthful_eight_ancestor(tmp_path):
    calls=[]
    def git(root,*args):
        calls.append(args)
        return rig.EIGHT_BASELINE_COMMIT if args[0]=='rev-parse' else ''
    assert rig.select_eight_baseline(git,tmp_path,'c'*40)==rig.EIGHT_BASELINE_COMMIT
    assert rig.EIGHT_BASELINE_COMMIT=='b08dab360510c96555860acd4ba4762e22d27817'
    assert ('merge-base','--is-ancestor',rig.EIGHT_BASELINE_COMMIT,'c'*40) in calls
    assert not any(args[0]=='fetch' for args in calls)


def test_positive_build_labels_only_actual_baseline_source(tmp_path):
    calls=[]
    rig.build_baseline_admin(lambda *a,**kw:calls.append(a),tmp_path,'synthetic-admin',rig.EIGHT_BASELINE_COMMIT,'8.0.0')
    assert 'AAVA_BUILD_COMMIT='+rig.EIGHT_BASELINE_COMMIT in calls[0]
    assert 'AAVA_BUILD_VERSION=8.0.0' in calls[0]
    assert calls[0][-1]==str(tmp_path)


@pytest.mark.parametrize('message',['Preparation needs action. Run agent prepare-8 and resolve the listed items.'])
def test_negative_requires_actual_prepare_refusal_and_identical_state(message):
    before={'head':'a'*40,'container':'synthetic-id','config':'digest'}
    assert rig.verify_major_refusal(1,message,before,dict(before))
    with pytest.raises(AssertionError,match='changed'):
        rig.verify_major_refusal(1,message,before,{**before,'head':'b'*40})
    with pytest.raises(AssertionError,match='refusal'):
        rig.verify_major_refusal(1,'unrelated Docker failure',before,before)
    with pytest.raises(AssertionError,match='succeeded'):
        rig.verify_major_refusal(0,message,before,before)


def test_full_rebuild_is_supported_cli_command_not_wrapper_flag(tmp_path):
    command=rig.full_rebuild_command(tmp_path/'agent','fixture/identity-target')
    assert command[1]=='update'
    assert '--rebuild=all' in command and '--include-ui=true' in command
    assert not any('skip-prepare' in item for item in command)


@pytest.mark.parametrize('positive_fails',[False,True])
def test_both_native_legs_are_mandatory_and_negative_evidence_survives(tmp_path,monkeypatch,positive_fails):
    import json
    from types import SimpleNamespace
    output=tmp_path/'result.json';calls=[]
    def case(args,negative=False):
        calls.append(negative)
        output.write_text(json.dumps({'passed':negative or not positive_fails,'negative':negative}))
        if not negative and positive_fails:raise RuntimeError('Synthetic positive failure')
    monkeypatch.setattr(rig,'qualify_case',case)
    if positive_fails:
        with pytest.raises(RuntimeError,match='Synthetic positive failure'):rig.qualify(SimpleNamespace(output=str(output)))
    else:rig.qualify(SimpleNamespace(output=str(output)))
    assert calls==[True,False]
    facts=json.loads(output.read_text())
    assert facts['unprepared_777_refusal']=={'passed':True,'negative':True}
    assert facts['passed'] is (not positive_fails)


def test_application_snapshot_detects_config_database_and_environment_changes(tmp_path):
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir()
    paths=[tmp_path/'config/users.json',tmp_path/'data/agents.db',tmp_path/'.env']
    for path in paths:path.write_bytes(b'synthetic original')
    before=rig.application_snapshot(tmp_path)
    for path in paths:
        path.write_bytes(b'synthetic changed')
        assert rig.application_snapshot(tmp_path)!=before
        path.write_bytes(b'synthetic original')
    assert rig.application_snapshot(tmp_path)==before


@pytest.mark.parametrize('mutation',['non_sqlite_shm','env_mode','symlink','directory_mode'])
def test_refusal_inventory_detects_non_sqlite_and_metadata_mutations(tmp_path,mutation):
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir()
    (tmp_path/'.env').write_text('synthetic fixture');(tmp_path/'.env').chmod(0o600)
    ordinary=tmp_path/'config/users-shm';ordinary.write_text('synthetic original')
    link=tmp_path/'config/link';link.symlink_to('users-shm')
    (tmp_path/'data').chmod(0o750)  # Ensure the later chmod changes mode even with umask 077.
    before=rig.application_snapshot(tmp_path)
    if mutation=='non_sqlite_shm':ordinary.write_text('synthetic changed')
    elif mutation=='env_mode':(tmp_path/'.env').chmod(0o644)
    elif mutation=='symlink':link.unlink();link.symlink_to('../data/missing')
    else:(tmp_path/'data').chmod(0o700)
    assert rig.application_snapshot(tmp_path)!=before


def test_only_verified_sqlite_shared_memory_content_is_volatile(tmp_path):
    import sqlite3
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir();(tmp_path/'.env').write_text('synthetic')
    database=tmp_path/'data/agents.db'
    with sqlite3.connect(database) as connection:connection.execute('CREATE TABLE synthetic(value TEXT)')
    sidecar=tmp_path/'data/agents.db-shm';sidecar.write_bytes(b'fixture shared-memory bytes')
    before=rig.application_snapshot(tmp_path)
    sidecar.write_bytes(b'changed shared-memory bytes')
    assert rig.application_snapshot(tmp_path)==before
    database.write_bytes(b'not a SQLite database')
    before=rig.application_snapshot(tmp_path)
    sidecar.write_bytes(b'ordinary user bytes must be hashed')
    assert rig.application_snapshot(tmp_path)!=before


def test_private_admin_volume_mutation_is_in_refusal_comparison(tmp_path):
    import json
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir();(tmp_path/'.env').write_text('synthetic')
    private={'uid':1000,'gid':1000,'mode':'0o700','empty':True}
    def run(*args,**kwargs):
        if args[:3]==('docker','exec','admin_ui'):return json.dumps(private)
        return 'synthetic-container'
    git=lambda *args:'a'*40
    before=rig.refusal_snapshot(tmp_path,git,lambda:{'digest':'synthetic'},run,'fixture')
    private['empty']=False
    after=rig.refusal_snapshot(tmp_path,git,lambda:{'digest':'synthetic'},run,'fixture')
    with pytest.raises(AssertionError,match='changed'):
        rig.verify_major_refusal(1,'Preparation needs action. Run agent prepare-8',before,after)


def test_negative_bootstrap_precedes_inventory_and_real_admission(tmp_path,monkeypatch):
    import subprocess
    calls=[];agent=tmp_path/'agent'
    def run(*args,**kwargs):
        calls.append('bootstrap');assert args[-1]=='--plan-only';agent.write_bytes(b'\x7fELFsynthetic-unit-fixture')
    def snapshot():calls.append('snapshot');return {'unchanged':True}
    def admit(command,**kwargs):
        calls.append('admission');assert command==rig.full_rebuild_command(agent,rig.TARGET_REF)
        assert kwargs['cwd']==tmp_path
        return subprocess.CompletedProcess(command,1,'Preparation needs action. Run agent prepare-8','')
    monkeypatch.setattr(rig.subprocess,'run',admit)
    result,before,after=rig.run_unprepared_admission(run,['synthetic-wrapper'],agent,tmp_path,snapshot)
    assert calls==['bootstrap','snapshot','admission','snapshot']
    assert result.returncode==1 and before==after


def test_unpublished_target_refusal_is_not_prepare_qualification():
    with pytest.raises(AssertionError,match='refusal'):
        rig.verify_major_refusal(1,'AVA 8.0 is not available yet.',{}, {})


def test_fixture_annotated_tag_never_changes_source_tags(tmp_path):
    import subprocess
    source=tmp_path/'source';origin=tmp_path/'origin.git'
    subprocess.run(['git','init','-q',str(source)],check=True)
    (source/'fixture').write_text('synthetic')
    subprocess.run(['git','-C',str(source),'add','.'],check=True)
    subprocess.run(['git','-C',str(source),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Fixture'],check=True)
    subprocess.run(['git','clone','--bare','--quiet',str(source),str(origin)],check=True)
    def git(root,*args):return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
    target=git(source,'rev-parse','HEAD')
    proof=rig.create_fixture_availability_tag(git,source,origin,target)
    assert proof['annotated_tag_type']=='tag' and proof['tag_target']==target
    assert proof['source_tags_before']==proof['source_tags_after']==''
    assert git(source,'tag','--list')==''
    with pytest.raises(RuntimeError,match='source'):
        rig.create_fixture_availability_tag(git,source,source,target)


@pytest.mark.parametrize('mutation',['untracked','image'])
def test_negative_inventory_detects_untracked_files_and_image_retags(tmp_path,mutation):
    import json
    (tmp_path/'config').mkdir();(tmp_path/'data').mkdir();(tmp_path/'.env').write_text('synthetic')
    state={'status':'!! .env','images':'sha256:original fixture:tag <none>'}
    def run(*args,**kwargs):
        if args[:3]==('docker','exec','admin_ui'):return json.dumps(dict(uid=1000,mode='0o700',empty=True))
        if args[:3]==('docker','image','ls'):return state['images']
        return 'synthetic-container'
    def git(root,*args):return state['status'] if args[0]=='status' else 'a'*40
    before=rig.refusal_snapshot(tmp_path,git,lambda:{},run,'fixture')
    if mutation=='untracked':state['status']+='\n?? stray-application-file'
    else:state['images']='sha256:changed fixture:tag <none>'
    after=rig.refusal_snapshot(tmp_path,git,lambda:{},run,'fixture')
    with pytest.raises(AssertionError,match='changed'):
        rig.verify_major_refusal(1,'Preparation needs action. Run agent prepare-8',before,after)


def test_only_exact_control_lease_presence_is_excepted_and_raw_evidence_remains():
    before={'git_status_porcelain_ignored':'!! .env'}
    after={'git_status_porcelain_ignored':'!! .env\n!! .agent/updates/control.lock'}
    assert rig.verify_major_refusal(1,'Preparation needs action. Run agent prepare-8',before,after)
    assert 'control.lock' in after['git_status_porcelain_ignored']
    for path in ('!! .agent/updates/control.lock-userdata','?? unexpected.txt','!! config/new-user-file'):
        changed={'git_status_porcelain_ignored':after['git_status_porcelain_ignored']+'\n'+path}
        with pytest.raises(AssertionError,match='changed'):
            rig.verify_major_refusal(1,'Preparation needs action. Run agent prepare-8',before,changed)


def test_negative_only_reuses_packaged_synthetic_engine_observer(tmp_path):
    driver=ROOT/'admin_ui/backend/tests/rigs/prepare8_packaged.py'
    positive=rig.recovery_compose_services(tmp_path,'actual-baseline-admin',driver,'owned-state')
    assert set(positive)=={'admin_ui'}
    negative=rig.recovery_compose_services(tmp_path,'actual-baseline-admin',driver,'owned-state','ai-engine:test')
    assert negative['admin_ui']==positive['admin_ui']
    engine=negative['ai_engine']
    assert engine['image']=='ai-engine:test' and 'build' not in engine
    assert engine['command']==['python','/rig.py','engine']
    assert engine['network_mode']=='host' and engine['env_file']==['.env']
    assert engine['volumes']==[str(tmp_path)+'/config:/app/config:ro',str(driver)+':/rig.py:ro']


def test_observer_preexisting_image_is_observed_without_pull():
    calls=[]
    def run(*args,**kw):calls.append(args);return 'sha256:'+'a'*64
    assert rig.observer_image_identity(run,'ai-engine:test')=='sha256:'+'a'*64
    assert calls==[('docker','image','inspect','ai-engine:test','--format','{{.Id}}')]


@pytest.mark.parametrize('tag_present',[False,True])
def test_real_git_tag_and_manifest_do_not_replace_required_runtime_observation(tmp_path,monkeypatch,tag_present):
    import json
    import subprocess
    spec=importlib.util.spec_from_file_location('availability_host',ROOT/'cli/internal/prepare8/host.py')
    host=importlib.util.module_from_spec(spec);spec.loader.exec_module(host)
    source=tmp_path/'source';origin=tmp_path/'origin.git';install=tmp_path/'install'
    def git(root,*args):return subprocess.check_output(['git','-C',str(root),*args],stderr=subprocess.DEVNULL,text=True).strip()
    subprocess.run(['git','init','-q',str(source)],check=True)
    shipped = (ROOT/'updater/upgrade-readiness.json').read_bytes()
    target_version = json.loads(shipped)['target_version']
    for version in ('7.7.7',target_version):
        main=source/'admin_ui/backend/main.py';main.parent.mkdir(parents=True,exist_ok=True)
        main.write_text('app=FastAPI(version='+repr(version)+')\n')
        if version==target_version:
            manifest=source/'updater/upgrade-readiness.json';manifest.parent.mkdir()
            manifest.write_bytes(shipped)
        git(source,'add','.');git(source,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Synthetic '+version)
        if version=='7.7.7':old=git(source,'rev-parse','HEAD')
    target=git(source,'rev-parse','HEAD')
    subprocess.run(['git','clone','--bare','--quiet',str(source),str(origin)],check=True)
    if tag_present:rig.create_fixture_availability_tag(git,source,origin,target)
    subprocess.run(['git','clone','--quiet',str(origin),str(install)],check=True)
    git(install,'checkout','--quiet','-B','fixture-source',old)
    assert git(source,'tag','--list')==''
    assert bool(host.git(install,'tag','--list','v8.*')) is tag_present
    (install/'data').mkdir()
    real_command=host.command
    def command(args,**kw):
        if args[:3]==['docker','compose','version']:return b'2.20.0'
        return real_command(args,**kw)
    monkeypatch.setattr(host,'command',command)
    def missing_engine(root):raise OSError('Synthetic unavailable required runtime')
    monkeypatch.setattr(host,'snapshot',missing_engine)
    options=dict(target_ref=rig.TARGET_REF,target_commit=target,cli_version='8.0.0',selection={})
    absent=host.collect(install,**options)
    assert (absent['readiness_raw'] is not None) is tag_present
    assert absent['readiness']['state']=='unknown'
    # The real parser needs observed Docker version independently of the tag.
    # This deliberately incomplete unit bracket cannot authorize admission.
    monkeypatch.setattr(host,'snapshot',lambda root:{'docker_version':'28.0.0'})
    observed=host.collect(install,**options)
    assert observed['readiness']['state']==('pass' if tag_present else 'unknown')
    assert observed['binding'] is None
    with pytest.raises(host.Refused,match='Preparation needs action' if tag_present else 'not available yet'):
        host.admit(install,tool_identity=None,**options)
    assert git(install,'rev-parse','HEAD')==old and not (install/'data/upgrade-prep').exists()


def test_eight_baseline_nonancestor_has_readable_error(tmp_path):
    failure = RuntimeError('fixture command failed 1: ')
    def git(root, *args):
        if args[0] == 'rev-parse':
            return rig.EIGHT_BASELINE_COMMIT
        assert args == ('merge-base', '--is-ancestor', rig.EIGHT_BASELINE_COMMIT, 'c'*40)
        raise failure
    with pytest.raises(RuntimeError, match='not an ancestor') as raised:
        rig.select_eight_baseline(git, tmp_path, 'c'*40)
    assert str(raised.value) == ('8.0 baseline ' + rig.EIGHT_BASELINE_COMMIT
        + ' is not an ancestor of the target ' + 'c'*40
        + '; re-pin EIGHT_BASELINE_COMMIT to a public commit of main')
    assert raised.value.__cause__ is failure


@pytest.mark.parametrize('code', [2, 128])
def test_eight_baseline_other_git_errors_are_preserved(tmp_path, code):
    failure = RuntimeError('fixture command failed '+str(code)+': synthetic Git failure')
    def git(root, *args):
        if args[0] == 'rev-parse':
            return rig.EIGHT_BASELINE_COMMIT
        raise failure
    with pytest.raises(RuntimeError) as raised:
        rig.select_eight_baseline(git, tmp_path, 'c'*40)
    assert raised.value is failure
