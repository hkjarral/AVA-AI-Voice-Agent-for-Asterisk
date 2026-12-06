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
