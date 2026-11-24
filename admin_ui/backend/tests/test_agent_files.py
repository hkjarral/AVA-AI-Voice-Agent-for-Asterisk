"""Portable Agent documents use synthetic configs, DBs and the mounted HTTP handlers."""

from concurrent.futures import ThreadPoolExecutor
import json
from secrets import token_hex

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents_store import AgentsStore
from services.config_actor import SYSTEM
from services.revisions import RevisionStore
from services.route_policy import get_principal


@pytest.fixture
def site(tmp_path, monkeypatch):
    from api import agents
    import settings
    from types import SimpleNamespace

    path = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    for attr, name in (
        ("CONFIG_PATH", "ai-agent.yaml"),
        ("LOCAL_CONFIG_PATH", "ai-agent.local.yaml"),
        ("ENV_PATH", ".env"),
    ):
        monkeypatch.setattr(settings, attr, str(tmp_path / name))
    with open(settings.CONFIG_PATH, "w") as f:
        yaml.safe_dump(
            {
                "config_version": 6,
                "default_provider": "desk",
                "asterisk": {"app_name": "fixture-app"},
                "providers": {
                    "local": {"enabled": False},
                    "desk": {
                        "type": "openai_realtime",
                        "greeting": "Welcome home",
                        "instructions": "Public role",
                    },
                },
                "contexts": {},
            },
            f,
        )
    app = FastAPI()
    app.include_router(agents.router, prefix="/api")
    principal = SimpleNamespace(is_admin=True)
    app.dependency_overrides[get_principal] = lambda: principal
    return TestClient(app), path, principal


def portable(name="Sample"):
    return {
        "format": "ava-agent",
        "format_version": 1,
        "exported_from": "8.0.0",
        "agent": {
            "display_name": name,
            "engine": {"kind": "provider", "name": "desk"},
            "voice": "alloy",
            "greeting": 'Hello, "visitor".',
            "prompt": "Use the caller's words.",
            "tools": [{"name": "hangup_call", "settings": {}}],
            "advanced": {},
        },
    }


def test_zero_agent_inspect_is_read_only_then_create_is_inactive_single_undoable_revision(
    site,
):
    from services.config_undo import undo_revision

    client, path, _ = site
    doc = portable()
    doc["agent"]["tools"].append({"name": "missing_tool", "settings": {}})
    doc["agent"]["slug"] = "../Test / desk"
    check = client.post("/api/agents/import/inspect", json=doc)
    assert check.status_code == 200
    assert (
        check.json()["missing_tools"] == ["missing_tool"]
        and check.json()["slug"] == "test_desk"
    )
    assert not path.exists()
    created = client.post("/api/agents/import", json=doc)
    assert created.status_code == 201
    result = created.json()
    assert not result["is_active"] and result["revision"]
    with AgentsStore() as store:
        row = store.get_by_slug("test_desk")
        assert (
            not row["is_active"]
            and not row["is_default"]
            and store.get_default() is None
        )
        assert json.loads(row["tools_json"]) == ["hangup_call"]
    history = RevisionStore()
    assert (
        len(history.list()) == 1
        and history.get(result["revision"]).summary == "Agent imported from file"
    )
    assert undo_revision(result["revision"], SYSTEM).ok
    with AgentsStore() as store:
        assert store.list_all() == []


def test_export_masks_credentials_resolves_default_and_reimports_on_second_install(
    site, tmp_path, monkeypatch
):
    from src.core.agent_text_markers import owns_text

    client, path, principal = site
    private = token_hex(28)
    with AgentsStore() as store:
        store.create(
            display_name="Museum Guide",
            provider="desk",
            prompt="",
            voice="alloy",
            notes="Public note",
            tools_json=json.dumps(
                {
                    "hangup_call": {
                        "label": "Public label",
                        "headers": {"X-Arbitrary": private},
                        "url": "https://fixture.invalid/" + private,
                    }
                }
            ),
        )
    result = client.get("/api/agents/museum_guide/export")
    assert (
        result.status_code == 200
        and private not in result.text
        and "«secret" not in result.text
    )
    doc = result.json()
    assert (
        doc["agent"]["greeting"] == "Welcome home"
        and doc["agent"]["prompt"] == "Public role"
    )
    assert "default route" in doc["agent"]["note"].lower()
    assert doc["agent"]["tools"] == [
        {"name": "hangup_call", "settings": {"label": "Public label"}}
    ]
    principal.is_admin = False
    viewer = client.get("/api/agents/museum_guide/export")
    assert viewer.status_code == 200
    for text in (
        "Museum Guide",
        "Welcome home",
        "Public role",
        "Public label",
        "Public note",
        private,
    ):
        assert text not in viewer.text
    principal.is_admin = True
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "second" / "agents.db"))
    assert client.post("/api/agents/import", json=doc).status_code == 201
    with AgentsStore() as store:
        row = store.get_by_slug("museum_guide")
        assert (
            row["greeting"] == "Welcome home"
            and owns_text(row, "greeting")
            and owns_text(row, "prompt")
        )
        assert row["notes"] == "Public note" and not row["is_active"]
    assert (
        client.get("/api/agents/museum_guide/export").json()["agent"]["tools"]
        == doc["agent"]["tools"]
    )


@pytest.mark.parametrize(
    "case",
    [
        "version",
        "wrong_type",
        "unknown",
        "large",
        "many_tools",
        "prompt",
        "key",
        "header",
        "url",
        "bearer",
        "marker",
        "duplicate",
    ],
)
def test_refused_files_are_bounded_value_free_and_never_written(site, case):
    client, path, _ = site
    private = token_hex(24)
    doc = portable()
    a = doc["agent"]
    switches = {
        "version": lambda: doc.update(format_version=2),
        "wrong_type": lambda: a.update(greeting=123),
        "unknown": lambda: a.update(unexpected=private),
        "large": lambda: a.update(prompt="x" * 300_000),
        "many_tools": lambda: a.update(
            tools=[{"name": f"custom_{i}", "settings": {}} for i in range(51)]
        ),
        "prompt": lambda: a.update(prompt="é" * 33000),
        "key": lambda: a["tools"][0]["settings"].update(api_key=private),
        "header": lambda: a["tools"][0]["settings"].update(
            headers={"X-Custom": private}
        ),
        "url": lambda: a.update(prompt="Read https://fixture.invalid/v/" + private),
        "bearer": lambda: a.update(greeting="Bearer " + private),
        "marker": lambda: a["tools"][0]["settings"].update(previous={"set": True}),
    }
    if case != "duplicate":
        switches[case]()
    raw = json.dumps(doc)
    if case == "duplicate":
        raw = raw.replace(
            '"format_version": 1', '"format_version": 2, "format_version": 1'
        )
    for route in ("inspect", "create"):
        url = "/api/agents/import" + ("/inspect" if route == "inspect" else "")
        response = client.post(
            url, content=raw, headers={"content-type": "application/json"}
        )
        assert response.status_code in (413, 422) and private not in response.text
    assert not path.exists()


def test_colliding_parallel_imports_preserve_default_and_existing_rows(site):
    from services.agent_files import import_agent

    client, path, _ = site
    with AgentsStore() as store:
        original = store.create(
            display_name="Sample", provider="desk", prompt="Original prompt"
        )
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(lambda _: import_agent(portable(), actor=SYSTEM), range(3))
        )
    assert {r["display_name"] for r in results} == {
        "Sample (imported)",
        "Sample (imported 2)",
        "Sample (imported 3)",
    }
    with AgentsStore() as store:
        assert (
            store.get_default() == original and store.get_by_slug("sample") == original
        )
        assert sum(r["is_active"] for r in store.list_all()) == 1


@pytest.mark.parametrize(
    "case", ["json_string", "tool_total", "hangup_type", "scope_type"]
)
def test_strict_private_or_malformed_nested_inputs_are_refused(site, case):
    client, path, _ = site
    doc = portable()
    agent = doc["agent"]
    canary = token_hex(24)
    if case == "json_string":
        agent["tools"][0]["settings"]["body_template"] = json.dumps({"api_key": canary})
    elif case == "tool_total":
        agent["advanced"]["pre_call_tools"] = [f"before_{i}" for i in range(50)]
    elif case == "hangup_type":
        agent["advanced"]["hangup_policy"] = {"strategy": False}
    else:
        agent["advanced"]["tool_configs"] = {"transfer": {"destination_policy": False}}
    for url in ("/api/agents/import/inspect", "/api/agents/import"):
        response = client.post(url, json=doc)
        assert response.status_code == 422 and canary not in response.text
    assert not path.exists()


def test_export_preserves_owned_null_greeting_and_filters_mirrored_values(site):
    from src.core.agent_text_markers import text_hash

    client, _, _ = site
    private = token_hex(24)
    with AgentsStore() as store:
        store.create(
            display_name="Quiet",
            provider="desk",
            prompt="Own role",
            greeting=None,
            greeting_owned_at="fixture",
            greeting_owned_hash=text_hash(None),
            notes="Call desk " + private,
            tools_json=json.dumps(
                {
                    "hangup_call": {
                        "headers": {"X-Fixture": private},
                        "label": "Public label",
                    }
                }
            ),
        )
    response = client.get("/api/agents/quiet/export")
    assert response.status_code == 200
    assert private not in response.text
    assert response.json()["agent"]["greeting"] == ""
    created = client.post("/api/agents/import", json=response.json())
    assert created.status_code == 201
    with AgentsStore() as store:
        imported = store.get_by_slug(created.json()["slug"])
        assert imported["greeting_owned_at"] and imported[
            "greeting_owned_hash"
        ] == text_hash(None)


def test_inspect_discriminates_managed_tools_from_config_sections(site):
    import settings
    from pathlib import Path

    client, _, _ = site
    cfg_path = Path(settings.CONFIG_PATH)
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg.update(
        tools={
            "extensions": {"support": "unused"},
            "profile_lookup": {"kind": "generic_http_lookup", "enabled": True},
            "disabled_lookup": {"kind": "generic_http_lookup", "enabled": False},
        }
    )
    cfg_path.write_text(yaml.safe_dump(cfg))
    doc = portable()
    doc["agent"]["advanced"]["pre_call_tools"] = [
        "profile_lookup",
        "disabled_lookup",
        "extensions",
    ]
    doc["agent"]["engine"]["name"] = "absent_engine"
    preview = client.post("/api/agents/import/inspect", json=doc)
    assert preview.status_code == 200
    assert preview.json()["missing_engine"] and preview.json()["missing_tools"] == [
        "disabled_lookup",
        "extensions",
    ]
    result = client.post("/api/agents/import", json=doc)
    assert result.status_code == 201
    with AgentsStore() as store:
        row = store.get_by_slug(result.json()["slug"])
        assert json.loads(row["extra_json"])["pre_call_tools"] == ["profile_lookup"]


def test_import_preserves_all_preexisting_m4_snapshot_selectors(site):
    from src.config import load_config
    from src.core.resolution_snapshot import AgentSource, snapshot
    import settings

    client, path, _ = site
    with AgentsStore() as store:
        store.create(display_name="Night Desk", provider="desk", prompt="Existing role")
        store.create(display_name="Other Desk", provider="desk", prompt="Other role")
    config = load_config(settings.CONFIG_PATH)
    source = AgentSource(path)
    before = snapshot(config, source)
    doc = portable("Night Desk")
    assert client.post("/api/agents/import", json=doc).status_code == 201
    after = snapshot(config, source)

    def key(row):
        return row["selector"], row["selector_value"]

    previous_keys = {key(row) for row in before}
    assert [row for row in after if key(row) in previous_keys] == before


def test_first_parallel_imports_never_promote_default(site):
    from services.agent_files import import_agent

    _, path, _ = site
    assert not path.exists()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda _: import_agent(portable(), actor=SYSTEM), range(4))
        )
    assert len({r["slug"] for r in results}) == 4
    with AgentsStore() as store:
        assert store.get_default() is None and all(
            not row["is_active"] for row in store.list_all()
        )


def test_import_reports_modular_adapter_as_missing_standalone_engine(site):
    from pathlib import Path
    import settings

    client, _, _ = site
    cfg = Path(settings.CONFIG_PATH)
    raw = yaml.safe_load(cfg.read_text())
    raw["providers"]["module_stt"] = {"type": "deepgram_stt", "enabled": True}
    cfg.write_text(yaml.safe_dump(raw))
    doc = portable()
    doc["agent"]["engine"]["name"] = "module_stt"
    assert client.post("/api/agents/import/inspect", json=doc).json()["missing_engine"]


def test_obsolete_route_exports_actual_fallback_provider_text(site):
    from src.config import load_config
    from src.core.resolution_snapshot import AgentSource, snapshot
    import settings

    client, path, _ = site
    with AgentsStore() as store:
        store.create(display_name="Inherited", provider="removed_provider", prompt="")
    record = next(
        row
        for row in snapshot(load_config(settings.CONFIG_PATH), AgentSource(path))
        if row["selector"] == "AI_AGENT" and row["selector_value"] == "inherited"
    )
    assert record["provider"] == "desk" and record["greeting"] == "Welcome home"
    exported = client.get("/api/agents/inherited/export")
    assert exported.status_code == 200
    assert exported.json()["agent"]["greeting"] == record["greeting"]
    import hashlib

    assert (
        hashlib.sha256(exported.json()["agent"]["prompt"].encode()).hexdigest()
        == record["prompt_sha256"]
    )


def test_import_reuses_agent_editor_email_validation(site):
    client, path, _ = site
    doc = portable()
    doc["agent"]["advanced"]["email_recipient"] = "invalid address"
    for url in ("/api/agents/import/inspect", "/api/agents/import"):
        response = client.post(url, json=doc)
        assert response.status_code == 422 and "invalid address" not in response.text
    assert not path.exists()


def test_ambiguous_live_yaml_refuses_all_agent_file_routes_without_echo(site):
    from pathlib import Path
    import settings

    client, path, _ = site
    private = token_hex(25)
    with AgentsStore() as store:
        original = store.create(
            display_name="Existing", provider="desk", prompt="Saved", greeting="Hello"
        )
    before = RevisionStore().list()
    Path(settings.CONFIG_PATH).write_text(
        f"providers: {{}}\nproviders:\n  {private}: {{}}\n"
    )
    for method, route in (
        ("get", "/api/agents/existing/export"),
        ("post", "/api/agents/import/inspect"),
        ("post", "/api/agents/import"),
    ):
        options = {} if method == "get" else {"json": portable()}
        response = getattr(client, method)(route, **options)
        assert response.status_code == 503 and private not in response.text
    assert RevisionStore().list() == before
    with AgentsStore() as store:
        assert store.list_all() == [original]
