"""Exercise knowledge edits against the actual private revision store and FTS5."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

import pytest

from services import knowledge_writes as writes
from services.config_undo import undo_revision
from services.revisions import Actor, RevisionStore
from src.knowledge import vault
from src.knowledge.fts import FTSBackend

OPERATOR = Actor("operator", "user", "account-fixture")


@pytest.fixture
def site(tmp_path, monkeypatch):
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    writes.ensure_layout()
    return vault.layout(data_dir=data), RevisionStore()


def note(path):
    return writes._read_note(path)


def save(path, text):
    return writes.save_note(path, text, expected_sha256=note(path).sha256, actor=OPERATOR)


def test_full_lifecycle_uses_one_real_revision_per_operation_and_no_note_text_in_journal(site):
    layout, history = site
    folder = writes.create_folder("Menus", actor=OPERATOR)
    create = writes.create_note("Menus/Desk.md", "PRIVATE_ALMOND_MENU", actor=OPERATOR)
    change = save("Menus/Desk.md", "PRIVATE_QUINCE_MENU")
    rename = writes.rename_note("Menus/Desk.md", "Menus/Today.md", expected_sha256=change.sha256, actor=OPERATOR)
    assert FTSBackend(layout.index).indexed_notes() == {"Menus/Today.md": change.sha256}
    order = writes.set_folder_order(["Menus", "General"], actor=OPERATOR)
    assert layout.folder_order.read_text().strip().startswith("[")
    assert writes.folder_order() == ["Menus", "General"]
    delete = writes.delete_note("Menus/Today.md", expected_sha256=rename.sha256, actor=OPERATOR)
    remove = writes.delete_folder("Menus", actor=OPERATOR)
    ids = [x.revision for x in (folder,create,change,rename,order,delete,remove)]
    assert ids == sorted(set(ids)) and len(ids) == 7
    with sqlite3.connect(history.path) as db:
        rows = db.execute("SELECT target,actor_type,state FROM config_revisions ORDER BY rev").fetchall()
        dump = "\n".join(db.iterdump())
    assert len(rows) == 7 and all(t.startswith("knowledge:") and (a,s)==("user","committed") for t,a,s in rows)
    assert "PRIVATE_ALMOND" not in dump and "PRIVATE_QUINCE" not in dump
    assert not FTSBackend(layout.index).indexed_notes()


def test_restore_edit_create_delete_and_rename_via_the_ordinary_undo_dispatcher(site):
    layout, store = site
    create = writes.create_note("Desk.md","original",actor=OPERATOR)
    edit = save("Desk.md", "changed")
    result = undo_revision(edit.revision, OPERATOR)
    assert result.ok and store.get(result.new_rev).undo_of == edit.revision
    assert note("Desk.md").body == "original"
    moved = writes.rename_note("Desk.md","Hours.md",expected_sha256=note("Desk.md").sha256,actor=OPERATOR)
    assert undo_revision(moved.revision,OPERATOR).ok
    assert not (layout.vault / "Hours.md").exists() and note("Desk.md").body == "original"
    deleted = writes.delete_note("Desk.md",expected_sha256=note("Desk.md").sha256,actor=OPERATOR)
    assert undo_revision(deleted.revision,OPERATOR).ok and note("Desk.md").body == "original"
    assert undo_revision(create.revision,OPERATOR).ok and not (layout.vault / "Desk.md").exists()


def test_conflict_returns_current_text_but_undo_only_reports_value_free_refusal(site):
    layout, store = site
    create = writes.create_note("Desk.md", "first", actor=OPERATOR)
    edit = save("Desk.md","second")
    (layout.vault/"Desk.md").write_text("outside operator change")
    with pytest.raises(writes.ChangedOnDisk) as error:
        writes.save_note("Desk.md","stale",expected_sha256=edit.sha256,actor=OPERATOR)
    assert error.value.current_text == "outside operator change" and error.value.code == "changed_on_disk"
    denied = undo_revision(edit.revision, OPERATOR)
    assert not denied.ok and "outside operator change" not in str(denied)
    assert (layout.vault/"Desk.md").read_text() == "outside operator change"


def test_history_is_bounded_and_an_evicted_version_cannot_be_restored(site):
    layout, history = site
    writes.create_note("Desk.md", "version-0",actor=OPERATOR)
    for i in range(1,23):
        save("Desk.md", f"version-{i}")
    assert len(list(layout.history.rglob("*.md"))) == 20
    # Return to the first edit's written bytes. Its preimage has been evicted.
    (layout.vault/"Desk.md").write_text("version-1")
    rev = history.last_committed("knowledge:Desk.md")
    assert not undo_revision(rev.rev - 21, OPERATOR).ok
    assert note("Desk.md").body == "version-1"


def test_folder_order_and_empty_folder_undo_preserve_contents(site):
    layout, _ = site
    create = writes.create_folder("Desk",actor=OPERATOR)
    order = writes.set_folder_order(["Desk"],actor=OPERATOR)
    assert undo_revision(order.revision,OPERATOR).ok and not layout.folder_order.exists()
    writes.create_note("Desk/Note.md", "keep",actor=OPERATOR)
    with pytest.raises(ValueError):
        writes.delete_folder("Desk", actor=OPERATOR)
    assert not undo_revision(create.revision,OPERATOR).ok
    assert note("Desk/Note.md").body == "keep"


def test_index_failure_leaves_committed_note_for_scanner_repair(site, monkeypatch):
    layout, history = site
    def unavailable(*a, **kw):
        raise sqlite3.OperationalError("simulated unavailable index")
    monkeypatch.setattr(FTSBackend, "update", unavailable)
    created = writes.create_note("Desk.md","can recover",actor=OPERATOR)
    assert not created.indexed
    assert note("Desk.md").body == "can recover" and history.get(created.revision).state == "committed"


def test_one_of_two_edits_from_the_same_observation_wins(site):
    result = writes.create_note("Desk.md","original",actor=OPERATOR)
    def attempt(text):
        try:
            writes.save_note("Desk.md",text,expected_sha256=result.sha256,actor=OPERATOR)
            return True
        except writes.ChangedOnDisk:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, ["one","two"])) == [False,True]
    assert note("Desk.md").body in ("one","two")


def test_failed_save_keeps_previous_history_and_preserves_the_existing_file_mode(site, monkeypatch):
    layout, _ = site
    a = writes.create_note("Desk.md","old",actor=OPERATOR)
    path = layout.vault / "Desk.md"
    path.chmod(0o600)
    written = save("Desk.md","new")
    assert path.stat().st_mode & 0o777 == 0o600
    previous = sorted(f.name for f in layout.history.rglob("*.md"))
    original = writes._publish
    def update_between_staging_and_publish(directory, name, raw, **kwargs):
        if name == "Desk.md":
            path.write_text("outside")
        return original(directory, name, raw, **kwargs)
    monkeypatch.setattr(writes,"_publish",update_between_staging_and_publish)
    with pytest.raises(writes.ChangedOnDisk):
        writes.save_note("Desk.md","unused",expected_sha256=written.sha256,actor=OPERATOR)
    assert path.read_text() == "outside"
    assert previous == sorted(f.name for f in layout.history.rglob("*.md"))


def test_mounted_undo_uses_existing_admin_policy_and_preserves_note_privacy(site, monkeypatch, tmp_path):
    import auth
    from api import changes
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from services.principal import Principal, get_principal
    from services.route_policy import ADMIN, enforce, router_policy

    _, history = site
    monkeypatch.setattr(changes, "_refresh", lambda: None)
    monkeypatch.setattr(auth, "SECRET_KEY", "knowledge-synthetic-test-key")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    auth.save_users({"operator": {"username": "operator", "hashed_password": "unused"}})
    writes.create_note("Desk.md","private-initial",actor=OPERATOR)
    edit = save("Desk.md","private-updated")
    app = FastAPI()
    actor = Principal("user","viewer","viewer",frozenset({"config.read"}),False)
    app.dependency_overrides[get_principal] = lambda: actor
    router_policy(changes.router, ADMIN)
    app.include_router(changes.router, prefix="/api/changes", dependencies=[Depends(enforce)])
    client = TestClient(app)
    assert client.post(f"/api/changes/{edit.revision}/undo").status_code == 403
    actor = Principal("user","operator","operator",frozenset({"config.read"}),True)
    client.headers["Authorization"] = f"Bearer {auth.create_access_token({'sub': 'operator'})}"
    detail = client.get(f"/api/changes/{edit.revision}")
    assert detail.status_code == 200 and detail.json()["undo_blocked_reason"] is None
    assert "private-" not in detail.text
    reply = client.post(f"/api/changes/{edit.revision}/undo").json()
    assert reply["ok"] and history.get(reply["new_rev"]).actor_principal_id == "recovery"
    assert note("Desk.md").body == "private-initial"


def test_knowledge_history_and_note_paths_refuse_symlinks_and_untrusted_target_names(site):
    layout, store = site
    writes.create_note("Desk.md","initial",actor=OPERATOR)
    outside = layout.root.parent / "outside"
    outside.mkdir()
    layout.history.rmdir()
    layout.history.symlink_to(outside, target_is_directory=True)
    with pytest.raises(vault.VaultPathError):
        save("Desk.md","unused")
    assert not list(outside.iterdir()) and note("Desk.md").body == "initial"
    for key in ("knowledge:../../private", "knowledge:.cache/Desk.md", "knowledge:bad/folder/note.md"):
        assert not writes.valid_target(key)


@pytest.mark.parametrize("operation", ["save", "delete", "rename"])
def test_outside_edit_at_atomic_publication_is_preserved(site, monkeypatch, operation):
    layout, _ = site
    current = writes.create_note("Desk.md", "initial", actor=OPERATOR)
    path = layout.vault / "Desk.md"
    native = writes._rename_at
    def outside_edit(srcfd, old, dstfd, new, **options):
        if "Desk.md" in (old, new):
            monkeypatch.setattr(writes, "_rename_at", native)
            path.write_text("edited during publication")
        return native(srcfd, old, dstfd, new, **options)
    monkeypatch.setattr(writes, "_rename_at", outside_edit)
    args = dict(expected_sha256=current.sha256, actor=OPERATOR)
    with pytest.raises(writes.ChangedOnDisk) as conflict:
        if operation == "save":
            writes.save_note("Desk.md", "draft", **args)
        elif operation == "delete":
            writes.delete_note("Desk.md", **args)
        else:
            writes.rename_note("Desk.md", "Moved.md", **args)
    assert path.read_text() == conflict.value.current_text == "edited during publication"
    assert not (layout.vault / "Moved.md").exists()


@pytest.mark.parametrize("operation", ["create", "save"])
def test_non_text_input_is_refused_before_changing_any_files(site, operation):
    layout, _ = site
    if operation == "create":
        with pytest.raises(ValueError):
            writes.create_note("Desk.md", None, actor=OPERATOR)
        assert not (layout.vault / "Desk.md").exists() and not layout.index.exists()
    else:
        current = writes.create_note("Desk.md", "initial", actor=OPERATOR)
        with pytest.raises(ValueError):
            writes.save_note("Desk.md", None, expected_sha256=current.sha256, actor=OPERATOR)
        assert note("Desk.md").body == "initial"


def test_journal_required_and_uncertain_finalization_reconciles_on_next_save(site, monkeypatch):
    layout, history = site
    initial = writes.create_note("Desk.md", "before", actor=OPERATOR)
    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic journal outage")
    with monkeypatch.context() as patch:
        patch.setattr(RevisionStore, "begin", unavailable)
        with pytest.raises(sqlite3.OperationalError):
            writes.save_note("Desk.md", "never written", expected_sha256=initial.sha256, actor=OPERATOR)
    assert note("Desk.md").body == "before"
    with monkeypatch.context() as patch:
        patch.setattr(RevisionStore, "finish_many", unavailable)
        with pytest.raises(sqlite3.OperationalError):
            writes.save_note("Desk.md", "after", expected_sha256=initial.sha256, actor=OPERATOR)
    assert note("Desk.md").body == "after"
    retry = save("Desk.md", "after")
    assert retry.indexed and history.get(retry.revision).state == "committed"
    assert FTSBackend(layout.index).indexed_notes() == {"Desk.md": retry.sha256}


def test_startup_layout_is_idempotent_and_preserves_existing_contents(site):
    layout, _ = site
    writes.ensure_layout()
    (layout.vault / "Desk.md").write_text("existing")
    writes.ensure_layout()
    assert note("Desk.md").body == "existing"
    assert all(p.is_dir() for p in (layout.vault, layout.history, layout.pending))
    assert layout.history.stat().st_mode & 0o077 == layout.pending.stat().st_mode & 0o077 == 0
    assert not layout.index.exists() and not layout.folder_order.exists()


def test_directory_sync_error_after_replacement_keeps_preimage_and_pending_revision(site, monkeypatch):
    import os
    layout, history = site
    initial = writes.create_note("Desk.md", "old", actor=OPERATOR)
    ino = layout.vault.stat().st_ino
    sync = os.fsync
    def sync_error(fd):
        if os.fstat(fd).st_ino == ino:
            raise OSError("synthetic directory sync failure")
        sync(fd)
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", sync_error)
        with pytest.raises(OSError):
            writes.save_note("Desk.md", "new", expected_sha256=initial.sha256, actor=OPERATOR)
    assert history.get(initial.revision + 1).state == "pending"
    retry = save("Desk.md", "new")
    assert retry.revision == initial.revision + 1
    assert undo_revision(retry.revision, OPERATOR).ok and note("Desk.md").body == "old"
