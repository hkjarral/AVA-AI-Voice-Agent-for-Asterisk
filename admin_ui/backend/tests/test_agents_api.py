from pathlib import Path

import pytest
from admin_session_fixture import authorize_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api import agents as agents_api
from agents_store import AgentsStore
from starter_agents import seed_starter_agents

@pytest.fixture
def client(tmp_path, monkeypatch):
    db = str(tmp_path / "agents.db")
    yaml_path = tmp_path / "ai-agent.yaml"
    contexts_dir = tmp_path / "contexts"
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))
    monkeypatch.setattr(agents_api, "_yaml_path", lambda: str(yaml_path))
    monkeypatch.setattr(agents_api, "_contexts_dir", lambda: str(contexts_dir))
    # stats endpoint reads a call-history DB path that won't exist in tests -> returns zeros
    app = FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    return TestClient(app)

def test_crud_roundtrip(client):
    r = client.post("/api/agents", json={"display_name": "Maria - Vendas",
        "provider": "openai_realtime", "prompt": "p", "extension": "801"})
    assert r.status_code == 201 and r.json()["slug"] == "maria_vendas"
    assert any(a["slug"] == "maria_vendas" for a in client.get("/api/agents").json())
    r = client.patch("/api/agents/maria_vendas", json={"role_label": "Vendas"})
    assert r.json()["role_label"] == "Vendas"
    assert client.delete("/api/agents/maria_vendas").status_code == 204


@pytest.mark.parametrize("policy", [
    {"timeout_action": "transfer"},
    {"timeout_action": "other"},
    {"timeout_action": "transfer", "fallback_destination": "missing"},
    {"timeout_action": "transfer", "fallback_destination": "reception", "transfer_message": " "},
])
def test_inactivity_fallback_rejects_invalid_direct_api_requests(client, monkeypatch, policy):
    import json
    from services import onboarding
    monkeypatch.setattr(onboarding, "effective_config", lambda: {"providers": {"local": {}}, "tools": {"transfer": {"destinations": {
        "reception": {"type": "queue", "target": "600"},
    }}}})
    response = client.post("/api/agents", json={"display_name": "Fallback", "provider": "local", "prompt": "p",
        "extra_json": json.dumps({"no_input": policy})})
    assert response.status_code == 422


def test_inactivity_fallback_roundtrip_and_scope_changes_are_validated(client, monkeypatch):
    import json
    from services import onboarding
    monkeypatch.setattr(onboarding, "effective_config", lambda: {"providers": {"local": {}}, "tools": {"transfer": {"destinations": {
        "reception": {"type": "queue", "target": "600"},
    }}}})
    extra = {"future_setting": {"keep": True}, "no_input": {
        "timeout_action": "transfer", "fallback_destination": "reception", "initial_timeout_sec": 42,
    }}
    response = client.post("/api/agents", json={"display_name": "Fallback", "provider": "local", "prompt": "p",
        "extra_json": json.dumps(extra)})
    assert response.status_code == 201
    saved = client.get("/api/agents/fallback").json()
    assert json.loads(saved["extra_json"]) == extra
    response = client.patch("/api/agents/fallback", json={"tool_configs_json": json.dumps({
        "transfer": {"destination_policy": "none"},
    })})
    assert response.status_code == 422
    assert client.patch("/api/agents/fallback", json={"extra_json": None}).status_code == 200


def test_tool_configs_are_validated_and_canonicalized(client):
    raw = {
        "transfer": {
            "destination_policy": "selected",
            "destination_keys": ["sales", "support", "sales"],
        },
        "google_calendar": {
            "calendar_policy": "selected",
            "calendar_keys": ["sales", "sales"],
        },
        "microsoft_calendar": {
            "account_policy": "selected",
            "account_keys": ["dispatch"],
        },
        "voicemail": {
            "mailbox_policy": "selected",
            "mailbox_key": "support",
        },
    }
    response = client.post(
        "/api/agents",
        json={
            "display_name": "Scoped",
            "provider": "local",
            "prompt": "p",
            "tool_configs_json": __import__("json").dumps(raw),
        },
    )
    assert response.status_code == 201, response.text
    stored = __import__("json").loads(response.json()["tool_configs_json"])
    assert stored["transfer"] == {
        "destination_policy": "selected",
        "destination_keys": ["sales", "support"],
    }
    assert stored["google_calendar"]["calendar_keys"] == ["sales"]
    assert stored["microsoft_calendar"]["account_keys"] == ["dispatch"]
    assert stored["voicemail"]["mailbox_key"] == "support"


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "[]",
        '{"calendar":{"policy":"none"}}',
        '{"transfer":{"destination_policy":"all"}}',
        '{"transfer":{"destination_policy":"none","destination_keys":["sales"]}}',
        '{"google_calendar":{"calendar_policy":"all","calendar_keys":[]}}',
        '{"microsoft_calendar":{"account_policy":"none","account_keys":["dispatch"]}}',
        '{"voicemail":{"mailbox_policy":"none","mailbox_key":"support"}}',
    ],
)
def test_invalid_tool_configs_rejected(client, raw):
    response = client.post(
        "/api/agents",
        json={
            "display_name": "Bad Policy",
            "provider": "local",
            "prompt": "p",
            "tool_configs_json": raw,
        },
    )
    assert response.status_code == 422


def test_agent_hangup_policy_is_validated_and_canonicalized(client):
    response = client.post(
        "/api/agents",
        json={
            "display_name": "Russian Confirmation",
            "provider": "local",
            "prompt": "p",
            "hangup_policy_json": __import__("json").dumps(
                {"strategy": "extend", "end_call": [" Да ", "нет", "да"]}
            ),
        },
    )
    assert response.status_code == 201, response.text
    assert __import__("json").loads(response.json()["hangup_policy_json"]) == {
        "strategy": "extend",
        "end_call": ["да", "нет"],
    }


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        '{"strategy":"all","end_call":["bye"]}',
        '{"strategy":"extend","end_call":[]}',
        '{"strategy":"inherit","end_call":["bye"]}',
    ],
)
def test_invalid_agent_hangup_policy_is_rejected(client, raw):
    response = client.post(
        "/api/agents",
        json={
            "display_name": "Bad Hangup Policy",
            "provider": "local",
            "prompt": "p",
            "hangup_policy_json": raw,
        },
    )
    assert response.status_code == 422

def test_delete_default_with_others_promotes(client):
    client.post("/api/agents", json={"display_name": "A", "provider": "local", "prompt": "p"})
    client.post("/api/agents", json={"display_name": "B", "provider": "local", "prompt": "p"})
    client.delete("/api/agents/a")
    agents = {a["slug"]: a for a in client.get("/api/agents").json()}
    assert agents["b"]["is_default"] == 1

def test_dialplan_snippet(client):
    client.post("/api/agents", json={"display_name": "Sales", "provider": "local",
                                     "prompt": "p", "extension": "801"})
    text = client.get("/api/agents/sales/dialplan").json()["dialplan"]
    assert "Set(AI_AGENT=sales)" in text and "Stasis(" in text and "801" in text

def test_templates_listed(client):
    names = {t["id"] for t in client.get("/api/agents/templates").json()}
    assert {"receptionist", "after_hours", "appointment_booker"} <= names


def test_starter_set_creates_exactly_three_agents_once(client):
    response = client.post(
        "/api/agents/starter-set",
        json={"provider": "openai_realtime", "assistant_name": "Ava"},
    )
    assert response.status_code == 200
    assert response.json()["created"] == ["receptionist", "sales", "support"]
    agents = client.get("/api/agents").json()
    assert {agent["slug"] for agent in agents} == {"receptionist", "sales", "support"}
    assert next(agent for agent in agents if agent["slug"] == "receptionist")["is_default"] == 1
    assert all(__import__("json").loads(agent["tools_json"]) == ["hangup_call"] for agent in agents)

    second = client.post(
        "/api/agents/starter-set", json={"provider": "openai_realtime"}
    )
    assert second.json()["already_configured"] is True
    assert len(client.get("/api/agents").json()) == 3


def test_pipeline_starter_set_preserves_profile_provider(client):
    response = client.post(
        "/api/agents/starter-set",
        json={"provider": "local", "pipeline": "local_hybrid"},
    )

    assert response.status_code == 200
    agents = client.get("/api/agents").json()
    assert len(agents) == 3
    assert all(agent["provider"] == "local" for agent in agents)
    assert all(
        __import__("json").loads(agent["extra_json"])["pipeline"] == "local_hybrid"
        for agent in agents
    )


def test_starter_set_uses_defaults_for_whitespace_name_and_role(client):
    response = client.post(
        "/api/agents/starter-set",
        json={
            "provider": "openai_realtime",
            "assistant_name": "   ",
            "assistant_role": "\t",
        },
    )

    assert response.status_code == 200
    receptionist = next(
        agent for agent in client.get("/api/agents").json()
        if agent["slug"] == "receptionist"
    )
    assert receptionist["prompt"].startswith("You are AVA,")
    assert "expected of a voice assistant." in receptionist["prompt"]


def test_starter_set_rolls_back_when_default_selection_fails(tmp_path, monkeypatch):
    with AgentsStore(db_path=str(tmp_path / "agents.db")) as store:
        def fail_default(_slug):
            raise RuntimeError("default write failed")

        monkeypatch.setattr(store, "_set_default", fail_default)

        with pytest.raises(RuntimeError, match="default write failed"):
            seed_starter_agents(store, provider="openai_realtime")

        assert store.list_all() == []


def test_starter_set_waits_for_pending_legacy_context_migration(
    client, tmp_path, monkeypatch
):
    yaml_path = tmp_path / "ai-agent.yaml"
    contexts_dir = tmp_path / "contexts"
    contexts_dir.mkdir()
    yaml_path.write_text(
        "contexts:\n  legacy_sales:\n    provider: openai_realtime\n    prompt: legacy\n"
    )
    monkeypatch.setattr(agents_api, "_yaml_path", lambda: str(yaml_path))
    monkeypatch.setattr(agents_api, "_contexts_dir", lambda: str(contexts_dir))

    response = client.post(
        "/api/agents/starter-set", json={"provider": "openai_realtime"}
    )

    assert response.status_code == 200
    assert response.json() == {
        "created": [],
        "already_configured": False,
        "legacy_contexts_pending": True,
    }
    assert client.get("/api/agents").json() == []


def test_manual_agent_create_waits_for_pending_legacy_context_migration(
    client, tmp_path
):
    (tmp_path / "ai-agent.yaml").write_text(
        "contexts:\n  legacy_support:\n    provider: openai_realtime\n    prompt: legacy\n"
    )

    response = client.post(
        "/api/agents",
        json={
            "display_name": "Manual Agent",
            "provider": "openai_realtime",
            "prompt": "manual",
        },
    )

    assert response.status_code == 409
    assert "Legacy Context import is pending" in response.json()["detail"]
    assert client.get("/api/agents").json() == []


def test_completed_migration_allows_replacement_agent_after_store_is_emptied(
    client, tmp_path
):
    (tmp_path / "ai-agent.yaml").write_text(
        "contexts:\n  legacy_support:\n    provider: openai_realtime\n    prompt: retained\n"
    )
    with agents_api._store() as store:
        with store.conn:
            store.conn.execute(
                "INSERT INTO schema_migrations(version, applied_at, contexts_hash) "
                "VALUES (1, '2026-07-17T00:00:00Z', 'retained')"
            )

    response = client.post(
        "/api/agents",
        json={
            "display_name": "Replacement Agent",
            "provider": "openai_realtime",
            "prompt": "replacement",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["slug"] == "replacement_agent"


def test_completed_migration_allows_starter_reseed_after_store_is_emptied(
    client, tmp_path
):
    (tmp_path / "ai-agent.yaml").write_text(
        "contexts:\n  legacy_support:\n    provider: openai_realtime\n    prompt: retained\n"
    )
    with agents_api._store() as store:
        with store.conn:
            store.conn.execute(
                "INSERT INTO schema_migrations(version, applied_at, contexts_hash) "
                "VALUES (1, '2026-07-17T00:00:00Z', 'retained')"
            )

    response = client.post(
        "/api/agents/starter-set", json={"provider": "openai_realtime"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["created"] == ["receptionist", "sales", "support"]


def test_starter_target_prefers_default_full_agent_over_stale_active_pipeline():
    provider, pipeline = agents_api._starter_target_from_config(
        {
            "default_provider": "primary_openai",
            "active_pipeline": "stale_hybrid",
            "providers": {
                "primary_openai": {"type": "openai_realtime"},
                "stt": {"type": "deepgram_stt"},
            },
            "pipelines": {"stale_hybrid": {"stt": "stt"}},
        }
    )

    assert (provider, pipeline) == ("primary_openai", None)


def test_starter_target_keeps_local_profile_provider_for_pipeline():
    provider, pipeline = agents_api._starter_target_from_config(
        {
            "default_provider": "local_hybrid",
            "active_pipeline": "local_hybrid",
            "providers": {
                "local": {"type": "full", "capabilities": ["stt", "llm", "tts"]},
            },
            "pipelines": {
                "local_hybrid": {
                    "stt": "local_stt",
                    "llm": "native_llm",
                    "tts": "local_tts",
                },
            },
        }
    )

    assert (provider, pipeline) == ("local", "local_hybrid")


def test_templates_are_packaged_outside_runtime_data_volume():
    """Compose mounts /app/data, so immutable assets must live under /app/api."""
    expected = Path(agents_api.__file__).parent / "data" / "agent_templates.json"
    assert Path(agents_api.TEMPLATES_PATH).resolve() == expected.resolve()
    assert expected.is_file()

def test_stats_zero_for_new_agent(client):
    client.post("/api/agents", json={"display_name": "S", "provider": "local", "prompt": "p"})
    s = client.get("/api/agents/s/stats").json()
    assert s == {"calls_30d": 0, "last_call": None}

def test_create_duplicate_slug_returns_422(client):
    client.post("/api/agents", json={"display_name": "Dup", "provider": "local", "prompt": "p"})
    r = client.post("/api/agents", json={"display_name": "Dup", "provider": "local", "prompt": "p2"})
    assert r.status_code == 422

def test_patch_missing_agent_404(client):
    assert client.patch("/api/agents/ghost", json={"role_label": "x"}).status_code == 404

def test_dialplan_missing_agent_404(client):
    assert client.get("/api/agents/ghost/dialplan").status_code == 404

def test_set_default_endpoint_switches_default(client):
    client.post("/api/agents", json={"display_name": "A", "provider": "local", "prompt": "p"})
    client.post("/api/agents", json={"display_name": "B", "provider": "local", "prompt": "p"})
    client.post("/api/agents/b/default")
    agents = {a["slug"]: a for a in client.get("/api/agents").json()}
    assert agents["b"]["is_default"] == 1 and agents["a"]["is_default"] == 0

def test_deactivate_via_patch_promotes_other(client):
    client.post("/api/agents", json={"display_name": "A", "provider": "local", "prompt": "p"})
    client.post("/api/agents", json={"display_name": "B", "provider": "local", "prompt": "p"})
    # a is default (created first); deactivate it -> b should become default
    client.patch("/api/agents/a", json={"is_active": False})
    agents = {a["slug"]: a for a in client.get("/api/agents").json()}
    assert agents["b"]["is_default"] == 1
    assert agents["a"]["is_active"] == 0

import sqlite3 as _sqlite3

def _seed_history(path, rows):
    c = _sqlite3.connect(path)
    c.execute(
        "CREATE TABLE call_records (id TEXT, call_id TEXT, context_name TEXT, outcome TEXT, "
        "duration_seconds REAL, start_time TEXT, routing_method TEXT)"
    )
    for i, (ctx, outcome, dur, rm) in enumerate(rows):
        c.execute(
            "INSERT INTO call_records VALUES (?,?,?,?,?,?,?)",
            (str(i), str(i), ctx, outcome, dur, "2026-06-13T00:0%d:00" % (i % 6), rm),
        )
    c.commit()
    c.close()


def test_summary_counts(tmp_path, monkeypatch):
    from api import agents as agents_api
    from agents_store import AgentsStore
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))
    store = AgentsStore(db_path=db)
    store.create(display_name="Alpha", provider="x", prompt="p")
    store.create(display_name="Beta", provider="x", prompt="p")

    hist = str(tmp_path / "calls.db")
    _seed_history(hist, [
        ("alpha", None, 60.0, "ai_agent"),
        ("alpha", "transferred", 30.0, "ai_agent"),
        ("beta", "transferred", 45.0, "ai_context"),
        ("beta", None, 90.0, "default"),
        ("beta", None, 120.0, "ai_agent"),
    ])
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.get("/api/agents/summary")
    assert r.status_code == 200
    data = r.json()
    assert data["total_routed"] == 5
    assert data["total_transfers"] == 2
    assert data["active_agents"] == 2
    assert data["active_calls"] == 0  # no engine running in tests


def test_stats_batch(tmp_path, monkeypatch):
    from api import agents as agents_api
    from agents_store import AgentsStore
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))
    store = AgentsStore(db_path=db)
    store.create(display_name="Agent One", provider="x", prompt="p")
    store.create(display_name="Agent Two", provider="x", prompt="p")

    hist = str(tmp_path / "calls.db")
    _seed_history(hist, [
        ("agent_one", None, 60.0, "ai_agent"),
        ("agent_one", "transferred", 40.0, "ai_agent"),
        ("agent_one", None, 80.0, "ai_agent"),
    ])
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.get("/api/agents/stats-batch")
    assert r.status_code == 200
    batch = {row["slug"]: row for row in r.json()}
    assert batch["agent_one"]["calls"] == 3
    assert batch["agent_one"]["transfers"] == 1
    assert batch["agent_one"]["avg_duration_seconds"] == round((60.0 + 40.0 + 80.0) / 3, 1)
    assert batch["agent_two"]["calls"] == 0
    assert batch["agent_two"]["transfers"] == 0
    assert batch["agent_two"]["avg_duration_seconds"] == 0.0
    assert batch["agent_two"]["last_call"] is None


def test_distribution(tmp_path, monkeypatch):
    from api import agents as agents_api
    from agents_store import AgentsStore
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))

    hist = str(tmp_path / "calls.db")
    _seed_history(hist, [
        ("alpha", None, 10.0, "ai_agent"),
        ("alpha", None, 10.0, "ai_agent"),
        ("alpha", None, 10.0, "ai_agent"),
        ("beta", None, 10.0, "ai_agent"),
        ("beta", None, 10.0, "ai_agent"),
        ("gamma", None, 10.0, "ai_agent"),
        (None, None, 10.0, "ai_agent"),   # NULL context — should be excluded
        ("", None, 10.0, "ai_agent"),     # empty context — should be excluded
    ])
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.get("/api/agents/distribution")
    assert r.status_code == 200
    items = r.json()
    assert items[0] == {"context_name": "alpha", "count": 3}
    assert items[1] == {"context_name": "beta", "count": 2}
    assert items[2] == {"context_name": "gamma", "count": 1}
    assert len(items) == 3  # NULL/empty excluded


def test_routing_methods(tmp_path, monkeypatch):
    from api import agents as agents_api
    from agents_store import AgentsStore
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))

    hist = str(tmp_path / "calls.db")
    _seed_history(hist, [
        ("ctx", None, 10.0, "ai_agent"),
        ("ctx", None, 10.0, "ai_agent"),
        ("ctx", None, 10.0, "ai_context"),
        ("ctx", None, 10.0, "default"),
        ("ctx", None, 10.0, None),        # NULL → unknown
    ])
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.get("/api/agents/routing-methods")
    assert r.status_code == 200
    data = r.json()
    assert data["ai_agent"] == 2
    assert data["ai_context"] == 1
    assert data["default"] == 1
    assert data["unknown"] == 1


def test_routing_methods_missing_column(tmp_path, monkeypatch):
    from api import agents as agents_api
    from agents_store import AgentsStore
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))

    # Create call_records table WITHOUT routing_method column
    hist = str(tmp_path / "calls.db")
    conn = _sqlite3.connect(hist)
    conn.execute(
        "CREATE TABLE call_records (id TEXT, context_name TEXT, outcome TEXT, duration_seconds REAL)"
    )
    conn.execute("INSERT INTO call_records VALUES ('1','ctx',NULL,30.0)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)
    r = c.get("/api/agents/routing-methods")
    assert r.status_code == 200
    data = r.json()
    # Column missing but the table has 1 legacy row: count it as 'unknown' (not hidden),
    # so the panel agrees with the other dashboards on an upgraded-but-unmigrated install.
    assert data == {"ai_agent": 0, "ai_context": 0, "default": 0, "unknown": 1}


def test_aggregate_endpoints_resilient_to_missing_table(tmp_path, monkeypatch):
    """summary, stats-batch, distribution return 200 with zero/empty when DB has no call_records."""
    from api import agents as agents_api
    from agents_store import AgentsStore

    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))
    store = AgentsStore(db_path=db)
    store.create(display_name="Alpha", provider="x", prompt="p")

    # DB file exists but has NO call_records table
    hist = str(tmp_path / "empty.db")
    conn = _sqlite3.connect(hist)
    conn.execute("CREATE TABLE other_table (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(agents_api, "CALL_HISTORY_DB", hist)

    app = __import__("fastapi").FastAPI()
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    from fastapi.testclient import TestClient
    c = TestClient(app)

    r = c.get("/api/agents/summary")
    assert r.status_code == 200
    data = r.json()
    assert data["total_routed"] == 0
    assert data["total_transfers"] == 0

    r = c.get("/api/agents/stats-batch")
    assert r.status_code == 200
    batch = r.json()
    assert isinstance(batch, list)
    assert all(row["calls"] == 0 for row in batch)

    r = c.get("/api/agents/distribution")
    assert r.status_code == 200
    assert r.json() == []


def test_create_pipeline_only_agent_no_provider_key(client):
    r = client.post("/api/agents", json={
        "display_name": "NoPK", "prompt": "p",
        "extra_json": '{"pipeline": "local_hybrid"}'})
    assert r.status_code == 201
    assert r.json()["provider"] == ""

def test_create_pipeline_only_agent_succeeds(client):
    r = client.post("/api/agents", json={
        "display_name": "Hybrid", "provider": "", "prompt": "p",
        "extra_json": '{"pipeline": "local_hybrid"}'})
    assert r.status_code == 201, r.text
    assert r.json()["provider"] == ""

def test_create_without_provider_or_pipeline_rejected(client):
    r = client.post("/api/agents", json={
        "display_name": "Nope", "provider": "", "prompt": "p"})
    assert r.status_code == 422

def test_create_with_provider_still_works(client):
    r = client.post("/api/agents", json={
        "display_name": "Mono", "provider": "openai_realtime", "prompt": "p"})
    assert r.status_code == 201

def test_patch_clearing_provider_requires_pipeline(client):
    client.post("/api/agents", json={
        "display_name": "Edit Me", "provider": "openai_realtime", "prompt": "p"})
    bad = client.patch("/api/agents/edit_me", json={"provider": "", "extra_json": "{}"})
    assert bad.status_code == 422
    ok = client.patch("/api/agents/edit_me",
                       json={"provider": "", "extra_json": '{"pipeline": "local_hybrid"}'})
    assert ok.status_code == 200 and ok.json()["provider"] == ""

def test_patch_null_clears_json_columns(client):
    # Pipeline-only agent: pipeline lives in extra_json, provider empty.
    client.post("/api/agents", json={
        "display_name": "Switcher", "provider": "", "prompt": "p",
        "tools_json": '["transfer"]', "extra_json": '{"pipeline": "local_hybrid"}'})
    # Switch to a monolithic provider and clear the JSON columns (the UI sends null).
    r = client.patch("/api/agents/switcher", json={
        "provider": "openai_realtime", "tools_json": None,
        "tool_configs_json": None, "extra_json": None})
    assert r.status_code == 200
    row = r.json()
    # The stale pipeline/tools must actually be gone — not silently retained.
    assert row["provider"] == "openai_realtime"
    assert row["extra_json"] in (None, "")
    assert row["tools_json"] in (None, "")
    assert row["tool_configs_json"] in (None, "")

def _seed_patch_target(client):
    """Create the agent the null-handling PATCH tests operate on and return its slug."""
    r = client.post("/api/agents", json={
        "display_name": "Null Target", "provider": "openai_realtime", "prompt": "original prompt",
        "role_label": "Sales", "greeting": "hello", "notes": "n"})
    assert r.status_code == 201
    return r.json()["slug"]

@pytest.mark.parametrize("field", ["display_name", "prompt"])
def test_patch_null_required_field_returns_422_and_leaves_row_unchanged(client, field):
    """An explicit null for a required text field is a 422 with the field in loc and writes nothing."""
    slug = _seed_patch_target(client)
    before = client.get(f"/api/agents/{slug}").json()
    r = client.patch(f"/api/agents/{slug}", json={field: None, "role_label": "Changed"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail[0]["loc"] == ["body", field]
    assert detail[0]["type"] == "value_error"
    assert client.get(f"/api/agents/{slug}").json() == before

def test_patch_omitted_required_fields_stay_unchanged(client):
    """A PATCH that omits display_name and prompt leaves both values as stored."""
    slug = _seed_patch_target(client)
    r = client.patch(f"/api/agents/{slug}", json={"role_label": "Support"})
    assert r.status_code == 200
    row = r.json()
    assert row["role_label"] == "Support"
    assert row["display_name"] == "Null Target"
    assert row["prompt"] == "original prompt"

@pytest.mark.parametrize("field", ["display_name", "prompt"])
def test_patch_empty_string_required_field_is_still_accepted(client, field):
    """An empty string for a required text field keeps its existing behavior and is stored as is."""
    slug = _seed_patch_target(client)
    r = client.patch(f"/api/agents/{slug}", json={field: ""})
    assert r.status_code == 200
    assert r.json()[field] == ""

def test_patch_null_nullable_field_still_clears_it(client):
    """Explicit nulls on nullable columns clear them and leave the other fields as stored."""
    slug = _seed_patch_target(client)
    r = client.patch(f"/api/agents/{slug}", json={"role_label": None, "greeting": None})
    assert r.status_code == 200
    row = r.json()
    assert row["role_label"] is None and row["greeting"] is None
    assert row["greeting_owned_at"]  # Clearing nullable text remains an operator choice.
    assert row["notes"] == "n" and row["prompt"] == "original prompt"
    assert row["display_name"] == "Null Target" and row["provider"] == "openai_realtime"

def test_reconcile_adds_new_yaml_context(client, tmp_path, monkeypatch):
    import yaml as _yaml
    from api import agents as agents_api
    (tmp_path / "contexts").mkdir()
    (tmp_path / "ai-agent.yaml").write_text(_yaml.dump({"contexts": {"newctx": {"provider": "a", "prompt": "hello"}}}))
    monkeypatch.setattr(agents_api, "_yaml_path", lambda: str(tmp_path / "ai-agent.yaml"))
    monkeypatch.setattr(agents_api, "_contexts_dir", lambda: str(tmp_path / "contexts"))
    r = client.post("/api/agents-migration/reconcile")
    assert r.status_code == 200
    assert any(c == ["added", "newctx"] or tuple(c) == ("added", "newctx") for c in r.json()["changed"])
    assert any(a["slug"] == "newctx" and a["is_operator_managed"] == 0 for a in client.get("/api/agents").json())


# --- v7 Agents OpenAPI follow-up -------------------------------------------------

def test_get_agent_by_slug(client):
    client.post("/api/agents", json={"display_name": "Sales", "provider": "local",
                                     "prompt": "p", "extension": "801"})
    r = client.get("/api/agents/sales")
    assert r.status_code == 200
    body = r.json()
    assert body["slug"] == "sales" and body["display_name"] == "Sales"
    # wire-compat: flags stay int 0/1, not bool
    assert body["is_active"] in (0, 1) and isinstance(body["is_active"], int)

def test_get_agent_by_slug_404(client):
    assert client.get("/api/agents/does-not-exist").status_code == 404

def test_slug_route_does_not_shadow_literal_routes(client):
    # /agents/templates and friends must still resolve as literals, not as {slug}.
    assert client.get("/api/agents/templates").status_code == 200
    assert isinstance(client.get("/api/agents/templates").json(), list)
    assert "ai_agent" in client.get("/api/agents/routing-methods").json()

def test_openapi_surfaces_agents_schema(client):
    """response_model wiring must produce typed schemas (not empty) in the spec."""
    spec = client.get("/openapi.json").json()
    assert "/api/agents/{slug}" in spec["paths"]
    assert "AgentOut" in spec["components"]["schemas"]
    agent_out = spec["components"]["schemas"]["AgentOut"]
    # every stored column is declared so no field is silently dropped
    for col in ("id", "slug", "display_name", "provider", "prompt",
                "is_active", "is_default", "is_operator_managed",
                "created_at", "updated_at"):
        assert col in agent_out["properties"], col
    # list endpoint returns an array of AgentOut, not a bare object
    list_schema = spec["paths"]["/api/agents"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert list_schema.get("type") == "array"

def _load_backend_main():
    """Load admin_ui/backend/main.py by path so it can't be shadowed by the
    repo-root main.py (the CLI entrypoint, which has no `app`). Skips when the
    full backend deps (docker, etc.) aren't installed in this environment."""
    import importlib.util
    from pathlib import Path

    main_path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("admin_ui_backend_main", main_path)
    if spec is None or spec.loader is None:
        pytest.skip(f"could not build import spec for {main_path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ImportError as exc:  # only skip for missing optional backend deps
        pytest.skip(f"admin_ui backend main.py not importable: {exc}")
    return module

def test_main_app_openapi_version_and_tag(monkeypatch):
    """version literal + agents tag description live in admin_ui/backend/main.py."""
    # Schema inspection must not create/rotate credentials in a developer checkout.
    monkeypatch.setattr("auth.ensure_default_user", lambda: None)
    main = _load_backend_main()
    from src import __version__
    assert main.app.version == __version__
    spec = main.app.openapi()
    tags = {t["name"]: t.get("description", "") for t in spec.get("tags", [])}
    assert tags.get("agents")  # present with a non-empty description


def test_patch_receipt_only_reports_new_agent_revision_and_preserves_the_row(client):
    created = client.post("/api/agents", json={"display_name":"Receipt", "provider":"local", "prompt":"initial"}).json()
    url = "/api/agents/" + created["slug"]
    changed = client.patch(url, json={"prompt":"updated"}).json()
    receipt = changed.pop("save_receipt")
    assert changed == client.get(url).json()
    revision, = receipt["revisions"]
    assert revision["target"] == "agent:" + created["slug"] and revision["rev"] > 0
    assert "save_receipt" not in client.patch(url, json={"prompt":"updated"}).json()
