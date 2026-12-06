"""Concurrent engine startup and legacy edits during the Admin text upgrade."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import sqlite3

import pytest

from agents_store import AgentsStore
from migrations import m4_agent_text as migration
from services.config_actor import SYSTEM
from services.config_undo import undo_revision
from services.revisions import RevisionStore
from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
from test_m4_agent_text_migration import config, files, path


def seed(*slugs):
    with AgentsStore() as store:
        for slug in slugs:
            store.create(display_name=slug, provider="desk", prompt="")


def test_engine_startup_can_commit_while_admin_planner_is_paused(path, monkeypatch):
    seed("desk")
    entered, release = Event(), Event()
    planner = migration.plan

    def paused(cfg, rows):
        entered.set()
        assert release.wait(15)
        return planner(cfg, rows)

    monkeypatch.setattr(migration, "plan", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(migration.apply, config(), path)
        try:
            assert entered.wait(8)
            assert ensure_legacy_contexts_imported({}, db_path=str(path))["already_configured"]
        finally:
            release.set()
        assert len(pending.result()) == 1


@pytest.mark.parametrize("change", ["text", "identity", "route", "fingerprint", "delete", "add"])
def test_plan_uses_current_row_identity_and_skips_changed_rows(path, monkeypatch, change):
    from src.core.agent_text_markers import text_hash
    seed("desk", "untouched")
    planner = migration.plan

    def change_after_planning(cfg, rows):
        edits = planner(cfg, rows)
        with sqlite3.connect(path, timeout=0.2) as old:
            statements = {
                "text": ("UPDATE agents SET greeting=? WHERE slug='desk'", ("Legacy choice",)),
                "identity": ("UPDATE agents SET id=? WHERE slug='desk'", ("replacement-id",)),
                "route": ("UPDATE agents SET provider=? WHERE slug='desk'", ("guide",)),
                "fingerprint": ("UPDATE agents SET greeting_owned_hash=? WHERE slug='desk'", (text_hash(None),)),
                "delete": ("DELETE FROM agents WHERE slug='desk'", ()),
                "add": ("""INSERT INTO agents(id,slug,display_name,provider,prompt,created_at,updated_at)
                           VALUES ('later','later','Later','desk','','now','now')""", ()),
            }
            old.execute(*statements[change])
        return edits

    monkeypatch.setattr(migration, "plan", change_after_planning)
    created = migration.apply(config(), path)
    targets = {RevisionStore().get(rev).target for rev in created}
    assert targets == ({"agent:desk", "agent:untouched"} if change == "add" else {"agent:untouched"})
    with AgentsStore() as store:
        desk = store.get_by_slug("desk")
        if change == "delete":
            assert desk is None
        elif change == "add":
            assert store.get_by_slug("later")["greeting_owned_at"] is None
        else:
            assert not desk["greeting_owned_at"]
            assert desk["greeting"] == ("Legacy choice" if change == "text" else None)


@pytest.mark.parametrize("layer", ["base", "local", "dotenv", "context"])
def test_recheck_config_inputs_before_materializing_any_agent(path, monkeypatch, layer):
    cfg, env = files(path, monkeypatch)
    seed("desk")
    classify = migration._classify_from_files

    def changed(rows):
        decisions = classify(rows)
        if layer == "base":
            cfg.write_text(cfg.read_text().replace("Hello", "New greeting"))
        elif layer == "local":
            cfg.with_name("ai-agent.local.yaml").write_text("providers:\n  desk:\n    greeting: New greeting\n")
        elif layer == "context":
            (cfg.parent / "contexts").mkdir()
            (cfg.parent / "contexts" / "new.yaml").write_text("name: Future\n")
        else:
            env.write_text(env.read_text() + "AGENT_FIXTURE_LABEL=New\n")
        return decisions

    monkeypatch.setattr(migration, "_classify_from_files", changed)
    migration.run_pending()
    with AgentsStore() as store:
        row = store.get_by_slug("desk")
        assert not row["greeting"] and not row["greeting_owned_at"]
    assert all(r.actor_type != "migration" for r in RevisionStore().list(target="agent:desk"))


def test_grouped_upgrade_cannot_be_undone_or_replayed_on_restart(path):
    seed("desk", "other")
    revisions = migration.apply(config(), path)
    assert len(revisions) == 2
    with AgentsStore() as store:
        before = store.list_all()
    for rev in revisions:
        result = undo_revision(rev, SYSTEM)
        assert not result.ok and result.reason == "Migration revisions cannot be undone."
    assert migration.apply(config(), path) == []
    with AgentsStore() as store:
        assert store.list_all() == before
    assert len([row for row in RevisionStore().list() if row.actor_type == "migration"]) == 2


def test_steady_state_and_small_batch_do_not_journal_an_entire_roster(path, monkeypatch):
    from services import agent_writes
    seed("eligible")
    with AgentsStore() as store:
        store.create(display_name="complete", provider="desk", prompt="Own role", greeting="Own greeting")

    original = agent_writes._documents
    batches = []

    def checked(store, slugs):
        batches.append(slugs)
        return original(store, slugs)

    monkeypatch.setattr(agent_writes, "_documents", checked)
    assert len(migration.apply(config(), path)) == 1
    assert batches and all(set(slugs or ()) == {"eligible"} for slugs in batches)
    batches.clear()
    assert migration.apply(config(), path) == []
    assert not batches
