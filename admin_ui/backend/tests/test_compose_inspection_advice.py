"""Synthetic SDK metadata only: no Docker, network or command dispatch."""

from types import SimpleNamespace
from unittest.mock import Mock
import shlex

import docker
import pytest
from fastapi import HTTPException
from api import system


@pytest.fixture
def stack(tmp_path, monkeypatch):
    host = "/srv/AVA installation"
    labels = {
        "com.docker.compose.service": "admin_ui",
        "com.docker.compose.project": "operator",
        "com.docker.compose.project.working_dir": host,
    }
    admin = SimpleNamespace(
        id="admin-current",
        reload=Mock(),
        attrs={
            "State": {"Running": True},
            "Config": {"Labels": labels, "Env": ["PRIVATE_FIXTURE=DO_NOT_RETURN"]},
            "Mounts": [
                {"Type": "bind", "Source": host, "Destination": str(tmp_path)},
                {
                    "Type": "bind",
                    "Source": "/run/user/501/docker.sock",
                    "Destination": "/var/run/docker.sock",
                },
            ],
        },
    )

    def get(name):
        if name == "admin_ui":
            return admin
        raise docker.errors.NotFound("invented missing")

    client = SimpleNamespace(
        api=docker.APIClient(base_url="unix:///var/run/docker.sock", version="1.41"),
        containers=SimpleNamespace(get=get),
    )
    monkeypatch.delenv("AAVA_ADMIN_UI_CONTAINER_NAME", raising=False)
    monkeypatch.delenv("HOSTNAME", raising=False)
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "operator.env").write_text("PRIVATE_FIXTURE=DO_NOT_RETURN\n")
    binding = {
        "host_root": host,
        "project_root": str(tmp_path),
        "project": "operator",
        "service": "ai_engine",
        "files": "-f docker-compose.yml",
        "environment": "--env-file operator.env",
        "_client": client,
    }
    return admin, client, binding


def words(advice):
    return shlex.split(advice["command"])


def test_bound_metadata_uses_actual_socket_and_shared_formatter(stack, monkeypatch):
    _, client, b = stack
    for key in system._host_command_builder().SELECTORS:
        monkeypatch.setenv(key, "PRIVATE_POISON")
    advice = system._compose_inspection_advice(
        b, metadata_only=True, reason="Inspect the current engine state."
    )
    expected = system._host_command_builder().inspection_command(
        docker_host="unix:///run/user/501/docker.sock",
        project="operator",
        service="ai_engine",
    )
    assert advice["command"] == expected and advice["daemon_verified"] is True
    assert "PRIVATE_" not in str(advice)
    args = words(advice)
    assert args[args.index("docker") + 1 : args.index("docker") + 3] == [
        "--host",
        "unix:///run/user/501/docker.sock",
    ]
    assert "--force-recreate" not in args


def test_full_file_binding_uses_shared_compose_ps(stack, monkeypatch):
    _, _, b = stack
    monkeypatch.setattr(system, "_verify_compose_operation_binding", Mock())
    advice = system._compose_inspection_advice(b)
    assert advice["command"] == system._host_command_builder().inspection_command(
        docker_host="unix:///run/user/501/docker.sock",
        root=b["host_root"],
        project="operator",
        compose_files=["docker-compose.yml"],
        environment_files=["operator.env"],
        service="ai_engine",
    )


def test_invalid_files_keep_proven_socket_but_do_not_read_compose(stack, monkeypatch):
    _, _, b = stack
    monkeypatch.setattr(
        system,
        "_verify_compose_operation_binding",
        Mock(side_effect=HTTPException(409, "PRIVATE_FAILURE")),
    )
    advice = system._compose_inspection_advice(b)
    assert advice["daemon_verified"] is True
    assert "ps" in words(advice) and "compose" not in words(advice)
    assert "PRIVATE" not in str(advice)
    assert "files" in advice["reason"].lower()


@pytest.mark.parametrize("fault", ["remote", "missing", "conflicting", "unreadable"])
def test_unproven_socket_only_lists_contexts_with_specific_safe_reason(stack, fault):
    admin, client, b = stack
    if fault == "remote":
        client.api = docker.APIClient(base_url="tcp://192.0.2.10:2375", version="1.41")
    elif fault == "missing":
        admin.attrs["Mounts"].pop()
    elif fault == "conflicting":
        admin.attrs["Mounts"].append(
            {
                "Type": "bind",
                "Source": "/other.sock",
                "Destination": "/var/run/docker.sock",
            }
        )
    else:
        client.containers.get = Mock(
            side_effect=docker.errors.APIError("PRIVATE_FAILURE")
        )
    advice = system._compose_inspection_advice(b, metadata_only=True)
    assert advice["daemon_verified"] is False
    assert words(advice)[-3:] == ["docker", "context", "ls"]
    assert "PRIVATE" not in str(advice)
    assert advice["reason"]


def test_project_root_survives_ambiguous_compose_labels_same_checkout(
    stack, monkeypatch
):
    admin, client, b = stack
    other = SimpleNamespace(
        id="other-admin",
        attrs={
            **admin.attrs,
            "Config": {
                "Labels": dict(
                    admin.attrs["Config"]["Labels"],
                    **{"com.docker.compose.project": "other-project"}
                )
            },
        },
        reload=Mock(),
    )
    client.containers.get = lambda name: other if name == "other-admin" else admin
    monkeypatch.setenv("AAVA_ADMIN_UI_CONTAINER_NAME", "other-admin")
    assert (
        system._compose_bound_project_root(client, b["project_root"]) == b["host_root"]
    )
    advice = system._compose_inspection_advice(b, metadata_only=True)
    assert advice["daemon_verified"] is True


def test_conflicting_project_sources_do_not_guess_a_root(stack, monkeypatch):
    admin, client, b = stack
    import copy

    other = SimpleNamespace(
        id="other-admin", attrs=copy.deepcopy(admin.attrs), reload=Mock()
    )
    other.attrs["Mounts"][0]["Source"] = "/srv/another-install"
    other.attrs["Config"]["Labels"][
        "com.docker.compose.project.working_dir"
    ] = "/srv/another-install"
    client.containers.get = lambda name: other if name == "other-admin" else admin
    monkeypatch.setenv("AAVA_ADMIN_UI_CONTAINER_NAME", "other-admin")
    with pytest.raises(ValueError):
        system._compose_bound_project_root(client, b["project_root"])


def test_early_label_only_refusal_never_prints_ambient_daemon_inspection():
    command = system._compose_labels_host_command("ai_engine", {}, "/srv/unknown")
    assert shlex.split(command)[-3:] == ["docker", "context", "ls"]
    assert "inspect" not in shlex.split(command)


def test_actual_project_bind_does_not_depend_on_any_compose_labels(stack, monkeypatch):
    import copy

    admin, client, b = stack
    other = SimpleNamespace(
        id="other-admin", attrs=copy.deepcopy(admin.attrs), reload=Mock()
    )
    admin.attrs["Config"]["Labels"] = {}
    other.attrs["Config"]["Labels"] = {
        "com.docker.compose.project": "disagreeing-project"
    }
    client.containers.get = lambda name: other if name == "other-admin" else admin
    monkeypatch.setenv("AAVA_ADMIN_UI_CONTAINER_NAME", "other-admin")
    assert (
        system._compose_bound_project_root(client, b["project_root"]) == b["host_root"]
    )
    advice = system._compose_inspection_advice(
        service="ai_engine",
        client=client,
        host_root=b["host_root"],
        project_root=b["project_root"],
        project="operator",
    )
    assert advice["daemon_verified"] is True
    assert "PRIVATE_" not in str(advice)


def test_unknown_exception_text_never_becomes_operator_reason(stack, monkeypatch):
    _, _, b = stack
    monkeypatch.setattr(
        system,
        "_compose_inspection_socket",
        Mock(side_effect=ValueError("PRIVATE_FAILURE")),
    )
    advice = system._compose_inspection_advice(b)
    assert "PRIVATE" not in str(advice)
    assert advice["daemon_verified"] is False


def test_changed_file_recheck_has_no_recursive_inspection(stack, monkeypatch):
    _, _, b = stack
    # Real verifier refuses the deliberately incomplete file signature binding.
    advice = system._compose_inspection_advice(b)
    assert advice["daemon_verified"] is True
    assert "compose" not in words(advice)
    assert "files" in advice["reason"].lower()


def test_all_early_inspection_paths_use_the_shared_builder(stack, monkeypatch):
    _, client, b = stack
    builder = system._host_command_builder()
    spy = Mock(wraps=builder.inspection_command)
    monkeypatch.setattr(builder, "inspection_command", spy)
    monkeypatch.setattr(
        system.docker,
        "from_env",
        Mock(side_effect=AssertionError("must not guess a daemon")),
    )
    command = system._compose_labels_host_command("ai_engine", {}, b["host_root"])
    assert shlex.split(command)[-3:] == ["docker", "context", "ls"]
    missing = SimpleNamespace(
        containers=SimpleNamespace(
            get=Mock(side_effect=docker.errors.NotFound("missing"))
        )
    )
    with pytest.raises(HTTPException) as caught:
        system._compose_stack_container(missing, b["host_root"], b["project_root"])
    assert (
        "docker context ls" in caught.value.detail
        and "docker inspect" not in caught.value.detail
    )
    unreadable = SimpleNamespace(
        containers=SimpleNamespace(
            get=Mock(side_effect=docker.errors.APIError("PRIVATE_FAILURE"))
        )
    )
    with pytest.raises(HTTPException) as caught:
        system._compose_stack_container(unreadable, b["host_root"], b["project_root"])
    assert (
        "PRIVATE" not in caught.value.detail
        and "docker context ls" in caught.value.detail
    )
    labels = {
        "com.docker.compose.project": "operator",
        "com.docker.compose.service": "ai_engine",
        "com.docker.compose.project.working_dir": b["host_root"],
        "com.docker.compose.project.config_files": b["host_root"]
        + "/docker-compose.yml",
        "com.docker.compose.project.environment_file": b["host_root"] + "/missing.env",
    }
    with pytest.raises(HTTPException) as caught:
        system._compose_environment_files(
            "ai_engine", labels, b["project_root"], b["host_root"], client=client
        )
    assert "--host unix:///run/user/501/docker.sock" in caught.value.detail
    assert (
        "docker inspect" not in caught.value.detail
        and "--force-recreate" not in caught.value.detail
    )
    assert spy.call_count >= 4
