from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from services.config_actor import SYSTEM
from services.config_writers import record_write, record_writes, writer_lock
from services.revisions import RevisionStore


def entry(target, before, after, **kw):
    return dict(target=target, before=before, after=after, base_hash="old", new_hash="new", **kw)


def test_pending_before_disk_then_committed_and_safe_at_rest(tmp_path):
    store = RevisionStore(tmp_path / "revisions.db")
    value = "fixture-private-content"
    def persist():
        row, = store.list()
        assert row.state == "pending"
        assert {"path": "color", "before": "red", "after": "blue"} in row.changes
    rev = record_write(store=store, **entry("env", {"color": "red"}, {"color": "blue", "CUSTOM": value},
                                           secret_names={"CUSTOM"}), persist=persist, actor=SYSTEM, summary="Saved")
    row = store.get(rev)
    assert row.state == "committed" and row.has_secret_change
    for p in tmp_path.glob("revisions.db*"):
        assert value.encode() not in p.read_bytes()


def test_grouped_agent_writes_share_one_disk_commit_and_one_group(tmp_path):
    store = RevisionStore(tmp_path / "revisions.db")
    entries = [entry("agent:first", {"default": 1}, {"default": 0}),
               entry("agent:second", {"default": 0}, {"default": 1})]
    calls = []
    revs = record_writes(store=store, entries=entries, persist=lambda: calls.append(True), actor=SYSTEM, summary="Default changed")
    assert calls == [True]
    assert [r.rev for r in store.group(revs["agent:second"])] == list(revs.values())
    def fail():
        raise OSError("private fixture failure text")
    with pytest.raises(OSError):
        record_writes(store=store, entries=entries, persist=fail, actor=SYSTEM, summary="Default changed")
    newest = store.list(limit=2)
    assert all(r.state == "failed" and r.fail_reason == "write failed" for r in newest)


def test_no_change_returns_previous_revision_without_persisting(tmp_path):
    store = RevisionStore(tmp_path / "revisions.db")
    rev = record_write(store=store, **entry("yaml", {}, {"mode": 1}), persist=lambda: None, actor=SYSTEM, summary="Saved")
    same = entry("yaml", {"mode": 1}, {"mode": 1})
    same["base_hash"] = same["new_hash"]
    assert record_write(store=store, **same, persist=lambda: pytest.fail("redundant write"), actor=SYSTEM, summary="Saved") == rev
    assert len(store.list()) == 1


def test_lock_serializes_independent_store_instances_and_is_reentrant(tmp_path):
    path = tmp_path / "history.db"
    gate, state = Barrier(2), []
    def writer(i):
        store = RevisionStore(path)
        gate.wait(timeout=4)
        with writer_lock(store), writer_lock(RevisionStore(path)):
            state.append(i)
            import time
            time.sleep(.02)
            assert state[-1] == i
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(writer, [1, 2]))
