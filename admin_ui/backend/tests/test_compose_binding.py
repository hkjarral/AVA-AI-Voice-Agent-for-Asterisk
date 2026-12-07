"""Bound Admin Compose configuration: local synthetic files, never a daemon."""

import json
import os
from pathlib import Path
import shlex
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from api import system


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery_image_matches", [True, False])
async def test_readiness_recovery_resolves_same_real_network_volume_and_environment(
    tmp_path, monkeypatch, recovery_image_matches
):
    binary = Path(
        "/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose"
    )
    if not binary.is_file():
        pytest.skip("local offline Compose config binary unavailable")
    project = tmp_path / "operator project"
    project.mkdir()
    (project / "docker-compose.yml").write_text(
        "services:\n  ai_engine:\n    image: invented/engine:offline\n"
    )
    (project / "docker-compose.override.yml").write_text(
        "services:\n  ai_engine:\n    network_mode: none\n    volumes:\n      - private_state:/fixture\n    environment:\n      EXTRA_FIXTURE: retained\nvolumes:\n  private_state:\n    name: invented_private\n"
    )
    (project / "operator.env").write_text("FIXTURE_ONLY=yes\n")
    labels = {
        "com.docker.compose.project": "operator",
        "com.docker.compose.service": "ai_engine",
        "com.docker.compose.project.working_dir": str(project),
        "com.docker.compose.project.config_files": str(project / "docker-compose.yml")
        + ","
        + str(project / "docker-compose.override.yml"),
        "com.docker.compose.project.environment_file": str(project / "operator.env"),
    }
    files, signatures = system._compose_recovery_files(
        "ai_engine", labels, str(project), str(project)
    )
    environment, env_signatures = system._compose_environment_files(
        "ai_engine", labels, str(project), str(project)
    )
    previous = MagicMock(status="running", id="old-container")
    old_id = "sha256:" + "1" * 64
    previous.image.id = old_id
    previous.image.tag.return_value = True
    previous.attrs = {
        "Image": old_id,
        "Config": {
            "Image": "invented/engine:offline",
            "Env": ["EXTRA_FIXTURE=retained"],
            "Labels": labels,
        },
    }
    replacement = MagicMock(status="running", id="new-container")
    recovered = MagicMock(status="running", id="recovered-container")
    client = MagicMock()
    # Current Admin's real SDK endpoint and exact host binds prove inspection authority.
    client.api = system.docker.APIClient(
        base_url="unix:///var/run/docker.sock", version="1.41"
    )
    admin = MagicMock(id="bound-admin")
    admin.attrs = {
        "State": {"Running": True},
        "Mounts": [
            {"Type": "bind", "Source": str(project), "Destination": str(project)},
            {
                "Type": "bind",
                "Source": "/run/user/501/docker.sock",
                "Destination": "/var/run/docker.sock",
            },
        ],
    }

    def get_admin(name):
        if name == "admin_ui":
            return admin
        raise system.docker.errors.NotFound("invented missing")

    client.containers.get.side_effect = get_admin
    client.images.get.return_value.tag.return_value = True
    binding = {
        "host_root": str(project),
        "project_root": str(project),
        "service": "ai_engine",
        "project": "operator",
        "labels": labels,
        "files": files,
        "environment": environment,
        "signatures": signatures,
        "environment_signatures": env_signatures,
        "container": previous,
        "_client": client,
    }
    resolved = []
    private_paths = []
    config = tmp_path / "empty-docker-config"
    config.mkdir()

    def dispatch(root, **kwargs):
        words = shlex.split(kwargs["command"])
        index = words.index("compose")
        end = words.index("up", index)
        assert root == str(project) and "--force-recreate" in words
        env = dict(
            os.environ,
            DOCKER_HOST="unix:///private/tmp/nonexistent-fixture.sock",
            DOCKER_CONFIG=str(config),
        )
        for key in tuple(env):
            if key.startswith("COMPOSE_") or key in {
                "DOCKER_CONTEXT",
                "DOCKER_TLS_VERIFY",
                "DOCKER_CERT_PATH",
            }:
                env.pop(key, None)
        result = subprocess.run(
            [str(binary), *words[index + 1 : end], "config", "--format", "json"],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stderr
        model = json.loads(result.stdout)
        resolved.append(model)
        if len(resolved) == 2:
            paths = list((project / ".agent/recreate-recovery").glob("*.yml"))
            assert len(paths) == 1
            private_paths.extend(paths)
            actual_labels = dict(labels)
            actual_labels["com.docker.compose.project.config_files"] = ",".join(
                str(project / words[i + 1])
                for i in range(index + 1, end)
                if words[i] == "-f"
            )
            actual_labels.update(model["services"]["ai_engine"].get("labels") or {})
            recovered.attrs = {
                "Image": old_id if recovery_image_matches else "sha256:" + "2" * 64,
                "Config": {
                    "Labels": actual_labels,
                    "Env": [
                        key + "=" + str(value)
                        for key, value in model["services"]["ai_engine"][
                            "environment"
                        ].items()
                    ],
                },
            }
        return 0, "synthetic-private-value-must-not-leak"

    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "a" * 40)
    monkeypatch.setattr(
        system,
        "_ensure_updater_image_for_ref",
        lambda *args, **kwargs: "updater:synthetic",
    )
    monkeypatch.setattr(
        system,
        "_find_compose_service_container",
        MagicMock(side_effect=[replacement, replacement, recovered]),
    )
    monkeypatch.setattr(system, "_run_updater_ephemeral", dispatch)
    monkeypatch.setattr(system, "_poll_health", AsyncMock(return_value="unhealthy"))
    result = await system._recreate_via_compose("ai_engine", binding=binding)
    assert result["status"] == "warning" and result["success"] is False
    assert result["recovery_status"] == (
        "recovered" if recovery_image_matches else "failed"
    )
    assert result["service_available"] is recovery_image_matches
    assert len(resolved) == 2
    for model in resolved:
        service = model["services"]["ai_engine"]
        assert service["network_mode"] == "none"
        assert service["environment"]["EXTRA_FIXTURE"] == "retained"
        assert service["volumes"][0]["source"] == "private_state"
        assert model["volumes"]["private_state"]["name"] == "invented_private"
        assert model["name"] == "operator"
    assert result["settings_pending"] is True
    assert "undo" in result["remediation"].lower()
    inspection = shlex.split(result["inspection_command"])
    assert inspection[inspection.index("--env-file") + 1] == str(
        project / "operator.env"
    )
    assert str(project / "docker-compose.override.yml") in inspection
    assert (
        inspection[inspection.index("--host") + 1] == "unix:///run/user/501/docker.sock"
    )
    assert "up" not in shlex.split(result["inspection_command"])
    assert "--force-recreate" not in result["inspection_command"]
    assert not result.get("host_command")
    assert all(not path.exists() for path in private_paths)
    assert "settings were not changed" not in result["message"].lower()
    assert "synthetic-private-value-must-not-leak" not in json.dumps(result)


@pytest.fixture
def stack(tmp_path, monkeypatch):
    from types import SimpleNamespace

    project = tmp_path / "project"
    project.mkdir()
    (project / "docker-compose.yml").write_text("services: {}\n")
    (project / "operator.env").write_text("CUSTOM_MEDIA_SECRET=synthetic-canary\n")

    def labels(service):
        return {
            "com.docker.compose.project": "operator",
            "com.docker.compose.service": service,
            "com.docker.compose.project.working_dir": str(project),
            "com.docker.compose.project.config_files": str(
                project / "docker-compose.yml"
            ),
            "com.docker.compose.project.environment_file": str(
                project / "operator.env"
            ),
        }

    def container(service):
        row = SimpleNamespace(
            id=service, status="running", name=service, reload=lambda: None
        )
        row.attrs = {
            "Config": {
                "Labels": labels(service),
                "Image": "invented/engine:offline",
                "Env": [],
            },
            "State": {"Running": True},
            "Mounts": [],
        }
        return row

    admin = container("admin_ui")
    engine = container("ai_engine")
    admin.attrs["Mounts"] = [
        {
            "Type": "bind",
            "Source": str(project),
            "Destination": str(project),
            "RW": True,
        }
    ]
    rows = {"admin_ui": admin, "ai_engine": engine}

    def get(name):
        if name not in rows:
            raise system.docker.errors.NotFound("synthetic absent")
        return rows[name]

    def listed(*, all, filters):
        terms = filters["label"]
        terms = [terms] if isinstance(terms, str) else terms
        return [row for row in rows.values() if all_labels(row, terms)]

    def all_labels(row, terms):
        return all(
            row.attrs["Config"]["Labels"].get(term.split("=", 1)[0])
            == term.split("=", 1)[1]
            for term in terms
        )

    client = SimpleNamespace(containers=SimpleNamespace(get=get, list=listed))
    monkeypatch.setenv("PROJECT_ROOT", str(project))
    monkeypatch.delenv("HOSTNAME", raising=False)
    monkeypatch.delenv("AAVA_ADMIN_UI_CONTAINER_NAME", raising=False)
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(project)
    )
    monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: client)
    return project, rows, client


def test_real_binding_uses_stack_project_and_selected_environment(stack):
    project, rows, client = stack
    binding = system._compose_operation_binding("ai_engine")
    assert binding["project"] == "operator"
    assert binding["files"] == "-f docker-compose.yml"
    assert binding["environment"] == "--env-file operator.env"
    assert "synthetic-canary" not in system._compose_host_command(binding)
    command = system._compose_service_command(
        "ai_engine", build=False, recreate=True, binding=binding
    )
    assert "-p operator" in command and "--env-file operator.env" in command
    assert "asterisk-ai-voice-agent" not in command


def test_absent_service_inherits_current_sibling_files_and_env(stack):
    project, rows, client = stack
    (project / "custom.yml").write_text("services: {}\n")
    rows["admin_ui"].attrs["Config"]["Labels"][
        "com.docker.compose.project.config_files"
    ] += "," + str(project / "custom.yml")
    del rows["ai_engine"]
    binding = system._compose_operation_binding("ai_engine")
    assert binding["files"] == "-f docker-compose.yml -f custom.yml"
    assert (
        binding["project"] == "operator"
        and binding["environment"] == "--env-file operator.env"
    )


@pytest.mark.parametrize(
    "fault",
    [
        "missing_env",
        "outside_env",
        "writable_data",
        "custom_writable_bind",
        "foreign_service",
        "different_group_files",
    ],
)
def test_binding_refuses_unsafe_sources_before_dispatch(stack, fault):
    project, rows, client = stack
    if fault == "missing_env":
        (project / "operator.env").unlink()
    elif fault == "outside_env":
        rows["ai_engine"].attrs["Config"]["Labels"][
            "com.docker.compose.project.environment_file"
        ] = "/invented/outside.env"
    elif fault == "foreign_service":
        rows["ai_engine"].attrs["Config"]["Labels"][
            "com.docker.compose.project"
        ] = "foreign"
    else:
        directory = project / ("data" if fault == "writable_data" else "policy")
        directory.mkdir()
        selected = directory / "custom.yml"
        selected.write_text("services: {}\n")
        rows["ai_engine"].attrs["Config"]["Labels"][
            "com.docker.compose.project.config_files"
        ] = str(selected)
        if fault == "custom_writable_bind":
            rows["ai_engine"].attrs["Mounts"] = [
                {
                    "Type": "bind",
                    "Source": str(directory),
                    "Destination": "/fixture",
                    "RW": True,
                }
            ]
    with pytest.raises(HTTPException) as caught:
        system._compose_operation_binding(
            None if fault == "different_group_files" else "ai_engine"
        )
    assert caught.value.status_code == 409
    assert "host" in caught.value.detail.lower()
    assert "synthetic-canary" not in caught.value.detail


def test_runner_rechecks_bytes_and_working_directory_before_any_docker_command(
    stack, tmp_path
):
    project, rows, client = stack
    binding = system._compose_operation_binding("ai_engine")
    command = system._compose_service_command("ai_engine", build=False, binding=binding)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "should-not-exist"
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ntouch "$MARKER"\n')
    docker.chmod(0o700)
    env = dict(
        os.environ,
        PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
        MARKER=str(marker),
        PROJECT_ROOT=str(project),
    )
    result = subprocess.run(
        ["bash", "-c", command], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert marker.exists()
    marker.unlink()
    (project / "operator.env").write_text("CHANGED=yes\n")
    result = subprocess.run(
        ["bash", "-c", command], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode != 0 and not marker.exists()
    (project / "operator.env").write_text("CUSTOM_MEDIA_SECRET=synthetic-canary\n")
    env["PROJECT_ROOT"] = str(tmp_path)
    result = subprocess.run(
        ["bash", "-c", command], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode != 0 and not marker.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["start", "stop", "restart"])
async def test_group_operations_keep_the_same_verified_project_files_and_env(
    stack, monkeypatch, operation
):
    calls = []
    monkeypatch.setattr(
        system,
        "_run_updater_ephemeral",
        lambda root, **kwargs: (calls.append(kwargs["command"]) or (0, "synthetic")),
    )
    monkeypatch.setattr(
        system, "_validate_websocket_restart_environment", lambda **kwargs: None
    )
    function = {
        "start": system.start_containers,
        "stop": system.stop_containers,
        "restart": system.restart_all_containers,
    }[operation]
    result = await function()
    assert result["success"] is True and len(calls) == 1
    assert "-p operator" in calls[0] and "--env-file operator.env" in calls[0]
    assert "-f docker-compose.yml" in calls[0]


def test_build_then_start_rechecks_files_after_the_build(stack, tmp_path):
    project, rows, client = stack
    binding = system._compose_operation_binding("ai_engine")
    scripts = project / "scripts"
    scripts.mkdir()
    build = scripts / "compose-build.sh"
    build.write_text(
        '#!/bin/bash\nprintf "CHANGED_DURING_BUILD=yes\\n" > operator.env\n'
    )
    command = system._compose_service_command("ai_engine", build=True, binding=binding)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "must-not-start"
    docker = bin_dir / "docker"
    docker.write_text('#!/bin/sh\ntouch "$MARKER"\n')
    docker.chmod(0o700)
    env = dict(
        os.environ,
        PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
        MARKER=str(marker),
        PROJECT_ROOT=str(project),
    )
    result = subprocess.run(
        ["bash", "-c", command], env=env, capture_output=True, text=True, timeout=10
    )
    assert result.returncode != 0
    assert not marker.exists()


def test_default_volume_override_is_not_bypassed_by_normal_admin_recreation(
    stack, tmp_path
):
    """Moved from restore's obsolete AST/no--f check to the real backend path."""
    project, rows, client = stack
    binary = Path(
        "/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose"
    )
    if not binary.is_file():
        pytest.skip("local offline Compose config binary unavailable")
    (project / "docker-compose.yml").write_text(
        "services:\n  ai_engine:\n    image: invented/engine:offline\n    volumes:\n      - private_state:/fixture\nvolumes:\n  private_state: {}\n"
    )
    override = project / "docker-compose.override.yml"
    override.write_text(
        "volumes:\n  private_state:\n    external: true\n    name: invented_restored_volume\n"
    )
    for row in rows.values():
        row.attrs["Config"]["Labels"][
            "com.docker.compose.project.config_files"
        ] += "," + str(override)
    binding = system._compose_operation_binding("ai_engine")
    command = system._compose_service_command(
        "ai_engine", build=False, recreate=True, binding=binding
    )
    words = shlex.split(command)
    index = words.index("compose")
    end = words.index("up", index)
    assert "--force-recreate" in words and "--no-build" in words
    config = tmp_path / "private-docker-config"
    config.mkdir()
    env = dict(
        os.environ,
        DOCKER_HOST="unix:///private/tmp/nonexistent-fixture.sock",
        DOCKER_CONFIG=str(config),
    )
    for key in tuple(env):
        if key.startswith("COMPOSE_") or key in {
            "DOCKER_CONTEXT",
            "DOCKER_TLS_VERIFY",
            "DOCKER_CERT_PATH",
        }:
            env.pop(key, None)
    result = subprocess.run(
        [str(binary), *words[index + 1 : end], "config", "--format", "json"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    model = json.loads(result.stdout)
    assert model["volumes"]["private_state"] == {
        "name": "invented_restored_volume",
        "external": True,
    }
    assert model["services"]["ai_engine"]["volumes"][0]["source"] == "private_state"
    assert model["name"] == "operator"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["start", "stop", "restart"])
async def test_group_operations_normalize_per_service_gpu_file_using_bound_env(
    stack, monkeypatch, operation
):
    from copy import deepcopy
    from types import SimpleNamespace

    project, rows, client = stack
    gpu = project / "docker-compose.gpu.yml"
    gpu.write_text("services:\n  local_ai_server:\n    image: invented/gpu:offline\n")
    (project / "operator.env").write_text("GPU_AVAILABLE=true\n")
    (project / ".env").write_text("GPU_AVAILABLE=false\n")
    local = SimpleNamespace(
        id="local",
        name="local_ai_server",
        reload=lambda: None,
        attrs=deepcopy(rows["ai_engine"].attrs),
    )
    local.attrs["Config"]["Labels"]["com.docker.compose.service"] = "local_ai_server"
    local.attrs["Config"]["Labels"][
        "com.docker.compose.project.config_files"
    ] += "," + str(gpu)
    rows["local_ai_server"] = local
    calls = []
    monkeypatch.setattr(
        system,
        "_run_updater_ephemeral",
        lambda root, **kwargs: (calls.append(kwargs["command"]) or (0, "synthetic")),
    )
    monkeypatch.setattr(
        system, "_validate_websocket_restart_environment", lambda **kwargs: None
    )
    function = {
        "start": system.start_containers,
        "stop": system.stop_containers,
        "restart": system.restart_all_containers,
    }[operation]
    assert (await function())["success"] is True
    words = shlex.split(calls[0])
    index = words.index("compose")
    assert [words[i + 1] for i in range(index, len(words) - 1) if words[i] == "-f"] == [
        "docker-compose.yml",
        "docker-compose.gpu.yml",
    ]
    assert words[words.index("--env-file") + 1] == "operator.env"
    assert words[words.index("-p") + 1] == "operator"


def test_safe_nested_compose_path_remains_supported(stack):
    project, rows, client = stack
    nested = project / "reviewed"
    nested.mkdir()
    selected = nested / "operator.yml"
    selected.write_text("services: {}\n")
    for row in rows.values():
        row.attrs["Config"]["Labels"][
            "com.docker.compose.project.config_files"
        ] += "," + str(selected)
    assert (
        system._compose_operation_binding("ai_engine")["files"]
        == "-f docker-compose.yml -f reviewed/operator.yml"
    )


def test_gpu_selection_refuses_environment_changed_and_restored_during_read(
    stack, monkeypatch
):
    import dotenv, time

    project, rows, client = stack
    (project / "docker-compose.gpu.yml").write_text("services: {}\n")
    env_path = project / "operator.env"
    env_path.write_text("GPU_AVAILABLE=false\n")
    before = env_path.stat()
    raw = env_path.read_bytes()
    read = dotenv.dotenv_values

    def changing(path, *args, **kwargs):
        time.sleep(0.002)
        env_path.write_text("GPU_AVAILABLE=true\n")
        values = read(path, *args, **kwargs)
        env_path.write_bytes(raw)
        os.utime(env_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return values

    monkeypatch.setattr(dotenv, "dotenv_values", changing)
    labels = dict(rows["ai_engine"].attrs["Config"]["Labels"])
    labels["com.docker.compose.service"] = "local_ai_server"
    with pytest.raises(HTTPException):
        system._compose_recreate_files(
            "local_ai_server", labels, str(project), str(project)
        )
