"""Read-only invented Docker metadata; never dispatch or read environment values."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system
from services import home_engine_recovery as recovery

_REAL_VERIFY = system._verify_compose_operation_binding


@pytest.fixture
def engine(monkeypatch):
    labels = {'org.ava.recreate-recovery': 'invented-verified-proof'}
    container = SimpleNamespace(id='current-id', attrs={'Config': {'Labels': labels}, 'State': {'Running': True}}, reload=Mock())
    binding = {'container': container, 'labels': labels.copy(), 'host_root': '/srv/AVA install', 'project': 'fixture', 'files': '-f docker-compose.yml -f custom.yml', 'environment': '--env-file private.env'}
    client = SimpleNamespace(containers=SimpleNamespace(list=Mock(return_value=[container])))
    monkeypatch.setattr(system.docker, 'from_env', lambda: client)
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: binding['host_root'])
    monkeypatch.setattr(system, '_compose_stack_labels', lambda *a: {'com.docker.compose.project': 'fixture'})
    monkeypatch.setattr(system, '_find_compose_service_container', lambda *a, **kw: container)
    monkeypatch.setattr(system, '_compose_operation_binding', lambda *a, **kw: binding)
    verify = Mock()
    monkeypatch.setattr(system, '_verify_compose_operation_binding', verify)
    return container, binding, verify


def test_viewer_never_inspects_docker(monkeypatch):
    monkeypatch.setattr(system.docker, 'from_env', Mock(side_effect=AssertionError('viewer Docker access')))
    assert recovery.read(False) is None


def test_current_recovered_engine_has_readonly_canonical_host_command(engine):
    container, binding, verify = engine
    result = recovery.read(True)
    assert result['state'] == 'recovery_configuration'
    import shlex
    command = result['host_command']
    assert "cd '/srv/AVA install'" in command
    args = shlex.split(command.split(' && ')[1])
    assert args == ['docker', 'compose', '--project-directory', '/srv/AVA install', '-f', 'docker-compose.yml', '-f', 'custom.yml', '--env-file', 'private.env', '-p', 'fixture', 'up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'ai_engine']
    assert 'fix' in result['guidance'].lower() and 'calls' in result['guidance']
    verify.assert_called_once_with(binding)
    assert container.reload.call_count >= 2


@pytest.mark.parametrize('condition', ['ambiguous', 'stopped', 'replaced'])
def test_unproven_current_engine_never_exposes_command(engine, monkeypatch, condition):
    container, binding, _ = engine
    if condition == 'ambiguous':
        monkeypatch.setattr(system, '_compose_operation_binding', Mock(side_effect=HTTPException(409, 'PRIVATE upstream text')))
    elif condition == 'stopped':
        container.attrs['State']['Running'] = False
    else:
        binding['container'] = SimpleNamespace(id='other-id')
    result = recovery.read(True)
    assert result['state'] == 'unverified'
    assert result.get('host_command') is None
    assert 'PRIVATE' not in str(result)


def test_canonical_engine_clears_without_saved_or_dismissible_state(engine):
    container, _, verify = engine
    assert recovery.read(True) is not None
    container.attrs['Config']['Labels'].clear()
    assert recovery.read(True) is None

@pytest.mark.asyncio
async def test_home_endpoint_admin_policy_and_viewer_defense(monkeypatch):
    from api import alerts
    from services.route_policy import ADMIN
    assert alerts.home_engine_recovery.__ava_policy__ == ADMIN
    monkeypatch.setattr(recovery, 'read', lambda admin: {'private': True} if admin else None)
    assert await alerts.home_engine_recovery(SimpleNamespace(is_admin=False)) == {'item': None}
    assert await alerts.home_engine_recovery(SimpleNamespace(is_admin=True)) == {'item': {'private': True}}


@pytest.mark.parametrize("fault", [None, "wrong_service", "wrong_order", "changed_file"])
def test_real_provenance_and_file_verification_gate_command(engine, tmp_path, monkeypatch, fault):
    import json
    container, binding, _ = engine
    (tmp_path / "docker-compose.yml").write_text("services: {}\n")
    (tmp_path / "custom.yml").write_text("services: {}\n")
    (tmp_path / "private.env").write_text("INVENTED_ONLY=yes\n")
    host = binding["host_root"]
    base = [host + "/docker-compose.yml", host + "/custom.yml"]
    transient = ".agent/recreate-recovery/recreate-fixture12.yml"
    proof = {"version": 1, "service": "ai_engine", "transient": transient, "base_files": base}
    labels = {
        "com.docker.compose.project": "fixture",
        "com.docker.compose.service": "ai_engine",
        "com.docker.compose.project.working_dir": host,
        "com.docker.compose.project.config_files": ",".join(base + [host + "/" + transient]),
        "com.docker.compose.project.environment_file": host + "/private.env",
        system._RECREATE_PROVENANCE_LABEL: json.dumps(proof),
    }
    binding.update(project_root=str(tmp_path), service="ai_engine", labels=labels)
    container.attrs["Config"]["Labels"] = labels
    def observed(*args, **kwargs):
        binding["files"], binding["signatures"] = system._compose_recreate_files("ai_engine", labels, str(tmp_path), host)
        binding["environment"], binding["environment_signatures"] = system._compose_environment_files("ai_engine", labels, str(tmp_path), host)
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
        monkeypatch.setattr(system, name, Mock(side_effect=AssertionError("Home must not dispatch")))
    result = recovery.read(True)
    assert (result["host_command"] is not None) == (fault is None)
    assert "INVENTED_ONLY" not in str(result)


def test_two_running_engine_candidates_hide_command(engine, monkeypatch):
    container, _, _ = engine
    duplicate = SimpleNamespace(id="duplicate", attrs=container.attrs)
    client = SimpleNamespace(containers=SimpleNamespace(list=Mock(return_value=[container, duplicate])))
    monkeypatch.setattr(system.docker, "from_env", lambda: client)
    assert recovery.read(True)["host_command"] is None

@pytest.mark.parametrize('kind', ['user', 'token', 'service'])
def test_http_viewer_cannot_inspect_recovery(kind, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import alerts
    from services.principal import Principal, get_principal
    from services.route_policy import enforce
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(alerts.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: Principal(kind, 'invented', 'invented', frozenset({'config.read'}), False)
    inspect = Mock(side_effect=AssertionError('unauthorized Docker inspection'))
    monkeypatch.setattr(recovery, 'read', inspect)
    response = TestClient(app).get('/api/home/engine-recovery')
    assert response.status_code == 403
    assert 'host_command' not in response.text
    inspect.assert_not_called()
