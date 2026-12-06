"""Stopped-runner cancellation must never turn uncertain liveness into authority."""
import fcntl
import json
import os
import time
from types import SimpleNamespace

import pytest

from services import update_job_control as control

JOB = 'a' * 32
DAEMON = 'synthetic-daemon'


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("HOSTNAME", "c" * 12)
    directory = tmp_path / '.agent/updates'
    (directory / 'jobs').mkdir(parents=True)
    (directory / 'update.lock').touch()
    job = {'job_id': JOB, 'type': 'update', 'status': 'running',
           'repo_root': str(tmp_path), 'started_at': '2026-01-01T00:00:00Z',
           'heartbeat_at': '2026-01-01T00:00:01Z', 'pre_update_sha': 'b' * 40,
           'pre_update_branch': 'aava-pre-update-' + JOB,
           'backup_dir_rel': '.agent/update-backups/' + JOB,
           'log_path': str(directory / 'jobs' / (JOB + '.log'))}
    path = directory / 'jobs' / (JOB + '.json')
    path.write_text(json.dumps(job))
    admin = SimpleNamespace(attrs={'Id': 'c' * 64, 'Name': '/admin_ui', 'Mounts': [
        {'Type': 'bind', 'Destination': str(tmp_path), 'Source': str(tmp_path)}]})
    client = SimpleNamespace(info=lambda: {'ID': DAEMON})
    client.containers = SimpleNamespace(list=lambda **kwargs: [admin], get=lambda name: admin)
    return tmp_path, path, job, client


def cancel(setup):
    root, path, job, client = setup
    return control.cancel_stopped_job(root, str(root), JOB, control.state_hash(job),
                                      actor='synthetic-admin', client=client)


def test_reconciliation_proves_absence_without_changing_the_job(setup):
    root, path, job, client = setup
    before = path.read_bytes()
    result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == 'stopped'
    assert result['can_cancel'] is True
    assert path.read_bytes() == before
    assert json.loads(path.read_text())['status'] == 'running'


def test_reconciliation_does_not_present_an_absence_claim_while_lease_is_held(setup):
    root, path, job, client = setup
    lease = root / '.agent/updates/control.lock'
    with lease.open('a+b') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == 'unknown'
    assert result['can_cancel'] is False
    assert json.loads(path.read_text()) == job


@pytest.mark.parametrize('matching', [False, True])
def test_reconciliation_attributes_running_only_to_exact_job_evidence(setup, matching):
    root, path, job, client = setup
    other_id = JOB if matching else 'b' * 32
    runner = SimpleNamespace(attrs={
        'Id': 'd' * 64, 'Name': '/aava-update-' + other_id[:12],
        'Config': {'Env': ['AAVA_UPDATE_JOB_ID=' + other_id, 'PROJECT_ROOT=' + str(root), 'AAVA_UPDATE_MODE=run']},
        'State': {'Status': 'running', 'Running': True, 'Paused': False,
                  'Restarting': False, 'Dead': False, 'Pid': 42}})
    admin = client.containers.get('admin_ui')
    client.containers.list = lambda **kwargs: [admin, runner]
    result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == ('running' if matching else 'unknown')
    assert result['can_cancel'] is False
    assert json.loads(path.read_text()) == job


def test_positive_observation_filters_job_names_but_absence_still_checks_all_runners(setup):
    root, _, job, client=setup
    calls=[];admin=client.containers.get('admin_ui')
    def listing(**kwargs):
        calls.append(kwargs)
        return [admin]
    client.containers.list=listing
    result=control.reconcile_job(root,str(root),JOB,control.state_hash(job),client=client)
    assert result['state']=='stopped'
    assert calls[0]['filters']=={'name':'^/?aava-(update|rollback)-'+JOB[:12]+'$'}
    assert len(calls)==3
    assert all('filters' not in call for call in calls[1:])


def test_reconciliation_terminal_fast_path_does_not_claim_a_current_runner_probe(setup):
    result = cancel(setup)
    root, path, job, client = setup
    client.info = lambda: pytest.fail('terminal record does not imply a Docker probe')
    observed = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert observed['state'] == 'terminal'
    assert observed['status'] == 'cancelled'
    assert observed['can_cancel'] is False
    assert 'no updater' not in observed['detail']
    assert json.loads(path.read_text()) == result


@pytest.mark.parametrize('lease_name', ['control.lock', 'update.lock'])
@pytest.mark.parametrize('recorded', ['starting', 'running'])
def test_matching_live_runner_is_observed_before_its_held_lease_or_quiet_guard(setup, lease_name, recorded):
    from datetime import datetime, timezone
    root, path, job, client = setup
    job['status'] = recorded
    job['started_at'] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(job))
    runner = SimpleNamespace(attrs={
        'Id': 'd' * 64, 'Name': '/aava-update-' + JOB[:12],
        'Config': {'Env': ['AAVA_UPDATE_JOB_ID=' + JOB, 'PROJECT_ROOT=' + str(root)]},
        'State': {'Status': 'running', 'Running': True, 'Paused': False,
                  'Restarting': False, 'Dead': False, 'Pid': 42}})
    admin = client.containers.get('admin_ui')
    client.containers.list = lambda **kwargs: [admin, runner]
    with (root / '.agent/updates' / lease_name).open('a+b') as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == 'running'
    assert result['can_cancel'] is False
    assert json.loads(path.read_text()) == job


def test_reconciliation_sees_concurrent_same_snapshot_cancellation_as_terminal(setup, monkeypatch):
    root, path, job, client = setup
    original = control.cancel_stopped_job
    def raced(*args, **kwargs):
        if kwargs.get('verify_only'):
            original(root, str(root), JOB, control.state_hash(job), actor='synthetic-admin', client=client)
        return original(*args, **kwargs)
    monkeypatch.setattr(control, 'cancel_stopped_job', raced)
    result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == 'terminal'
    assert result['status'] == 'cancelled'
    assert result['can_cancel'] is False
    assert 'no updater' not in result['detail']
    assert json.loads(path.read_text())['status'] == 'cancelled'


def test_cancel_endpoint_uses_the_existing_authenticated_update_boundary(setup, monkeypatch, caplog):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import system
    import auth
    caplog.set_level('INFO', logger=system.logger.name)
    root, path, job, docker = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setattr(auth, 'USERS_PATH', str(root / 'users.json'))
    auth.save_users({'synthetic-admin': {
        'username': 'synthetic-admin',
        'hashed_password': auth.get_password_hash('synthetic-cancel-password'),
        'must_change_password': False,
    }})
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: docker)
    app = FastAPI()
    app.include_router(system.router, prefix='/api/system', dependencies=[Depends(auth.get_current_user)])
    client = TestClient(app)
    url = '/api/system/updates/jobs/' + JOB + '/cancel'
    body = {'expected_state': control.state_hash(job)}
    assert client.post(url, json=body).status_code == 401
    # Auth may have been reloaded after the route captured its dependency.
    # Exercise actual bearer verification and current-user lookup in either case.
    token = auth.create_access_token({'sub': 'synthetic-admin'})
    result = client.post(url, json=body, headers={'Authorization': 'Bearer ' + token})
    assert result.status_code == 200, result.text
    assert result.json()['job']['status'] == 'cancelled'
    assert result.json()['job']['cancellation']['actor'] == 'recovery'
    assert json.loads(path.read_text())['backup_dir_rel'] == job['backup_dir_rel']
    assert 'marked stopped by operator synthetic-admin' in caplog.text


@pytest.mark.parametrize('subject,rotation,status', [(None,False,401),('synthetic-admin',True,403)])
def test_cancel_keeps_real_session_and_password_rotation_guards_before_docker(setup, monkeypatch, subject, rotation, status):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import Mock
    from api import system
    import auth
    root, path, job, _ = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    get_docker = Mock()
    monkeypatch.setattr(system.docker, 'from_env', get_docker)
    monkeypatch.setattr(auth, 'get_user', lambda username: auth.UserInDB(
        username='synthetic-admin',hashed_password='synthetic-unused',must_change_password=rotation))
    app = FastAPI()
    app.include_router(system.router,prefix='/api/system',dependencies=[Depends(auth.get_current_user)])
    token = auth.jwt.encode({'sub':subject},auth.SECRET_KEY,algorithm=auth.ALGORITHM)
    result = TestClient(app).post('/api/system/updates/jobs/'+JOB+'/cancel',
        json={'expected_state':control.state_hash(job)},headers={'Authorization':'Bearer '+token})
    assert result.status_code == status
    get_docker.assert_not_called()
    assert json.loads(path.read_text()) == job


def test_job_read_exposes_a_bound_absence_observation_without_cancelling(setup, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import system
    root, path, job, docker = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: docker)
    app = FastAPI()
    app.include_router(system.router, prefix='/api/system')
    response = TestClient(app).get('/api/system/updates/jobs/' + JOB)
    assert response.status_code == 200
    observed = response.json()['job']
    assert observed['runner_reconciliation']['state'] == 'stopped'
    assert observed['runner_reconciliation']['can_cancel'] is True
    assert observed['control_version'] == control.state_hash(job)
    assert json.loads(path.read_text()) == job


def test_job_read_returns_the_concurrent_terminal_record_instead_of_stale_starting_data(setup, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import system
    root, path, job, docker = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: docker)
    original = control.reconcile_job
    def raced(*args, **kwargs):
        cancel(setup)
        return original(*args, **kwargs)
    monkeypatch.setattr(control, 'reconcile_job', raced)
    app = FastAPI()
    app.include_router(system.router, prefix='/api/system')
    response = TestClient(app).get('/api/system/updates/jobs/' + JOB)
    assert response.status_code == 200
    observed = response.json()['job']
    assert observed['status'] == 'cancelled'
    assert observed['control_version'] == control.state_hash(json.loads(path.read_text()))


@pytest.mark.asyncio
@pytest.mark.parametrize('status,age,explicit,expected', [
    ('running',5,False,False),('running',31,False,True),
    ('running',5,True,True),('starting',5,False,True),
])
async def test_job_poll_only_reconciles_starting_stale_or_explicit_checks(setup, monkeypatch, status, age, explicit, expected):
    from datetime import datetime,timezone
    from unittest.mock import AsyncMock
    from api import system
    root,path,job,_=setup
    job.update(status=status,heartbeat_at=datetime.fromtimestamp(time.time()-age,timezone.utc).isoformat())
    path.write_text(json.dumps(job))
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    probe=AsyncMock(return_value={'state':'unknown','can_cancel':False,'detail':'Synthetic observation'})
    monkeypatch.setattr(system,'_reconcile_update_job',probe)
    if explicit:
        result=await system.updates_job(JOB,reconcile=True)
    else:
        result=await system.updates_job(JOB)
    assert probe.call_count==int(expected)
    assert ('runner_reconciliation' in result.job)==expected


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['malformed','oversized','unreadable','not_mapping','empty','no_status','nonfinite','surrogate'])
async def test_unreadable_job_has_fixed_host_guidance_without_mutation_or_daemon_probe(setup, monkeypatch, kind):
    from api import system
    from unittest.mock import Mock
    import builtins
    root,path,_,_=setup
    if kind=='malformed':
        path.write_text('{synthetic-private-sentinel')
    elif kind=='oversized':
        path.write_bytes(b'x'*(1024*1024+1))
    elif kind=='not_mapping':
        path.write_text('["synthetic-private-sentinel"]')
    elif kind=='empty':
        path.write_text('{}')
    elif kind=='no_status':
        path.write_text(json.dumps({'job_id':JOB}))
    elif kind=='nonfinite':
        path.write_text('{"job_id":"'+JOB+'","status":"running","value":NaN}')
    elif kind=='surrogate':
        path.write_bytes(b'{"status":"running","value":"\\ud800"}')
    before=path.read_bytes();metadata=path.stat()
    if kind=='unreadable':
        original=builtins.open
        def denied(target,*args,**kwargs):
            if str(target)==str(path):
                raise PermissionError('synthetic-private-sentinel')
            return original(target,*args,**kwargs)
        monkeypatch.setattr(builtins,'open',denied)
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    probe=Mock(side_effect=AssertionError('unreadable identity must not be reconstructed from Docker'))
    monkeypatch.setattr(system.docker,'from_env',probe)
    lease=root/'.agent/updates/control.lock'
    with lease.open('a+b') as held:
        fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
        lease_before=lease.stat()
        result=await system.updates_job(JOB)
        assert result.job['record_unavailable'] is True
        assert result.job['runner_reconciliation']['state']=='unknown'
        assert result.job['runner_reconciliation']['can_cancel'] is False
        assert result.job['recovery_guide']=='UPGRADE_7_7_6.md#unreadable-update-record'
        assert 'synthetic-private-sentinel' not in json.dumps(result.job)
        assert lease.stat()==lease_before
    assert path.read_bytes()==before
    assert (path.stat().st_ino,path.stat().st_mode,path.stat().st_uid,path.stat().st_gid)==(metadata.st_ino,metadata.st_mode,metadata.st_uid,metadata.st_gid)
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_routine_poll_does_not_reuse_a_saved_runner_observation(setup, monkeypatch):
    from api import system
    from datetime import datetime,timezone
    root,path,job,_=setup
    job.update(heartbeat_at=datetime.now(timezone.utc).isoformat(),
               runner_reconciliation={'state':'stopped','can_cancel':True})
    path.write_text(json.dumps(job))
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    result=await system.updates_job(JOB)
    assert 'runner_reconciliation' not in result.job
    assert result.job['control_version']==control.state_hash(job)
    assert json.loads(path.read_text())==job


def test_reconciliation_unavailable_daemon_is_unknown_not_stopped(setup):
    root, path, job, client = setup
    client.info = lambda: (_ for _ in ()).throw(OSError('synthetic failure'))
    result = control.reconcile_job(root, str(root), JOB, control.state_hash(job), client=client)
    assert result['state'] == 'unknown'
    assert result['can_cancel'] is False
    assert json.loads(path.read_text()) == job


def test_concurrent_cancellations_write_one_terminal_record_and_survive_restart(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import importlib
    writes = []
    original_write = control._atomic_write
    def write(path, value):
        writes.append(value['status'])
        return original_write(path, value)
    monkeypatch.setattr(control, '_atomic_write', write)
    def attempt():
        try:
            return cancel(setup)['status']
        except control.Blocked:
            return 'blocked'
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: attempt(), range(2)))
    assert 'cancelled' in results
    assert writes == ['cancelled']
    # The saved record, not an in-memory flag, makes repetition idempotent.
    root, path, job, client = setup
    refreshed = importlib.reload(control)
    assert refreshed.cancel_stopped_job(root, str(root), JOB, refreshed.state_hash(job),
                                        actor='synthetic-admin', client=client)['status'] == 'cancelled'


def test_legacy_launched_running_job_absent_on_verified_local_daemon_can_cancel(setup):
    root, path, original, _ = setup
    result = cancel(setup)
    assert result['status'] == 'cancelled'
    for key in ['pre_update_sha', 'pre_update_branch', 'backup_dir_rel']:
        assert result[key] == original[key]
    assert result['cancellation']['actor'] == 'synthetic-admin'
    assert result['cancellation']['daemon_id'] == DAEMON
    assert result['cancellation']['runner_absent'] is True
    assert json.loads(path.read_text()) == result
    assert cancel(setup) == result


@pytest.mark.parametrize('state', ['created', 'running', 'paused', 'restarting', 'exited', 'dead'])
def test_any_retained_matching_runner_refuses_including_restartable_stopped_runner(setup, state):
    root, _, _, client = setup
    runner = SimpleNamespace(attrs={'Name': '/aava-update-' + JOB[:12],
        'Config': {'Env': ['AAVA_UPDATE_JOB_ID=' + JOB, 'PROJECT_ROOT=' + str(root)]},
        'State': {'Status': state}, 'HostConfig': {'RestartPolicy': {'Name': 'always'}}})
    admin = client.containers.get('admin_ui')
    client.containers.list = lambda **kwargs: [admin, runner]
    with pytest.raises(control.Blocked, match='still has a container'):
        cancel(setup)


@pytest.mark.parametrize('status', ['unknown', 'failed'])
def test_never_launched_or_terminal_state_cannot_be_cancelled_by_absence(setup, status):
    _, path, job, _ = setup
    job['status'] = status; path.write_text(json.dumps(job))
    with pytest.raises(control.Blocked, match='identify an interrupted update'):
        cancel(setup)


def test_unreachable_daemon_fails_closed(setup):
    _, path, job, client = setup
    client.info = lambda: (_ for _ in ()).throw(OSError('synthetic unavailable'))
    with pytest.raises(control.Blocked, match='Docker'):
        cancel(setup)
    assert json.loads(path.read_text()) == job


def test_job_daemon_witness_mismatch_refuses(setup):
    _, path, job, _ = setup
    job['runner_daemon_id'] = 'different-daemon';path.write_text(json.dumps(job))
    with pytest.raises(control.Blocked, match='serving this AVA installation'):
        cancel(setup)


def test_other_install_admin_mount_cannot_prove_this_job(setup):
    _, _, _, client = setup
    client.containers.get('admin_ui').attrs['Mounts'][0]['Source'] = '/synthetic-other-install'
    with pytest.raises(control.Blocked, match='installation'):
        cancel(setup)


@pytest.mark.parametrize('lock_name', ['control.lock', 'update.lock'])
def test_competing_submission_or_cli_lock_refuses_without_relaxing_lock(setup, lock_name):
    root, _, _, _ = setup
    with (root / '.agent/updates' / lock_name).open('a+b') as holder:
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(control.Blocked, match='preparing|using this installation'):
            cancel(setup)


def test_state_changed_during_inspection_is_not_cancelled(setup):
    _, path, job, client = setup
    original_list = client.containers.list
    def changed(**kwargs):
        path.write_text(json.dumps(dict(job, heartbeat_at='2026-01-01T00:00:02Z')))
        return original_list(**kwargs)
    client.containers.list = changed
    with pytest.raises(control.Blocked, match='changed'):
        cancel(setup)
    assert json.loads(path.read_text())['status'] == 'running'


def test_runner_appears_on_second_inventory_refuses(setup):
    _, _, _, client = setup
    admin = client.containers.get('admin_ui');calls = []
    runner = SimpleNamespace(attrs={'Name': '/aava-update-' + JOB[:12], 'State': {'Status': 'created'}})
    def inventory(**kwargs):
        calls.append(True);return [admin] if len(calls)==1 else [admin,runner]
    client.containers.list = inventory
    with pytest.raises(control.Blocked, match='still has a container'):
        cancel(setup)


def test_inventory_limit_refuses(setup):
    _, _, _, client = setup
    client.containers.list = lambda **kwargs: [SimpleNamespace(attrs={})] * 1001
    with pytest.raises(control.Blocked, match='too many containers'):
        cancel(setup)


def test_cancel_api_is_admin_session_only_and_preserves_recovery(setup, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import system
    from services.principal import Principal, get_principal
    from services.route_policy import enforce
    root, _, original, docker = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(root))
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: docker)
    app = FastAPI()
    app.include_router(system.router, prefix='/api/system', dependencies=[Depends(enforce)])
    who = [None]
    app.dependency_overrides[get_principal] = lambda: who[0]
    client = TestClient(app)
    url = '/api/system/updates/jobs/' + JOB + '/cancel'
    body = {'expected_state': control.state_hash(original)}
    assert client.post(url, json=body).status_code == 401
    who[0] = Principal('user', 'viewer', 'viewer', frozenset(), False)
    assert client.post(url, json=body).status_code == 403
    who[0] = Principal('token', 'token', 'token', frozenset({'config.approve'}), True)
    assert client.post(url, json=body).status_code == 403
    who[0] = Principal('user', 'admin', 'admin', frozenset({'config.approve'}), True)
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['job']['status'] == 'cancelled'
    assert response.json()['job']['backup_dir_rel'] == original['backup_dir_rel']


def test_stale_display_does_not_release_reservation_without_cancellation(setup, monkeypatch):
    from api import system
    root, _, original, _ = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setattr(system, '_is_update_job_stale', lambda *args, **kwargs: True)
    assert system._find_active_update_job()['job_id'] == JOB
    cancel(setup)
    assert system._find_active_update_job() is None


def test_incomplete_inventory_and_daemon_change_refuse(setup):
    _, _, _, client = setup
    client.containers.list = lambda **kwargs: [SimpleNamespace(attrs={})]
    with pytest.raises(control.Blocked, match='incomplete'):
        cancel(setup)
    client.containers.list = lambda **kwargs: []
    identities = iter([DAEMON, 'replacement-daemon'])
    client.info = lambda: {'ID': next(identities)}
    with pytest.raises(control.Blocked, match='connection changed'):
        cancel(setup)


def test_verification_budget_does_not_write_after_timeout(setup, monkeypatch):
    _, path, job, client = setup
    clock = [1.0]
    monkeypatch.setattr(control.time, 'monotonic', lambda: clock[0])
    original = client.containers.list
    def late(**kwargs):
        clock[0] = 20.0
        return original(**kwargs)
    client.containers.list = late
    with pytest.raises(control.Blocked, match='time limit'):
        cancel(setup)
    assert json.loads(path.read_text()) == job


def test_post_replace_sync_failure_is_uncertain_not_false_refusal(setup, monkeypatch):
    _, path, _, _ = setup
    original = control.os.fsync
    calls = []
    def sync(fd):
        calls.append(fd)
        if len(calls) == 2:
            raise OSError('synthetic directory sync failure')
        return original(fd)
    monkeypatch.setattr(control.os, 'fsync', sync)
    with pytest.raises(control.OutcomeUnknown, match='uncertain'):
        cancel(setup)
    assert json.loads(path.read_text())['status'] == 'cancelled'
    assert cancel(setup)['status'] == 'cancelled'


def test_another_admin_process_lease_blocks_until_that_process_releases(setup):
    import subprocess
    import sys
    root, _, _, _ = setup
    path = root / '.agent/updates/control.lock'
    code = 'import fcntl,sys;f=open(sys.argv[1],"a+b");fcntl.flock(f,fcntl.LOCK_EX);print("ready",flush=True);sys.stdin.readline()'
    child = subprocess.Popen([sys.executable, '-c', code, str(path)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        with pytest.raises(control.Blocked, match='preparing'):
            cancel(setup)
    finally:
        child.communicate('release\n', timeout=5)
    assert child.returncode == 0
    assert cancel(setup)['status'] == 'cancelled'


@pytest.mark.asyncio
async def test_shared_preflight_runs_before_control_file_creation(tmp_path, monkeypatch):
    from fastapi import HTTPException
    monkeypatch.setenv('PROJECT_ROOT', str(tmp_path))
    calls = []
    async def preflight():
        assert not (tmp_path / '.agent/updates/control.lock').exists()
        calls.append('preflight')
        raise HTTPException(409, 'Synthetic actionable spool refusal')
    @control.serialized_submission(before_lease=preflight)
    async def submit():
        calls.append('submit')
    with pytest.raises(HTTPException, match='spool refusal'):
        await submit()
    assert calls == ['preflight']
    assert not (tmp_path / '.agent').exists()


@pytest.mark.asyncio
async def test_delayed_submission_keeps_cancellation_and_other_admin_out(setup, monkeypatch):
    import asyncio
    from fastapi import HTTPException
    root, _, _, _ = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    ready, finish = asyncio.Event(), asyncio.Event()
    @control.serialized_submission
    async def prepare():
        ready.set()
        await finish.wait()
    first = asyncio.create_task(prepare())
    done, _ = await asyncio.wait([first, asyncio.create_task(ready.wait())], timeout=2, return_when=asyncio.FIRST_COMPLETED)
    if first in done:
        first.result()
    assert ready.is_set()
    try:
        with pytest.raises(control.Blocked, match='preparing'):
            cancel(setup)
        with pytest.raises(HTTPException, match='preparing'):
            await prepare()
    finally:
        finish.set()
        await first
    assert cancel(setup)['status'] == 'cancelled'


def test_legacy_custom_hostname_refuses_but_recorded_daemon_can_be_verified(setup, monkeypatch):
    _, path, job, _ = setup
    monkeypatch.setenv('HOSTNAME', 'synthetic-custom-hostname')
    with pytest.raises(control.Blocked, match='serving this AVA installation'):
        cancel(setup)
    job['runner_daemon_id'] = DAEMON
    path.write_text(json.dumps(job))
    assert cancel(setup)['status'] == 'cancelled'


@pytest.fixture
def adequate_capacity(monkeypatch):
    from api import system
    from services import update_preflight
    from unittest.mock import AsyncMock
    monkeypatch.setattr(update_preflight, "check", lambda *args, **kwargs: None)
    monkeypatch.setattr(system, "updates_plan", AsyncMock(return_value=SimpleNamespace(plan={"services_rebuild": ["ai_engine"]})))


@pytest.mark.asyncio
async def test_normal_web_reservation_binds_daemon_before_launch_under_lease(tmp_path, monkeypatch, adequate_capacity):
    from api import system
    monkeypatch.setenv('PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(tmp_path))
    monkeypatch.setattr(system, '_docker_sock_host_path_from_admin_ui_container', lambda: '/synthetic/docker.sock')
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'd' * 40)
    monkeypatch.setattr(system, '_ensure_updater_image_for_ref', lambda *args, **kwargs: 'synthetic-updater')
    launched = []
    def run(*args, **kwargs):
        jid = kwargs['environment']['AAVA_UPDATE_JOB_ID']
        saved = json.loads((tmp_path / '.agent/updates/jobs' / (jid + '.json')).read_text())
        assert saved['runner_daemon_id'] == DAEMON
        with pytest.raises(control.Blocked):
            with control.file_lock(tmp_path / '.agent/updates/control.lock', 'held'):
                pass
        launched.append(jid)
    docker = SimpleNamespace(info=lambda: {'ID': DAEMON}, containers=SimpleNamespace(run=run))
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: docker)
    response = await system.updates_run(system.UpdateRunRequest(ref='main', local_changes='retain'))
    assert launched == [response.job_id]


def runner_probe_setup(tmp_path, monkeypatch):
    from api import system
    from unittest.mock import Mock
    monkeypatch.setenv('PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(tmp_path))
    monkeypatch.setattr(system, '_docker_sock_host_path_from_admin_ui_container', lambda: '/synthetic.sock')
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'd' * 40)
    monkeypatch.setattr(system, '_ensure_updater_image_for_ref', lambda *args, **kwargs: 'synthetic-updater')
    jobs = tmp_path / '.agent/updates/jobs'
    jobs.mkdir(parents=True)
    source = 'e' * 32
    (jobs / (source + '.json')).write_text(json.dumps({
        'job_id':source,'status':'failed','pre_update_branch':'synthetic-old',
        'backup_dir_rel':'.agent/update-backups/'+source,'include_ui':True,'update_cli_host':False,
        'plan':{'services_rebuild':['ai_engine']}}))
    monkeypatch.setattr(system, "_rollback_source_status", lambda job: {"available": True})
    return system, Mock(), source


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['update','rollback'])
@pytest.mark.parametrize('stage', ['construction','info'])
async def test_daemon_probe_keeps_the_event_loop_and_unrelated_read_available(tmp_path, monkeypatch, adequate_capacity, action, stage):
    import asyncio
    import threading
    from fastapi import HTTPException
    system, run, source = runner_probe_setup(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    released_while_blocked, timeouts = [], []
    def blocked():
        entered.set()
        released_while_blocked.append(release.wait(0.5))
        raise OSError('synthetic definite prelaunch probe failure')
    def info():
        return blocked() if stage == 'info' else {'ID':DAEMON}
    client = SimpleNamespace(info=info,containers=SimpleNamespace(run=run),close=lambda:None)
    def construct(**kwargs):
        timeouts.append(kwargs.get('timeout'))
        return blocked() if stage == 'construction' else client
    monkeypatch.setattr(system.docker, 'from_env', construct)
    async def unrelated_read():
        while not entered.is_set():
            await asyncio.sleep(0)
        assert isinstance((await system.updates_history()).jobs,list)
        release.set()
    tick = asyncio.create_task(unrelated_read())
    try:
        with pytest.raises(HTTPException) as error:
            if action == 'update':
                await system.updates_run(system.UpdateRunRequest(ref='main'))
            else:
                await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
        assert error.value.status_code == 500
        await asyncio.wait_for(tick,1)
        assert released_while_blocked == [True]
        assert timeouts == [2]
        run.assert_not_called()
        saved = [json.loads(p.read_text()) for p in (tmp_path/'.agent/updates/jobs').glob('*.json') if p.stem != source]
        assert len(saved) == 1 and saved[0]['status'] == 'failed'
    finally:
        release.set()
        await asyncio.gather(tick,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['construction','info'])
async def test_cancelled_daemon_probe_finishes_before_releasing_lease_and_closes_client(tmp_path, monkeypatch, adequate_capacity, stage):
    import asyncio
    import threading
    from unittest.mock import Mock
    system, run, _ = runner_probe_setup(tmp_path, monkeypatch)
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    closed = Mock()
    def blocked():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
    def info():
        if stage == 'info':
            blocked()
        return {'ID':DAEMON}
    client = SimpleNamespace(info=info,containers=SimpleNamespace(run=run),close=closed)
    def construct(**kwargs):
        if stage == 'construction':
            blocked()
        return client
    monkeypatch.setattr(system.docker, 'from_env', construct)
    request = asyncio.create_task(system.updates_run(system.UpdateRunRequest(ref='main')))
    try:
        await asyncio.wait_for(entered.wait(),1)
        request.cancel()
        await asyncio.sleep(0)
        assert not request.done()
        with pytest.raises(control.Blocked):
            with control.file_lock(tmp_path/'.agent/updates/control.lock','held'):
                pass
        # A second disconnect must not abandon the bounded worker or its client.
        request.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await request
        closed.assert_called_once()
        run.assert_not_called()
        saved = system._find_active_update_job()
        assert saved['recorded_status'] == 'starting'
        assert 'runner_daemon_id' not in saved
    finally:
        release.set()
        await asyncio.gather(request,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['update','rollback'])
async def test_launch_daemon_must_match_the_short_probe_before_any_runner_request(tmp_path, monkeypatch, adequate_capacity, action):
    from unittest.mock import Mock
    from fastapi import HTTPException
    system,run,source=runner_probe_setup(tmp_path,monkeypatch)
    probe_close,launch_close=Mock(),Mock()
    probe=SimpleNamespace(info=lambda:{'ID':DAEMON},close=probe_close)
    launch=SimpleNamespace(info=lambda:{'ID':'different-daemon'},close=launch_close,containers=SimpleNamespace(run=run))
    clients=iter([probe,launch])
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:next(clients))
    with pytest.raises(HTTPException) as error:
        if action=='update':
            await system.updates_run(system.UpdateRunRequest(ref='main'))
        else:
            await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
    assert error.value.status_code==500 and 'no runner was requested' in error.value.detail
    run.assert_not_called();probe_close.assert_called_once();launch_close.assert_called_once()
    saved=[json.loads(p.read_text()) for p in (tmp_path/'.agent/updates/jobs').glob('*.json') if p.stem!=source]
    assert len(saved)==1 and saved[0]['status']=='failed'
    assert 'runner_daemon_id' not in saved[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['construction','info'])
async def test_cancelled_launch_client_preparation_drains_without_late_launch(tmp_path, monkeypatch, adequate_capacity, stage):
    import asyncio
    import threading
    from unittest.mock import Mock
    system,run,_=runner_probe_setup(tmp_path,monkeypatch)
    entered=asyncio.Event();release=threading.Event();loop=asyncio.get_running_loop()
    probe_close,launch_close=Mock(),Mock()
    def held():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(2)
    def launch_info():
        if stage=='info': held()
        return {'ID':DAEMON}
    probe=SimpleNamespace(info=lambda:{'ID':DAEMON},close=probe_close)
    launch=SimpleNamespace(info=launch_info,close=launch_close,containers=SimpleNamespace(run=run))
    def construct(**kwargs):
        if kwargs.get('timeout')==2: return probe
        if stage=='construction': held()
        return launch
    monkeypatch.setattr(system.docker,'from_env',construct)
    request=asyncio.create_task(system.updates_run(system.UpdateRunRequest(ref='main')))
    try:
        await asyncio.wait_for(entered.wait(),1)
        request.cancel();await asyncio.sleep(0)
        assert not request.done()
        with pytest.raises(control.Blocked):
            with control.file_lock(tmp_path/'.agent/updates/control.lock','held'): pass
        release.set()
        with pytest.raises(asyncio.CancelledError): await request
        run.assert_not_called();probe_close.assert_called_once();launch_close.assert_called_once()
        saved=system._find_active_update_job()
        assert saved['recorded_status']=='starting' and 'runner_daemon_id' not in saved
    finally:
        release.set();await asyncio.gather(request,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['cancel','reconcile'])
async def test_recovery_client_construction_does_not_block_unrelated_reads(setup, monkeypatch, action):
    import asyncio
    import threading
    from api import system
    import auth
    root, _, job, client = setup
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    entered, release = threading.Event(), threading.Event()
    progressed, timeouts = [], []
    def construct(**kwargs):
        timeouts.append(kwargs.get('timeout'))
        entered.set();progressed.append(release.wait(0.5))
        return client
    monkeypatch.setattr(system.docker,'from_env',construct)
    async def unrelated_read():
        while not entered.is_set():
            await asyncio.sleep(0)
        assert isinstance((await system.updates_history()).jobs,list)
        release.set()
    tick=asyncio.create_task(unrelated_read())
    try:
        if action == 'cancel':
            result=await system.updates_cancel(JOB,system.UpdateCancelRequest(expected_state=control.state_hash(job)),person=__import__('services.principal', fromlist=['Principal']).Principal('user','synthetic-admin','synthetic-admin',frozenset({'config.approve'}),True))
            assert result.job['status'] == 'cancelled'
        else:
            result=await system._reconcile_update_job({**job,'control_version':control.state_hash(job)})
            assert result['state'] == 'stopped'
        await asyncio.wait_for(tick,1)
        assert progressed == [True] and timeouts == [2]
    finally:
        release.set()
        await asyncio.gather(tick,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['update','rollback'])
async def test_separate_launch_sdk_client_allows_a_real_three_second_create(tmp_path, monkeypatch, adequate_capacity, action):
    import http.server
    import threading
    from unittest.mock import Mock
    import docker
    from docker.constants import DEFAULT_TIMEOUT_SECONDS
    system, _, source = runner_probe_setup(tmp_path, monkeypatch)
    # The real SDK must not consult the operator's Docker credentials/context.
    config = tmp_path/'docker-config'
    config.mkdir()
    (config/'config.json').write_text('{"auths":{}}')
    monkeypatch.setenv('DOCKER_CONFIG',str(config))
    paths, threads, timeouts = [], [], []
    container_id = 'f'*64
    class Daemon(http.server.BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def reply(self,status,payload=None):
            data=b'' if payload is None else json.dumps(payload).encode()
            self.send_response(status);self.send_header('Content-Length',str(len(data)))
            self.send_header('Content-Type','application/json');self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError,ConnectionResetError):
                pass
        def do_GET(self):
            paths.append(self.path)
            if self.path.endswith('/info'):
                self.reply(200,{'ID':DAEMON})
            elif '/containers/' in self.path and self.path.endswith('/json'):
                self.reply(200,{'Id':container_id,'Name':'/synthetic-runner','Config':{'Image':'synthetic-updater'},'State':{'Status':'running'}})
            else:
                self.reply(404,{'message':'unexpected synthetic path'})
        def do_POST(self):
            threads.append(threading.current_thread())
            paths.append(self.path)
            length=int(self.headers.get('Content-Length','0'))
            assert length < 65536
            self.rfile.read(length)
            if '/containers/create' in self.path:
                time.sleep(3)
                self.reply(201,{'Id':container_id,'Warnings':[]})
            elif self.path.endswith('/start'):
                self.reply(204)
            else:
                self.reply(404,{'message':'unexpected synthetic path'})
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Daemon)
    serving=threading.Thread(target=server.serve_forever,daemon=True)
    serving.start()
    def factory(**kwargs):
        timeout=kwargs.get('timeout',DEFAULT_TIMEOUT_SECONDS)
        timeouts.append(timeout)
        return docker.DockerClient(base_url='http://127.0.0.1:'+str(server.server_port),version='1.45',timeout=timeout)
    monkeypatch.setattr(system.docker,'from_env',factory)
    try:
        started=time.monotonic()
        if action == 'update':
            result=await system.updates_run(system.UpdateRunRequest(ref='main'))
        else:
            result=await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
        assert time.monotonic()-started >= 3
        assert result.job_id
        assert timeouts == [2,DEFAULT_TIMEOUT_SECONDS]
        assert sum('/containers/create' in path for path in paths) == 1
        assert sum(path.endswith('/start') for path in paths) == 1
        assert sum(path.endswith('/info') for path in paths) == 2
    finally:
        server.shutdown();server.server_close();serving.join(2)
        for thread in threads:
            thread.join(4)
        assert not serving.is_alive() and all(not thread.is_alive() for thread in threads)


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['update','rollback'])
@pytest.mark.parametrize('write_number', [1,2])
async def test_reservation_and_daemon_fsync_do_not_block_other_reads(tmp_path, monkeypatch, adequate_capacity, action, write_number):
    import asyncio
    import threading
    system, run, source = runner_probe_setup(tmp_path, monkeypatch)
    client=SimpleNamespace(info=lambda:{'ID':DAEMON},containers=SimpleNamespace(run=run),close=lambda:None)
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    entered, release=threading.Event(),threading.Event()
    writes, progressed=[],[]
    original=system._write_update_job_marker
    def write(job_id,value):
        writes.append(value['status'])
        if len(writes)==write_number:
            entered.set();progressed.append(release.wait(0.5))
        original(job_id,value)
    monkeypatch.setattr(system,'_write_update_job_marker',write)
    async def read():
        while not entered.is_set():
            await asyncio.sleep(0)
        assert isinstance((await system.updates_history()).jobs,list)
        release.set()
    task=asyncio.create_task(read())
    try:
        if action=='update':
            await system.updates_run(system.UpdateRunRequest(ref='main'))
        else:
            await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
        await asyncio.wait_for(task,1)
        assert progressed==[True]
        run.assert_called_once()
    finally:
        release.set();await asyncio.gather(task,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('write_number', [1,2])
async def test_cancellation_during_fsync_drains_the_write_under_lease_without_late_launch(tmp_path, monkeypatch, adequate_capacity, write_number):
    import asyncio
    import threading
    system, run, _=runner_probe_setup(tmp_path, monkeypatch)
    client=SimpleNamespace(info=lambda:{'ID':DAEMON},containers=SimpleNamespace(run=run),close=lambda:None)
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    entered=asyncio.Event();release=threading.Event();loop=asyncio.get_running_loop()
    writes=[];original=system._write_update_job_marker
    def write(job_id,value):
        writes.append(value['status'])
        if len(writes)==write_number:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(2)
        original(job_id,value)
    monkeypatch.setattr(system,'_write_update_job_marker',write)
    request=asyncio.create_task(system.updates_run(system.UpdateRunRequest(ref='main')))
    try:
        await asyncio.wait_for(entered.wait(),1)
        request.cancel();await asyncio.sleep(0)
        assert not request.done()
        with pytest.raises(control.Blocked):
            with control.file_lock(tmp_path/'.agent/updates/control.lock','held'):
                pass
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await request
        run.assert_not_called()
        assert system._find_active_update_job()['recorded_status']=='starting'
    finally:
        release.set();await asyncio.gather(request,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["update", "rollback"])
async def test_uncertain_runner_creation_does_not_release_the_durable_reservation(tmp_path, monkeypatch, action, adequate_capacity):
    from api import system
    from fastapi import HTTPException
    monkeypatch.setenv('PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(tmp_path))
    monkeypatch.setattr(system, '_docker_sock_host_path_from_admin_ui_container', lambda: '/synthetic/docker.sock')
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'd' * 40)
    monkeypatch.setattr(system, '_ensure_updater_image_for_ref', lambda *args, **kwargs: 'synthetic-updater')
    launched = []
    def timeout(*args, **kwargs):
        launched.append(kwargs['environment']['AAVA_UPDATE_JOB_ID'])
        raise TimeoutError('Synthetic reply lost after runner creation')
    client = SimpleNamespace(info=lambda: {'ID': DAEMON}, containers=SimpleNamespace(run=timeout))
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: client)
    if action == 'rollback':
        import subprocess
        subprocess.run(["git", "init", "-b", "synthetic-old"], cwd=tmp_path, check=True, capture_output=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "--allow-empty", "-m", "baseline"], cwd=tmp_path, check=True, capture_output=True)
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
        jobs = tmp_path / '.agent/updates/jobs'
        jobs.mkdir(parents=True)
        source = 'e' * 32
        (jobs / (source + '.json')).write_text(json.dumps({
            'job_id': source, 'status': 'failed', 'include_ui': True,
            'pre_update_branch': 'synthetic-old', 'pre_update_sha': sha,
            'plan': {'services_rebuild': ['ai_engine']},
            'backup_dir_rel': '.agent/update-backups/' + source,
            'update_cli_host': False,
        }))
        async def submit():
            return await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
    else:
        async def submit():
            return await system.updates_run(system.UpdateRunRequest(ref='main', local_changes='retain'))
    with pytest.raises(HTTPException) as caught:
        await submit()
    assert caught.value.status_code == 503
    assert launched[0] in caught.value.detail
    saved = json.loads((tmp_path / '.agent/updates/jobs' / (launched[0] + '.json')).read_text())
    assert saved['status'] == 'starting'
    assert system._find_active_update_job()['job_id'] == launched[0]
    with pytest.raises(HTTPException) as blocked:
        await submit()
    assert blocked.value.status_code == 409
    assert len(launched) == 1


@pytest.mark.parametrize('recorded', ['stale', 'unknown', 'unrecognized'])
def test_ambiguous_journal_never_releases_a_web_reservation(setup, monkeypatch, recorded):
    from api import system
    root, path, job, _ = setup
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    job['status'] = recorded
    path.write_text(json.dumps(job))
    assert system._find_active_update_job()['job_id'] == JOB
    with pytest.raises(control.Blocked, match='identify an interrupted update'):
        cancel(setup)

def starting_reservation(setup, *, age=720, kind=None):
    root, path, job, client = setup
    job.clear()
    job.update(job_id=JOB, status="starting", repo_root=str(root),
               started_at="2026-01-01T00:00:00Z")
    if kind:
        job["type"] = kind
    path.write_text(json.dumps(job))
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


@pytest.mark.parametrize("kind", [None, "rollback"])
def test_quiet_starting_reservation_can_be_cancelled_on_first_install(setup, kind):
    path = starting_reservation(setup, kind=kind)
    (path.parent.parent / "update.lock").unlink()
    result = cancel(setup)
    assert result["status"] == "cancelled"
    assert "backup_dir_rel" not in result
    assert cancel(setup) == result


@pytest.mark.parametrize("activity", ["state", "log", "heartbeat", "future_start"])
def test_recent_starting_job_activity_refuses(setup, activity):
    path = starting_reservation(setup)
    if activity == "state":
        path.touch()
    elif activity == "log":
        path.with_suffix(".log").touch()
    else:
        job = setup[2]
        job["heartbeat_at" if activity == "heartbeat" else "started_at"] = "2099-01-01T00:00:00Z"
        path.write_text(json.dumps(job))
        stamp = time.time() - 720
        os.utime(path, (stamp, stamp))
    with pytest.raises(control.Blocked, match="10 minutes"):
        cancel(setup)
    assert json.loads(path.read_text())["status"] == "starting"


def test_starting_job_log_appears_during_docker_check(setup):
    path = starting_reservation(setup)
    client = setup[3]
    original = client.containers.list
    def activity(**kwargs):
        path.with_suffix(".log").touch()
        return original(**kwargs)
    client.containers.list = activity
    with pytest.raises(control.Blocked, match="10 minutes|changed"):
        cancel(setup)
    assert json.loads(path.read_text())["status"] == "starting"

@pytest.mark.parametrize("kind", ["log_symlink", "partial_write", "lock_held", "runner_present"])
def test_starting_job_keeps_reservation_with_unresolved_local_evidence(setup, kind):
    root, path, job, client = setup
    starting_reservation(setup)
    if kind == "lock_held":
        with control.file_lock(path.parent.parent / "update.lock", "occupied"):
            with pytest.raises(control.Blocked, match="using this installation"):
                cancel(setup)
    else:
        if kind == "log_symlink":
            path.with_suffix(".log").symlink_to(path)
        elif kind == "partial_write":
            path.with_suffix(".json.tmp").touch()
        else:
            client.containers.list = lambda **kwargs: [SimpleNamespace(attrs={
                "Name": "/aava-update-" + JOB[:12], "State": {"Status": "exited"}})]
        with pytest.raises(control.Blocked):
            cancel(setup)
    assert json.loads(path.read_text()) == job


@pytest.fixture(autouse=True)
def isolated_resource_policy(monkeypatch):
    """Isolate synthetic lifecycle tests from resource probes tested separately."""
    from services import update_preflight
    monkeypatch.setattr(update_preflight, "_probe", lambda *args, **kwargs: {})
    monkeypatch.setattr(update_preflight, "_measurement_key", lambda *args: None)


@pytest.fixture(autouse=True)
def _legacy_update_target_transport(monkeypatch):
    """These lifecycle tests target 7.x; major preparation has separate end-to-end coverage."""
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'e' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="7.7.6")')


@pytest.fixture(autouse=True)
def _legacy_update_target_transport(monkeypatch):
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'e' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="7.7.7")')
