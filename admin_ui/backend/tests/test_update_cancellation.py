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
    await ready.wait()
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
    monkeypatch.setattr(update_preflight, "check", lambda *args: None)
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
    monkeypatch.setattr(system.docker, 'from_env', lambda: docker)
    response = await system.updates_run(system.UpdateRunRequest(ref='main', local_changes='retain'))
    assert launched == [response.job_id]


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
    monkeypatch.setattr(system.docker, 'from_env', lambda: client)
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
