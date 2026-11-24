import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from src.core import call_history as history


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    return str(tmp_path / "history.db")


def call(days=0):
    now = datetime.now(timezone.utc) - timedelta(days=days)
    return history.CallRecord(call_id=uuid4().hex, start_time=now, end_time=now)


async def test_export_off_does_not_track_ordinary_calls(path, monkeypatch):
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    store = history.CallHistoryStore(path)
    row = call()
    assert await store.save(row)
    assert await store.append_phase_tool(row.call_id, "pre_call", {"name": "generated"})
    assert await store.delete(row.id)
    assert await store.claim_export_batch() == []
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM export_outbox").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM export_keys").fetchone() == (0,)


async def test_all_writes_and_exact_ack(path):
    store = history.CallHistoryStore(path)
    row = call()
    assert await store.save(row, [{"turn_index": 0, "total_ms": 15, "stack": "generated"}])
    assert await store.save(row)
    assert await store.append_phase_tool(row.call_id, "post_call", {"name": "generated"})
    assert await store.update_phase_tool(row.call_id, "post_call", "generated", None, {"status": "ok"})
    assert await store.update_external_lifecycle(row.call_id, external_metadata={}, external_disposition="done")
    assert await store.claim_export_batch(3) == [(row.call_id, i) for i in (1, 2, 3)]
    live, turns, version = await store.read_export_record(row.call_id)
    assert live["record_version"] == version == 4 and turns[0]["total_ms"] == 15
    await store.ack_export([(row.call_id, 1), (row.call_id, 2)])
    assert await store.claim_export_batch() == [(row.call_id, 3), (row.call_id, 4)]
    assert await store.delete(row.id)
    assert await store.read_export_record(row.call_id) == (None, [], 5)
    assert not await store.save(row)
    await store.ack_export([(row.call_id, 3), (row.call_id, 4)])
    assert await store.claim_export_batch() == [(row.call_id, 5)]
    await store.ack_export([(row.call_id, 5)])
    assert await store.claim_export_batch() == []


@pytest.mark.parametrize("method", ["delete", "delete_before", "cleanup_old_records"])
async def test_tombstone_deferred_while_export_off(path, monkeypatch, method):
    enabled = history.CallHistoryStore(path)
    row = call(4)
    await enabled.save(row)
    await enabled.ack_export(await enabled.claim_export_batch())
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    monkeypatch.setenv("CALL_HISTORY_RETENTION_DAYS", "1")
    off = history.CallHistoryStore(path)
    if method == "delete":
        assert await off.delete(row.id)
    elif method == "delete_before":
        assert await off.delete_before(datetime.now(timezone.utc)) == 1
    else:
        assert await off.cleanup_old_records() == 1
    assert await off.claim_export_batch() == []
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM export_outbox").fetchone() == (0,)
    assert await enabled.claim_export_batch() == [(row.call_id, 2)]
    assert await enabled.read_export_record(row.call_id) == (None, [], 2)


async def test_range_replay_and_policy_change_are_versioned(path, monkeypatch):
    store = history.CallHistoryStore(path)
    old, recent, erased = call(4), call(), call()
    for row in (old, recent, erased):
        await store.save(row)
    await store.delete(erased.id)
    await store.ack_export(await store.claim_export_batch())
    since, until = (recent.start_time - timedelta(hours=1)).timestamp(), (recent.start_time + timedelta(hours=1)).timestamp()
    assert await store.enqueue_range(since, until) == 2
    assert await store.enqueue_range(since, until) == 0
    assert set(await store.claim_export_batch()) == {(recent.call_id, 1), (erased.call_id, 2)}
    await store.ack_export(await store.claim_export_batch())
    await store.prepare_export_policy("include", "include")
    await store.prepare_export_policy("omit", "mask")
    assert set(await store.claim_export_batch()) == {(old.call_id, 2), (recent.call_id, 2)}
    assert (await store.read_export_record(erased.call_id))[2] == 2
    await store.prepare_export_policy("omit", "mask")
    assert (await store.read_export_record(recent.call_id))[2] == 2


@pytest.mark.parametrize("damage", ["DELETE FROM export_outbox", "DROP TABLE export_outbox"])
async def test_missing_outbox_rebuilds_keys_and_reports_affected_window(path, damage):
    store = history.CallHistoryStore(path)
    old, new = call(1), call()
    for row in (old, new):
        assert await store.save(row)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(damage)
    restarted = history.CallHistoryStore(path)
    assert set(await restarted.claim_export_batch()) == {(old.call_id, 1), (new.call_id, 1)}
    status = await restarted.get_export_status()
    assert status["gap_since_ts"] <= old.start_time.timestamp()
    assert status["gap_until_ts"] >= new.start_time.timestamp()
    assert status["last_gap_at"] > 0


async def test_rejected_queue_write_leaves_no_partial_key_and_call_is_durable(path):
    store = history.CallHistoryStore(path)
    row = call()
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TRIGGER refuse_new_key BEFORE INSERT ON export_outbox
                      BEGIN SELECT RAISE(ABORT, 'generated failure'); END""")
    assert await store.save(row)
    assert (await store.get_by_call_id(row.call_id)).id == row.id
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM export_outbox").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM export_keys").fetchone() == (0,)


async def test_degraded_version_four_still_records(path, monkeypatch):
    def broken(db):
        raise sqlite3.OperationalError("generated failure")
    monkeypatch.setattr(history, "MIGRATIONS", [(v, broken if v == 4 else m) for v, m in history.MIGRATIONS])
    store = history.CallHistoryStore(path)
    row = call()
    assert await store.save(row)
    assert (await store.get_by_call_id(row.call_id)).record_version == 1
    assert await store.claim_export_batch() == []
    assert not (await store.get_export_status())["ready"]


async def test_interrupted_range_and_policy_resume_from_committed_cursor(path, monkeypatch):
    from src.core import export_outbox

    monkeypatch.setattr(export_outbox, "PAGE_SIZE", 2)
    store = history.CallHistoryStore(path)
    rows = [call() for _ in range(5)]
    for row in rows:
        await store.save(row)
    await store.ack_export(await store.claim_export_batch())
    await store.prepare_export_policy("include", "include")
    original = export_outbox.reconcile_page

    def fail_after_first_page(db, job=None):
        if db.execute("SELECT 1 FROM export_reconcile WHERE cursor IS NOT NULL").fetchone():
            raise RuntimeError("simulated interruption")
        return original(db, job)

    monkeypatch.setattr(export_outbox, "reconcile_page", fail_after_first_page)
    with pytest.raises(RuntimeError):
        await store.enqueue_range(0, 2**31)
    monkeypatch.setattr(export_outbox, "reconcile_page", original)
    restored = history.CallHistoryStore(path)
    assert await restored.enqueue_range(0, 2**31) == 3
    assert len(await restored.claim_export_batch()) == 5
    await restored.ack_export(await restored.claim_export_batch())

    monkeypatch.setattr(export_outbox, "reconcile_page", fail_after_first_page)
    with pytest.raises(RuntimeError):
        await restored.prepare_export_policy("omit", "mask")
    monkeypatch.setattr(export_outbox, "reconcile_page", original)
    restarted = history.CallHistoryStore(path)
    progress = (await restarted.get_export_status())["privacy_reexport"]
    assert progress == {"enqueued": 2, "initial_count": 5, "scanning": True}
    assert await restarted.prepare_export_policy("omit", "mask") == 3
    assert set(await restarted.claim_export_batch()) == {(row.call_id, 2) for row in rows}
    assert (await restarted.get_export_status())["privacy_reexport"] == {
        "enqueued": 5, "initial_count": 5, "scanning": False,
    }


async def test_older_writer_cannot_resurrect_a_delivered_tombstone(path):
    store = history.CallHistoryStore(path)
    row = call()
    assert await store.save(row)
    await store.ack_export(await store.claim_export_batch())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM call_records WHERE id=?", (row.id,))
        # A rolled-back writer omits all M1 columns and uses INSERT OR REPLACE.
        db.execute("INSERT OR REPLACE INTO call_records(id,call_id,start_time,end_time) VALUES (?,?,?,?)",
                   (row.id, row.call_id, row.start_time.isoformat(), row.end_time.isoformat()))
    assert await store.claim_export_batch() == [(row.call_id, 2)]
    assert await store.read_export_record(row.call_id) == (None, [], 2)
    await store.ack_export([(row.call_id, 2)])
    assert await store.read_export_record(row.call_id) == (None, [], 2)


async def test_range_respects_offsets_and_half_open_boundaries(path):
    store = history.CallHistoryStore(path)
    floor = datetime(2026, 5, 1, tzinfo=timezone.utc).timestamp()
    rows = []
    for delta in [-1, 0, 10, 11]:
        row = call()
        row.start_time = datetime.fromtimestamp(floor + delta, timezone(timedelta(hours=3)))
        row.end_time = row.start_time
        assert await store.save(row)
        rows.append(row)
    await store.ack_export(await store.claim_export_batch())
    assert await store.enqueue_range(floor, floor + 11) == 2
    assert set(await store.claim_export_batch()) == {(rows[1].call_id, 1), (rows[2].call_id, 1)}


async def test_gap_is_visible_before_claim_and_preserves_disjoint_damage(path):
    store = history.CallHistoryStore(path)
    early, late = call(4), call()
    for row in (early, late):
        assert await store.save(row)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM export_outbox WHERE call_id=?", (row.call_id,))
        status = await store.get_export_status()
        assert status["last_gap_at"] is not None
        assert status["gap_since_ts"] <= early.start_time.timestamp()
        assert status["gap_until_ts"] >= row.start_time.timestamp()
        await store.ack_export(await store.claim_export_batch())


async def test_delete_of_unbackfilled_call_queues_only_terminal_version(path, monkeypatch):
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    existing = history.CallHistoryStore(path)
    row = call()
    assert await existing.save(row)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    enabled = history.CallHistoryStore(path)
    assert await enabled.delete(row.id)
    assert await enabled.claim_export_batch() == [(row.call_id, 2)]
    assert await enabled.read_export_record(row.call_id) == (None, [], 2)


async def test_bad_range_never_poisons_subsequent_delivery(path):
    store = history.CallHistoryStore(path)
    with pytest.raises(ValueError):
        await store.enqueue_range(0, 1e100)
    row = call()
    assert await store.save(row)
    assert await store.claim_export_batch() == [(row.call_id, 1)]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM export_reconcile").fetchone() == (0,)


def older_insert(db, row, version=1):
    db.execute("INSERT INTO call_records(id,call_id,start_time,end_time,record_version) VALUES (?,?,?,?,?)",
               (row.id, row.call_id, row.start_time.isoformat(), row.end_time.isoformat(), version))


async def test_source_gap_after_older_writer_uses_commit_order_and_resumes(path, monkeypatch):
    from src.core import export_outbox

    monkeypatch.setattr(export_outbox, "PAGE_SIZE", 1)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    disabled = history.CallHistoryStore(path)
    await disabled.configure_export_capture()
    historical = call(20)
    assert await disabled.save(historical)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    active = history.CallHistoryStore(path)
    await active.configure_export_capture()
    existing = call(1)
    assert await active.save(existing)
    assert await active.claim_export_batch() == [(existing.call_id, 1)]
    await active.ack_export([(existing.call_id, 1)])
    first, second = call(3), call(7)
    with closing(sqlite3.connect(path)) as db, db:
        older_insert(db, first)
        older_insert(db, second)
        assert db.execute("SELECT COUNT(*) FROM export_keys WHERE call_id IN (?,?)",
                          (first.call_id, second.call_id)).fetchone() == (0,)
    assert await active.claim_export_batch() == [(first.call_id, 1)]
    await active.ack_export([(first.call_id, 1)])
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert await resumed.claim_export_batch() == [(second.call_id, 1)]
    await resumed.ack_export([(second.call_id, 1)])
    assert await resumed.claim_export_batch() == []
    status = await resumed.get_export_status()
    assert status["last_gap_at"] is not None
    assert status["gap_since_ts"] <= second.start_time.timestamp()
    assert status["gap_until_ts"] >= first.start_time.timestamp()
    assert status["gap_since_ts"] > historical.start_time.timestamp()
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM export_keys WHERE call_id=?", (historical.call_id,)).fetchone()


async def test_older_versioned_update_is_reported_and_only_current_version_requeued(path):
    store = history.CallHistoryStore(path)
    await store.configure_export_capture()
    row = call(1)
    assert await store.save(row)
    await store.ack_export(await store.claim_export_batch())
    assert (await store.get_export_status())["last_gap_at"] is None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE call_records SET record_version=record_version+1 WHERE id=?", (row.id,))
        db.execute("UPDATE call_records SET record_version=record_version+1 WHERE id=?", (row.id,))
    restarted = history.CallHistoryStore(path)
    await restarted.configure_export_capture()
    assert await restarted.claim_export_batch() == [(row.call_id, 3)]
    status = await restarted.get_export_status()
    assert status["gap_since_ts"] <= row.start_time.timestamp() < status["gap_until_ts"]
    await restarted.ack_export([(row.call_id, 3)])
    assert await restarted.claim_export_batch() == []


async def test_disabled_interval_is_not_automatically_backfilled(path, monkeypatch):
    store = history.CallHistoryStore(path)
    await store.configure_export_capture()
    assert await store.claim_export_batch() == []
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    off = history.CallHistoryStore(path)
    await off.configure_export_capture()
    ordinary = call()
    assert await off.save(ordinary)
    with closing(sqlite3.connect(path)) as db, db:
        older_insert(db, call(2))
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert await resumed.claim_export_batch() == []
    assert (await resumed.get_export_status())["last_gap_at"] is None


async def test_passive_admin_open_cannot_disable_live_engine_capture(path, monkeypatch):
    engine = history.CallHistoryStore(path)
    await engine.configure_export_capture()
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    admin = history.CallHistoryStore(path)
    historical = call(2)
    with closing(sqlite3.connect(path)) as db, db:
        older_insert(db, historical)
    assert await engine.claim_export_batch() == [(historical.call_id, 1)]
    assert (await engine.get_export_status())["last_gap_at"]
    assert not (await admin.get_export_status())["enabled"]


async def test_disabled_engine_removes_capture_triggers_and_save_survives_damaged_export_tables(path, monkeypatch):
    active = history.CallHistoryStore(path)
    await active.configure_export_capture()
    row = call()
    assert await active.save(row)
    await active.ack_export(await active.claim_export_batch())
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    off = history.CallHistoryStore(path)
    await off.configure_export_capture()
    with closing(sqlite3.connect(path)) as db, db:
        triggers = db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'export_%'").fetchall()
        assert triggers == []
        db.execute("DROP TABLE export_keys")
    another = call()
    assert await off.save(another)
    assert await off.append_phase_tool(another.call_id, "pre_call", {"name":"fixture"})
    assert await off.delete(another.id)


async def test_disabled_interval_reconciles_only_previously_tracked_updates_and_deletions(path, monkeypatch):
    active = history.CallHistoryStore(path)
    await active.configure_export_capture()
    deleted, updated = call(), call()
    for row in (deleted, updated):
        assert await active.save(row)
    await active.ack_export(await active.claim_export_batch())
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    off = history.CallHistoryStore(path)
    await off.configure_export_capture()
    assert await off.delete(deleted.id)
    assert await off.append_phase_tool(updated.call_id, "pre_call", {"name":"fixture"})
    assert await off.save(call(30))
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert set(await resumed.claim_export_batch()) == {(deleted.call_id, 2), (updated.call_id, 2)}
    assert await resumed.read_export_record(deleted.call_id) == (None, [], 2)


async def test_queue_failure_commits_calls_warns_once_and_recovers_after_restart(path, monkeypatch, caplog):
    store = history.CallHistoryStore(path)
    await store.configure_export_capture()
    rows = [call(), call(3)]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER synthetic_reject BEFORE INSERT ON export_outbox
                      BEGIN SELECT RAISE(ABORT,'synthetic-private-driver-text'); END""")
    for row in rows:
        assert await store.save(row) and (await store.get(row.id)).call_id == row.call_id
    assert await store.append_phase_tool(rows[0].call_id, "pre_call", {"name":"fixture"})
    assert "synthetic-private-driver-text" not in caplog.text
    assert len([r for r in caplog.records if "deferred" in r.message.lower() and "export" in r.message.lower()]) == 1
    status = await store.get_export_status()
    assert status["gap_since_ts"] <= rows[1].start_time.timestamp() < status["gap_until_ts"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER synthetic_reject")
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert set(await resumed.claim_export_batch()) == {(rows[0].call_id, 2), (rows[1].call_id, 1)}


@pytest.mark.parametrize("damaged", ["export_keys", "export_state"])
async def test_enabled_history_keeps_writing_when_optional_trigger_dependency_disappears(path, damaged):
    active = history.CallHistoryStore(path)
    await active.configure_export_capture()
    previous = call()
    assert await active.save(previous)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"DROP TABLE {damaged}")
    newest = call()
    assert await active.save(newest)
    assert await active.append_phase_tool(newest.call_id, "pre_call", {"name":"fixture"})
    assert await active.delete(previous.id)
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert (await resumed.get_by_call_id(newest.call_id)).record_version == 2
    assert (newest.call_id, 2) in await resumed.claim_export_batch()


async def test_off_interval_reuse_cannot_cancel_an_existing_export_tombstone(path, monkeypatch):
    enabled = history.CallHistoryStore(path)
    row = call()
    assert await enabled.save(row)
    await enabled.ack_export(await enabled.claim_export_batch())
    assert await enabled.delete(row.id)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    off = history.CallHistoryStore(path)
    await off.configure_export_capture()
    assert await off.save(row)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    resumed = history.CallHistoryStore(path)
    await resumed.configure_export_capture()
    assert await resumed.claim_export_batch() == [(row.call_id,2)]
    assert await resumed.read_export_record(row.call_id) == (None, [], 2)


async def test_failed_capture_ledger_never_blocks_call_or_phase_updates(path):
    store = history.CallHistoryStore(path)
    await store.configure_export_capture()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER reject_watermark BEFORE UPDATE ON export_state
            WHEN NEW.key='source_latest' BEGIN SELECT RAISE(ABORT,'private watermark fault'); END""")
        db.execute("""CREATE TRIGGER reject_version BEFORE UPDATE ON export_keys
            BEGIN SELECT RAISE(ABORT,'private index fault'); END""")
    row = call()
    assert await store.save(row)
    assert await store.append_phase_tool(row.call_id, "pre_call", {"name": "fixture"})
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER reject_watermark")
        db.execute("DROP TRIGGER reject_version")
    assert await store.claim_export_batch() == [(row.call_id,2)]


@pytest.mark.parametrize("policy,needs_rewrite", [(("include", "include"), True), (("mask", "include"), False)])
async def test_existing_unmasked_metadata_policy_rewrites_delivered_keys_once(path, policy, needs_rewrite):
    import json

    store = history.CallHistoryStore(path)
    row = call()
    await store.save(row)
    await store.ack_export(await store.claim_export_batch())
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO export_state(key,value) VALUES ('policy',?)", (json.dumps(policy),))
    restarted = history.CallHistoryStore(path)
    assert await restarted.prepare_export_policy(*policy) == int(needs_rewrite)
    assert await restarted.claim_export_batch() == ([(row.call_id, 2)] if needs_rewrite else [])
    assert await restarted.prepare_export_policy(*policy) == 0
