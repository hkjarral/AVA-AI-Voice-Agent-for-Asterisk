"""Prospective saved-call counters using real SQLite history writes, no services."""

from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import pytest

from src.core import activity_history as capture
from src.core.call_history import CallHistoryStore, CallRecord

START = datetime(2026, 10, 10, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def site(tmp_path, monkeypatch):
    clock = [START]
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    original = CallHistoryStore._get_connection

    def connect(self):
        db = original(self)
        # Only the receipt-clock function is overridden. The actual writer,
        # transactions, migrations and installed SQL triggers remain real.
        builtin = db.execute("SELECT strftime('%s','now')").fetchone()[0]

        def strftime(fmt, value):
            if fmt == "%s" and value == "now":
                return str(int(clock[0]))
            if value == "now":
                return datetime.fromtimestamp(clock[0], timezone.utc).strftime(fmt)
            try:
                return datetime.fromisoformat(value).strftime(fmt)
            except (ValueError, TypeError):
                return None

        db.create_function("strftime", 2, strftime, deterministic=True)
        return db

    monkeypatch.setattr(CallHistoryStore, "_get_connection", connect)
    path = tmp_path / "history.db"
    store = CallHistoryStore(str(path))
    return path, store, clock


async def save(store, ident, at, routing="ai_agent"):
    return await store.save(
        CallRecord(
            call_id=ident,
            caller_number="+15555550123",
            caller_name="Private Name",
            context_name="desk",
            routing_method=routing,
            start_time=datetime.fromtimestamp(at - 100, timezone.utc),
            end_time=datetime.fromtimestamp(at - 1, timezone.utc),
            conversation_history=[{"role": "user", "content": "Private Transcript"}],
        )
    )


def snapshot(path, now):
    return capture.read(path, now=now)


@pytest.mark.asyncio
async def test_new_capture_does_not_backfill_old_history(site):
    path, store, clock = site
    before = snapshot(path, clock[0])
    assert before.known and before.coverage_since == START and before.buckets == ()
    assert await save(store, "late-finished", START - 86400)
    clock[0] += 120
    after = snapshot(path, clock[0])
    assert sum(bucket.count for bucket in after.buckets) == 1
    assert after.buckets[0].start == START  # receipt, never backdated call start
    assert after.coverage_since == START


@pytest.mark.asyncio
async def test_seven_days_real_writer_gives_complete_saved_hour_counts(site):
    path, store, clock = site
    for day in range(8):
        clock[0] = START + day * 86400 + 10
        for n in range(3 if day < 7 else 10):
            assert await save(store, f"day-{day}-{n}", START + day * 86400)
    clock[0] += 3600
    snap = snapshot(path, clock[0])
    assert snap.known and snap.coverage_since == START
    assert [b.count for b in snap.buckets] == [3] * 7 + [10]
    assert capture.count(snap, START + 7 * 86400, START + 7 * 86400 + 3600) == 10
    assert capture.count(snap, START - 3600, START) is None
    assert capture.count(snap, START + 3600, START + 7200) == 0


@pytest.mark.asyncio
async def test_system_phone_duplicate_save_and_rollback_do_not_count(site):
    path, store, clock = site
    assert await save(store, "one", START)
    assert await save(store, "one", START)
    assert await save(store, "system", START, routing="system_phone")
    with store._get_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT INTO call_records SELECT * FROM call_records WHERE 0")
        db.execute("DELETE FROM call_records WHERE call_id='one'")
        db.rollback()
    snap = snapshot(path, START + 60)
    assert capture.count(snap, START, START + 60) == 1


@pytest.mark.asyncio
async def test_deletion_and_retention_invalidate_receipt_interval(site):
    path, store, clock = site
    assert await save(store, "old-call", START)
    clock[0] = START + 86400
    assert await save(store, "new-call", clock[0])
    with store._get_connection() as db:
        db.execute("DELETE FROM call_records WHERE call_id='old-call'")
    snap = snapshot(path, clock[0] + 60)
    assert capture.count(snap, START, START + 3600) is None
    assert capture.count(snap, START + 86400, START + 86400 + 60) == 1
    assert any(not b.valid for b in snap.buckets)


@pytest.mark.asyncio
async def test_relevant_rewrite_is_gap_but_note_update_is_not(site):
    path, store, clock = site
    assert await save(store, "one", START)
    with store._get_connection() as db:
        db.execute(
            "UPDATE call_records SET diagnostics_snapshot='{}' WHERE call_id='one'"
        )
    assert capture.count(snapshot(path, START + 60), START, START + 60) == 1
    with store._get_connection() as db:
        db.execute(
            "UPDATE call_records SET routing_method='system_phone' WHERE call_id='one'"
        )
    assert capture.count(snapshot(path, START + 60), START, START + 60) is None


@pytest.mark.asyncio
async def test_missing_replaced_trigger_and_schema_gap_restart_coverage(site):
    path, store, clock = site
    assert await save(store, "one", START)
    with store._get_connection() as db:
        db.execute("DROP TRIGGER activity_saved_insert")
    assert not snapshot(path, START + 60).known
    clock[0] = START + 3600
    assert await save(store, "two", clock[0])  # repair starts a fresh generation
    snap = snapshot(path, clock[0] + 60)
    assert snap.known and snap.coverage_since == clock[0]
    assert capture.count(snap, START, START + 60) is None
    assert capture.count(snap, clock[0], clock[0] + 60) == 1


@pytest.mark.asyncio
async def test_shared_file_reopen_preserves_coverage_but_copy_does_not(site, tmp_path):
    path, store, clock = site
    assert await save(store, "one", START)
    first = snapshot(path, START + 60)
    again = CallHistoryStore(str(path))
    assert snapshot(path, START + 60).dataset == first.dataset
    other = tmp_path / "copy.db"
    with sqlite3.connect(path) as src, sqlite3.connect(other) as dst:
        src.backup(dst)
    assert not snapshot(other, START + 60).known
    clock[0] += 3600
    CallHistoryStore(str(other))
    second = snapshot(other, clock[0] + 60)
    assert second.known and second.dataset != first.dataset
    assert second.coverage_since == clock[0]


@pytest.mark.asyncio
async def test_clock_regression_and_pruned_counter_window_are_unknown(site):
    path, store, clock = site
    assert await save(store, "one", START)
    clock[0] += 120
    assert await save(store, "two", clock[0])
    assert not snapshot(path, START + 10).known
    clock[0] += 36 * 86400
    assert await save(store, "later", clock[0])
    snap = snapshot(path, clock[0] + 60)
    assert capture.count(snap, START, START + 60) is None
    assert len(snap.buckets) <= capture.MAX_BUCKETS


@pytest.mark.asyncio
async def test_capture_storage_contains_no_caller_or_record_identifiers(site):
    path, store, clock = site
    assert await save(store, "private-native-call-id", START)
    with sqlite3.connect(path) as db:
        tables = [
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE 'activity_saved_%'"
            )
        ]
        assert tables
        text = repr([db.execute("SELECT * FROM " + t).fetchall() for t in tables])
    for private in (
        "15555550123",
        "Private Name",
        "Private Transcript",
        "private-native-call-id",
    ):
        assert private not in text


def test_absent_symlink_nonregular_and_uninitialized_sources_fail_closed(tmp_path):
    missing = tmp_path / "missing.db"
    assert not snapshot(missing, START).known and not missing.exists()
    with sqlite3.connect(tmp_path / "empty.db"):
        pass
    assert not snapshot(tmp_path / "empty.db", START).known
    link = tmp_path / "link.db"
    link.symlink_to(tmp_path / "empty.db")
    assert not snapshot(link, START).known
    assert not snapshot(tmp_path, START).known


@pytest.mark.asyncio
async def test_real_history_retention_invalidates_without_a_false_zero(
    site, monkeypatch
):
    path, store, clock = site
    monkeypatch.setenv("CALENDLY_DB_PATH", str(path.parent / "absent-calendly.db"))
    monkeypatch.setenv("CALENDLY_TOKEN_PATH", str(path.parent / "absent-token.json"))
    assert await save(store, "old", START)
    assert await store.delete_before(datetime.fromtimestamp(START, timezone.utc)) == 1
    assert capture.count(snapshot(path, START + 60), START, START + 60) is None


@pytest.mark.asyncio
async def test_capture_repair_failure_cannot_discard_a_call(site, monkeypatch):
    path, store, clock = site
    with store._get_connection() as db:
        db.execute("CREATE TABLE unrelated_schema_change(id INTEGER)")

    def fail(*args):
        raise sqlite3.OperationalError("synthetic unavailable aggregate")

    monkeypatch.setattr(capture, "ensure", fail)
    assert await save(store, "must-survive", START)
    assert await store.get_by_call_id("must-survive") is not None
    assert not snapshot(path, START + 60).known


@pytest.mark.asyncio
async def test_failed_v14_cannot_establish_capture_and_retries_without_backfill(
    tmp_path, monkeypatch
):
    from src.core import call_history as history

    original = history.MIGRATIONS

    def fail(db):
        capture.migrate(db)
        raise sqlite3.OperationalError("synthetic v14 failure")

    monkeypatch.setattr(
        history, "MIGRATIONS", [(v, fail if v == 14 else fn) for v, fn in original]
    )
    path = tmp_path / "history.db"
    store = history.CallHistoryStore(str(path))
    assert store._enabled
    with sqlite3.connect(path) as db:
        assert history.current_schema_version(db) == 13
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='activity_saved_meta'"
        ).fetchone()
    assert await save(store, "before-capture", START)
    assert not snapshot(path, datetime.now(timezone.utc).timestamp()).known
    monkeypatch.setattr(history, "MIGRATIONS", original)
    again = history.CallHistoryStore(str(path))
    snap = snapshot(path, datetime.now(timezone.utc).timestamp())
    assert snap.known and snap.buckets == ()


@pytest.mark.asyncio
async def test_clock_regression_write_invalidates_until_new_continuity(site):
    path, store, clock = site
    clock[0] += 120
    assert await save(store, "later", clock[0])
    clock[0] -= 120
    assert await save(store, "clock-backward", clock[0])
    assert not snapshot(path, clock[0] + 60).known
    assert capture.count(snapshot(path, START + 3600), START, START + 3600) is None
