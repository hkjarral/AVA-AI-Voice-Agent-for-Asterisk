"""Verify the index and journal across an independently mounted vault's absence."""
import os
import sqlite3

import pytest

from services import knowledge_scan as scan, knowledge_startup, knowledge_writes as writes
from services.revisions import RevisionStore
from src.knowledge import mount, vault
from src.knowledge.fts import FTSBackend


@pytest.fixture
def site(tmp_path, monkeypatch):
    data, private = tmp_path/"data", tmp_path/"private"
    data.mkdir()
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    layout = vault.layout(data_dir=data)
    monkeypatch.setattr(writes, "_layout", lambda: layout)
    table = tmp_path/"mountinfo"
    table.write_text(f"51 1 8:8 /fake {data} rw,relatime - ext4 /synthetic rw\n")
    monkeypatch.setattr(mount,"MOUNTINFO",table)
    writes.ensure_layout()
    for i in range(5):
        (layout.vault/f"N{i}.md").write_text(f"original text {i}")
    store = RevisionStore()
    worker = scan.VaultScanner(store)
    worker.run(full=True)
    return layout, store, worker


def records(store):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT rev,target,state FROM config_revisions ORDER BY rev").fetchall()


@pytest.mark.parametrize("restart", [False, True])
def test_empty_replacement_preserves_index_and_history_until_original_returns(site, restart):
    layout, store, worker = site
    original = FTSBackend(layout.index).indexed_notes()
    baseline = records(store)
    layout.vault.rename(layout.root/"detached")
    layout.vault.mkdir()
    with pytest.raises(OSError):
        (scan.reconcile(store=store) if restart else worker.run())
    assert knowledge_startup.prepare()["state"] == "vault_changed"
    assert not list(layout.vault.iterdir())
    assert FTSBackend(layout.index).indexed_notes() == original and records(store) == baseline
    layout.vault.rmdir()
    (layout.root/"detached").rename(layout.vault)
    assert knowledge_startup.prepare()["state"] == "ready"
    assert scan.reconcile(store=store).external_revisions == 0


def test_matching_identity_allows_real_bulk_removal(site):
    layout, store, worker = site
    for note in layout.vault.glob("*.md"):
        note.unlink()
    marker = layout.vault/".ava-vault-id"
    raw = marker.read_bytes()
    marker.write_bytes(b"9"*32)
    with pytest.raises(OSError):
        scan.reconcile(store=store)
    assert len(FTSBackend(layout.index).indexed_notes()) == 5 and records(store)==[]
    marker.write_bytes(raw)
    assert worker.run().external_revisions == 5
    assert not FTSBackend(layout.index).indexed_notes()
    assert scan.reconcile(store=store).external_revisions == 0


def test_unmarked_index_cannot_bootstrap_unrelated_vault(site):
    layout, store, worker = site
    from services import knowledge_identity as identity
    outer = identity.anchor_path(layout)
    outer.unlink()
    (layout.vault/".ava-vault-id").unlink()
    prior = FTSBackend(layout.index).indexed_notes()
    with pytest.raises(OSError):
        writes.ensure_layout()
    assert not outer.exists() and not (layout.vault/".ava-vault-id").exists()
    assert FTSBackend(layout.index).indexed_notes() == prior and records(store)==[]


def test_full_hash_and_manual_rebuild_observe_same_size_same_mtime_rewrite(site, monkeypatch):
    layout, store, worker = site
    p = layout.vault/"N0.md"
    before = p.stat()
    p.write_text("modified text 0")
    assert p.stat().st_size == before.st_size
    os.utime(p,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert worker.run().external_revisions == 0
    monkeypatch.setattr(scan, "_monotonic", lambda: worker.last_full_at+scan.FULL_HASH_SECONDS+1)
    assert worker.run().external_revisions == 1
    assert FTSBackend(layout.index).search("modified",["General"],3)
    p.write_text("original text 0")
    os.utime(p,ns=(before.st_atime_ns,before.st_mtime_ns))
    assert scan.reconcile(store=store).external_revisions == 1


def test_replacing_whole_tree_is_reported_without_initializing_a_new_one(site):
    layout, store, worker = site
    layout.root.rename(layout.root.parent/"disconnected")
    assert knowledge_startup.admin_observation() == {"state":"vault_changed"}
    assert knowledge_startup.prepare() == {"state":"vault_changed"}
    assert not layout.root.exists() and records(store) == []


def test_mounted_vault_replaced_while_reading_rolls_back_the_index_transaction(site, monkeypatch):
    layout, store, worker = site
    old = FTSBackend(layout.index).indexed_notes()
    (layout.vault/"N0.md").write_text("changed before interruption")
    read = vault.read_note
    def interrupt(path, **kwargs):
        note = read(path, **kwargs)
        layout.vault.rename(layout.root/"detached")
        layout.vault.mkdir()
        return note
    monkeypatch.setattr(vault, "read_note", interrupt)
    with pytest.raises(OSError):
        worker.run()
    assert FTSBackend(layout.index).indexed_notes() == old and records(store) == []


def test_health_admits_resuming_interrupted_initial_binding_only_on_original_directory(tmp_path, monkeypatch):
    from services import knowledge_identity as identity
    data = tmp_path/"data"
    private = tmp_path/"admin"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    layout = vault.layout(data_dir=data)
    layout.root.mkdir(parents=True)
    publish = identity._publish
    def interrupt(directory, name, raw, **options):
        if name == ".ava-vault-id":
            raise OSError("synthetic interrupted first publication")
        publish(directory, name, raw, **options)
    with monkeypatch.context() as patch:
        patch.setattr(identity, "_publish", interrupt)
        with pytest.raises(OSError): identity.initialize(layout)
    observation = {"state":"ready", "identity":"synthetic"}
    assert identity.health(layout, observation) == observation
    layout.vault.rename(layout.root/"detached")
    layout.vault.mkdir()
    assert identity.health(layout, observation) == {"state":"vault_changed"}
    with pytest.raises(identity.VaultIdentityError): identity.initialize(layout)
    assert not list(layout.vault.iterdir())
    layout.vault.rmdir()
    (layout.root/"detached").rename(layout.vault)
    identity.initialize(layout)
    identity.verify(layout)


def test_temporary_detach_at_enumeration_reads_only_the_pinned_directory(site, monkeypatch):
    layout, store, worker = site
    prior = FTSBackend(layout.index).indexed_notes()
    list_notes = vault.list_notes
    def detach(**kwargs):
        layout.vault.rename(layout.root/"detached")
        layout.vault.mkdir()
        try:
            return list_notes(**kwargs)
        finally:
            layout.vault.rmdir()
            (layout.root/"detached").rename(layout.vault)
    monkeypatch.setattr(vault, "list_notes", detach)
    assert scan.reconcile(store=store).external_revisions == 0
    assert FTSBackend(layout.index).indexed_notes() == prior


def test_enumeration_permission_error_preserves_entire_snapshot(site, monkeypatch):
    layout, store, worker = site
    prior = FTSBackend(layout.index).indexed_notes()
    def denied(_directory, **kwargs):
        raise PermissionError("synthetic denied directory")
    monkeypatch.setattr(vault, "_entries", denied)
    with pytest.raises(PermissionError):
        scan.reconcile(store=store)
    assert FTSBackend(layout.index).indexed_notes() == prior and records(store)==[]
