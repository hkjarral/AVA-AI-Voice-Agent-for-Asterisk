from concurrent.futures import ThreadPoolExecutor

import pytest

from services.revisions import Actor, RevisionStore


ACTOR = Actor("fixture-user", "user")
SECRET = {"secret": True}
MISSING = {"missing": True}
CHANGE = {"path": "providers.demo.api_key", "before": MISSING, "after": SECRET}
INVERSE = {"path": CHANGE["path"], "before": SECRET, "after": MISSING}


def begin(store, target="yaml", **extra):
    fields = dict(target=target, actor=ACTOR, summary="Updated configuration", changes=[CHANGE],
                  inverse=[INVERSE], base_hash="old", new_hash="new", has_secret_change=True)
    return store.begin(**{**fields, **extra})


def test_pending_then_committed_revision_is_immutable_and_redacted(tmp_path):
    store = RevisionStore(tmp_path / "history.db")
    rev = begin(store)
    row = store.get(rev)
    assert row.state == "pending" and row.actor_id == ACTOR.id
    assert store.last_committed("yaml") is None
    store.commit(rev)
    assert store.last_committed("yaml").changes == [CHANGE]
    assert store.get(rev).inverse == [INVERSE]
    store.commit(rev)
    with pytest.raises(ValueError):
        store.fail(rev, "late failure")
    assert store.get(rev).state == "committed"


@pytest.mark.parametrize("field", ["changes", "inverse"])
def test_unredacted_inputs_fail_before_persistence(tmp_path, field):
    store = RevisionStore(tmp_path / "history.db")
    with pytest.raises(ValueError, match="unredacted secret"):
        begin(store, **{field: [{**CHANGE, "after": "generated-private-value"}]})
    assert store.list() == []
    assert b"generated-private-value" not in (tmp_path / "history.db").read_bytes()


def test_newest_first_pagination_target_and_committed_filter(tmp_path):
    store = RevisionStore(tmp_path / "history.db")
    first = begin(store)
    store.commit(first)
    other = begin(store, "env")
    last = begin(store)
    store.fail(last, "write failed")
    assert [r.rev for r in store.list(target="yaml")] == [last, first]
    assert [r.rev for r in store.list(limit=1, before=last)] == [other]
    assert [r.rev for r in store.list(limit=1, state="committed")] == [first]
    assert store.last_committed("yaml").rev == first
    assert store.get(last).fail_reason == "write failed"


@pytest.mark.parametrize(("observed", "state", "reason"), [
    ("new", "committed", None), ("old", "failed", "write did not take effect"),
    ("unrelated", "failed", "unknown file state"), (None, "failed", "unknown file state"),
])
def test_restart_reconciles_pending_from_target_hash(tmp_path, observed, state, reason):
    path = tmp_path / "history.db"
    rev = begin(RevisionStore(path))
    restarted = RevisionStore(path)
    assert restarted.reconcile_pending(lambda target: observed) == [rev]
    assert (restarted.get(rev).state, restarted.get(rev).fail_reason) == (state, reason)
    assert restarted.reconcile_pending(lambda _: observed) == []


def test_concurrent_initialization_and_begin_allocate_distinct_revisions(tmp_path):
    path = tmp_path / "history.db"
    with ThreadPoolExecutor(max_workers=2) as pool:
        revisions = list(pool.map(lambda target: begin(RevisionStore(path), target), ["yaml", "env"]))
    assert sorted(revisions) == [1, 2]


def test_revision_database_is_private_on_creation_and_reopen(tmp_path):
    path = tmp_path / "history.db"
    RevisionStore(path)
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    RevisionStore(path)
    assert path.stat().st_mode & 0o777 == 0o600


def test_first_key_published_between_stat_and_private_state_check_is_reused(tmp_path, monkeypatch):
    from services import journal_rekey
    from src.core.revision_privacy import _installation_key_and_identity
    store=RevisionStore(tmp_path/'journal.db')
    published=[]
    def other_worker_committed(path):
        published.append(_installation_key_and_identity(path)[0])
        return True
    monkeypatch.setattr(journal_rekey, 'contains_private_state', other_worker_committed)
    assert store.privacy_key == published[0]


def test_permission_repair_never_opens_live_sqlite_files(tmp_path, monkeypatch):
    """Closing a non-SQLite descriptor can discard the process's SQLite locks."""
    import os
    import sqlite3
    from contextlib import closing

    path = tmp_path / "history.db"
    RevisionStore(path)
    with closing(sqlite3.connect(path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM config_revisions").fetchone()
        files = [path, tmp_path / "history.db-wal", tmp_path / "history.db-shm"]
        assert all(p.exists() for p in files)
        for p in files:
            p.chmod(0o644)
        raw = []
        original_open = os.open

        def opened(name, *args, **kwargs):
            descriptor = original_open(name, *args, **kwargs)
            if str(name) in {str(p) for p in files}:
                raw.append(str(name))
            return descriptor

        monkeypatch.setattr(os, "open", opened)
        RevisionStore(path)
        assert raw == []
        assert all(p.stat().st_mode & 0o777 == 0o600 for p in files)


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_nonregular_journal_file_refused_without_changing_destination(tmp_path, suffix):
    path = tmp_path / "history.db"
    decoy = tmp_path / "ordinary.txt"
    decoy.write_text("public fixture")
    decoy.chmod(0o644)
    (tmp_path / ("history.db" + suffix)).symlink_to(decoy)
    with pytest.raises((OSError, ValueError)):
        RevisionStore(path)
    assert decoy.read_text() == "public fixture"
    assert decoy.stat().st_mode & 0o777 == 0o644


def test_first_open_waits_for_a_short_rollback_writer_to_finish(tmp_path):
    import sqlite3
    import time
    from contextlib import closing
    from threading import Event

    path = tmp_path / "history.db"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("CREATE TABLE old_config(item)")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("SELECT * FROM old_config").fetchall()
        started = Event()

        def open_store():
            started.set()
            return begin(RevisionStore(path))

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(open_store)
            assert started.wait(2)
            time.sleep(0.35)
            writer.rollback()
            assert future.result(timeout=5) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_separate_admin_processes_can_initialize_one_journal(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    from contextlib import closing

    # Start both workers before releasing the two pipe barriers. Neither
    # subprocess inherits a SQLite connection from the parent.
    path = tmp_path / "shared-history.db"
    worker = """
import sys
from services.revisions import Actor, RevisionStore
print('ready', flush=True)
assert sys.stdin.readline().strip() == 'go'
store = RevisionStore(sys.argv[1])
revision = store.begin(target='yaml', actor=Actor('worker', 'system'), summary='Updated',
                       changes=[], inverse=[], base_hash='', new_hash='', has_secret_change=False)
store.commit(revision)
print(revision, flush=True)
"""
    processes = [subprocess.Popen([sys.executable, "-c", worker, str(path)], text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path)))
                 for _ in range(2)]
    try:
        for process in processes:
            assert process.stdout.readline().strip() == "ready"
        for process in processes:
            process.stdin.write("go\n")
            process.stdin.flush()
        outcomes = [p.communicate(timeout=10) for p in processes]
        assert all(p.returncode == 0 for p in processes), outcomes
        assert sorted(int(out.strip()) for out, _ in outcomes) == [1, 2]
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert db.execute("SELECT rev,state FROM config_revisions ORDER BY rev").fetchall() == [
            (1, "committed"), (2, "committed")]


def test_private_journal_creation_supports_percent_and_spaces(tmp_path):
    import os

    path = tmp_path / "config & 100% private" / "revision#history.db"
    previous = os.umask(0o077)
    try:
        store = RevisionStore(path)
    finally:
        os.umask(previous)
    assert path.stat().st_mode & 0o777 == 0o600
    revision = begin(store)
    assert store.get(revision).state == "pending"
