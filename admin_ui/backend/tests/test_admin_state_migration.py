import sqlite3

import pytest

import auth
import settings
from services import backup_import
from services.revisions import RevisionStore


@pytest.fixture
def layout(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    config = tmp_path / "config"
    private = tmp_path / "private"
    for directory in (shared, config, private):
        directory.mkdir(mode=0o700)
    monkeypatch.setenv("AGENTS_DB_PATH", str(shared / "agents.db"))
    monkeypatch.setattr(auth, "USERS_PATH", str(config / "users.json"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(config / "override.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(config / ".env"))
    journal = RevisionStore(shared / "config_revisions.db")
    key = journal.privacy_key
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    return journal, config, private, key


def test_migrate_journal_origins_key_and_gap_then_repeat(layout):
    from services import admin_state_migration as migration
    from services.config_writers import _history_path
    from services.history_gaps import marker_paths

    journal, config, private, key = layout
    origin = config / "login_origins.db"
    with sqlite3.connect(origin) as db:
        db.execute("CREATE TABLE login_origins(origin BLOB PRIMARY KEY, last_login REAL NOT NULL)")
        db.execute("INSERT INTO login_origins VALUES (?, ?)", (b"synthetic-hash", 4))
    old_markers = marker_paths(journal.path)
    for path in old_markers:
        path.write_bytes(b"synthetic-gap")
    migration.migrate_admin_state(private)
    migration.migrate_admin_state(private)
    assert RevisionStore(read_only=True).path == _history_path() == private / "config_revisions.db"
    assert RevisionStore().privacy_key == key
    assert not journal.path.exists() and not (journal.path.parent / "revision-state.key").exists()
    assert not origin.exists() and all(not path.exists() for path in old_markers)
    assert all(path.read_bytes() == b"synthetic-gap" for path in marker_paths(_history_path()))
    with sqlite3.connect(private / origin.name) as db:
        assert db.execute("SELECT * FROM login_origins").fetchone() == (b"synthetic-hash", 4.0)
    for name in ("config_revisions.db", "revision-state.key", "login_origins.db"):
        assert (private / name).stat().st_mode & 0o777 == 0o600


def test_active_restore_blocks_before_moving_any_file(layout):
    from services import admin_state_migration as migration

    journal, config, private, key = layout
    ledger = backup_import._locations(journal.path)[1]
    with backup_import._database(ledger) as db, db:
        db.execute("INSERT INTO operations VALUES('fixture','applying','unused')")
    with pytest.raises(RuntimeError, match="unfinished backup import"):
        migration.migrate_admin_state(private)
    assert not list(private.iterdir())
    assert (journal.path.parent / "revision-state.key").read_bytes() == key and journal.path.exists()


def test_restart_after_copy_reuses_matching_destination_and_preserves_collisions(layout, monkeypatch):
    from services import admin_state_migration as migration

    journal, config, private, key = layout
    old_key = journal.path.parent / "revision-state.key"
    (private / old_key.name).write_bytes(b"X" * 32)
    with pytest.raises(RuntimeError, match="differ"):
        migration.migrate_admin_state(private)
    assert old_key.read_bytes() == key and journal.path.exists()
    (private / old_key.name).write_bytes(key)
    with monkeypatch.context() as patch:
        patch.setattr(migration, "_retire", lambda *args: (_ for _ in ()).throw(OSError("fixture interruption")))
        with pytest.raises(OSError):
            migration.migrate_admin_state(private)
    migration.migrate_admin_state(private)
    assert not old_key.exists() and RevisionStore().privacy_key == key


def test_rollback_then_upgrade_preserves_new_successful_origins(layout):
    from services import admin_state_migration as migration
    from services.login_throttle import remember_login_origin, known_login_origin
    journal, config, private, key = layout
    legacy = config / "login_origins.db"
    remember_login_origin(legacy, "admin", "192.0.2.10", now=1000)
    migration.migrate_admin_state(private)
    remember_login_origin(private / legacy.name, "admin", "192.0.2.11", now=1010)
    remember_login_origin(legacy, "admin", "192.0.2.12", now=1020)
    migration.migrate_admin_state(private)
    assert not legacy.exists()
    for address in ("192.0.2.10", "192.0.2.11", "192.0.2.12"):
        assert known_login_origin(private / legacy.name, "admin", address, now=1030)


def test_refuses_a_link_in_place_of_an_input_key(layout):
    from services import admin_state_migration as migration
    journal, config, private, key = layout
    original = journal.path.parent / "revision-state.key"
    original.unlink()
    unrelated = config / "other"
    unrelated.write_text("fixture")
    original.symlink_to(unrelated)
    with pytest.raises(RuntimeError, match="regular files"):
        migration.migrate_admin_state(private)
    assert journal.path.exists() and unrelated.read_text() == "fixture" and not list(private.iterdir())


def test_active_sqlite_writer_keeps_all_legacy_files_in_place(layout):
    from services import admin_state_migration as migration
    from contextlib import closing
    journal, _, private, _ = layout
    with closing(sqlite3.connect(journal.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises((sqlite3.OperationalError, RuntimeError)):
            migration.migrate_admin_state(private)
        assert journal.path.exists() and not list(private.iterdir())
        writer.rollback()


def test_empty_legacy_recovery_ledger_follows_the_new_journal_address(layout):
    from services import admin_state_migration as migration
    journal, _, private, _ = layout
    old_location = backup_import._locations(journal.path)[0]
    with backup_import._database(old_location):
        pass
    migration.migrate_admin_state(private)
    new_location = backup_import._locations(private / journal.path.name)[0]
    assert new_location.exists() and not old_location.exists()
    with sqlite3.connect(new_location) as db:
        assert not db.execute("SELECT * FROM operations").fetchall()


def test_changed_source_during_retirement_is_preserved(layout, monkeypatch):
    from services import admin_state_migration as migration
    journal, _, private, _ = layout
    old_key = journal.path.parent / "revision-state.key"
    old_retire = migration._retire
    def changed(source, *args):
        if source == old_key:
            source.write_bytes(b"R" * 32)
        return old_retire(source, *args)
    monkeypatch.setattr(migration, "_retire", changed)
    with pytest.raises(RuntimeError, match="changed"):
        migration.migrate_admin_state(private)
    assert old_key.read_bytes() == b"R" * 32


def test_normal_agent_edit_records_only_in_private_journal(layout):
    from agents_store import AgentsStore
    from services.admin_state_migration import migrate_admin_state
    journal, _, private, _ = layout
    migrate_admin_state(private)
    with AgentsStore() as agents:
        created = agents.create(display_name="Private journal fixture", provider="local", prompt="Fixture")
    assert RevisionStore().last_committed("agent:" + created["slug"]) is not None
    assert not journal.path.exists()
    assert not (journal.path.parent / "revision-state.key").exists()


def test_direct_account_db_migrates_when_private_state_is_enabled(layout):
    from services.accounts import AccountStore
    from services.admin_state_migration import migrate_admin_state
    _, config, private, _ = layout
    original = config / "accounts.db"
    account = AccountStore(original).create("former-user", "stored-fixture", "viewer")
    migrate_admin_state(private)
    assert not original.exists()
    assert AccountStore().get(account.id) == account
    migrate_admin_state(private)
    assert AccountStore().verify("former-user", "stored-fixture").id == account.id


def test_moving_service_credentials_preserves_token_and_pending_rotation(layout, monkeypatch):
    from services.admin_state_migration import migrate_admin_state
    from services import service_identities as identities
    from services.accounts import AccountStore

    _, config, private, _ = layout
    with monkeypatch.context() as direct:
        direct.delenv("AAVA_ADMIN_STATE_DIR")
        token = identities.issue_service_token("assistant")
        old = identities.service_token_path("assistant")
        pending = "avs_" + "X" * 43
        old.with_suffix(".next").write_text(pending)
        with AccountStore().transaction() as db:
            db.execute("UPDATE service_tokens SET pending_hash=? WHERE name='assistant'", (identities._digest(pending),))
    migrate_admin_state(private)
    assert identities.verify_service_token(token) == "assistant"
    assert not old.exists() and not old.with_suffix(".next").exists()
    identities.ensure_service_token("assistant")
    assert identities.verify_service_token(pending) == "assistant"
    assert identities.verify_service_token(token) is None
    assert identities.service_token_path("assistant").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("side", ["legacy", "private"])
def test_service_migration_requires_owned_directory_entries(layout, tmp_path, side):
    from services.admin_state_migration import migrate_admin_state

    _, config, private, _ = layout
    outside = tmp_path / "unrelated"
    outside.mkdir()
    base = config if side == "legacy" else private
    (base / "service-credentials").symlink_to(outside, target_is_directory=True)
    source = config / "service-credentials" / "assistant"
    source.mkdir(parents=True)
    (source / "credential.token").write_text("fixture")
    with pytest.raises(RuntimeError, match="directory"):
        migrate_admin_state(private)
    assert (source / "credential.token").read_text() == "fixture"
    if side == "private":
        assert list(outside.iterdir()) == []
