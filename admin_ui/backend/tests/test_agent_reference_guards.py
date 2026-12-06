"""B8: pipeline/provider references between Agents and YAML are guarded under the config lock."""

import json
import threading
import time
from secrets import token_hex
from unittest.mock import AsyncMock

import pytest
import yaml
from admin_session_fixture import authorize_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import agents as agents_api
from api import config
from services import agent_references


@pytest.fixture
def env(tmp_path, monkeypatch):
    secret = token_hex()
    base = {
        "providers": {"openai_realtime": {"api_key": secret}, "spare_provider": {"enabled": True}},
        "pipelines": {"local_hybrid": {"llm": "openai_realtime"}, "spare_pipe": {"llm": "openai_realtime"}},
    }
    base_path, local_path = tmp_path / "ai-agent.yaml", tmp_path / "ai-agent.local.yaml"
    base_path.write_text(yaml.safe_dump(base, sort_keys=False))
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(base_path))
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(local_path))
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(config, "_fetch_engine_config_state", AsyncMock(return_value=None))
    monkeypatch.setattr(config, "_validate_ai_agent_config", lambda *args, **kwargs: {"warnings": []})
    monkeypatch.setattr(config, "_migrate_inline_provider_secrets", lambda parsed: False)
    app = FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    app.include_router(config.router, prefix="/api/config")
    client = TestClient(app)
    assert client.post("/api/agents", json={"display_name": "Front Desk", "provider": "openai_realtime",
                                            "prompt": "p"}).status_code == 201
    return client, base, local_path, secret


def _without(base, section, name):
    doc = json.loads(json.dumps(base))
    doc[section].pop(name)
    return yaml.safe_dump(doc, sort_keys=False)


def _assign(client, pipeline):
    return client.patch("/api/agents/front_desk", json={"provider": "", "extra_json": json.dumps({"pipeline": pipeline})})


def test_assignment_after_usage_check_then_delete_is_refused(env):
    client, base, local_path, secret = env
    usage = [a for a in client.get("/api/agents").json() if "spare_pipe" in (a.get("extra_json") or "")]
    assert usage == []  # the UI hint says the pipeline is unused
    assert _assign(client, "spare_pipe").status_code == 200
    before = local_path.read_bytes() if local_path.exists() else None
    response = client.post("/api/config/yaml", json={"content": _without(base, "pipelines", "spare_pipe")})
    assert response.status_code == 409
    assert response.json() == {"detail": "In use by agents", "agents": ["Front Desk"]}
    assert secret not in response.text
    assert (local_path.read_bytes() if local_path.exists() else None) == before


def test_provider_delete_refused_while_agent_references_it(env):
    client, base, _, secret = env
    response = client.post("/api/config/yaml", json={"content": _without(base, "providers", "openai_realtime")})
    assert response.status_code == 409
    assert response.json() == {"detail": "In use by agents", "agents": ["Front Desk"]}
    assert secret not in response.text


def test_assignment_after_delete_is_refused(env):
    client, base, _, secret = env
    assert client.post("/api/config/yaml", json={"content": _without(base, "pipelines", "spare_pipe")}).status_code == 200
    response = _assign(client, "spare_pipe")
    assert response.status_code == 422
    assert response.json() == {"detail": "Unknown pipeline", "field": "pipeline", "value": "spare_pipe"}
    assert secret not in response.text
    saved = client.get("/api/agents/front_desk").json()
    assert saved["provider"] == "openai_realtime" and "spare_pipe" not in (saved.get("extra_json") or "")


def test_create_with_unknown_provider_is_refused_without_a_row(env):
    client, _, _, _ = env
    response = client.post("/api/agents", json={"display_name": "Ghost", "provider": "missing", "prompt": "p"})
    assert response.status_code == 422
    assert response.json() == {"detail": "Unknown provider", "field": "provider", "value": "missing"}
    assert client.get("/api/agents/ghost").status_code == 404


def test_happy_paths_unchanged(env):
    client, base, _, _ = env
    assert client.post("/api/agents", json={"display_name": "Hybrid", "provider": "", "prompt": "p",
                                            "extra_json": json.dumps({"pipeline": "local_hybrid"})}).status_code == 201
    assert _assign(client, "spare_pipe").status_code == 200
    assert client.patch("/api/agents/front_desk", json={"role_label": "Desk"}).status_code == 200
    assert client.post("/api/config/yaml", json={"content": _without(base, "providers", "spare_provider")}).status_code == 200


def test_unchanged_legacy_reference_does_not_block_unrelated_edit(env, tmp_path):
    client, _, _, _ = env
    import sqlite3
    with sqlite3.connect(tmp_path / "agents.db") as db:
        db.execute("UPDATE agents SET provider='retired' WHERE slug='front_desk'")
    assert client.patch("/api/agents/front_desk", json={"role_label": "Desk"}).status_code == 200


def _race(monkeypatch, hook_name, first, second):
    """Run ``second`` while ``first`` is inside the locked reference check."""
    real = getattr(agent_references, hook_name)
    results = {}

    def hooked(*args, **kwargs):
        if "thread" not in results:
            results["thread"] = threading.Thread(target=lambda: results.setdefault("second", second()))
            results["thread"].start()
            time.sleep(0.3)
            results["blocked"] = "second" not in results  # the lock holds the other writer out
        return real(*args, **kwargs)

    monkeypatch.setattr(agent_references, hook_name, hooked)
    results["first"] = first()
    results["thread"].join(10)
    return results


def _status(result):
    return getattr(result, "status_code", 200)


def test_concurrent_delete_then_assignment_serialises(env, monkeypatch):
    _, base, _, _ = env
    content = _without(base, "pipelines", "spare_pipe")
    patch = lambda: agents_api.patch_agent("front_desk", agents_api.AgentPatch(
        provider="", extra_json=json.dumps({"pipeline": "spare_pipe"})))
    results = _race(monkeypatch, "_agent_rows", lambda: config._save_editor_config(content), patch)
    assert results["blocked"] is True
    assert results["first"]["status"] == "success"
    assert _status(results["second"]) == 422


def test_concurrent_assignment_then_delete_serialises(env, monkeypatch):
    _, base, _, _ = env
    content = _without(base, "pipelines", "spare_pipe")

    def delete():
        try:
            return config._save_editor_config(content)
        except agent_references.AgentReferenceError as exc:
            return exc

    patch = lambda: agents_api.patch_agent("front_desk", agents_api.AgentPatch(
        provider="", extra_json=json.dumps({"pipeline": "spare_pipe"})))
    results = _race(monkeypatch, "_current_config", patch, delete)
    assert results["blocked"] is True
    assert _status(results["first"]) == 200
    assert results["second"].status_code == 409 and results["second"].body["agents"] == ["Front Desk"]


def test_import_reports_dangling_references_as_warnings(env, monkeypatch, tmp_path):
    _, _, _, _ = env
    import sqlite3
    with sqlite3.connect(tmp_path / "agents.db") as db:
        db.execute("UPDATE agents SET provider='retired' WHERE slug='front_desk'")
    assert agent_references.dangling_references() == ["Agent Front Desk references missing provider retired"]


def test_import_route_adds_warnings_without_blocking(env, monkeypatch, tmp_path):
    client, _, _, _ = env
    import io
    import sqlite3
    import zipfile
    from migrations import m4_agent_text
    from services import config_writers
    monkeypatch.setattr(config_writers, "import_backup", lambda *args, **kwargs: None)
    monkeypatch.setattr(m4_agent_text, "run_pending", lambda: True)
    with sqlite3.connect(tmp_path / "agents.db") as db:
        db.execute("UPDATE agents SET extra_json=? WHERE slug='front_desk'", (json.dumps({"pipeline": "gone"}),))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ai-agent.yaml", "providers: {}\n")
    response = client.post("/api/config/import", files={"file": ("backup.zip", buffer.getvalue())})
    assert response.status_code == 200
    assert response.json()["warnings"] == ["Agent Front Desk references missing pipeline gone"]
