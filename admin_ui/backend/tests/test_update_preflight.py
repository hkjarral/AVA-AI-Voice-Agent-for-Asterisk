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

    def refuse(*args, **kwargs):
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


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["restart", "local_ai_rebuild"])
async def test_non_update_operations_build_uncached_helper_without_update_policy(monkeypatch, tmp_path, operation):
    from unittest.mock import AsyncMock, MagicMock
    from api import local_ai

    client = MagicMock()
    client.images.get.side_effect = RuntimeError("uncached")
    helper = MagicMock()
    helper.wait.return_value = {"StatusCode": 0}
    helper.logs.return_value = b"built"
    client.containers.run.return_value = helper
    previous = MagicMock(id="old", status="running")
    previous.attrs = {"Config": {"Image": "engine:previous", "Env": []}}
    previous.image.tag.return_value = True
    replacement = MagicMock(id="new", status="running")
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system.docker, "from_env", lambda: client)
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/sock")
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)
    monkeypatch.setattr(system, "_find_compose_service_container", Mock(side_effect=[previous, replacement, replacement]))
    policy = Mock(side_effect=HTTPException(409, "Docker 20.10; update refused"))
    monkeypatch.setattr(update_preflight, "check", policy)
    build = Mock(return_value=(0, "built"))
    monkeypatch.setattr(system, "_run_docker_with_updater_status", build)
    if operation == "restart":
        # Synthetic native stack authority is independent of the shared updater
        # builder's Web-only resource policy; Compose ownership has its own suite.
        binding = {"service":"ai_engine", "host_root":str(tmp_path), "project_root":str(tmp_path),
                   "project":"synthetic", "files":"-f docker-compose.yml", "environment":"", "labels":{}, "container":None, "_client":client}
        monkeypatch.setattr(system, "_compose_operation_binding", lambda *a: binding)
        monkeypatch.setattr(system, "_compose_service_command", lambda *a, **kw: "synthetic-compose")
        monkeypatch.setattr(system, "_verify_compose_operation_binding", lambda *a: None)
        monkeypatch.setattr(system, "_compose_recovery_files", lambda *a: ("-f docker-compose.yml", ()))
        monkeypatch.setattr(system, "_compose_recreate_files", lambda *a: ("-f docker-compose.yml", ()))
        monkeypatch.setattr(system, "_compose_environment_files", lambda *a: ("", ()))
        monkeypatch.setattr(system, "_find_compose_service_container", Mock(return_value=replacement))
        result = await system._recreate_via_compose("ai_engine", health_check=False)
        assert result["status"] == "success"
    else:
        binding = {"service":"local_ai_server", "host_root":str(tmp_path)}
        monkeypatch.setattr(system, "_compose_operation_binding", lambda *a: binding)
        monkeypatch.setattr(system, "_compose_service_command", lambda *a, **kw: "synthetic-compose")
        monkeypatch.setattr(local_ai, "_read_env_values", lambda *a: {})
        monkeypatch.setattr(local_ai, "_update_env_file", lambda *a: None)
        monkeypatch.setattr(local_ai, "_disk_build_preflight", lambda *a, **kw: (True, None))
        monkeypatch.setattr(system, "_recreate_via_compose", AsyncMock())
        result = await local_ai.rebuild_local_ai_server(local_ai.RebuildRequest(include_faster_whisper=True))
        assert result.success, result.message
        system._recreate_via_compose.assert_awaited_once_with("local_ai_server", binding=binding)
    build.assert_called_once()
    policy.assert_not_called()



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


@pytest.mark.asyncio
@pytest.mark.parametrize("ref", ["main", "v7.7.6"])
async def test_preview_refuses_before_uncached_helper_pull_or_build(monkeypatch, ref):
    """Update admission covers both helper sources without restricting shared builders."""
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/install")
    monkeypatch.setattr(update_preflight, "preview", Mock(side_effect=HTTPException(
        409, "This preview predicts that the update would be refused. Docker 20.10 is installed.")))
    image = Mock()
    runner = Mock()
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    monkeypatch.setattr(system, "_run_updater_ephemeral", runner)
    with pytest.raises(HTTPException, match="update would be refused"):
        await system.updates_plan(ref=ref)
    runner.assert_not_called()
    image.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["mount", "label", "other", "docker_error"])
async def test_rollback_local_ai_identity_and_docker_error_fail_closed(monkeypatch, tmp_path, identity):
    from unittest.mock import MagicMock
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/sock")
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)
    client = MagicMock()
    attrs = {"Mounts": [], "Config": {"Labels": {}}}
    if identity == "mount":
        attrs["Mounts"] = [{"Source": str(tmp_path)}]
    if identity == "label":
        attrs["Config"]["Labels"]["com.docker.compose.project.working_dir"] = str(tmp_path)
    if identity == "docker_error":
        client.containers.list.side_effect = RuntimeError("Docker unavailable")
    else:
        client.containers.list.return_value = [SimpleNamespace(attrs=attrs)]
    monkeypatch.setattr(system.docker, "from_env", lambda **kw: client)
    jobs = tmp_path / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    source = "b" * 32
    (jobs / (source + ".json")).write_text(json.dumps({"job_id": source}))
    checks = []
    def check(root, services=None):
        checks.append(services)
        if services is not None:
            raise HTTPException(409, "synthetic capacity refusal")
    monkeypatch.setattr(update_preflight, "check", check)
    marker = Mock()
    monkeypatch.setattr(system, "_write_update_job_marker", marker)
    with pytest.raises(HTTPException) as failure:
        await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
    assert failure.value.status_code == 409
    if identity == "docker_error":
        assert "previous version's images" in failure.value.detail
        assert "Check the Docker connection on Home" in failure.value.detail
        assert checks == [None]
    else:
        expected = ["ai_engine"] + (["local_ai_server"] if identity in {"mount", "label"} else [])
        assert checks == [None, expected]
    client.close.assert_called_once()
    marker.assert_not_called()


@pytest.fixture(autouse=True)
def _legacy_update_target_transport(monkeypatch):
    """These lifecycle tests target 7.x; major preparation has separate end-to-end coverage."""
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'e' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="7.7.6")')


def test_adapter_passes_only_exact_commits_and_internal_phase(monkeypatch):
    calls=[]
    def fake(args,**kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0,stdout='{"ok":true,"measured":{"warnings":[]}}')
    monkeypatch.setattr(update_preflight.subprocess,'run',fake)
    update_preflight.check('/host/install',source_commit='a'*40,target_commit='b'*40)
    assert calls[0][-4:]==['--source-commit','a'*40,'--target-commit','b'*40]
    assert '--phase' not in calls[0]
    update_preflight.check('/host/install',preliminary=True)
    assert calls[1][-2:]==['--phase','preliminary']
    with pytest.raises(HTTPException):
        update_preflight.check('/host/install',target_commit='release/7.7')
    assert len(calls)==2
