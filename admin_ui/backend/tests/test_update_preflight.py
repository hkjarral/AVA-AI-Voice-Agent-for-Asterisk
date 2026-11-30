import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from api import system
from services import update_preflight


def test_adapter_uses_shipped_script_current_python_and_closed_timeout(monkeypatch):
    import sys

    monkeypatch.delenv("PROJECT_ROOT", raising=False)

    def fake(args, **kwargs):
        assert args[0] == sys.executable
        assert args[1].endswith("/cli/internal/updatepreflight/probe.py")
        assert kwargs["timeout"] == 65
        assert kwargs["env"]["AAVA_PREFLIGHT_WEB"] == "1"
        return SimpleNamespace(returncode=0, stdout='{"ok":true,"measured":{}}')

    monkeypatch.setattr(update_preflight.subprocess, "run", fake)
    assert update_preflight.check("/install", ["ai_engine"]) == {}


def test_refusal_is_normal_actionable_error(monkeypatch):
    monkeypatch.setattr(
        update_preflight.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=2,
            stdout=json.dumps(
                {"ok": False, "detail": "available 1 GiB; required 8 GiB"}
            ),
        ),
    )
    with pytest.raises(HTTPException) as e:
        update_preflight.check("/install")
    assert e.value.status_code == 409
    assert "refused before it started" in e.value.detail
    assert "available 1" in e.value.detail


@pytest.mark.asyncio
async def test_run_exact_refusal_before_reservation_or_image_build(monkeypatch):
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: "/install"
    )
    monkeypatch.setattr(
        system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/sock"
    )
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)

    async def plan(**kwargs):
        return SimpleNamespace(plan={"services_rebuild": ["ai_engine"]})

    monkeypatch.setattr(system, "updates_plan", plan)

    def refuse(*args):
        raise HTTPException(409, "available 1 GiB; required 8 GiB")

    monkeypatch.setattr(update_preflight, "check", refuse)
    marker = Mock()
    image = Mock()
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    with pytest.raises(HTTPException, match="409"):
        await system.updates_run(system.UpdateRunRequest())
    marker.assert_not_called()
    image.assert_not_called()


def test_updater_bootstrap_refuses_before_build_or_context_materialization(monkeypatch):
    class Images:
        def get(self, tag):
            raise RuntimeError("uncached")

    monkeypatch.setattr(
        system.docker, "from_env", lambda: SimpleNamespace(images=Images())
    )

    def refuse(*a):
        raise HTTPException(409, "available 1; required 2")

    monkeypatch.setattr(update_preflight, "check", refuse)
    build = Mock()
    archive = Mock()
    monkeypatch.setattr(system, "_run_docker_with_updater_status", build)
    monkeypatch.setattr(system, "_materialize_git_archive_context", archive)
    with pytest.raises(HTTPException) as e:
        system._ensure_updater_image_for_sha("/install", "updater:test")
    assert e.value.status_code == 409
    build.assert_not_called()
    archive.assert_not_called()


def test_packaged_policy_exists_independently_of_checkout():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "admin_ui/Dockerfile").read_text()
    assert (
        "COPY cli/internal/updatepreflight/probe.py /usr/local/lib/aava-update-preflight.py"
        in dockerfile
    )
    module = (root / "admin_ui/backend/services/update_preflight.py").read_text()
    assert (
        "Path('/usr/local/lib/aava-update-preflight.py')" in module
        or 'Path("/usr/local/lib/aava-update-preflight.py")' in module
    )


@pytest.mark.asyncio
async def test_prelease_hook_uses_shared_spool_and_capacity_policy(monkeypatch):
    calls = []
    monkeypatch.setattr(
        system,
        "_project_host_root_from_admin_ui_container",
        lambda: "/verified-install",
    )
    monkeypatch.setattr(update_preflight, "check", lambda *args: calls.append(args))
    await system._update_submission_preflight()
    assert calls == [("/verified-install",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["plan", "run", "rollback"])
@pytest.mark.parametrize("version", ["20.10.24", None])
async def test_web_version_refusal_blocks_preview_run_and_rollback_before_work(monkeypatch, tmp_path, operation, version):
    """Exercise normal API admission, preserving the shared guard for each path."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "web_version_policy", Path(__file__).resolve().parents[3] / "cli/internal/updatepreflight/probe.py"
    )
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    with pytest.raises(probe.Refusal) as refusal:
        probe.require_web_version({"ServerVersion": version})
    detail = str(refusal.value)
    monkeypatch.setattr(update_preflight.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=2, stdout=json.dumps({"ok": False, "detail": detail})))
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)
    marker, image, runner = Mock(), Mock(), Mock()
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    monkeypatch.setattr(system, "_run_updater_ephemeral", runner)
    update_preflight.invalidate()
    with pytest.raises(HTTPException) as failure:
        if operation == "plan":
            await system.updates_plan()
        elif operation == "run":
            await system.updates_run(system.UpdateRunRequest())
        else:
            await system.updates_rollback(system.UpdateRollbackRequest(from_job_id="b" * 32))
    assert failure.value.status_code == 409
    assert "Web updates and rollback require Docker 23 or later" in failure.value.detail
    assert ("20.10.24" if version else "could not verify") in failure.value.detail
    marker.assert_not_called()
    image.assert_not_called()
    runner.assert_not_called()
    assert not (tmp_path / ".agent").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("plan,prior,expected", [
    ({"services_rebuild": ["local_ai_server"]}, [], ["local_ai_server"]),
    ({"services_rebuild": ["admin_ui", "ai_engine"]}, [], ["ai_engine"]),
    ({"services_restart": ["ai_engine"]}, [], []),
    ({}, [], ["ai_engine"]),
    ({}, ["local_ai_server"], ["ai_engine", "local_ai_server"]),
])
async def test_rollback_rechecks_saved_exact_build_set_before_new_job(monkeypatch, tmp_path, plan, prior, expected):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/synthetic.sock")
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)
    monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: SimpleNamespace(
        containers=SimpleNamespace(list=lambda **kw: [])))
    jobs = tmp_path / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    source = "b" * 32
    (jobs / (source + ".json")).write_text(json.dumps({
        "job_id": source, "plan": plan, "pre_update_running_services": prior}))
    checks = []
    def check(root, services=None):
        checks.append(services)
        if services is not None:
            raise HTTPException(409, "synthetic capacity refusal")
    monkeypatch.setattr(update_preflight, "check", check)
    marker = Mock()
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    with pytest.raises(HTTPException, match="synthetic capacity refusal"):
        await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
    assert checks == [None, expected]
    marker.assert_not_called()
