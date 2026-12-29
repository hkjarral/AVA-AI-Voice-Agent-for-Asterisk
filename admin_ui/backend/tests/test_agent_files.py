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


def reviewed_import(client, doc):
    preview = client.post("/api/agents/import/inspect", json=doc)
    assert preview.status_code == 200
    return client.post("/api/agents/import", json=doc, headers={"If-Match": preview.headers["etag"]})


def import_after_fresh_review(_):
    from services.agent_files import FileError, import_agent, inspect_import

    doc = portable()
    for attempt in range(4):
        etag = inspect_import(doc).etag()
        try:
            return import_agent(doc, actor=SYSTEM, if_match=etag)
        except FileError as exc:
            if exc.status != 412 or attempt == 3:
                raise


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
    created = reviewed_import(client, doc)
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
            extra_json=json.dumps({"input_language_codes": ["uk-UA", "ru-RU"]}),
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
    assert doc["agent"]["advanced"]["input_language_codes"] == ["uk-UA", "ru-RU"]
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
    assert reviewed_import(client, doc).status_code == 201
    with AgentsStore() as store:
        row = store.get_by_slug("museum_guide")
        assert (
            row["greeting"] == "Welcome home"
            and owns_text(row, "greeting")
            and owns_text(row, "prompt")
        )
        assert row["notes"] == "Public note" and not row["is_active"]
        assert json.loads(row["extra_json"])["input_language_codes"] == ["uk-UA", "ru-RU"]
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
            url, content=raw, headers={"content-type": "application/json", "If-Match":"fixture"}
        )
        assert response.status_code in (413, 422) and private not in response.text
    assert not path.exists()


def test_colliding_parallel_imports_preserve_default_and_existing_rows(site):

    client, path, _ = site
    with AgentsStore() as store:
        original = store.create(
            display_name="Sample", provider="desk", prompt="Original prompt"
        )
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(import_after_fresh_review, range(3))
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
        response = client.post(url, json=doc, headers={"If-Match": "fixture"})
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
    created = reviewed_import(client, response.json())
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
    result = reviewed_import(client, doc)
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
    assert reviewed_import(client, doc).status_code == 201
    after = snapshot(config, source)

    def key(row):
        return row["selector"], row["selector_value"]

    previous_keys = {key(row) for row in before}
    assert [row for row in after if key(row) in previous_keys] == before


def test_inspect_waits_for_initial_schema_lock_without_writing(site, monkeypatch):
    import sqlite3
    from contextlib import closing
    from threading import Timer
    from services.agent_files import inspect_import

    _, path, _ = site
    doc = portable()
    expected = inspect_import(doc).etag()
    assert not path.exists()
    connect = sqlite3.connect
    with closing(connect(path, check_same_thread=False)) as creator:
        # The creator holds an exclusive lock before creating the first table.
        creator.execute("BEGIN EXCLUSIVE")
        release = Timer(0.1, creator.rollback)

        class Reader(sqlite3.Connection):
            def execute(self, sql, *args):
                if "sqlite_master" in sql and not release.ident:
                    release.start()
                return super().execute(sql, *args)

        def open_reader(*args, **kwargs):
            return connect(*args, factory=Reader, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", open_reader)
        try:
            assert inspect_import(doc).etag() == expected
        finally:
            if release.ident is not None:
                release.join()
        assert creator.execute("SELECT name FROM sqlite_master").fetchall() == []


def test_inspect_does_not_treat_a_broken_agent_schema_as_empty(site):
    import sqlite3
    from contextlib import closing
    from services.agent_files import inspect_import

    _, path, _ = site
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE agents(slug TEXT)")
    with pytest.raises(sqlite3.OperationalError, match="display_name"):
        inspect_import(portable())


def test_first_parallel_imports_never_promote_default(site):

    _, path, _ = site
    assert not path.exists()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(import_after_fresh_review, range(4))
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
        response = client.post(url, json=doc, headers={"If-Match": "fixture"})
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
        options = {} if method == "get" else {"json": portable(), "headers":{"If-Match":"fixture"}}
        response = getattr(client, method)(route, **options)
        assert response.status_code == 503 and private not in response.text
    assert RevisionStore().list() == before
    with AgentsStore() as store:
        assert store.list_all() == [original]


def test_portable_prose_roundtrip_preserves_resolution_on_another_install(site, tmp_path, monkeypatch):
    import settings
    from src.config import load_config
    from src.core.resolution_snapshot import AgentSource, snapshot

    client, source, _ = site
    monkeypatch.setenv("SHORT_FIXTURE_PASSWORD", "ell")
    greeting = "Hello, visitor. Read the ${public_label} sign."
    prompt = "Send callers to https://example.com/booking?lang=en and greet {caller_name}."
    with AgentsStore() as store:
        store.create(display_name="Help Desk", provider="desk", greeting=greeting, prompt=prompt)
    cfg = load_config(settings.CONFIG_PATH)
    before = snapshot(cfg, AgentSource(source))
    response = client.get("/api/agents/help_desk/export")
    assert response.status_code == 200
    doc = response.json()
    assert (doc["agent"]["greeting"], doc["agent"]["prompt"]) == (greeting, prompt)
    destination = tmp_path / "second" / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(destination))
    assert client.post("/api/agents/import/inspect", json=doc).status_code == 200
    imported = reviewed_import(client, doc)
    assert imported.status_code == 201
    with AgentsStore() as store:
        store.set_active(imported.json()["slug"], True)
    assert snapshot(cfg, AgentSource(destination)) == before


@pytest.mark.parametrize("field", ["display_name", "greeting", "prompt"])
@pytest.mark.parametrize("case", ["known", "credential_span", "short_exact"])
def test_private_essential_prose_refuses_export_with_value_free_field_reason(site, monkeypatch, field, case):
    client, _, _ = site
    private = token_hex(18) if case != "short_exact" else "xyz"
    monkeypatch.setenv("PORTABLE_TEST_SECRET", private if case != "credential_span" else "unused-known-value")
    value = {"known": "Contact " + private, "credential_span": "Go to https://example.org/booking?api_key=" + private,
             "short_exact": private}[case]
    fields = dict(slug="desk_agent", display_name="Desk", provider="desk", prompt="Help", greeting="Welcome")
    fields[field] = value
    with AgentsStore() as store:
        store.create(**fields)
    result = client.get("/api/agents/desk_agent/export")
    assert result.status_code == 422
    assert result.json() == {"detail": f"Cannot export {field} because it contains a credential or stored-value marker."}
    assert private not in result.text


def test_preview_shows_exact_normalized_settings_written_by_import(site):
    client, _, _ = site
    doc = portable()
    doc["agent"]["tools"] = [
        {"name": "hangup_call", "settings": {"label": "Desk time", "flags": [False, 2]}},
        {"name": "missing_tool", "settings": {"label": "Unavailable setting"}},
    ]
    doc["agent"]["advanced"] = {
        "post_call_tools": ["hangup_call", "missing_tool"], "notes": "Public notes", "email_enabled": False,
        "tool_configs": {"transfer": {"destination_policy": "none"}, "google_calendar": {"calendar_policy": "inherit"}},
        "hangup_policy": {"strategy": "extend", "end_call": ["  HAVE A GOOD DAY ", "have a good day"]},
    }
    expected = {"voice": "alloy", "greeting": doc["agent"]["greeting"], "prompt": doc["agent"]["prompt"],
                "tools": doc["agent"]["tools"][:1], "advanced": {
                    "post_call_tools": ["hangup_call"], "notes": "Public notes", "email_enabled": False,
                    "tool_configs": {"transfer": {"destination_policy": "none", "destination_keys": []}},
                    "hangup_policy": {"strategy": "extend", "end_call": ["have a good day"]}}}
    check = client.post("/api/agents/import/inspect", json=doc)
    assert check.status_code == 200, check.text
    review = check.json()
    assert review["settings"] == expected
    assert review["missing_tools"] == ["missing_tool"] and "Unavailable setting" not in check.text
    created = reviewed_import(client, doc)
    assert created.status_code == 201
    assert created.json()["settings"] == expected
    with AgentsStore() as store:
        row = store.get_by_slug(review["slug"])
    for name in ("greeting", "prompt", "voice"):
        assert row[name] == expected[name]
    assert json.loads(row["tools_json"]) == {"hangup_call": expected["tools"][0]["settings"]}
    for name in ("tool_configs", "hangup_policy"):
        assert json.loads(row[name + "_json"]) == expected["advanced"][name]
    assert json.loads(row["extra_json"]) == {"post_call_tools": ["hangup_call"]}
    assert row["notes"] == "Public notes" and row["email_enabled"] == 0


def test_imported_inactive_explicit_slug_is_rejected_by_call_entry_even_with_active_default(site):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from src.core.agent_store import EngineAgentStore
    from src.core.models import CallSession
    from src.core.transport_orchestrator import TransportOrchestrator
    pytest.importorskip("webrtcvad", reason="This cross-stack case uses the Engine runtime alongside the Admin API")
    from src.engine import Engine

    client, path, _ = site
    with AgentsStore() as store:
        store.create(display_name="Active", provider="desk", prompt="Default")
    response = reviewed_import(client, portable())
    assert response.status_code == 201
    slug = response.json()["slug"]
    async def variable(_method, _resource, *, params, tolerate_statuses):
        return {"value": slug if params["variable"] == "AI_AGENT" else ""}
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(send_command=variable)
    engine._save_session = AsyncMock()
    engine.transport_orchestrator = TransportOrchestrator({})
    engine.transport_orchestrator.agent_store = EngineAgentStore(str(path))
    session = CallSession(call_id="offline", caller_channel_id="offline")
    asyncio.run(engine._resolve_audio_profile(session, "offline"))
    assert session.context_name == slug and session.routing_method == "ai_agent"
    assert "could not resolve an active Agent" in session.context_resolution_error
    assert engine.transport_orchestrator.agent_store.default_slug() == "active"


def test_reviewed_import_is_refused_when_unavailable_tool_becomes_enabled(site):
    from pathlib import Path
    import settings

    client, path, _ = site
    doc = portable()
    doc["agent"]["tools"].append({"name": "profile_lookup", "settings": {"label": "Only on enabled tool"}})
    preview = client.post("/api/agents/import/inspect", json=doc)
    assert preview.status_code == 200
    assert preview.json()["missing_tools"] == ["profile_lookup"]
    assert "Only on enabled tool" not in preview.text
    yaml_file = Path(settings.CONFIG_PATH)
    cfg = yaml.safe_load(yaml_file.read_text())
    cfg["tools"] = {"profile_lookup": {"kind": "generic_http_lookup", "enabled": True}}
    yaml_file.write_text(yaml.safe_dump(cfg))
    response = client.post("/api/agents/import", json=doc, headers={"If-Match": preview.headers["etag"]})
    assert response.status_code == 412 and "Only on enabled tool" not in response.text
    assert not path.exists()
    refreshed = client.post("/api/agents/import/inspect", json=doc)
    assert "Only on enabled tool" in refreshed.text
    assert client.post("/api/agents/import", json=doc, headers={"If-Match": refreshed.headers["etag"]}).status_code == 201



def test_explicit_inactive_slug_preserves_an_existing_active_display_name_route(site):
    from src.core.agent_store import EngineAgentStore
    from src.core.transport_orchestrator import TransportOrchestrator, agent_selector

    client, path, _ = site
    with AgentsStore() as store:
        store.create(slug="existing_desk", display_name="public_desk", provider="desk", prompt="Original")
    runtime = TransportOrchestrator({})
    runtime.agent_store = EngineAgentStore(str(path))

    def resolve(slug):
        return runtime.get_context_config(*agent_selector({"AI_AGENT": slug}, runtime.agent_store))

    assert resolve("public_desk").agent_slug == "existing_desk"
    doc = portable("Other Desk")
    doc["agent"]["slug"] = "public_desk"
    imported = reviewed_import(client, doc)
    assert imported.status_code == 201 and imported.json()["slug"] == "public_desk"
    assert resolve("public_desk").agent_slug == "existing_desk"
    other = reviewed_import(client, portable("Quiet Desk"))
    assert other.status_code == 201 and resolve(other.json()["slug"]) is None


@pytest.mark.parametrize("suffix", ["/appointment?api%5Fkey=", "/appointment?X-Amz-Signature=", "/app#access_token="])
def test_portable_prose_refuses_signed_links_without_reflecting_the_query(site, suffix):
    client, _, _ = site
    private = token_hex(12)
    with AgentsStore() as store:
        store.create(display_name="Desk", provider="desk", greeting="Welcome",
                     prompt="Please use https://example.com" + suffix + private)
    result = client.get("/api/agents/desk/export")
    assert result.status_code == 422 and private not in result.text
    assert "Cannot export prompt" in result.json()["detail"]


def test_public_note_links_survive_but_private_mirrors_stay_out_of_export(site):
    client, _, _ = site
    private = token_hex(18)
    with AgentsStore() as store:
        store.create(display_name="Desk", provider="desk", greeting="Welcome", prompt="Help",
                     notes="Read https://example.org/guest/guide for ${visitor}.",
                     tools_json=json.dumps({"hangup_call": {"headers": {"X-Custom": private},
                                                            "label": "Call " + private}}))
    response = client.get("/api/agents/desk/export")
    assert response.status_code == 200 and private not in response.text
    assert response.json()["agent"]["advanced"]["notes"] == "Read https://example.org/guest/guide for ${visitor}."
    assert client.post("/api/agents/import/inspect", json=response.json()).status_code == 200


def test_import_requires_explicit_preview_etag_before_first_write(site):
    client, path, _ = site
    doc = portable()
    for headers, expected in (({}, 428), ({"If-Match": "*"}, 412)):
        response = client.post("/api/agents/import", json=doc, headers=headers)
        assert response.status_code == expected
        assert not path.exists()
    preview = client.post("/api/agents/import/inspect", json=doc)
    reviewed = {"If-Match": preview.headers["etag"]}
    assert client.post("/api/agents/import", json=doc, headers=reviewed).status_code == 201
    assert client.post("/api/agents/import", json=doc, headers=reviewed).status_code == 412


def test_simultaneous_clients_cannot_import_the_same_review_twice(site):
    client, _, _ = site
    doc = portable()
    preview = client.post("/api/agents/import/inspect", json=doc)
    headers = {"If-Match": preview.headers["etag"]}

    def submit(_):
        return client.post("/api/agents/import", json=doc, headers=headers).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, range(2))) == [201, 412]
    with AgentsStore() as store:
        assert len(store.list_all()) == 1


@pytest.mark.parametrize("invalid", ["uk-UA", ["uk_UA"], ["en", 3], ["en", ""]])
def test_caller_languages_invalid_import_and_create_do_not_write(site, invalid):
    client, path, _ = site
    doc = portable()
    doc["agent"]["advanced"]["input_language_codes"] = invalid
    for url in ("/api/agents/import/inspect", "/api/agents/import"):
        response = client.post(url, json=doc, headers={"If-Match": "fixture"})
        assert response.status_code == 422
    response = client.post("/api/agents", json={
        "display_name": "Desk", "slug": "desk", "provider": "desk", "prompt": "Hello",
        "extra_json": json.dumps({"input_language_codes": invalid}),
    })
    assert response.status_code == 422 and "input_language_codes" in response.text
    assert not path.exists()


def test_patch_caller_languages_is_atomic_and_keeps_other_extras(site):
    client, _, _ = site
    with AgentsStore() as store:
        store.create(display_name="Reception", provider="desk", prompt="Welcome")
    def patch(value):
        return client.patch("/api/agents/reception", json={
            "extra_json": json.dumps({"input_language_codes": value, "other": True}),
        })

    saved = patch([" uk-UA ", "UK-ua", "ru-RU"])
    assert saved.status_code == 200
    assert patch(["en_US"]).status_code == 422
    with AgentsStore() as store:
        assert json.loads(store.get_by_slug("reception")["extra_json"]) == {
            "other": True, "input_language_codes": ["uk-UA", "ru-RU"],
        }


@pytest.mark.parametrize("original", [["uk_UA"], ["en,ru"], "en", ["en", 4]])
def test_unrelated_patch_preserves_restored_invalid_languages(site, original):
    client, _, _ = site
    with AgentsStore() as store:
        store.create(display_name="Legacy", provider="desk", prompt="Welcome",
                     extra_json=json.dumps({"input_language_codes": original}))

    def patch(codes):
        return client.patch("/api/agents/legacy", json={"extra_json": json.dumps({
            "input_language_codes": codes, "background_music": "lobby",
        })})

    assert patch(original).status_code == 200
    assert patch(["other_invalid"]).status_code == 422
    with AgentsStore() as store:
        assert json.loads(store.get_by_slug("legacy")["extra_json"]) == {
            "input_language_codes": original, "background_music": "lobby",
        }
    assert patch(["uk-UA"]).status_code == 200


def test_language_limit_keeps_all_accepted_hints_portable(site):
    client, _, _ = site
    hints = [f"en-{index:03d}" for index in range(250)]
    payload = {"display_name": "Reception", "provider": "desk", "slug": "reception",
               "prompt": "Welcome", "greeting": "Hello"}
    def extra(codes):
        return {"extra_json": json.dumps({"input_language_codes": codes})}

    too_many = extra(hints + ["en-250"])
    rejected = client.post("/api/agents", json={**payload, **too_many})
    assert rejected.status_code == 422 and "250" in rejected.text
    created = client.post("/api/agents", json={**payload, **extra(hints + ["EN-001"])})
    assert created.status_code == 201, created.text
    assert client.patch("/api/agents/reception", json=too_many).status_code == 422
    doc = client.get("/api/agents/reception/export").json()
    assert doc["agent"]["advanced"]["input_language_codes"] == hints
    doc["agent"]["display_name"] = "Second"
    doc["agent"]["slug"] = "second"
    assert reviewed_import(client, doc).status_code == 201
    with AgentsStore() as store:
        assert json.loads(store.get_by_slug("second")["extra_json"])["input_language_codes"] == hints
        store.create(display_name="Legacy", provider="desk", prompt="Hello", greeting="Hi", **too_many)
    assert client.get("/api/agents/legacy/export").status_code == 422
