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
