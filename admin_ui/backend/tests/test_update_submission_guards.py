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
    monkeypatch.setattr(system.docker, "from_env", lambda: SimpleNamespace(containers=SimpleNamespace(run=run)))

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
        assert run.call_count == 1
        assert run.call_args.kwargs["environment"]["AAVA_UPDATE_MODE"] == "run"
        assert marker.call_count == 1
        image.assert_called_once()
    else:
        with pytest.raises(HTTPException) as failure:
            await system.updates_run(body)
        assert failure.value.status_code == 500
        expected = "synthetic timeout" if outcome == "timeout" else "unrelated synthetic" if outcome == "ordinary-error" else "use host CLI recovery"
        assert expected in str(failure.value.detail)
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
