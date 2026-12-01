# SPDX-License-Identifier: Elastic-2.0
"""agent.db: schema, WAL, append-only discipline, revoke counts, retention, outbox state."""

import sqlite3

import pytest

from ava_bot.harness.store import BLOB_TTL_S, EVENT_TTL_S, Store


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    s = Store(tmp_path / "agent.db", clock=clock)
    yield s
    s.close()


def test_wal_and_exact_tables(store, tmp_path):
    db = sqlite3.connect(tmp_path / "agent.db")
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    cols = {t: [r[1] for r in db.execute(f"PRAGMA table_info({t})")] for t in ("events", "summaries", "blobs", "turn_state")}
    assert cols == {
        "events": ["id", "investigation", "turn_id", "seq", "kind", "at", "payload_json", "tokens", "sensitive"],
        "summaries": ["investigation", "seq_upto", "body_json", "at"],
        "blobs": ["id", "investigation", "turn_id", "bytes", "sha256", "created_at"],
        "turn_state": ["turn_id", "investigation", "state", "accepted_at", "outbox_json"],
    }


def test_seq_is_per_investigation(store):
    assert [store.append("a", "t", "user", {"text": str(i)}) for i in range(3)] == [1, 2, 3]
    assert store.append("b", "t", "user", {}) == 1
    assert [e["seq"] for e in store.events("a", after=1)] == [2, 3]


def test_events_are_append_only(store):
    store.append("a", "t", "user", {"text": "x"})
    with pytest.raises(sqlite3.IntegrityError):
        store._db.execute("UPDATE events SET payload_json='{}'")
    store.add_summary("a", "t", 1, {"text": "s"})
    with pytest.raises(sqlite3.IntegrityError):
        store._db.execute("UPDATE summaries SET body_json='{}'")


def test_unknown_event_kind_refused(store):
    with pytest.raises(ValueError):
        store.append("a", "t", "thought", {})


def test_summary_writes_condensation_event(store):
    store.append("a", "t", "user", {})
    store.add_summary("a", "t", 1, {"text": "summary"})
    assert store.latest_summary("a") == {"seq_upto": 1, "body": {"text": "summary"}}
    assert store.events("a")[-1]["kind"] == "condensation"


def test_blob_and_ref_event_written_together(store):
    blob_id, seq = store.put_blob("a", "t", b"x" * 9000, {"tool_call_id": "c1", "head": "xxx"})
    assert store.blob(blob_id) == b"x" * 9000
    ev = store.events("a")[-1]
    assert ev["seq"] == seq and ev["kind"] == "tool_result_ref" and ev["payload"]["bytes"] == 9000


def test_accept_turn_is_idempotent_and_atomic(store):
    assert store.accept_turn("t1", "a", {"conversation_epoch": 2}, {"text": "hi"}) is True
    assert store.accept_turn("t1", "a", {"conversation_epoch": 2}, {"text": "hi"}) is False
    assert [e["kind"] for e in store.events("a")] == ["user"]
    turn = store.turn("t1")
    assert turn["state"] == "accepted" and turn["meta"]["seq"] == 0 and turn["meta"]["pending"] == []


def test_outbox_enqueue_confirm_and_state(store):
    store.accept_turn("t1", "a", {}, {"text": "hi"})
    first = store.enqueue_reply("t1", "interim", "one", [], state="awaiting")
    second = store.enqueue_reply("t1", "final", "two", ["call:1"])
    assert (first["reply_seq"], second["reply_seq"]) == (1, 2)
    assert store.turn("t1")["state"] == "awaiting"
    assert [t["turn_id"] for t in store.turns_with_pending()] == ["t1"]
    store.confirm_reply("t1", 1)
    assert [p["reply_seq"] for p in store.turn("t1")["meta"]["pending"]] == [2]
    store.confirm_reply("t1", 2)
    assert store.turns_with_pending() == []


def test_seq_only_grows(store):
    store.accept_turn("t1", "a", {}, {})
    store.set_seq("t1", 5)
    store.set_seq("t1", 3)
    assert store.turn("t1")["meta"]["seq"] == 5


def test_delete_investigations_counts_and_spares_others(store):
    store.accept_turn("t1", "a", {}, {"text": "x"})
    store.append("a", "t1", "assistant", {"content": "y"})
    store.add_summary("a", "t1", 2, {"text": "s"})
    store.put_blob("a", "t1", b"z" * 10, {})
    store.enqueue_reply("t1", "final", "secret text", [])
    store.accept_turn("t2", "b", {}, {"text": "keep"})
    counts = store.delete_investigations(["a", "missing"])
    assert counts == {"events": 4, "summaries": 1, "blobs": 1}
    assert store.events("a") == [] and store.latest_summary("a") is None
    assert len(store.events("b")) == 1
    assert store.turn("t1") is None and store.turn("t2") is not None


def test_delete_investigations_clears_turn_rows_and_resume_payload(store, tmp_path):
    store.accept_turn("t1", "a", {}, {"text": "x"})
    store.update_meta("t1", state="running", resume={"resume_id": "r1", "observe": "private detail"})
    store.delete_investigations(["a"])
    assert store.turn("t1") is None and store.turns() == []
    db = sqlite3.connect(tmp_path / "agent.db")
    assert "private detail" not in "\n".join(db.iterdump())


def test_sweep_applies_ttls(store, clock):
    store.append("a", "t", "user", {})
    store.put_blob("a", "t", b"x", {})
    clock.now += BLOB_TTL_S + 1
    store.append("a", "t", "user", {})
    assert store.sweep() == {"blobs": 1, "events": 0, "summaries": 0}
    clock.now += EVENT_TTL_S + 1
    assert store.sweep()["events"] == 3


def test_resume_seen_by_id_and_outcome_order(store):
    store.append("a", "t", "resume", {"resume_id": "r1", "kind": "action", "ref_id": "x", "outcome_seq": 2})
    assert store.resume_seen("r1", "action", "x", 9)
    assert store.resume_seen("r2", "action", "x", 2)
    assert store.resume_seen("r3", "action", "x", 1)
    assert not store.resume_seen("r4", "action", "x", 3)
    assert not store.resume_seen("r5", "proposal", "x", 1)


def test_live_turn_listing_and_meta_update(store):
    store.accept_turn("t1", "a", {}, {})
    store.accept_turn("t2", "a", {}, {})
    store.set_state("t2", "finished")
    store.update_meta("t1", resume={"resume_id": "r"}, state="running")
    assert [t["turn_id"] for t in store.turns()] == ["t1"]
    assert store.turn("t1")["meta"]["resume"] == {"resume_id": "r"}
    assert store.turn("t1")["state"] == "running"


def test_reopen_keeps_data(tmp_path):
    s = Store(tmp_path / "x.db")
    s.accept_turn("t1", "a", {}, {"text": "hi"})
    s.close()
    s = Store(tmp_path / "x.db")
    assert s.turn("t1")["investigation"] == "a"
    s.close()
