"""Trace the real submission -> foreground plan chain before job reservation."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from api import system
from services import update_preflight
from test_update_build_retry import fixture as retry_fixture, plan_for


GUARD_ERROR = ('ERR: checkout owner UID 1000 differs from Git metadata owner UID 0 '
               'at /synthetic/project/.git/index; use host CLI recovery\n')
IMAGE = "sha256:" + "e" * 64
STATE_ERROR = GUARD_ERROR.replace("Git metadata", "updater state").replace(".git/index", ".agent/updates")

CASES = [(False, "refused", "plan", error) for error in [GUARD_ERROR, STATE_ERROR]]
CASES += [(False, outcome, "plan", GUARD_ERROR) for outcome in ["timeout", "accepted"]]
CASES += [(True, "refused", stage, error) for stage in ["retry_check", "plan"]
          for error in [GUARD_ERROR, STATE_ERROR]]
CASES += [(True, outcome, stage, GUARD_ERROR) for stage in ["retry_check", "plan"]
          for outcome in ["timeout", "ordinary_failure"]]
CASES += [(True, "accepted", "plan", GUARD_ERROR)]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry,outcome,stage,diagnostic", CASES)
async def test_actual_run_foreground_plan_precedes_job_reservation(
    monkeypatch, tmp_path, retry, outcome, stage, diagnostic
):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/synthetic.sock")
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "b" * 40)
    monkeypatch.setattr(system, "_find_active_update_job", lambda: None)
    monkeypatch.setattr(update_preflight, "check", lambda *a, **kw: {})
    monkeypatch.setattr(update_preflight, "preview", lambda *a, **kw: {})
    body = system.UpdateRunRequest(ref="v8.0.0", update_cli_host=False)
    expected_plan = {"services_rebuild": ["ai_engine"], "services_restart": [], "dirty": False}
    if retry:
        from services import update_build_retry
        _, _, binding, _ = retry_fixture(tmp_path)
        body = system.UpdateRunRequest(ref="main", checkout=False, local_changes="abort",
                                       update_cli_host=False, retry=binding)
        expected_plan = plan_for(binding)
        monkeypatch.setattr(update_build_retry, "require_remote_target", lambda *a: None)
        monkeypatch.setattr(system, "_ensure_updater_image_for_sha", lambda *a, **kw: IMAGE)
        monkeypatch.setattr(system, "_pin_retry_runner_image", lambda image: image)
    jobs = tmp_path / ".agent/updates/jobs"
    pending = tmp_path / ".agent/updates/pending-docker.json"
    previous_jobs = {p.name: p.read_bytes() for p in jobs.glob("*.json")}
    previous_pending = pending.read_bytes() if pending.exists() else None
    calls = []

    def foreground(root, **kwargs):
        assert root == str(tmp_path)
        assert kwargs["env"]["AAVA_UPDATE_MODE"] == "plan"
        calls.append(kwargs)
        if "command" in kwargs:  # Existing retry binding check, not a new guard.
            assert retry and "update-retry-check" in kwargs["command"]
            assert kwargs["timeout_sec"] == 30
            if stage != "retry_check":
                return 0, ""
        else:
            assert kwargs["timeout_sec"] == 120  # Existing full-plan timeout remains unchanged.
            assert kwargs["capture_stderr"] is False  # Actual adapter retains failed stderr.
            assert kwargs["prepared_image"] == (IMAGE if retry else None)
            assert kwargs["prefer_pull_ref"] == (None if retry else "v8.0.0")
        assert not list(jobs.glob("*.json")) or retry
        if outcome == "refused":
            return 2, "synthetic surrounding output\n" + diagnostic + "unrelated synthetic payload\n"
        if outcome == "timeout":
            return 124, "[updater] Wait failed: synthetic timeout"
        if outcome == "ordinary_failure":
            return 2, "ERR: unrelated synthetic helper failure"
        return 0, json.dumps(expected_plan)

    # Keep updates_plan and updates_run themselves intact. Only the actual Docker
    # execution boundary and unrelated capacity/remote observations are controlled.
    monkeypatch.setattr(system, "_run_updater_ephemeral", foreground)

    async def idle():
        return {"active_calls": 0, "reachable": True}

    monkeypatch.setattr(system, "_check_active_calls", idle)
    marker = Mock(wraps=system._write_update_job_marker)
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    image = Mock(return_value=IMAGE)
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    start = Mock()
    run = Mock()
    create = Mock(return_value=SimpleNamespace(attrs={"Image": IMAGE}, start=start))
    monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: SimpleNamespace(
        info=lambda: {"ID": "synthetic-daemon"}, containers=SimpleNamespace(run=run, create=create)))
    if outcome == "accepted":
        response = await system.updates_run(body)
        assert len(response.job_id) == 32
        saved = json.loads((jobs / (response.job_id + ".json")).read_text())
        assert saved["status"] == "starting"
        assert saved["runner_daemon_id"] == "synthetic-daemon"
        assert marker.called
        assert run.call_count == (0 if retry else 1)
        assert create.call_count == (1 if retry else 0)
        assert start.call_count == (1 if retry else 0)
        launched = create if retry else run
        assert launched.call_args.kwargs["environment"]["AAVA_UPDATE_MODE"] == "run"
    else:
        with pytest.raises(HTTPException) as failure:
            await system.updates_run(body)
        assert failure.value.status_code == (409 if retry else 500)
        detail = str(failure.value.detail)
        if retry:
            if outcome == "refused":
                assert detail == diagnostic.strip()
                assert "synthetic surrounding" not in detail
                assert "unrelated synthetic payload" not in detail
            else:
                expected = ("The prepared runner cannot verify this exact failed-build retry. "
                            "Use host recovery or a new normal update preview." if stage == "retry_check" else
                            "Retry preview no longer matches the failed build. No checkout or application build "
                            "was started; use a new normal update preview.")
                assert detail == expected
        else:
            assert (diagnostic.strip() if outcome == "refused" else "Failed to compute update plan") in detail
        marker.assert_not_called()
        image.assert_not_called()
        run.assert_not_called()
        create.assert_not_called()
        assert {p.name: p.read_bytes() for p in jobs.glob("*.json")} == previous_jobs
    assert len(calls) == (2 if retry and stage == "plan" else 1)
    assert (pending.read_bytes() if pending.exists() else None) == previous_pending


@pytest.mark.parametrize("text", [
    "prefix " + GUARD_ERROR, " " + GUARD_ERROR, GUARD_ERROR.rstrip() + " extra",
    GUARD_ERROR.replace("ERR:", "WARN:"), GUARD_ERROR.replace("metadata", "data"),
    GUARD_ERROR.replace("UID 1000", "UID owner"), GUARD_ERROR.replace("at /", "near /"),
    "ERR: unrelated failure", "", None,
])
def test_retry_ownership_extractor_rejects_unrelated_or_partial_lines(text):
    assert system._update_ownership_refusal_line(text) is None


@pytest.mark.parametrize("line", [GUARD_ERROR, STATE_ERROR])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_retry_ownership_extractor_returns_only_the_exact_line(line, newline):
    exact = line.strip()
    assert system._update_ownership_refusal_line("other output" + newline + exact + newline + "trailer") == exact


@pytest.fixture(autouse=True)
def exact_8_to_8_target(monkeypatch):
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'b' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *args: b'app=FastAPI(version="8.0.0")')
    monkeypatch.setattr(upgrade_prep_gate, 'source_version', lambda *args: '8.0.0')
