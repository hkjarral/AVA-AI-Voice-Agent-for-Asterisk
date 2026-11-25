"""Generated local notes exercise the real scanner, journal, and SQLite index."""
import asyncio
import sqlite3
import threading
import time

import pytest

from services import knowledge_scan as scan
from services import knowledge_writes as writes
from services.config_undo import undo_revision
from services.revisions import Actor, RevisionStore
from src.knowledge import vault
from src.knowledge.fts import FTSBackend

OPERATOR = Actor("tester", "user", "test-account")


@pytest.fixture
def site(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    writes.ensure_layout()
    return vault.layout(data_dir=data), RevisionStore()


def rows(store):
    with sqlite3.connect(store.path) as db:
        return db.execute("SELECT rev,target,actor_type,state,group_id FROM config_revisions ORDER BY rev").fetchall()


def test_new_changed_removed_grouped_without_bodies_and_stable_through_restart(site):
    layout, history = site
    first = writes.create_note("First.md", "old first", actor=OPERATOR)
    writes.create_note("Gone.md", "old second", actor=OPERATOR)
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    (layout.vault / "Gone.md").unlink()
    (layout.vault / "First.md").write_text("synthetic outside text")
    (layout.vault / "New.md").write_text("created elsewhere")
    worker.run()
    events = [r for r in rows(history) if r[2] == "external"]
    assert {r[1] for r in events} == {"knowledge:First.md", "knowledge:Gone.md", "knowledge:New.md"}
    assert len({r[4] for r in events}) == 1 and events[0][4]
    assert all(r[3] == "committed" for r in events)
    assert not undo_revision(events[0][0], OPERATOR).ok
    with sqlite3.connect(history.path) as db:
        assert "synthetic outside text" not in "\n".join(db.iterdump())
    assert set(FTSBackend(layout.index).indexed_notes()) == {"First.md", "New.md"}
    (layout.vault / "Offline.md").write_text("during restart")
    scan.reconcile(store=history)
    assert len(rows(history)) == 6 and rows(history)[-1][1:3] == ("knowledge:Offline.md", "external")
    scan.reconcile(store=history)
    assert len(rows(history)) == 6


def test_incremental_only_hashes_changed_notes_and_repairs_failed_admin_index(site, monkeypatch):
    layout, history = site
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    with monkeypatch.context() as patch:
        def failed(*a, **kw):
            raise sqlite3.OperationalError("synthetic")
        patch.setattr(FTSBackend, "update", failed)
        result = writes.create_note("Desk.md", "known phrase", actor=OPERATOR)
    assert not result.indexed
    worker.run()
    assert FTSBackend(layout.index).indexed_notes() == {"Desk.md":result.sha256}
    assert len(rows(history)) == 1
    (layout.vault / "Other.md").write_text("other new text")
    seen = []
    reader = vault.read_note
    def counted(path, **kwargs):
        seen.append(path)
        return reader(path, **kwargs)
    monkeypatch.setattr(vault, "read_note", counted)
    worker.run()
    worker.run()
    assert seen == ["Other.md"]
    backend = FTSBackend(layout.index)
    expected = backend.search("known phrase", ["General"], 3)
    assert expected
    layout.index.unlink()
    worker.run()
    assert FTSBackend(layout.index).search("known phrase", ["General"], 3) == expected


def test_unavailable_vault_never_relabels_all_notes_as_removed(site):
    layout, history = site
    writes.create_note("Desk.md", "only", actor=OPERATOR)
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    layout.vault.rename(layout.root / "detached")
    with pytest.raises(OSError):
        worker.run()
    assert len(rows(history)) == 1 and "Desk.md" in FTSBackend(layout.index).indexed_notes()


def test_unchanged_5000_notes_fast_and_reads_zero_bodies(site, monkeypatch):
    layout, history = site
    for i in range(5000):
        (layout.vault / f"Generated-{i}.md").write_text("generated text")
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    def unexpected(*args, **kwargs):
        pytest.fail("unchanged scan opened a note body")
    monkeypatch.setattr(vault, "read_note", unexpected)
    started = time.perf_counter()
    worker.run()
    elapsed = time.perf_counter() - started
    print(f"unchanged 5000-note scan: {elapsed:.3f} seconds")
    assert elapsed < 1.5


@pytest.mark.asyncio
async def test_worker_runs_off_loop_and_finishes_its_last_pass_before_shutdown(site, monkeypatch):
    layout, history = site
    threads = []
    started = threading.Event()
    release = threading.Event()
    def run(self, *, full=False):
        threads.append((threading.get_ident(), full))
        if len(threads) == 2:
            started.set()
            assert release.wait(2)
    monkeypatch.setattr(scan.VaultScanner, "run", run)
    async def lifespan():
        async with scan.scanner(interval=.01, store=history):
            assert await asyncio.to_thread(started.wait, 1)
    task = asyncio.create_task(lifespan())
    assert await asyncio.to_thread(started.wait, 1)
    await asyncio.sleep(.025)
    assert not task.done()
    release.set()
    await asyncio.wait_for(task, 1)
    assert [full for _, full in threads] == [True,False]
    assert all(ident != threading.get_ident() for ident, _ in threads)


def test_failed_group_persistence_retries_visible_files_and_does_not_duplicate_rows(site, monkeypatch):
    layout, history = site
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    (layout.vault / "A.md").write_text("alpha")
    (layout.vault / "B.md").write_text("beta")
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise sqlite3.OperationalError("synthetic history outage")
        patch.setattr(history, "finish_many", unavailable)
        with pytest.raises(sqlite3.OperationalError):
            worker.run()
    assert len(rows(history)) == 2 and all(r[3] == "pending" for r in rows(history))
    worker.run()
    restored = rows(history)
    assert len(restored) == 2 and all(r[3] == "committed" for r in restored)
    assert restored[0][4] == restored[1][4]


def test_on_demand_observation_records_removal_after_index_deleted_and_restart(site):
    layout, history = site
    writes.create_note("Desk.md", "available before restart", actor=OPERATOR)
    scan.reconcile(store=history)
    layout.index.unlink()
    (layout.vault / "Desk.md").unlink()
    outcome = scan.reconcile(store=history)
    assert outcome.rebuilt and outcome.external_revisions == 1
    assert rows(history)[-1][1:4] == ("knowledge:Desk.md", "external", "committed")
    assert FTSBackend(layout.index).stats()["notes"] == 0


def test_operator_can_save_during_hourly_hash_without_reverting_note_or_journal(site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    layout, history = site
    previous = writes.create_note("Desk.md", "first version", actor=OPERATOR)
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    worker.last_full_at -= scan.FULL_HASH_SECONDS + 1
    read = vault.read_note
    hashed, release = threading.Event(), threading.Event()

    def pause_scanner(path, **kwargs):
        note = read(path, **kwargs)
        if threading.current_thread().name.startswith("hourly") and not hashed.is_set():
            hashed.set()
            assert release.wait(5)
        return note

    monkeypatch.setattr(vault, "read_note", pause_scanner)
    with ThreadPoolExecutor(1, thread_name_prefix="hourly") as scanner, ThreadPoolExecutor(1) as operator:
        scanning = scanner.submit(worker.run)
        assert hashed.wait(3)
        saving = operator.submit(writes.save_note, "Desk.md", "new version", actor=OPERATOR,
                                 expected_sha256=previous.sha256)
        try:
            latest = saving.result(timeout=1.5)
        finally:
            release.set()
        result = scanning.result(timeout=5)
    assert not result.rebuilt and result.examined == 1 and result.external_revisions == 0
    assert FTSBackend(layout.index).indexed_notes() == {"Desk.md": latest.sha256}
    assert all(r[2] != "external" for r in rows(history))


def test_hourly_compares_canonical_hash_with_live_index_and_journal(site):
    import os
    from src.knowledge.passages import split

    layout, history = site
    (layout.vault / "Desk.md").write_text("first version")
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    index = FTSBackend(layout.index)
    index.remove_note("Desk.md")
    worker.last_full_at -= scan.FULL_HASH_SECONDS + 1
    result = worker.run()
    assert not result.rebuilt and result.external_revisions == 0
    assert index.search("version", ["General"], 4)
    # An out-of-band reindex can see an edit before the journal.
    note = layout.vault / "Desk.md"
    before = note.stat()
    note.write_text("other version")
    os.utime(note, ns=(before.st_atime_ns, before.st_mtime_ns))
    observed = vault.read_note("Desk.md", data_dir=layout.root.parent)
    index.index_note(observed, split(observed))
    worker.last_full_at -= scan.FULL_HASH_SECONDS + 1
    assert worker.run().external_revisions == 1
    assert rows(history)[-1][1:4] == ("knowledge:Desk.md", "external", "committed")


@pytest.mark.parametrize("recreate", [False, True])
def test_hourly_observes_removal_or_replacement_after_hash_snapshot(site, monkeypatch, recreate):
    import os
    layout, history = site
    path = layout.vault / "Desk.md"
    path.write_text("before")
    original = path.stat()
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    worker.last_full_at -= scan.FULL_HASH_SECONDS + 1
    capture = worker._hash_snapshot

    def replace_after_capture(layout):
        snapshot = capture(layout)
        if recreate:
            replacement = layout.vault / "replacement"
            replacement.write_text("latest")
            os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
            replacement.replace(path)
        else:
            path.unlink()
        return snapshot

    monkeypatch.setattr(worker, "_hash_snapshot", replace_after_capture)
    result = worker.run()
    assert result.external_revisions == 1
    index = FTSBackend(layout.index)
    assert not index.search("before", ["General"], 1)
    assert bool(index.search("latest", ["General"], 1)) is recreate
    assert bool(index.indexed_notes()) is recreate
    assert rows(history)[-1][1:4] == ("knowledge:Desk.md", "external", "committed")


def test_replaced_vault_between_hourly_phases_preserves_index_and_history(site, monkeypatch):
    layout, history = site
    (layout.vault / "Desk.md").write_text("owned")
    worker = scan.VaultScanner(history)
    worker.run(full=True)
    worker.last_full_at -= scan.FULL_HASH_SECONDS + 1
    baseline = FTSBackend(layout.index).indexed_notes(), rows(history)
    capture = worker._hash_snapshot

    def detach(layout):
        snapshot = capture(layout)
        layout.vault.rename(layout.root / "offline")
        layout.vault.mkdir()
        (layout.vault / "Other.md").write_text("replacement")
        return snapshot

    monkeypatch.setattr(worker, "_hash_snapshot", detach)
    with pytest.raises(OSError):
        worker.run()
    assert (FTSBackend(layout.index).indexed_notes(), rows(history)) == baseline


def test_outside_edit_retains_indexed_passage_until_scan_or_manual_rebuild(site):
    layout,history=site
    writes.create_note('Supply.md','# Supply\nCopperbolt stock costs nine tokens.',actor=OPERATOR)
    worker=scan.VaultScanner(history);worker.run(full=True)
    index=FTSBackend(layout.index)
    def text():return ' '.join(hit.text for hit in index.search('Copperbolt stock',['General'],5))
    assert 'nine tokens' in text()
    (layout.vault/'Supply.md').write_text('# Supply\nCopperbolt stock costs twelve tokens.')
    assert 'nine tokens' in text() and 'twelve tokens' not in text()
    worker.run()
    assert 'twelve tokens' in text()
    (layout.vault/'Supply.md').write_text('# Supply\nCopperbolt stock costs seven tokens.')
    scan.reconcile(store=history)
    assert 'seven tokens' in text() and 'twelve tokens' not in text()
