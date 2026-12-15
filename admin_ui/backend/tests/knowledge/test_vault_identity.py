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


def _repin(layout, *, device=0, inode=0):
    from services import knowledge_identity as identity
    path = identity.anchor_path(layout)
    phase, token, dev, ino = path.read_bytes().split()
    path.write_bytes(b"%s %s %d %d\n" % (phase, token, int(dev) + device, int(ino) + inode))


def test_device_number_change_on_remount_keeps_the_same_vault(site):
    from services import knowledge_backup
    layout, store, worker = site
    _repin(layout, device=40)  # what a recreated container on ZFS or overlay reports
    assert knowledge_startup.prepare()["state"] == "ready"
    assert scan.reconcile(store=store).external_revisions == 0
    writes.ensure_layout()
    assert knowledge_backup.summary()["note_count"] == 5
    from io import BytesIO
    from zipfile import ZipFile

    snapshot = BytesIO()
    with ZipFile(snapshot, "w") as archive:
        assert knowledge_backup.add_snapshot(archive) == 5
    with ZipFile(snapshot) as archive:
        assert archive.read("knowledge/vault/N0.md") == b"original text 0"
        assert not any(".ava-vault-id" in name for name in archive.namelist())
    (layout.vault/"N0.md").write_text("edited after the remount")
    assert worker.run().external_revisions == 1 and records(store)


@pytest.mark.parametrize("change", ["inode", "token", "missing-marker"])
def test_vault_identity_still_requires_inode_and_marker(site, change):
    layout, store, worker = site
    marker = layout.vault/".ava-vault-id"
    _repin(layout, device=40, inode=1 if change == "inode" else 0)
    if change == "token":
        marker.write_bytes(b"5"*32)
    elif change == "missing-marker":
        marker.unlink()
    prior = FTSBackend(layout.index).indexed_notes()
    assert knowledge_startup.prepare()["state"] == "vault_changed"
    from services import knowledge_backup

    with pytest.raises(OSError):
        knowledge_backup.summary()
    with pytest.raises(OSError):
        scan.reconcile(store=store)
    with pytest.raises(OSError):
        writes.ensure_layout()
    assert FTSBackend(layout.index).indexed_notes() == prior and records(store) == []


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


@pytest.mark.parametrize("marker_state", ["missing", "wrong", "matching"])
def test_pending_recovery_after_device_change_needs_matching_marker(tmp_path, monkeypatch, marker_state):
    from services import knowledge_identity as identity

    private = tmp_path / "admin"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    layout = vault.layout(data_dir=tmp_path / "data")
    layout.root.mkdir(parents=True)
    publish = identity._publish

    def interrupt(directory, name, raw, **options):
        if name == identity._MARKER and marker_state == "missing":
            raise OSError("before marker")
        if name == identity._ANCHOR and raw.startswith(b"ready "):
            raise OSError("after marker")
        publish(directory, name, raw, **options)

    with monkeypatch.context() as patch:
        patch.setattr(identity, "_publish", interrupt)
        with pytest.raises(OSError, match="marker"):
            identity.initialize(layout)
    marker = layout.vault / identity._MARKER
    if marker_state == "wrong":
        marker.write_bytes(b"wrong")
    _repin(layout, device=40)
    anchor = identity.anchor_path(layout)
    pending = anchor.read_bytes()
    observation = {"state": "ready"}
    if marker_state == "matching":
        assert identity.health(layout, observation) == observation
        identity.initialize(layout)
        identity.initialize(layout)
        assert identity.verify(layout) == pending.split()[1] == marker.read_bytes()
        assert int(anchor.read_bytes().split()[2]) == layout.vault.stat().st_dev
    else:
        assert identity.health(layout, observation) == {"state": "vault_changed"}
        with pytest.raises(identity.VaultIdentityError):
            identity.initialize(layout)
        assert anchor.read_bytes() == pending
        assert not layout.index.exists()
        if marker_state == "missing":
            assert not marker.exists()
            _repin(layout, device=-40)
            identity.initialize(layout)
            assert identity.verify(layout) == pending.split()[1]
        else:
            assert marker.read_bytes() == b"wrong"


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


@pytest.fixture
def adoption(site):
    from services import knowledge_adoption
    from services.principal import Principal
    layout, store, _ = site
    layout.vault.rename(layout.root/"original")
    layout.vault.mkdir()
    (layout.vault/"Replacement.md").write_text("private test contents")
    user = Principal("user", "admin-id", "operator", frozenset(), True)
    return knowledge_adoption, user, layout, store


def test_adoption_is_audited_before_reconciling(adoption, monkeypatch):
    action, user, layout, store = adoption
    preview = action.preview_adoption(user, store=store)
    assert preview["note_count"] == 1 and set(preview) == {"note_count", "proof"}
    assert records(store) == [] and len(FTSBackend(layout.index).indexed_notes()) == 5
    original = scan.reconcile
    def inspected(**kwargs):
        row, = records(store)
        assert row[1:] == ("knowledge:vault-adoption", "committed")
        return original(**kwargs)
    monkeypatch.setattr(scan, "reconcile", inspected)
    result = action.adopt_vault(user, proof=preview["proof"], store=store)
    row = store.get(result["revision"])
    assert row.actor_id == "operator" and row.actor_principal_id == "admin-id" and not row.inverse
    assert "private test contents" not in str(row) and "Replacement.md" not in str(row)
    assert result["note_count"] == 1 and result["external_revisions"] == 6
    assert set(FTSBackend(layout.index).indexed_notes()) == {"Replacement.md"}
    assert (layout.root/"original"/"N0.md").exists()
    assert action.preview_adoption(user, store=store) is None
    with pytest.raises(ValueError): action.adopt_vault(user, proof=preview["proof"], store=store)


@pytest.mark.parametrize("kind,is_admin", [("user", False), ("token", True), ("service", True)])
def test_adoption_needs_a_human_administrator(adoption, kind, is_admin):
    from dataclasses import replace
    action, user, layout, store = adoption
    other = replace(user, kind=kind, is_admin=is_admin)
    proof = action.preview_adoption(user, store=store)["proof"]
    with pytest.raises(PermissionError): action.preview_adoption(other, store=store)
    with pytest.raises(PermissionError): action.adopt_vault(other, proof=proof, store=store)
    assert not records(store)


@pytest.mark.parametrize("change", ["directory", "content", "count", "wrong-proof", "original-back"])
def test_stale_adoption_does_not_publish_identity_or_change_history(adoption, change):
    action, user, layout, store = adoption
    proof = action.preview_adoption(user, store=store)["proof"]
    note = layout.vault/"Replacement.md"
    if change == "directory":
        layout.vault.rename(layout.root/"parked")
        layout.vault.mkdir()
        note.write_text("private test contents")
    elif change == "content":
        info=note.stat()
        note.write_text("PRIVATE test contents")
        os.utime(note,ns=(info.st_atime_ns,info.st_mtime_ns))
    elif change == "count":
        (layout.vault/"Added.md").write_text("second")
    elif change == "original-back":
        layout.vault.rename(layout.root/"parked")
        (layout.root/"original").rename(layout.vault)
    else:
        proof="0"*64
    with pytest.raises(ValueError): action.adopt_vault(user, proof=proof, store=store)
    assert records(store)==[] and len(FTSBackend(layout.index).indexed_notes())==5


def test_restored_copy_with_same_identity_marker_requires_confirmation(site):
    import shutil
    layout, store, worker = site
    layout.vault.rename(layout.root/"original")
    shutil.copytree(layout.root/"original",layout.vault)
    assert knowledge_startup.admin_observation()["state"]=="vault_changed"
    with pytest.raises(OSError): worker.run()


def test_change_to_folder_identity_marker_invalidates_preview(adoption):
    action, user, layout, store = adoption
    proof = action.preview_adoption(user, store=store)["proof"]
    (layout.vault/".ava-vault-id").write_bytes(b"5"*32)
    with pytest.raises(action.StaleVaultPreview): action.adopt_vault(user, proof=proof, store=store)
    assert not records(store)


def test_adoption_journal_failure_preserves_both_mounts(adoption, monkeypatch):
    action, user, layout, store = adoption
    preview = action.preview_adoption(user, store=store)
    def fail(*_):
        raise sqlite3.OperationalError("synthetic unavailable journal")
    monkeypatch.setattr(store,"record_vault_adoption",fail)
    with pytest.raises(sqlite3.OperationalError):
        action.adopt_vault(user, proof=preview["proof"], store=store)
    assert not (layout.vault/".ava-vault-id").exists()
    assert knowledge_startup.admin_observation()["state"]=="vault_changed"
    assert len(FTSBackend(layout.index).indexed_notes())==5 and not records(store)


def test_interrupted_reanchoring_stays_closed_and_only_records_approval_once(adoption, monkeypatch):
    from services import knowledge_identity as identity
    action, user, layout, store = adoption
    pub = identity._publish
    def interrupt(directory, name, data, **options):
        if name==identity._ANCHOR: raise OSError("interrupted")
        return pub(directory,name,data,**options)
    preview = action.preview_adoption(user, store=store)
    with monkeypatch.context() as patch:
        patch.setattr(identity,"_publish",interrupt)
        with pytest.raises(OSError): action.adopt_vault(user, proof=preview["proof"], store=store)
    assert knowledge_startup.admin_observation()["state"]=="vault_changed"
    revision, = records(store)
    preview = action.preview_adoption(user, store=store)
    assert action.adopt_vault(user, proof=preview["proof"], store=store)["revision"]==revision[0]


def test_scan_retries_after_adoption_rebuild_failure(site, adoption, monkeypatch):
    action, user, layout, store = adoption
    _, _, worker = site
    preview = action.preview_adoption(user, store=store)
    with monkeypatch.context() as patch:
        def unavailable(**_):
            raise sqlite3.OperationalError("synthetic unavailable index")
        patch.setattr(scan,"reconcile",unavailable)
        result = action.adopt_vault(user, proof=preview["proof"], store=store)
    assert result["external_revisions"] is None and len(records(store))==1
    assert len(FTSBackend(layout.index).indexed_notes()) == 5
    assert worker.run().rebuilt
    assert set(FTSBackend(layout.index).indexed_notes())=={"Replacement.md"}


def test_competing_marker_publication_after_approval_cannot_reanchor(adoption, monkeypatch):
    from services import knowledge_identity as identity
    action, user, layout, store = adoption
    proof = action.preview_adoption(user, store=store)["proof"]
    before = identity.anchor_path(layout).read_bytes()
    publish = identity._publish
    def replace_marker(directory, name, raw, **options):
        publish(directory, name, raw, **options)
        if name == identity._MARKER:
            (layout.vault/identity._MARKER).write_bytes(b"1"*32)
    monkeypatch.setattr(identity, "_publish", replace_marker)
    with pytest.raises(action.StaleVaultPreview):
        action.adopt_vault(user, proof=proof, store=store)
    assert identity.anchor_path(layout).read_bytes() == before
    assert len(FTSBackend(layout.index).indexed_notes()) == 5


def test_invalid_utf8_is_excluded_from_count_but_bound_to_review(adoption):
    action, user, layout, store = adoption
    invalid = layout.vault/"Invalid.md"
    invalid.write_bytes(b"\xff")
    preview = action.preview_adoption(user, store=store)
    assert preview["note_count"] == 1
    invalid.write_bytes(b"\xfe")
    with pytest.raises(action.StaleVaultPreview): action.adopt_vault(user,proof=preview["proof"],store=store)
    preview = action.preview_adoption(user, store=store)
    assert action.adopt_vault(user,proof=preview["proof"],store=store)["note_count"] == 1
    assert invalid.read_bytes() == b"\xfe" and set(FTSBackend(layout.index).indexed_notes()) == {"Replacement.md"}


def test_hourly_scan_never_publishes_old_snapshot_across_an_approved_adoption(site, monkeypatch):
    from services import knowledge_adoption
    from services.principal import Principal

    layout, store, scanner = site
    scanner.last_full_at -= scan.FULL_HASH_SECONDS + 1
    capture = scanner._hash_snapshot
    accepted_rows = []

    def adopt_after_capture(layout):
        old_snapshot = capture(layout)
        layout.vault.rename(layout.root / "retired")
        layout.vault.mkdir()
        (layout.vault / "N0.md").write_text("new operating hours")
        user = Principal("user", "synthetic-admin", "operator", frozenset(), True)
        preview = knowledge_adoption.preview_adoption(user, store=store)
        knowledge_adoption.adopt_vault(user, proof=preview["proof"], store=store)
        accepted_rows.extend(records(store))
        return old_snapshot

    monkeypatch.setattr(scanner, "_hash_snapshot", adopt_after_capture)
    with pytest.raises(OSError, match="changed before the hourly check"):
        scanner.run()
    assert records(store) == accepted_rows
    backend = FTSBackend(layout.index)
    assert set(backend.indexed_notes()) == {"N0.md"}
    assert backend.search("operating hours", ["General"], 1)
