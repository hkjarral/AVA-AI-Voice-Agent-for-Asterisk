import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BACKEND_ROOT))

from api import system  # noqa: E402


def _labels(service="ai_engine", files=None):
    return {
        "com.docker.compose.project": "asterisk-ai-voice-agent",
        "com.docker.compose.service": service,
        "com.docker.compose.project.working_dir": "/srv/aava",
        "com.docker.compose.project.config_files": ",".join(
            files or ["/srv/aava/docker-compose.yml"]
        ),
    }


@pytest.fixture(autouse=True)
def local_project(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / ".env").write_text("FIXTURE_ONLY=yes\n")

    def synthetic_stack(client, host_root, project_root):
        files = ["/srv/aava/docker-compose.yml"]
        if (tmp_path / "docker-compose.override.yml").exists():
            files.append("/srv/aava/docker-compose.override.yml")
        return _labels("admin_ui", files)

    monkeypatch.setattr(system, "_compose_stack_labels", synthetic_stack)


@pytest.mark.asyncio
async def test_updater_preparation_failure_does_not_touch_service():
    previous = MagicMock(status="running", id="old-container")
    previous.attrs = {
        "Config": {"Labels": _labels(), "Image": "fixture/engine:latest", "Env": []},
        "Image": "sha256:" + "1" * 64,
    }
    client = MagicMock()
    client.containers.list.return_value = []
    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system,
        "_ensure_updater_image_for_ref",
        side_effect=HTTPException(500, "build context unreadable"),
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system, "_find_compose_service_container", return_value=previous
    ), patch.object(
        system, "_run_updater_ephemeral"
    ) as dispatch:
        with pytest.raises(HTTPException) as exc:
            await system._recreate_via_compose("ai_engine", health_check=False)
    assert exc.value.detail == "build context unreadable"
    dispatch.assert_not_called()
    previous.image.tag.assert_not_called()
    previous.stop.assert_not_called()


@pytest.mark.asyncio
async def test_compose_failure_keeps_still_running_service_available():
    previous = MagicMock()
    previous.status = "running"
    previous.attrs = {
        "Config": {
            "Image": "asterisk-ai-voice-agent-ai-engine:latest",
            "Labels": _labels(),
        }
    }
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    client = MagicMock()
    client.containers.list.return_value = []
    client.images.remove.return_value = None

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system, "_find_compose_service_container", return_value=previous
    ), patch.object(
        system, "_run_updater_ephemeral", return_value=(1, "compose rejected config")
    ):
        result = await system._recreate_via_compose("ai_engine", health_check=False)

    assert result["service_available"] is True
    assert result["recovery_status"] == "not_needed"
    previous.stop.assert_not_called()
    previous.remove.assert_not_called()


@pytest.mark.asyncio
async def test_digest_only_previous_image_aborts_before_compose():
    previous = MagicMock()
    previous.status = "running"
    previous.attrs = {"Config": {"Labels": _labels()}}
    previous.image.id = "sha256:abcdef123456"
    client = MagicMock()
    client.containers.list.return_value = []

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system, "_find_compose_service_container", return_value=previous
    ), patch.object(
        system, "_run_updater_ephemeral"
    ) as run_updater:
        with pytest.raises(HTTPException) as exc:
            await system._recreate_via_compose("ai_engine", health_check=False)

    assert exc.value.status_code == 409
    assert "no restorable tag" in exc.value.detail["message"]
    assert __import__("shlex").split(exc.value.detail["inspection_command"])[-3:] == [
        "docker",
        "context",
        "ls",
    ]
    assert "--force-recreate" not in exc.value.detail["inspection_command"]
    assert "image" in exc.value.detail["remediation"]
    previous.image.tag.assert_not_called()
    run_updater.assert_not_called()


@pytest.mark.asyncio
async def test_rollback_tag_cleanup_failure_does_not_hide_success():
    previous = MagicMock()
    previous.status = "running"
    previous.id = "old-container"
    previous.attrs = {"Config": {"Image": "aava-ai-engine:latest", "Labels": _labels()}}
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    replacement = MagicMock()
    replacement.status = "running"
    replacement.id = "new-container"
    client = MagicMock()
    client.containers.list.return_value = []
    client.images.remove.side_effect = RuntimeError("cleanup failed")

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system,
        "_find_compose_service_container",
        side_effect=[previous, replacement, replacement],
    ), patch.object(
        system, "_run_updater_ephemeral", return_value=(0, "service recreated")
    ):
        result = await system._recreate_via_compose("ai_engine", health_check=False)

    assert result["status"] == "success"
    assert result["service_available"] is True
    client.images.remove.assert_called_once()


@pytest.mark.asyncio
async def test_compose_failure_restores_previous_image_when_service_disappears(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    previous = MagicMock()
    previous.status = "running"
    previous.attrs = {
        "Config": {
            "Image": "asterisk-ai-voice-agent-ai-engine:latest",
            "Labels": _labels(),
        }
    }
    previous.attrs["Config"]["Env"] = [
        "OPENAI_API_KEY=old-secret",
        "TOKEN=ab$cd",
        "TZ=UTC",
    ]
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    recovered = MagicMock()
    recovered.attrs = {
        "Image": previous.attrs["Image"],
        "Config": {
            "Labels": dict(previous.attrs["Config"].get("Labels", {})),
            "Env": list(previous.attrs["Config"].get("Env", [])),
        },
    }
    recovered.status = "running"
    rollback_image = MagicMock()
    rollback_image.tag.return_value = True
    client = MagicMock()
    client.containers.list.return_value = []
    client.images.get.return_value = rollback_image

    captured_recovery_environment = []
    updater_calls = 0

    def run_updater(*args, **kwargs):
        nonlocal updater_calls
        updater_calls += 1
        if updater_calls == 1:
            return 1, "replacement failed after stop"
        override_paths = list((tmp_path / ".agent" / "recreate-recovery").glob("*.yml"))
        assert len(override_paths) == 1
        override = system.yaml.safe_load(override_paths[0].read_text(encoding="utf-8"))
        captured_recovery_environment.extend(
            override["services"]["ai_engine"]["environment"]
        )
        return 0, "previous image restored"

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system,
        "_find_compose_service_container",
        side_effect=[previous, None, recovered],
    ), patch.object(
        system,
        "_run_updater_ephemeral",
        side_effect=run_updater,
    ) as run_updater:
        result = await system._recreate_via_compose("ai_engine", health_check=False)

    assert result["service_available"] is True
    assert result["recovery_status"] == "recovered"
    assert run_updater.call_count == 2
    rollback_image.tag.assert_called_once_with(
        "asterisk-ai-voice-agent-ai-engine", tag="latest", force=True
    )
    # Compose reduces $$ to a literal $, so the restored container receives the
    # original TOKEN=ab$cd rather than interpolating $cd from the host.
    assert "TOKEN=ab$$cd" in captured_recovery_environment
    assert list((tmp_path / ".agent" / "recreate-recovery").glob("*.yml")) == []
    previous.stop.assert_not_called()
    previous.remove.assert_not_called()


def test_runtime_data_and_secrets_are_excluded_from_root_build_context():
    dockerignore = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert "data/" in dockerignore.splitlines()
    assert "secrets/" in dockerignore.splitlines()
    assert ".agent/" in dockerignore.splitlines()
    assert "**/node_modules/" in dockerignore.splitlines()


def test_admin_image_packages_shared_config_apply_policy():
    compose = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (PROJECT_ROOT / "admin_ui" / "Dockerfile").read_text(encoding="utf-8")

    assert "context: ." in compose
    assert "dockerfile: admin_ui/Dockerfile" in compose
    assert "COPY src/config_apply.py ./config_apply.py" in dockerfile


def test_recovery_uses_previous_gpu_topology(tmp_path):
    (tmp_path / "docker-compose.gpu.yml").touch()

    flags = system._compose_recovery_files(
        "local_ai_server",
        _labels(
            "local_ai_server",
            ["/srv/aava/docker-compose.yml", "/srv/aava/docker-compose.gpu.yml"],
        ),
        str(tmp_path),
        "/srv/aava",
    )[0]

    assert flags == "-f docker-compose.yml -f docker-compose.gpu.yml"


def test_recovery_does_not_use_new_gpu_setting_for_previous_cpu_service(tmp_path):
    (tmp_path / "docker-compose.gpu.yml").touch()

    flags = system._compose_recovery_files(
        "local_ai_server", _labels("local_ai_server"), str(tmp_path), "/srv/aava"
    )[0]

    assert flags == "-f docker-compose.yml"


@pytest.mark.parametrize(
    "files",
    [
        ["docker-compose.yml", "docker-compose.override.yml"],
        ["docker-compose.yml", "docker-compose.override.yml", "docker-compose.gpu.yml"],
        ["docker-compose.yml", "reviewed/custom settings.yml"],
    ],
)
def test_recovery_preserves_inspected_file_order_including_custom_override(
    tmp_path, files
):
    import shlex

    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("services: {}\n")
    flags = system._compose_recovery_files(
        "ai_engine",
        _labels(files=["/srv/aava/" + name for name in files]),
        str(tmp_path),
        "/srv/aava",
    )[0]
    assert shlex.split(flags) == [item for name in files for item in ["-f", name]]


@pytest.mark.parametrize(
    "fault",
    [
        "missing_labels",
        "wrong_project",
        "wrong_service",
        "wrong_workdir",
        "outside",
        "deleted",
        "symlink",
        "duplicate",
        "fifo",
    ],
)
def test_unrecoverable_file_binding_refuses_before_replacement(tmp_path, fault):
    labels = _labels()
    if fault == "missing_labels":
        labels = {}
    elif fault == "wrong_project":
        labels["com.docker.compose.project"] = "invalid project"
    elif fault == "wrong_service":
        labels["com.docker.compose.service"] = "other"
    elif fault == "wrong_workdir":
        labels["com.docker.compose.project.working_dir"] = "/other"
    elif fault == "outside":
        labels["com.docker.compose.project.config_files"] = "/srv/aava/../unrelated.yml"
    elif fault == "deleted":
        (tmp_path / "docker-compose.yml").unlink()
    elif fault == "symlink":
        (tmp_path / "docker-compose.yml").unlink()
        (tmp_path / "docker-compose.yml").symlink_to("reviewed.yml")
        (tmp_path / "reviewed.yml").write_text("services: {}")
    elif fault == "duplicate":
        labels[
            "com.docker.compose.project.config_files"
        ] += ",/srv/aava/docker-compose.yml"
    elif fault == "fifo":
        import os

        (tmp_path / "docker-compose.yml").unlink()
        os.mkfifo(tmp_path / "docker-compose.yml")
    with pytest.raises(HTTPException):
        system._compose_recovery_files("ai_engine", labels, str(tmp_path), "/srv/aava")[
            0
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files",
    [
        ["docker-compose.yml", "docker-compose.override.yml"],
        ["docker-compose.yml", "docker-compose.gpu.yml"],
        [
            "docker-compose.yml",
            "docker-compose.override.yml",
            "reviewed/custom settings.yml",
        ],
    ],
)
async def test_actual_start_failure_recovers_exact_inspected_order_and_prior_environment(
    tmp_path, files
):
    import shlex
    from unittest.mock import AsyncMock

    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("services: {}\n")
    previous = MagicMock(status="running", id="old-container")
    previous.attrs = {
        "Config": {
            "Image": "fixture/engine:latest",
            "Labels": _labels(files=["/srv/aava/" + name for name in files]),
            "Env": ["TOKEN=original$literal", "GPU_AVAILABLE=false"],
        }
    }
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    replacement = MagicMock(status="exited", id="new-container")
    recovered = MagicMock(status="running", id="recovered-container")
    recovered.attrs = {
        "Image": previous.attrs["Image"],
        "Config": {
            "Labels": dict(previous.attrs["Config"].get("Labels", {})),
            "Env": list(previous.attrs["Config"].get("Env", [])),
        },
    }
    client = MagicMock()
    client.containers.list.return_value = []
    client.images.get.return_value.tag.return_value = True
    calls = []

    def execute(*args, **kwargs):
        command = shlex.split(kwargs["command"])
        calls.append(command)
        start = command.index("compose") + 1
        end = command.index("-p")
        expected = [value for name in files for value in ["-f", name]]
        assert command[start:end][: len(expected)] == expected
        if len(calls) == 2:
            assert command[start:end][len(expected)] == "-f"
            override = list((tmp_path / ".agent/recreate-recovery").glob("*.yml"))
            payload = system.yaml.safe_load(override[0].read_text())
            assert payload["services"]["ai_engine"]["environment"] == [
                "TOKEN=original$$literal",
                "GPU_AVAILABLE=false",
            ]
        return (
            (1, "synthetic start failure")
            if len(calls) == 1
            else (0, "synthetic command accepted")
        )

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system,
        "_find_compose_service_container",
        side_effect=[previous, replacement, recovered],
    ), patch.object(
        system, "_run_updater_ephemeral", side_effect=execute
    ), patch.object(
        system, "_poll_health", new=AsyncMock(return_value="timeout")
    ):
        result = await system._recreate_via_compose("ai_engine")
    assert result["recovery_status"] == "recovered" and len(calls) == 2
    assert previous.stop.call_count == previous.remove.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["missing_labels", "drift_before_dispatch", "deleted_before_dispatch"]
)
async def test_actual_recreate_refuses_unrecoverable_binding_before_replacement(
    tmp_path, fault
):
    previous = MagicMock(status="running", id="old-container")
    previous.attrs = {
        "Config": {
            "Image": "fixture/engine:latest",
            "Labels": {} if fault == "missing_labels" else _labels(),
            "Env": ["FIXTURE=yes"],
        }
    }

    def tag(*args, **kwargs):
        if fault == "drift_before_dispatch":
            (tmp_path / "docker-compose.yml").write_text("services: {changed: {}}\n")
        elif fault == "deleted_before_dispatch":
            (tmp_path / "docker-compose.yml").unlink()
        return True

    previous.image.tag.side_effect = tag
    client = MagicMock()
    client.containers.list.return_value = []
    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system, "_find_compose_service_container", return_value=previous
    ), patch.object(
        system, "_run_updater_ephemeral"
    ) as execute:
        with pytest.raises(HTTPException) as caught:
            await system._recreate_via_compose("ai_engine", health_check=False)
    assert caught.value.status_code == 409
    execute.assert_not_called()
    previous.stop.assert_not_called()
    previous.remove.assert_not_called()


@pytest.mark.asyncio
async def test_deleted_override_after_failed_replacement_never_falls_back_to_base(
    tmp_path,
):
    override = tmp_path / "docker-compose.override.yml"
    override.write_text("services: {}\n")
    previous = MagicMock(status="running", id="old-container")
    previous.attrs = {
        "Config": {
            "Image": "fixture/engine:latest",
            "Labels": _labels(
                files=[
                    "/srv/aava/docker-compose.yml",
                    "/srv/aava/docker-compose.override.yml",
                ]
            ),
            "Env": ["FIXTURE=yes"],
        }
    }
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    client = MagicMock()
    client.containers.list.return_value = []

    def execute(*args, **kwargs):
        override.unlink()
        return 1, "synthetic-private-key-canary"

    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system, "_find_compose_service_container", side_effect=[previous, None]
    ), patch.object(
        system, "_run_updater_ephemeral", side_effect=execute
    ) as run:
        result = await system._recreate_via_compose("ai_engine", health_check=False)
    assert run.call_count == 1
    assert result["recovery_status"] == "failed"
    assert result["service_available"] is False
    assert result["settings_pending"] is None
    assert not result.get("host_command")
    assert __import__("shlex").split(result["inspection_command"])[-3:] == [
        "docker",
        "context",
        "ls",
    ]
    assert "--force-recreate" not in result["inspection_command"]
    assert "synthetic-private-key-canary" not in __import__("json").dumps(result)
    assert "missing or unreadable" in result["recovery_reason"]
    client.images.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("inventory", ["absent", "ambiguous", "unavailable"])
async def test_authoritative_absence_preserves_normal_start_but_not_ambiguous_lookup(
    tmp_path, inventory
):
    (tmp_path / "docker-compose.override.yml").write_text("services: {}\n")
    client = MagicMock()
    client.containers.list.return_value = []
    client.containers.get.side_effect = system.docker.errors.NotFound(
        "synthetic absent"
    )
    if inventory == "absent":
        client.containers.list.return_value = []
    elif inventory == "ambiguous":
        collision = MagicMock()
        collision.name = "ai_engine"
        collision.attrs = {
            "Config": {
                "Labels": {
                    "com.docker.compose.service": "ai_engine",
                    "com.docker.compose.project": "unrelated",
                }
            }
        }
        client.containers.list.return_value = [collision]
    else:
        client.containers.list.side_effect = RuntimeError("synthetic unavailable")
    replacement = MagicMock(status="running", id="new-container")
    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system,
        "_find_compose_service_container",
        side_effect=[None, replacement, replacement],
    ), patch.object(
        system, "_run_updater_ephemeral", return_value=(0, "synthetic start")
    ) as execute:
        if inventory == "absent":
            result = await system._recreate_via_compose("ai_engine", health_check=False)
            assert result["status"] == "success"
            assert (
                "-f docker-compose.yml -f docker-compose.override.yml"
                in execute.call_args.kwargs["command"]
            )
        else:
            with pytest.raises(HTTPException) as caught:
                await system._recreate_via_compose("ai_engine", health_check=False)
            assert caught.value.status_code == 409
            execute.assert_not_called()


def test_targeted_lookup_ignores_other_project_with_different_container_name():
    client = MagicMock()
    client.containers.list.return_value = []
    client.containers.get.side_effect = system.docker.errors.NotFound(
        "synthetic absent"
    )
    # Docker performs exact label filtering: unrelated retained versions never
    # enter the result, regardless of the daemon's total container count.
    client.containers.list.return_value = []
    assert (
        system._find_compose_service_container(
            client, "ai_engine", project="asterisk-ai-voice-agent"
        )
        is None
    )
    client.containers.list.assert_called_once_with(
        all=True,
        filters={
            "label": [
                "com.docker.compose.project=asterisk-ai-voice-agent",
                "com.docker.compose.service=ai_engine",
            ]
        },
    )


def test_absent_selection_ignores_distinct_retained_project(tmp_path):
    client = MagicMock()
    client.containers.list.return_value = []
    client.containers.get.side_effect = system.docker.errors.NotFound(
        "synthetic absent"
    )

    def filtered(*, all, filters):
        assert filters == {
            "label": [
                "com.docker.compose.project=asterisk-ai-voice-agent",
                "com.docker.compose.service=ai_engine",
            ]
        }
        return []

    client.containers.list.side_effect = filtered
    labels = system._compose_labels_for_absent_service(
        client, "ai_engine", str(tmp_path), "/srv/aava"
    )
    assert (
        labels["com.docker.compose.project.config_files"]
        == "/srv/aava/docker-compose.yml"
    )


@pytest.mark.parametrize("old_gpu,new_gpu", [(False, True), (True, False)])
def test_standard_forward_gpu_toggle_keeps_override_and_original_recovery_set(
    tmp_path, monkeypatch, old_gpu, new_gpu
):
    import shlex

    for name in ["docker-compose.override.yml", "docker-compose.gpu.yml"]:
        (tmp_path / name).write_text("services: {}\n")
    files = ["/srv/aava/docker-compose.yml", "/srv/aava/docker-compose.override.yml"]
    if old_gpu:
        files.append("/srv/aava/docker-compose.gpu.yml")
    labels = _labels("local_ai_server", files)
    (tmp_path / ".env").write_text(
        "GPU_AVAILABLE=" + ("true" if new_gpu else "false") + "\n"
    )
    flags, _ = system._compose_recreate_files(
        "local_ai_server", labels, str(tmp_path), "/srv/aava"
    )
    forward = ["docker-compose.yml", "docker-compose.override.yml"] + (
        ["docker-compose.gpu.yml"] if new_gpu else []
    )
    assert shlex.split(flags) == [item for name in forward for item in ["-f", name]]
    prior = system._compose_recovery_files(
        "local_ai_server", labels, str(tmp_path), "/srv/aava"
    )[0]
    assert shlex.split(prior) == [
        item for name in files for item in ["-f", name.removeprefix("/srv/aava/")]
    ]


def test_marked_recovered_container_uses_stable_files_after_secret_override_deleted(
    tmp_path,
):
    import json

    (tmp_path / "docker-compose.override.yml").write_text("services: {}\n")
    base = ["/srv/aava/docker-compose.yml", "/srv/aava/docker-compose.override.yml"]
    transient = ".agent/recreate-recovery/recreate-fixture12.yml"
    labels = _labels(files=base + ["/srv/aava/" + transient])
    labels["org.ava.recreate-recovery"] = json.dumps(
        {
            "version": 1,
            "service": "ai_engine",
            "transient": transient,
            "base_files": base,
        }
    )
    flags, _ = system._compose_recovery_files(
        "ai_engine", labels, str(tmp_path), "/srv/aava"
    )
    assert flags == "-f docker-compose.yml -f docker-compose.override.yml"


@pytest.mark.parametrize(
    "fault", ["unmarked", "wrong_service", "wrong_order", "outside"]
)
def test_ambiguous_recovery_provenance_never_selects_deleted_or_environment_override(
    tmp_path, fault
):
    import json

    base = ["/srv/aava/docker-compose.yml"]
    transient = ".agent/recreate-recovery/recreate-fixture12.yml"
    labels = _labels(files=base + ["/srv/aava/" + transient])
    proof = {
        "version": 1,
        "service": "ai_engine",
        "transient": transient,
        "base_files": base,
    }
    if fault == "wrong_service":
        proof["service"] = "local_ai_server"
    elif fault == "wrong_order":
        proof["base_files"] = ["/srv/aava/other.yml"]
    elif fault == "outside":
        proof["transient"] = "../private.yml"
    if fault != "unmarked":
        labels["org.ava.recreate-recovery"] = json.dumps(proof)
    with pytest.raises(HTTPException):
        system._compose_recovery_files("ai_engine", labels, str(tmp_path), "/srv/aava")


@pytest.mark.asyncio
async def test_failure_recovery_then_new_environment_change_uses_no_old_secret_file(
    tmp_path,
):
    import json
    import shlex
    from unittest.mock import AsyncMock

    (tmp_path / "docker-compose.override.yml").write_text("services: {}\n")
    (tmp_path / ".env").write_text("TOKEN=operator-new-value\n")
    base = ["/srv/aava/docker-compose.yml", "/srv/aava/docker-compose.override.yml"]
    previous = MagicMock(status="running", id="first-container")
    previous.attrs = {
        "Config": {
            "Image": "fixture/engine:latest",
            "Labels": _labels(files=base),
            "Env": ["TOKEN=previous$literal"],
        }
    }
    previous.image.id = "sha256:" + "1" * 64
    previous.attrs["Image"] = previous.image.id
    previous.image.tag.return_value = True
    failed = MagicMock(status="exited", id="unhealthy-container")
    recovered = MagicMock(status="running", id="recovered-container")
    recovered.attrs = {
        "Image": previous.attrs["Image"],
        "Config": {
            "Labels": dict(previous.attrs["Config"].get("Labels", {})),
            "Env": list(previous.attrs["Config"].get("Env", [])),
        },
    }
    recovered.image.tag.return_value = True
    client = MagicMock()
    client.containers.list.return_value = []
    client.images.get.return_value.tag.return_value = True
    calls = []
    secret_paths = []

    def execute(*args, **kwargs):
        command = shlex.split(kwargs["command"])
        calls.append(command)
        if len(calls) == 2:
            overrides = list((tmp_path / ".agent/recreate-recovery").glob("*.yml"))
            assert len(overrides) == 1
            secret_paths.extend(overrides)
            payload = system.yaml.safe_load(overrides[0].read_text())["services"][
                "ai_engine"
            ]
            assert payload["environment"] == ["TOKEN=previous$$literal"]
            proof = json.loads(payload["labels"]["org.ava.recreate-recovery"])
            assert set(proof) == {"version", "service", "base_files", "transient"}
            assert "TOKEN" not in json.dumps(proof) and proof["base_files"] == base
            recovered.attrs = {
                "Image": previous.attrs["Image"],
                "Config": {
                    "Image": "fixture/engine:latest",
                    "Env": ["TOKEN=previous$literal"],
                    "Labels": dict(
                        _labels(files=base + ["/srv/aava/" + proof["transient"]]),
                        **payload["labels"]
                    ),
                },
            }
        return (
            (1, "synthetic start failure")
            if len(calls) == 1
            else (0, "synthetic command accepted")
        )

    common = [
        patch.object(
            system,
            "_project_host_root_from_admin_ui_container",
            return_value="/srv/aava",
        ),
        patch.object(system, "_current_project_head_sha", return_value="abc123"),
        patch.object(
            system, "_ensure_updater_image_for_ref", return_value="updater:test"
        ),
        patch.object(system.docker, "from_env", return_value=client),
    ]
    from contextlib import ExitStack

    with ExitStack() as stack:
        for item in common:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(
                system,
                "_find_compose_service_container",
                side_effect=[previous, failed, recovered],
            )
        )
        stack.enter_context(
            patch.object(system, "_run_updater_ephemeral", side_effect=execute)
        )
        stack.enter_context(
            patch.object(system, "_poll_health", new=AsyncMock(return_value="timeout"))
        )
        result = await system._recreate_via_compose("ai_engine")
    assert result["recovery_status"] == "recovered"
    assert secret_paths and all(not path.exists() for path in secret_paths)
    (tmp_path / ".env").write_text("TOKEN=operator-next-value\n")
    next_container = MagicMock(status="running", id="next-container")
    with patch.object(
        system, "_project_host_root_from_admin_ui_container", return_value="/srv/aava"
    ), patch.object(
        system, "_current_project_head_sha", return_value="abc123"
    ), patch.object(
        system, "_ensure_updater_image_for_ref", return_value="updater:test"
    ), patch.object(
        system.docker, "from_env", return_value=client
    ), patch.object(
        system,
        "_find_compose_service_container",
        side_effect=[recovered, next_container, next_container],
    ), patch.object(
        system, "_run_updater_ephemeral", side_effect=execute
    ):
        result = await system._recreate_via_compose("ai_engine", health_check=False)
    assert result["status"] == "success" and len(calls) == 3
    index = calls[2].index("compose") + 1
    end = calls[2].index("-p")
    assert calls[2][index:end] == [
        "-f",
        "docker-compose.yml",
        "-f",
        "docker-compose.override.yml",
        "--env-file",
        ".env",
    ]
    assert "operator-next-value" in (tmp_path / ".env").read_text()
    assert all(not path.exists() for path in secret_paths)
