"""Read-only invented Docker metadata; never dispatch or read environment values."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import docker

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system
from services import home_engine_recovery as recovery

_REAL_STACK_CONTAINER = system._compose_stack_container
_REAL_VERIFY = system._verify_compose_operation_binding
_REAL_BOUND_ROOT = system._compose_bound_project_root


@pytest.fixture
def engine(monkeypatch):
    labels = {
        "org.ava.recreate-recovery": "invented-verified-proof",
        "com.docker.compose.service": "ai_engine",
        "com.docker.compose.project": "fixture",
        "com.docker.compose.project.working_dir": "/srv/AVA install",
    }
    container = SimpleNamespace(
        id="current-id",
        attrs={
            "Config": {"Labels": labels},
            "State": {"Running": True},
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/srv/AVA install/src",
                    "Destination": "/app/src",
                }
            ],
        },
        reload=Mock(),
    )
    binding = {
        "container": container,
        "labels": labels.copy(),
        "host_root": "/srv/AVA install",
        "project": "fixture",
        "files": "-f docker-compose.yml -f custom.yml",
        "environment": "--env-file .env",
    }
    admin = SimpleNamespace(
        id="bound-admin",
        attrs={
            "Config": {"Labels": {"com.docker.compose.project": "fixture"}},
            "State": {"Running": True},
            "Mounts": [
                {
                    "Type": "bind",
                    "Source": "/run/user/501/docker.sock",
                    "Destination": "/var/run/docker.sock",
                }
            ],
        },
        reload=Mock(),
    )
    client = SimpleNamespace(
        api=docker.APIClient(base_url="unix:///var/run/docker.sock", version="1.41"),
        containers=SimpleNamespace(list=Mock(return_value=[container])),
    )
    binding["_client"] = client
    binding["project_root"] = "/app/project"
    binding["service"] = "ai_engine"
    binding["_test_client"] = client
    binding["_test_admin"] = admin
    monkeypatch.setattr(
        system, "_compose_stack_container", lambda *a: admin, raising=False
    )
    monkeypatch.setattr(system.docker, "from_env", lambda: client)
    monkeypatch.setattr(
        system,
        "_compose_bound_project_root",
        lambda *args: binding["host_root"],
        raising=False,
    )
    monkeypatch.setattr(
        system,
        "_project_host_root_from_admin_ui_container",
        lambda: binding["host_root"],
    )
    monkeypatch.setattr(
        system,
        "_compose_stack_labels",
        lambda *a: {"com.docker.compose.project": "fixture"},
    )
    monkeypatch.setattr(
        system, "_find_compose_service_container", lambda *a, **kw: container
    )
    monkeypatch.setattr(system, "_compose_operation_binding", lambda *a, **kw: binding)
    verify = Mock()
    monkeypatch.setattr(system, "_verify_compose_operation_binding", verify)
    return container, binding, verify


def test_viewer_never_inspects_docker(monkeypatch):
    monkeypatch.setattr(
        system.docker,
        "from_env",
        Mock(side_effect=AssertionError("viewer Docker access")),
    )
    assert recovery.read(False) is None


def test_current_recovered_engine_has_readonly_canonical_host_command(engine):
    container, binding, verify = engine
    result = recovery.read(True)
    assert result["state"] == "recovery_configuration"
    # Compare with the actual standalone recovery implementation, not a copied string.
    from scripts.upgrade_recovery import restore

    command = result["host_command"]
    assert command == restore._host_engine_recreate_command(
        {
            "path": binding["host_root"],
            "project": binding["project"],
            "docker_host": "unix:///run/user/501/docker.sock",
            "compose_files": ["docker-compose.yml", "custom.yml"],
        }
    )
    assert "Fix" in result["steps"][0] and "calls" in result["guidance"]
    verify.assert_called_once_with(binding)
    assert container.reload.call_count >= 2


@pytest.mark.parametrize("condition", ["ambiguous", "stopped", "replaced"])
def test_unproven_current_engine_never_exposes_command(engine, monkeypatch, condition):
    container, binding, _ = engine
    if condition == "ambiguous":
        monkeypatch.setattr(
            system,
            "_compose_operation_binding",
            Mock(side_effect=HTTPException(409, "PRIVATE upstream text")),
        )
    elif condition == "stopped":
        container.attrs["State"]["Running"] = False
    else:
        binding["container"] = SimpleNamespace(id="other-id")
    result = recovery.read(True)
    assert result["state"] == "unverified"
    assert result.get("host_command") is None
    assert "PRIVATE" not in str(result)


def test_canonical_engine_clears_without_saved_or_dismissible_state(engine):
    container, _, verify = engine
    assert recovery.read(True) is not None
    container.attrs["Config"]["Labels"].clear()
    assert recovery.read(True) is None


@pytest.mark.asyncio
async def test_home_endpoint_admin_policy_and_viewer_defense(monkeypatch):
    from api import alerts
    from services.route_policy import ADMIN

    assert alerts.home_engine_recovery.__ava_policy__ == ADMIN
    monkeypatch.setattr(
        recovery, "read", lambda admin: {"private": True} if admin else None
    )
    assert await alerts.home_engine_recovery(SimpleNamespace(is_admin=False)) == {
        "item": None
    }
    assert await alerts.home_engine_recovery(SimpleNamespace(is_admin=True)) == {
        "item": {"private": True}
    }


@pytest.mark.parametrize(
    "fault", [None, "wrong_service", "wrong_order", "changed_file"]
)
def test_real_provenance_and_file_verification_gate_command(
    engine, tmp_path, monkeypatch, fault
):
    import json

    container, binding, _ = engine
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "custom.yml").write_text("services: {}\n")
    (tmp_path / "private.env").write_text("INVENTED_ONLY=yes\n")
    host = binding["host_root"]
    base = [host + "/docker-compose.yml", host + "/custom.yml"]
    transient = ".agent/recreate-recovery/recreate-fixture12.yml"
    proof = {
        "version": 1,
        "service": "ai_engine",
        "transient": transient,
        "base_files": base,
    }
    labels = {
        "com.docker.compose.project": "fixture",
        "com.docker.compose.service": "ai_engine",
        "com.docker.compose.project.working_dir": host,
        "com.docker.compose.project.config_files": ",".join(
            base + [host + "/" + transient]
        ),
        "com.docker.compose.project.environment_file": host + "/private.env",
        system._RECREATE_PROVENANCE_LABEL: json.dumps(proof),
    }
    binding.update(project_root=str(tmp_path), service="ai_engine", labels=labels)
    container.attrs["Config"]["Labels"] = labels

    def observed(*args, **kwargs):
        binding["files"], binding["signatures"] = system._compose_recreate_files(
            "ai_engine", labels, str(tmp_path), host
        )
        binding["environment"], binding["environment_signatures"] = (
            system._compose_environment_files("ai_engine", labels, str(tmp_path), host)
        )
        if fault == "changed_file":
            (tmp_path / "custom.yml").write_text("services: {invented: {}}\n")
        return binding

    if fault == "wrong_service":
        proof["service"] = "admin_ui"
    elif fault == "wrong_order":
        proof["base_files"] = list(reversed(base))
    labels[system._RECREATE_PROVENANCE_LABEL] = json.dumps(proof)
    monkeypatch.setattr(system, "_compose_operation_binding", observed)
    monkeypatch.setattr(system, "_verify_compose_operation_binding", _REAL_VERIFY)
    for name in ("_run_updater_ephemeral", "_run_docker", "_recreate_via_compose"):
        monkeypatch.setattr(
            system, name, Mock(side_effect=AssertionError("Home must not dispatch"))
        )
    result = recovery.read(True)
    assert (result["host_command"] is not None) == (fault is None)
    assert "INVENTED_ONLY" not in str(result)


def test_two_running_engine_candidates_hide_command(engine, monkeypatch):
    container, _, _ = engine
    duplicate = SimpleNamespace(id="duplicate", attrs=container.attrs)
    client = SimpleNamespace(
        containers=SimpleNamespace(list=Mock(return_value=[container, duplicate]))
    )
    monkeypatch.setattr(system.docker, "from_env", lambda: client)
    assert recovery.read(True)["host_command"] is None


@pytest.mark.parametrize("kind", ["user", "token", "service"])
def test_http_viewer_cannot_inspect_recovery(kind, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import alerts
    from services.principal import Principal, get_principal
    from services.route_policy import enforce

    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(alerts.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal(
        kind, "invented", "invented", frozenset({"config.read"}), False
    )
    inspect = Mock(side_effect=AssertionError("unauthorized Docker inspection"))
    monkeypatch.setattr(recovery, "read", inspect)
    response = TestClient(app).get("/api/home/engine-recovery")
    assert response.status_code == 403
    assert "host_command" not in response.text
    inspect.assert_not_called()


@pytest.mark.parametrize(
    "source", ["/var/run/docker.sock", "/run/user/501/docker.sock"]
)
def test_host_command_pins_real_bound_socket_not_ambient_selectors(
    engine, monkeypatch, source
):
    from scripts.upgrade_recovery import restore

    _, binding, _ = engine
    binding["_test_admin"].attrs["Mounts"][0]["Source"] = source
    for key in (
        "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_PROFILES",
        "COMPOSE_PATH_SEPARATOR",
        "DOCKER_CONTEXT",
        "DOCKER_HOST",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "DOCKER_API_VERSION",
    ):
        monkeypatch.setenv(key, "PRIVATE_POISON")
    result = recovery.read(True)
    assert result["host_command"] == restore._host_engine_recreate_command(
        {
            "path": binding["host_root"],
            "project": binding["project"],
            "docker_host": "unix://" + source,
            "compose_files": ["docker-compose.yml", "custom.yml"],
        }
    )
    assert "PRIVATE_POISON" not in str(result)


@pytest.mark.parametrize(
    "fault",
    [
        "remote",
        "missing",
        "duplicate",
        "relative",
        "foreign_destination",
        "stopped_admin",
    ],
)
def test_unverified_sdk_endpoint_or_admin_mount_hides_command(engine, fault):
    _, binding, _ = engine
    client = binding["_test_client"]
    admin = binding["_test_admin"]
    if fault == "remote":
        client.api = docker.APIClient(base_url="tcp://192.0.2.10:2375", version="1.41")
    elif fault == "missing":
        admin.attrs["Mounts"] = []
    elif fault == "duplicate":
        admin.attrs["Mounts"] *= 2
    elif fault == "relative":
        admin.attrs["Mounts"][0]["Source"] = "relative.sock"
    elif fault == "foreign_destination":
        admin.attrs["Mounts"][0]["Destination"] = "/other.sock"
    elif fault == "stopped_admin":
        admin.attrs["State"]["Running"] = False
    result = recovery.read(True)
    assert result["host_command"] is None
    assert result["state"] == "unverified"


def test_ordered_custom_env_files_keep_restore_argument_order(engine):
    import shlex
    from scripts.upgrade_recovery import restore

    _, binding, _ = engine
    binding["environment"] = (
        "--env-file reviewed/first.env --env-file reviewed/second.env"
    )
    reference = shlex.split(
        restore._host_engine_recreate_command(
            {
                "path": binding["host_root"],
                "project": binding["project"],
                "docker_host": "unix:///run/user/501/docker.sock",
                "compose_files": ["docker-compose.yml", "custom.yml"],
            }
        )
    )
    at = reference.index("--env-file")
    reference[at : at + 2] = [
        "--env-file",
        binding["host_root"] + "/reviewed/first.env",
        "--env-file",
        binding["host_root"] + "/reviewed/second.env",
    ]
    assert shlex.split(recovery.read(True)["host_command"]) == reference


def test_home_refusal_and_actual_restore_share_identical_host_command(engine):
    from scripts.upgrade_recovery import restore

    _, binding, _ = engine
    command = restore._host_engine_recreate_command(
        {
            "path": binding["host_root"],
            "project": binding["project"],
            "docker_host": "unix:///run/user/501/docker.sock",
            "compose_files": ["docker-compose.yml", "custom.yml"],
        }
    )
    assert recovery.read(True)["host_command"] == command
    assert system._compose_host_command(binding, "ai_engine") == command


def test_ambiguous_refusal_returns_inspection_instead_of_mutation(engine):
    _, binding, _ = engine
    binding["_client"] = binding["_test_client"]
    binding["_test_admin"].attrs["Mounts"] *= 2
    result = system._compose_host_command(binding, "ai_engine")
    assert "--force-recreate" not in result
    assert "docker context ls" in result


def test_real_admin_stack_bind_is_the_socket_authority(engine, tmp_path, monkeypatch):
    _, binding, _ = engine
    host = binding["host_root"]
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "custom.yml").write_text("services: {}\n")
    admin = binding["_test_admin"]
    admin.attrs["Config"]["Labels"] = {
        "com.docker.compose.project": "fixture",
        "com.docker.compose.service": "admin_ui",
        "com.docker.compose.project.working_dir": host,
        "com.docker.compose.project.config_files": host
        + "/docker-compose.yml,"
        + host
        + "/custom.yml",
    }
    admin.attrs["Mounts"].append(
        {"Type": "bind", "Source": host, "Destination": str(tmp_path)}
    )
    binding["project_root"] = str(tmp_path)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("HOSTNAME", raising=False)
    monkeypatch.delenv("AAVA_ADMIN_UI_CONTAINER_NAME", raising=False)

    def get(name):
        if name == "admin_ui":
            return admin
        raise docker.errors.NotFound("invented missing container")

    binding["_test_client"].containers.get = get
    monkeypatch.setattr(system, "_compose_stack_container", _REAL_STACK_CONTAINER)
    result = recovery.read(True)
    assert result["host_command"] is not None
    assert "--host unix:///run/user/501/docker.sock" in result["host_command"]
    admin.attrs["Mounts"][1]["Source"] = "/srv/foreign"
    unverified = recovery.read(True)
    assert unverified["state"] == "unverified"
    assert unverified["host_command"] is None


def test_shared_pure_formatter_shipped_in_production_admin_context():
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "admin_ui/Dockerfile").read_text()
    assert (
        "COPY scripts/upgrade_recovery/host_command.py /app/host_command.py"
        in dockerfile
    )
    builder = system._host_command_builder()
    from scripts.upgrade_recovery import host_command

    assert builder.recreate_command is host_command.recreate_command


def test_actual_nondefault_sdk_socket_destination_is_bound(engine):
    _, binding, _ = engine
    binding["_test_client"].api = docker.APIClient(
        base_url="unix:///run/ava/control.sock", version="1.41"
    )
    binding["_test_admin"].attrs["Mounts"][0]["Destination"] = "/run/ava/control.sock"
    assert (
        "--host unix:///run/user/501/docker.sock" in recovery.read(True)["host_command"]
    )
    binding["_test_admin"].attrs["Mounts"][0]["Destination"] = "/var/run/docker.sock"
    assert recovery.read(True)["host_command"] is None


def test_admin_replacement_during_hint_projection_hides_command(engine, monkeypatch):
    _, binding, _ = engine
    admin = binding["_test_admin"]
    replacement = SimpleNamespace(id="replacement", attrs=admin.attrs)
    calls = iter([admin, admin, replacement])
    monkeypatch.setattr(system, "_compose_stack_container", lambda *args: next(calls))
    assert recovery.read(True)["host_command"] is None


def test_labels_without_socket_authority_only_offer_inspection(engine):
    _, binding, _ = engine
    result = system._compose_labels_host_command(
        "ai_engine", binding["labels"], binding["host_root"]
    )
    assert "docker context ls" in result
    assert "--force-recreate" not in result


def test_marked_current_engine_remains_visible_when_admin_stack_is_ambiguous(
    engine, monkeypatch
):
    container, binding, _ = engine
    order = []
    binding["_test_client"].containers.list.side_effect = lambda **kw: order.append(
        "engine"
    ) or [container]

    def ambiguous(*args):
        order.append("admin")
        raise HTTPException(409, "PRIVATE upstream password diagnostic")

    monkeypatch.setattr(system, "_compose_stack_container", ambiguous)
    result = recovery.read(True)
    assert result and result["state"] == "unverified"
    assert order.index("engine") < order.index("admin")
    assert result["host_command"] is None
    assert result["inspection_command"] and result["reason"]
    assert "Admin" in result["reason"]
    assert "PRIVATE" not in str(result) and "password diagnostic" not in str(result)
    assert len(result["steps"]) == 3


@pytest.mark.parametrize("fault", ["foreign_workdir", "foreign_mount", "wrong_service"])
def test_foreign_recovery_marker_is_not_attributed_to_this_install(
    engine, monkeypatch, fault
):
    container, _, _ = engine
    if fault == "foreign_workdir":
        container.attrs["Config"]["Labels"][
            "com.docker.compose.project.working_dir"
        ] = "/srv/other"
    elif fault == "foreign_mount":
        container.attrs["Mounts"][0]["Source"] = "/srv/other/src"
    else:
        container.attrs["Config"]["Labels"]["com.docker.compose.service"] = "foreign"
    binding = Mock(side_effect=AssertionError("foreign marker must not bind Admin"))
    monkeypatch.setattr(system, "_compose_stack_container", binding)
    assert recovery.read(True) is None
    binding.assert_not_called()


def test_verified_recovery_uses_agreed_message_and_numbered_steps(engine):
    result = recovery.read(True)
    assert (
        result["message"]
        == "The engine is running a temporary recovery setup from AVA's last restart attempt."
    )
    assert result["steps"] == [
        "Fix the setting that failed in the same settings page and save.",
        "Run this command on the server to return the engine to your saved configuration:",
        "Check that this message is gone.",
    ]
    assert result["reason"] is None and result["inspection_command"] is None


def test_unverified_recovery_uses_the_shared_read_only_advice(engine, monkeypatch):
    monkeypatch.setattr(
        system,
        "_compose_stack_container",
        Mock(side_effect=HTTPException(409, "PRIVATE")),
    )
    advice = Mock(
        return_value={
            "command": "shared read-only inspection",
            "reason": "Fixed safe reason",
            "daemon_verified": False,
        }
    )
    monkeypatch.setattr(system, "_compose_inspection_advice", advice, raising=False)
    result = recovery.read(True)
    assert result["inspection_command"] == "shared read-only inspection"
    assert result["reason"] == "Fixed safe reason"
    advice.assert_called_once()


def test_stopped_marked_engine_does_not_describe_active_canonical_engine_as_recovered(
    engine,
):
    import copy

    stopped, binding, _ = engine
    stopped.attrs["State"]["Running"] = False
    active = SimpleNamespace(
        id="active-canonical", attrs=copy.deepcopy(stopped.attrs), reload=Mock()
    )
    active.attrs["State"]["Running"] = True
    active.attrs["Config"]["Labels"].pop(system._RECREATE_PROVENANCE_LABEL)
    binding["_test_client"].containers.list.return_value = [stopped, active]
    result = recovery.read(True)
    assert result["state"] == "unverified" and result["host_command"] is None
    assert "stopped" in result["message"]
    assert "engine is running a temporary" not in result["message"]


def test_actual_unique_project_bind_preserves_warning_despite_missing_admin_labels(
    engine, monkeypatch
):
    _, binding, _ = engine
    admin = binding["_test_admin"]
    admin.attrs["Config"]["Labels"] = {}
    admin.attrs["Mounts"].append(
        {"Type": "bind", "Source": binding["host_root"], "Destination": "/app/project"}
    )

    def get(name):
        if name == "admin_ui":
            return admin
        raise docker.errors.NotFound("invented")

    binding["_test_client"].containers.get = get
    monkeypatch.setenv("PROJECT_ROOT", "/app/project")
    monkeypatch.delenv("AAVA_ADMIN_UI_CONTAINER_NAME", raising=False)
    monkeypatch.delenv("HOSTNAME", raising=False)
    monkeypatch.setattr(system, "_compose_bound_project_root", _REAL_BOUND_ROOT)
    monkeypatch.setattr(system, "_compose_stack_container", _REAL_STACK_CONTAINER)
    result = recovery.read(True)
    assert result["state"] == "unverified" and result["host_command"] is None
    assert result["reason"] and result["inspection_command"]
    assert "--force-recreate" not in result["inspection_command"]


def test_engine_enumeration_is_filtered_to_the_current_checkout(engine):
    _, binding, _ = engine
    recovery.read(True)
    discovery = binding["_test_client"].containers.list.call_args_list[0]
    assert discovery.kwargs == {
        "all": True,
        "filters": {
            "label": [
                "com.docker.compose.service=ai_engine",
                "com.docker.compose.project.working_dir=" + binding["host_root"],
            ]
        },
    }


def test_failed_refresh_never_claims_a_live_recovery_state_or_echoes_diagnostics(
    engine,
):
    container, _, _ = engine
    container.reload.side_effect = RuntimeError(
        "PRIVATE credential-shaped upstream diagnostic"
    )
    result = recovery.read(True)
    assert result["state"] == "unverified"
    assert "cannot verify its current state" in result["message"]
    assert result["host_command"] is None and result["inspection_command"]
    assert "PRIVATE" not in str(result)


@pytest.mark.parametrize("unreadable", [False, True])
def test_project_peer_from_another_checkout_prevents_recreate_hint(
    engine, monkeypatch, unreadable
):
    import copy

    local, binding, _ = engine
    attrs = copy.deepcopy(local.attrs)
    attrs["Config"]["Labels"][
        "com.docker.compose.project.working_dir"
    ] = "/srv/other-checkout"
    attrs["Mounts"][0]["Source"] = "/srv/other-checkout/src"
    peer = SimpleNamespace(id="foreign-project-peer", attrs=attrs, reload=Mock())
    if unreadable:
        peer.reload.side_effect = RuntimeError("PRIVATE unreadable peer diagnostic")

    def listed(**kwargs):
        labels = kwargs["filters"]["label"]
        return (
            [local]
            if any(
                value.startswith("com.docker.compose.project.working_dir=")
                for value in labels
            )
            else [local, peer]
        )

    binding["_test_client"].containers.list.side_effect = listed
    command = Mock(return_value="NEVER OFFER PROJECT-WIDE MUTATION")
    monkeypatch.setattr(system, "_compose_verified_host_command", command)
    result = recovery.read(True)
    assert result["state"] == "unverified" and result["host_command"] is None
    assert result["inspection_command"] and "PRIVATE" not in str(result)
    command.assert_not_called()
