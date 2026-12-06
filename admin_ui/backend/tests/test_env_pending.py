"""Saved .env versus the environment running containers were started with (B4)."""
import secrets
from types import SimpleNamespace

import docker
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import config

SERVICES = ["ai_engine", "local_ai_server", "admin_ui"]


class _Containers:
    def __init__(self, envs):
        self.envs = envs

    def get(self, name):
        if name not in self.envs:
            raise docker.errors.NotFound("missing")
        return SimpleNamespace(name=name, status="running", labels={},
                               attrs={"Config": {"Env": list(self.envs[name])}})

    def list(self, **_):
        return []


@pytest.fixture
def pending_api(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(config.settings, "ENV_PATH", str(path))
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {})
    app = FastAPI()
    app.include_router(config.router, prefix="/config")

    def run(text, envs):
        path.write_text(text)
        monkeypatch.setattr(docker, "from_env", lambda: SimpleNamespace(containers=_Containers(envs)))
        return TestClient(app).get("/config/env/pending")
    return run


def _base(extra=()):
    # Docker-injected and image-default variables must never count.
    return ["PATH=/usr/bin", "HOSTNAME=abc123", "HEALTH_BIND_HOST=0.0.0.0", *extra]


def test_no_differences_reports_nothing_pending(pending_api):
    env = _base(["LOG_LEVEL=info"])
    body = pending_api("LOG_LEVEL=info\n", {name: env for name in SERVICES}).json()
    assert body["pending"] is False and body["count"] == 0 and body["variables"] == []
    assert body["containers_to_restart"] == [] and body["unknown_containers"] == []
    assert body["checked_at"]


def test_changed_non_secret_variable_names_container_without_values(pending_api):
    envs = {"ai_engine": _base(["LOG_LEVEL=info"]), "local_ai_server": _base(), "admin_ui": _base()}
    response = pending_api("LOG_LEVEL=debug\n", envs)
    body = response.json()
    assert body["pending"] is True and body["count"] == 1
    assert body["variables"] == [{"name": "LOG_LEVEL", "containers": ["ai_engine"], "change": "changed", "secret": False}]
    assert body["containers_to_restart"] == ["ai_engine"]
    assert "debug" not in response.text and "info" not in response.text


def test_changed_secret_is_reported_by_name_only(pending_api):
    saved, running = secrets.token_hex(), secrets.token_hex()
    envs = {"ai_engine": _base([f"OPENAI_API_KEY={running}"]), "local_ai_server": _base(), "admin_ui": _base()}
    response = pending_api(f"OPENAI_API_KEY={saved}\n", envs)
    assert response.json()["variables"] == [
        {"name": "OPENAI_API_KEY", "containers": ["ai_engine"], "change": "changed", "secret": True}]
    assert saved not in response.text and running not in response.text


def test_variable_new_in_file_is_added_and_removed_from_file_is_removed(pending_api):
    envs = {"ai_engine": _base(["LOG_FORMAT=json"]), "local_ai_server": _base(), "admin_ui": _base()}
    body = pending_api("LOG_LEVEL=debug\n", envs).json()
    changes = {item["name"]: item["change"] for item in body["variables"]}
    assert changes == {"LOG_LEVEL": "added", "LOG_FORMAT": "removed"}
    assert body["count"] == 2 and body["containers_to_restart"] == ["ai_engine"]


def test_missing_container_is_unknown_and_not_pending(pending_api):
    envs = {"ai_engine": _base(["TZ=UTC"]), "admin_ui": _base(["TZ=UTC"])}
    body = pending_api("TZ=UTC\nLOCAL_WS_PORT=8765\n", envs).json()
    assert body["unknown_containers"] == ["local_ai_server"]
    assert [item["name"] for item in body["variables"]] == ["LOCAL_WS_PORT"]
    assert body["variables"][0]["containers"] == ["ai_engine"]


def test_docker_unavailable_hides_banner(pending_api, monkeypatch):
    pending_api("LOG_LEVEL=debug\n", {})

    def broken():
        raise docker.errors.DockerException("no socket")
    monkeypatch.setattr(docker, "from_env", broken)
    app = FastAPI()
    app.include_router(config.router, prefix="/config")
    response = TestClient(app).get("/config/env/pending")
    assert response.status_code == 200
    body = response.json()
    assert body["pending"] is False and body["variables"] == [] and body["unknown_containers"] == SERVICES


def test_unreadable_saved_env_is_503(pending_api, monkeypatch):
    def unreadable(*_, **__):
        raise PermissionError("denied")
    monkeypatch.setattr("dotenv.dotenv_values", unreadable)
    response = pending_api("LOG_LEVEL=debug\n", {name: _base() for name in SERVICES})
    assert response.status_code == 503
    assert response.json() == {"detail": "Saved environment could not be read"}


def test_response_never_contains_any_known_value(pending_api):
    values = {key: secrets.token_hex() for key in ("JWT_SECRET", "HEALTH_API_TOKEN", "SMTP_PASSWORD", "ASTERISK_HOST")}
    text = "".join(f"{key}={value}\n" for key, value in values.items())
    stale = [f"{key}=old-{value}" for key, value in values.items()]
    response = pending_api(text, {name: _base(stale) for name in SERVICES})
    assert response.status_code == 200 and response.json()["pending"] is True
    for value in values.values():
        assert value not in response.text
    flags = {item["name"]: item["secret"] for item in response.json()["variables"]}
    assert flags == {"JWT_SECRET": True, "HEALTH_API_TOKEN": True, "SMTP_PASSWORD": True, "ASTERISK_HOST": False}
