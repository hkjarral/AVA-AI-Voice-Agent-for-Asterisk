"""Real agent and journal transactions with synthetic route configuration."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import sqlite3

import pytest

from agents_store import AgentsStore
from services.revisions import RevisionStore


def config():
    return NS(providers={"desk": {"type": "openai_realtime", "greeting": "Hello", "instructions": "Desk"},
                         "guide": {"type": "openai_realtime", "greeting": "Hello", "instructions": "Guide"}},
              pipelines={}, llm=NS(initial_greeting=None, prompt=None))


@pytest.fixture
def path(tmp_path, monkeypatch):
    path = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    return path


def test_existing_only_and_noop(path):
    from migrations.m4_agent_text import apply
    assert apply(config(), path) == []
    assert not path.exists()
    assert not (path.parent / "config_revisions.db").exists()


def test_atomic_group_and_per_field_idempotence_even_for_late_agents(path):
    from migrations.m4_agent_text import apply
    with AgentsStore() as store:
        for key in ("one", "two", "explicit"):
            store.create(display_name=key, provider="desk", prompt="", greeting="Keep" if key == "explicit" else None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = list(pool.map(lambda _: apply(config(), path), range(2)))
    assert sorted(map(len, batches)) == [0, 2]
    history = RevisionStore()
    revisions = [history.get(rev) for revs in batches for rev in revs]
    assert len({r.group_id for r in revisions}) == 1 and revisions[0].group_id
    assert all(r.actor_type == "migration" and r.state == "committed" for r in revisions)
    assert all("provider" in r.summary and "Hello" not in r.summary for r in revisions)
    with AgentsStore() as store:
        row = store.get_by_slug("one")
        assert row["greeting_owned_at"] and row["greeting"] == "Hello"
        assert row["prompt_owned_at"] is None and row["prompt"] == ""
        assert store.get_by_slug("explicit")["greeting_owned_at"] is None
        store.delete("two")
        store.create(display_name="late", provider="desk", prompt="New")
    assert len(apply(config(), path)) == 1
    assert apply(config(), path) == []
    with AgentsStore() as store:
        assert store.get_by_slug("two") is None
        assert store.get_by_slug("late")["prompt_owned_at"] is None


@pytest.mark.parametrize("failure", ["journal", "third_update"])
def test_migration_failure_leaves_all_agents_retryable(path, monkeypatch, failure):
    from migrations.m4_agent_text import apply
    with AgentsStore() as store:
        for key in ("a", "b", "c"):
            store.create(display_name=key, provider="desk", prompt="")
        if failure == "third_update":
            store.conn.execute("""CREATE TRIGGER stop_third BEFORE UPDATE OF greeting ON agents
                WHEN NEW.slug='c' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
    with monkeypatch.context() as m:
        if failure == "journal":
            original = RevisionStore.begin
            def fail_third(self, **kwargs):
                if kwargs["target"] == "agent:c":
                    raise OSError("fixture")
                return original(self, **kwargs)
            m.setattr(RevisionStore, "begin", fail_third)
        with pytest.raises((OSError, sqlite3.IntegrityError)):
            apply(config(), path)
    with AgentsStore() as store:
        assert all(not r["greeting"] and not r["greeting_owned_at"] for r in store.list_all())
        if failure == "third_update":
            store.conn.execute("DROP TRIGGER stop_third")
    assert len(apply(config(), path)) == 3


def test_editor_marks_only_deliberate_fields_and_reconcile_preserves_them(path, monkeypatch):
    from api import agents
    from migrations import m4_agent_text
    monkeypatch.setattr(m4_agent_text, "run_pending", lambda **kw: True)
    from services import agent_references
    monkeypatch.setattr(agent_references, "_current_config", lambda: {"providers": {"desk": {}}})
    row = agents.create_agent(agents.AgentIn(display_name="Owned", provider="desk", prompt="Desk"), None)
    assert row["prompt_owned_at"] and row["greeting_owned_at"] is None
    row = agents.patch_agent("owned", agents.AgentPatch(prompt="Desk", greeting="", notes="Changed"))
    assert row["greeting_owned_at"] is None
    row = agents.patch_agent("owned", agents.AgentPatch(greeting="My greeting"))
    assert row["greeting_owned_at"]
    row = agents.patch_agent("owned", agents.AgentPatch(prompt=""))
    assert row["prompt"] == "" and row["prompt_owned_at"]
    monkeypatch.setattr(agents, "merged_effective_contexts", lambda *args: {
        "Owned": {"provider": "desk", "prompt": "Old YAML prompt", "greeting": "Old YAML greeting"}})
    agents.migration_reconcile()
    with AgentsStore() as store:
        row = store.get_by_slug("owned")
        assert (row["greeting"], row["prompt"]) == ("My greeting", "")
    # The nullable API representation is retained, while its deliberate clear
    # remains owned and cannot be repopulated from the legacy YAML greeting.
    row = agents.patch_agent("owned", agents.AgentPatch(greeting=None))
    assert row["greeting"] is None and row["greeting_owned_at"]
    agents.migration_reconcile()
    with AgentsStore() as store:
        row = store.get_by_slug("owned")
        assert row["greeting"] is None and row["greeting_owned_at"]


def files(path, monkeypatch):
    import settings
    import yaml
    cfg = path.parent / "ai-agent.yaml"
    env = path.parent / ".env"
    cfg.write_text(yaml.safe_dump({
        "config_version": 6, "asterisk": {"app_name": "fixture-app"},
        "default_provider": "desk", "audio_transport": "audiosocket",
        "providers": {"local": {"enabled": False}, "desk": {"type": "openai_realtime", "greeting": "Hello", "instructions": "Public prompt"}}}))
    env.write_text("ASTERISK_ARI_USERNAME=fixture\nASTERISK_ARI_PASSWORD=fixture\n")
    monkeypatch.setattr(settings, "CONFIG_PATH", str(cfg))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(cfg.with_name("ai-agent.local.yaml")))
    monkeypatch.setattr(settings, "ENV_PATH", str(env))
    return cfg, env


def test_file_classifier_never_replaces_an_owned_empty_sibling(path, monkeypatch):
    from api import agents
    from migrations.m4_agent_text import run_pending
    files(path, monkeypatch)
    created = agents.create_agent(agents.AgentIn(display_name="Desk", provider="desk", prompt=""), None)
    assert run_pending()
    with AgentsStore() as store:
        row = store.get_by_slug("desk")
        assert row["greeting"] == "Hello" and row["greeting_owned_at"]
        assert row["prompt"] == "" and row["prompt_owned_at"] == created["prompt_owned_at"]


def test_expanded_private_environment_text_is_never_materialized(path, monkeypatch, capfd):
    import secrets
    from migrations.m4_agent_text import run_pending
    cfg, env = files(path, monkeypatch)
    private = secrets.token_hex(20)
    cfg.write_text(cfg.read_text().replace("Hello", "Welcome ${EXAMPLE_API_KEY}"))
    env.write_text(env.read_text() + "EXAMPLE_API_KEY=" + private + "\n")
    with AgentsStore() as store:
        store.create(display_name="late", provider="desk", prompt="")
    assert run_pending()
    with AgentsStore() as store:
        row = store.get_by_slug("late")
        assert row["greeting"] is None and row["greeting_owned_at"] is None
        # A provider prompt remains live for the legacy outbound render path.
        assert row["prompt"] == "" and row["prompt_owned_at"] is None
    assert private not in str([rev.changes for rev in RevisionStore().list()])
    assert private not in "".join(capfd.readouterr())


def test_read_only_state_hides_configured_credential_in_preview(path, monkeypatch, capfd):
    import json
    import secrets
    from migrations.m4_agent_text import read_agent_text_state
    cfg, env = files(path, monkeypatch)
    private = secrets.token_hex(20)
    env.write_text(env.read_text() + "EXAMPLE_API_KEY=" + private + "\n")
    cfg.write_text(cfg.read_text().replace("Hello", "Welcome " + private))
    with AgentsStore() as store:
        store.create(display_name="late", provider="desk", prompt="")
    before = len(RevisionStore().list())
    state = read_agent_text_state()
    assert state["agent_text"]["late"]["greeting"]["routes"][0]["value"] is None
    assert private not in json.dumps(state)
    assert len(RevisionStore().list()) == before
    cfg.write_text("providers: [" + private)
    assert read_agent_text_state() == {"status": "unavailable"}
    assert private not in "".join(capfd.readouterr())


@pytest.mark.asyncio
async def test_startup_and_zip_import_only_process_the_current_agents_file(path, monkeypatch):
    import io
    import zipfile
    from fastapi import UploadFile
    import main
    from api import config as http_config
    from services import admin_state, service_identities
    files(path, monkeypatch)
    monkeypatch.setattr(admin_state, "validate_admin_state", lambda: None)
    monkeypatch.setattr(main.auth, "remember_recovery_versions", lambda: None)
    monkeypatch.setattr(service_identities, "ensure_service_token", lambda *_: None)
    with AgentsStore() as store:
        store.create(display_name="original", provider="desk", prompt="")
    async with main._lifespan(main.app):
        pass
    with AgentsStore() as store:
        orig = store.get_by_slug("original")
        assert orig["greeting"] == "Hello" and orig["greeting_owned_at"]
        store.create(display_name="restored", provider="desk", prompt="")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("ai-agent.local.yaml", "providers:\n  desk:\n    greeting: New greeting\n")
        archive.writestr("operator/agents.db", b"unrelated archive content")
    buf.seek(0)
    result = await http_config.import_configuration(None, UploadFile(file=buf, filename="fixture.zip"))
    assert result["success"]
    with AgentsStore() as store:
        assert store.get_by_slug("restored")["greeting"] == "New greeting"
        assert store.get_by_slug("original") == orig


def test_committed_batch_survives_journal_finalize_failure_and_recovers_once(path, monkeypatch):
    from migrations.m4_agent_text import apply
    from services.agent_writes import observe_agents
    with AgentsStore() as store:
        store.create(display_name="late", provider="desk", prompt="")
    with monkeypatch.context() as m:
        def unavailable(_self, _revs, **_opts):
            raise OSError("fixture")
        m.setattr(RevisionStore, "finish_many", unavailable)
        with pytest.raises(OSError):
            apply(config(), path)
    history = RevisionStore()
    pending = [r for r in history.list() if r.actor_type == "migration"]
    assert len(pending) == 1 and pending[0].state == "pending"
    observe_agents(history, db_path=path)
    assert history.get(pending[0].rev).state == "committed"
    assert apply(config(), path) == []
    assert len([r for r in history.list() if r.actor_type == "migration"]) == 1


def test_read_only_report_distinguishes_absent_and_unreadable_database(path, monkeypatch):
    from migrations.m4_agent_text import read_agent_text_state
    files(path, monkeypatch)
    report = read_agent_text_state()
    assert report["unmanaged_routes"] and not report["deprecations"]
    assert not path.exists()
    path.mkdir()
    assert read_agent_text_state() == {"status": "unavailable"}


def test_old_db_restore_preserves_preupgrade_hash_then_migrates_only_eligible_field(path, monkeypatch):
    import agents_store
    from migrations.m4_agent_text import run_pending
    from services.agent_writes import agent_hash, observe_agents
    files(path, monkeypatch)
    # The volume came from an older executable. It lacks both additive columns.
    old_schema = "\n".join(line for line in agents_store.SCHEMA.splitlines() if "_owned_at TEXT" not in line)
    with sqlite3.connect(path) as db:
        db.executescript(old_schema)
        db.execute("""INSERT INTO agents (id,slug,display_name,provider,prompt,created_at,updated_at)
                      VALUES ('old','old','Old','desk','Keep original prompt','fixture','fixture')""")
    original_hash = agent_hash("old")
    with AgentsStore() as store:
        assert store.get_by_slug("old")["greeting_owned_at"] is None
    assert agent_hash("old") == original_hash
    history = RevisionStore()
    assert observe_agents(history, db_path=path) == []
    assert run_pending()
    assert run_pending()
    revisions = history.list(target="agent:old")
    assert [r.actor_type for r in revisions] == ["migration"]
    with AgentsStore() as store:
        row = store.get_by_slug("old")
        assert row["greeting"] == "Hello" and row["greeting_owned_at"]
        assert row["prompt"] == "Keep original prompt" and row["prompt_owned_at"] is None
        assert row["is_default"] == 0


def test_reconcile_late_legacy_row_inherits_then_reenters_migration(path, monkeypatch):
    from api import agents
    cfg, _ = files(path, monkeypatch)
    cfg.write_text(cfg.read_text() + "\ncontexts:\n  New:\n    provider: desk\n    prompt: A public role\n")
    result = agents.migration_reconcile()
    assert ("added", "new") in result["changed"]
    with AgentsStore() as store:
        row = store.get_by_slug("new")
        assert row["greeting"] == "Hello" and row["greeting_owned_at"]
        assert row["prompt"] == "A public role" and row["prompt_owned_at"] is None


def old_write(path, **fields):
    import runpy
    from pathlib import Path
    cls = runpy.run_path(str(Path(__file__).parent / "fixtures/v774_agent_text_writer.py"))["AgentsStore"]
    writer = cls(path)
    try:
        writer.update("desk", **fields)
    finally:
        writer.conn.close()


@pytest.mark.parametrize("field", ["greeting", "prompt"])
@pytest.mark.parametrize("event", ["old_clear", "old_edit", "old_noop", "new_clear", "new_edit"])
def test_versioned_text_edit_lifecycle(path, monkeypatch, field, event):
    from api import agents
    from migrations.m4_agent_text import run_pending
    from services.agent_writes import observe_agents
    from services.config_actor import SYSTEM
    from services.config_undo import undo_revision
    from src.core.agent_text_markers import owns_text, text_hash
    files(path, monkeypatch)
    original = agents.create_agent(agents.AgentIn(display_name="desk", provider="desk", prompt="Initial role", greeting="Initial greeting"), None)
    other = "prompt" if field == "greeting" else "greeting"
    assert owns_text(original, field) and owns_text(original, other)
    hist = RevisionStore()
    observe_agents(hist, db_path=path)
    if event.startswith("new_"):
        value = "" if event == "new_clear" else "Edited by the current operator"
        agents.patch_agent("desk", agents.AgentPatch(**{field: value}))
    else:
        replacement = {"old_clear": "", "old_edit": "Updated by the previous writer", "old_noop": original[field]}[event]
        old_write(path, **{field: replacement})
        with AgentsStore() as store:
            unobserved = store.get_by_slug("desk")
        assert owns_text(unobserved, field) == (event == "old_noop")
        view = agents.AgentOut.model_validate(unobserved).model_dump()
        assert bool(view[field + "_owned_at"]) == (event == "old_noop")
        assert field + "_owned_hash" not in view
    assert run_pending()
    with AgentsStore() as store:
        row = store.get_by_slug("desk")
    assert owns_text(row, other) and row[other + "_owned_at"] == original[other + "_owned_at"]
    assert owns_text(row, field) == (event != "old_clear")
    assert row[field + "_owned_hash"] == text_hash(row[field])
    if event == "old_clear":
        assert row[field + "_owned_at"] is None and not row[field]
    observe_agents(hist, db_path=path)
    revisions = hist.list(target="agent:desk")
    if event == "old_noop":
        assert len(revisions) == 1
    else:
        assert len(revisions) == 2
        newest = revisions[0]
        if event.startswith("old_"):
            assert newest.actor_type == "external" and field.capitalize() in newest.summary
            assert not undo_revision(newest.rev, SYSTEM).ok
        else:
            assert undo_revision(newest.rev, SYSTEM).ok
            with AgentsStore() as store:
                restored = store.get_by_slug("desk")
                assert restored[field] == original[field] and owns_text(restored, field)
    assert run_pending()
    observe_agents(hist, db_path=path)
    assert len(hist.list(target="agent:desk")) == len(revisions) + event.startswith("new_")


def test_released_choice_survives_reconcile_and_operator_can_reclaim_it(path, monkeypatch):
    from api import agents
    from migrations.m4_agent_text import run_pending
    from src.core.agent_text_markers import owns_text
    cfg, _ = files(path, monkeypatch)
    agents.create_agent(agents.AgentIn(display_name="Desk", provider="desk", greeting="Explicit", prompt="Role"), None)
    old_write(path, greeting="")
    assert run_pending()
    cfg.write_text(cfg.read_text() + "\ncontexts:\n  Desk:\n    provider: desk\n    greeting: Legacy context text\n    prompt: Role\n")
    agents.migration_reconcile()
    with AgentsStore() as store:
        row = store.get_by_slug("desk")
    assert not row["greeting"] and not owns_text(row, "greeting")
    reclaimed = agents.patch_agent("desk", agents.AgentPatch(greeting="An explicit override"))
    assert owns_text(reclaimed, "greeting")


def test_external_retry_cleans_marker_once_and_never_publishes_unkeyed_fingerprint(path, monkeypatch):
    import json
    from api import agents
    from migrations.m4_agent_text import run_pending
    from services.agent_writes import observe_agents
    from src.core.agent_text_markers import text_hash
    files(path, monkeypatch)
    row = agents.create_agent(agents.AgentIn(display_name="desk", provider="desk", prompt="Initial", greeting="Hello"), None)
    original = RevisionStore.finish_many
    def fail_finish(self, revisions, *, failed=False):
        if revisions and not failed:
            raise OSError("fixture")
        return original(self, revisions, failed=failed)
    old_write(path, greeting="")
    with monkeypatch.context() as m:
        m.setattr(RevisionStore, "finish_many", fail_finish)
        assert not run_pending()
    hist = RevisionStore()
    observe_agents(hist, db_path=path)
    assert run_pending()
    revisions = hist.list(target="agent:desk")
    assert [r.actor_type for r in revisions].count("external") == 1
    assert all(r.state == "committed" for r in revisions)
    assert text_hash(row["greeting"]) not in json.dumps([r.changes for r in revisions])


def test_wizard_seed_owns_its_text_and_preview_adoption_leaves_other_field_inheriting(path, monkeypatch):
    from api import agents
    from starter_agents import seed_starter_agents
    from src.core.agent_text_markers import owns_text
    files(path, monkeypatch)
    with AgentsStore() as store:
        result = seed_starter_agents(store, provider="desk", assistant_role="gallery docent",
                                    receptionist_greeting="Welcome to the gallery")
        assert result["created"] and store.get_default()["greeting"] == "Welcome to the gallery"
        for slug in result["created"]:
            row = store.get_by_slug(slug)
            assert owns_text(row, "greeting") and owns_text(row, "prompt")
        store.create(display_name="late", provider="desk", greeting=None, prompt="")
    adopted = agents.patch_agent("late", agents.AgentPatch(greeting="A chosen greeting", prompt=""))
    assert owns_text(adopted, "greeting")
    assert not owns_text(adopted, "prompt") and adopted["prompt_owned_hash"] is None
