"""Exercise the normal run's real foreground plan before reserving a job."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from api import system


OWNERSHIP_ERROR = (
    "ERR: checkout owner UID 1000 differs from Git metadata owner UID 0 "
    "at /synthetic/project/.git/index; use host CLI recovery"
)


def setup_submission(monkeypatch, tmp_path):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/synthetic.sock")
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "b" * 40)
    marker = Mock(wraps=system._write_update_job_marker)
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    image = Mock(return_value="synthetic:runner")
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    run = Mock()
    monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: SimpleNamespace(
        info=lambda: {"ID": "synthetic-daemon"}, containers=SimpleNamespace(run=run, list=lambda **kwargs: [])))

    async def idle():
        return {"active_calls": 0, "reachable": True}

    monkeypatch.setattr(system, "_check_active_calls", idle)
    return marker, image, run


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["git-owner", "state-owner", "timeout", "ordinary-error", "accepted"])
async def test_normal_run_checks_real_plan_before_uuid_or_job(monkeypatch, tmp_path, outcome):
    marker, image, run = setup_submission(monkeypatch, tmp_path)
    jobs = tmp_path / ".agent/updates/jobs"
    allocated = Mock(wraps=system.uuid.uuid4)
    monkeypatch.setattr(system.uuid, "uuid4", allocated)
    calls = []

    def foreground(root, **kwargs):
        assert root == str(tmp_path)
        assert kwargs["env"]["AAVA_UPDATE_MODE"] == "plan"
        assert kwargs["env"]["AAVA_UPDATE_REF"] == "v7.7.6"
        assert kwargs["env"]["AAVA_UPDATE_RESOLVED_SHA"] == "e" * 40
        assert kwargs["timeout_sec"] == 120
        assert kwargs["capture_stderr"] is False
        assert not allocated.called
        assert not list(jobs.glob("*.json"))
        calls.append(kwargs)
        if outcome == "accepted":
            return 0, json.dumps({"services_rebuild": ["ai_engine"], "services_restart": []})
        if outcome == "timeout":
            return 124, "[updater] Wait failed: synthetic timeout"
        if outcome == "ordinary-error":
            return 2, "ERR: unrelated synthetic helper failure"
        diagnostic = OWNERSHIP_ERROR.replace("Git metadata", "updater state") if outcome == "state-owner" else OWNERSHIP_ERROR
        return 2, diagnostic + "\n"

    monkeypatch.setattr(system, "_run_updater_ephemeral", foreground)
    body = system.UpdateRunRequest(ref="v7.7.6", include_ui=True, checkout=False, update_cli_host=False)
    if outcome == "accepted":
        result = await system.updates_run(body)
        saved = json.loads((jobs / (result.job_id + ".json")).read_text())
        assert saved["status"] == "starting"
        assert saved["runner_daemon_id"] == "synthetic-daemon"
        assert run.call_count == 1
        assert run.call_args.kwargs["environment"]["AAVA_UPDATE_MODE"] == "run"
        assert marker.called
        image.assert_called_once()
    else:
        with pytest.raises(HTTPException) as failure:
            await system.updates_run(body)
        assert failure.value.status_code == 500
        detail = str(failure.value.detail)
        if outcome in {"timeout", "ordinary-error"}:
            assert "The update source could not be checked." in detail
            assert "synthetic timeout" not in detail
            assert "unrelated synthetic" not in detail
            assert "Recovery (run these commands in a host SSH shell):" in detail
        else:
            assert "use host CLI recovery" in detail
        allocated.assert_not_called()
        marker.assert_not_called()
        image.assert_not_called()
        run.assert_not_called()
        assert not list(jobs.glob("*.json"))
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["starting", "running"])
async def test_existing_job_blocks_before_foreground_plan(monkeypatch, tmp_path, status):
    marker, image, run = setup_submission(monkeypatch, tmp_path)
    monkeypatch.setattr(system, "_find_active_update_job", lambda: {"job_id": "a" * 32, "status": status})
    foreground = Mock()
    monkeypatch.setattr(system, "_run_updater_ephemeral", foreground)
    allocated = Mock(wraps=system.uuid.uuid4)
    monkeypatch.setattr(system.uuid, "uuid4", allocated)
    with pytest.raises(HTTPException) as failure:
        await system.updates_run(system.UpdateRunRequest(ref="v7.7.6"))
    assert failure.value.status_code == 409
    foreground.assert_not_called()
    allocated.assert_not_called()
    marker.assert_not_called()
    image.assert_not_called()
    run.assert_not_called()


@pytest.mark.asyncio
async def test_cancelled_foreground_request_never_reserves_or_launches(monkeypatch, tmp_path):
    marker, image, run = setup_submission(monkeypatch, tmp_path)
    started = asyncio.Event()

    async def waiting_plan(**kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(system, "updates_plan", waiting_plan)
    request = asyncio.create_task(system.updates_run(system.UpdateRunRequest(ref="v7.7.6")))
    await asyncio.wait_for(started.wait(), timeout=1)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request
    marker.assert_not_called()
    image.assert_not_called()
    run.assert_not_called()


@pytest.mark.parametrize('kind', ['Git metadata', 'updater state'])
def test_ownership_plan_refusal_preserves_only_the_exact_guard_line(kind):
    exact = OWNERSHIP_ERROR.replace('Git metadata', kind)
    detail = system._update_plan_failure_detail(host_root='/synthetic/project', ref='v7.7.6',
        include_ui=True, checkout=False, updater_output='earlier output\r\n' + exact + '\r\ntrailer')
    assert detail == exact


@pytest.mark.parametrize('output', [
    'ERR: unrelated failure', 'prefix ' + OWNERSHIP_ERROR, OWNERSHIP_ERROR + ' extra',
    OWNERSHIP_ERROR.replace('Git metadata', 'tracked file'),
])
def test_ordinary_plan_failure_keeps_recovery_guidance_without_raw_diagnostics(output):
    detail = system._update_plan_failure_detail(host_root='/synthetic/project', ref='v7.7.6',
        include_ui=True, checkout=False, updater_output=output)
    assert detail.startswith('Failed to compute update plan.')
    assert output not in detail
    assert "The update source could not be checked." in detail
    assert "Recovery (run these commands in a host SSH shell):" in detail
    assert "AGENT_VERSION=v7.7.6" in detail
    assert "--checkout=false --include-ui=true" in detail


@pytest.mark.parametrize('other_action', ['update', 'rollback'])
@pytest.mark.parametrize('lost_reply', [False, True])
def test_two_api_processes_cannot_duplicate_a_submission_or_lost_launch_intent(monkeypatch, tmp_path, other_action, lost_reply):
    import multiprocessing
    context = multiprocessing.get_context('fork')
    preparing, release = context.Event(), context.Event()
    first_result, first_write = context.Pipe(duplex=False)
    other_result, other_write = context.Pipe(duplex=False)
    setup_submission(monkeypatch, tmp_path)
    jobs_dir = tmp_path / '.agent/updates/jobs'
    if other_action == 'rollback':
        jobs_dir.mkdir(parents=True)
        (jobs_dir / ('e' * 32 + '.json')).write_text(json.dumps({
            'job_id': 'e' * 32, 'status': 'failed', 'include_ui': True,
            'pre_update_branch': 'synthetic-old', 'backup_dir_rel': '.agent/update-backups/' + 'e' * 32,
        }))

    def plan(root, **kwargs):
        preparing.set()
        if not release.wait(5):
            raise RuntimeError('synthetic test synchronization timed out')
        return 0, json.dumps({'services_rebuild': ['ai_engine'], 'services_restart': []})

    def runner(*args, **kwargs):
        if lost_reply:
            raise TimeoutError('synthetic Docker reply lost after creating runner')

    monkeypatch.setattr(system, '_run_updater_ephemeral', plan)
    monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: SimpleNamespace(
        info=lambda: {'ID': 'synthetic-daemon'}, containers=SimpleNamespace(run=runner, list=lambda **kwargs: [])))

    def request(action, output):
        try:
            if action == 'update':
                result = asyncio.run(system.updates_run(system.UpdateRunRequest(ref='v7.7.6')))
            else:
                result = asyncio.run(system.updates_rollback(system.UpdateRollbackRequest(from_job_id='e' * 32)))
            output.send(('accepted', result.job_id))
        except HTTPException as error:
            output.send((error.status_code, str(error.detail)))
        finally:
            output.close()

    first = context.Process(target=request, args=('update', first_write))
    other = context.Process(target=request, args=(other_action, other_write))
    first.start()
    try:
        assert preparing.wait(5)
        assert all(json.loads(path.read_text())['status'] == 'failed' for path in jobs_dir.glob('*.json'))
        if lost_reply:
            # The first API process has gone away, releasing its kernel lease;
            # the next API process must still honor its durable unknown intent.
            release.set()
            assert first_result.poll(5)
            assert first_result.recv()[0] == 503
            first.join(5)
            assert first.exitcode == 0
        other.start()
        assert other_result.poll(5)
        assert other_result.recv()[0] == 409
        other.join(5)
        assert other.exitcode == 0
        release.set()
        if not lost_reply:
            assert first_result.poll(5)
            assert first_result.recv()[0] == 'accepted'
            first.join(5)
            assert first.exitcode == 0
        jobs = [path for path in jobs_dir.glob('*.json') if path.stem != 'e' * 32]
        assert len(jobs) == 1
        assert json.loads(jobs[0].read_text())['status'] == 'starting'
    finally:
        release.set()
        for child in (first, other):
            if child.pid is not None:
                child.join(5)
                if child.is_alive():
                    child.terminate()
                    child.join(5)
        first_result.close()
        other_result.close()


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
