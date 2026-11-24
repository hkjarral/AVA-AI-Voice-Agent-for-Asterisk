import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from threading import Barrier
from uuid import uuid4

import pytest

from src.core import call_history as history


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    return str(tmp_path / "history.db")


def test_fresh_db_and_repeated_startup(db_path):
    assert history.CallHistoryStore(db_path)._initialized
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
        assert [row[0] for row in rows] == [version for version, _ in history.MIGRATIONS]
        assert all(datetime.fromisoformat(applied_at) for _, applied_at in rows)
        assert history.current_schema_version(conn) == rows[-1][0]
        assert history.CallHistoryStore(db_path)._initialized
        assert conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall() == rows


@pytest.mark.parametrize("already_has_routing", [False, True])
async def test_additive_upgrade_preserves_legacy_rows(db_path, already_has_routing):
    now = datetime.now(timezone.utc)
    old_call_id = uuid4().hex
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("""
            CREATE TABLE call_records (
                id TEXT PRIMARY KEY, call_id TEXT NOT NULL, caller_number TEXT, caller_name TEXT,
                start_time TEXT NOT NULL, end_time TEXT NOT NULL, duration_seconds REAL,
                provider_name TEXT, pipeline_name TEXT, pipeline_components TEXT, context_name TEXT,
                conversation_history TEXT, outcome TEXT, transfer_destination TEXT, error_message TEXT,
                tool_calls TEXT, avg_turn_latency_ms REAL, max_turn_latency_ms REAL, total_turns INTEGER,
                caller_audio_format TEXT, codec_alignment_ok INTEGER, barge_in_count INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("INSERT INTO call_records(id, call_id, start_time, end_time) VALUES (?,?,?,?)",
                     (uuid4().hex, old_call_id, now.isoformat(), now.isoformat()))
        if already_has_routing:
            conn.execute("ALTER TABLE call_records ADD COLUMN routing_method TEXT")
            conn.execute("UPDATE call_records SET routing_method = 'ai_agent'")
        assert history.current_schema_version(conn) == 0

    store = history.CallHistoryStore(db_path)
    assert store._initialized
    legacy = await store.get_by_call_id(old_call_id)
    assert legacy.routing_method == ("ai_agent" if already_has_routing else None)
    assert legacy.pre_call_tool_calls == legacy.post_call_tool_calls == []
    record = history.CallRecord(call_id=uuid4().hex, start_time=now, end_time=now)
    assert await store.save(record)
    assert (await store.get_by_call_id(record.call_id)).id == record.id
    with closing(sqlite3.connect(db_path)) as conn:
        assert history.current_schema_version(conn) == history.MIGRATIONS[-1][0]
        assert conn.execute("SELECT calendly_erasure_required FROM call_records WHERE call_id = ?",
                            (old_call_id,)).fetchone() == (1,)


def test_failed_migration_rolls_back_ddl_and_retries(db_path, monkeypatch):
    original = history.MIGRATIONS
    next_version = original[-1][0] + 1

    def migrate(conn):
        conn.execute("ALTER TABLE call_records ADD COLUMN upgrade_probe TEXT")

    def fail(conn):
        migrate(conn)
        raise sqlite3.OperationalError("generated migration failure")

    monkeypatch.setattr(history, "MIGRATIONS", [*original, (next_version, fail)])
    assert not history.CallHistoryStore(db_path)._enabled
    with closing(sqlite3.connect(db_path)) as conn:
        assert history.current_schema_version(conn) == original[-1][0]
        assert "upgrade_probe" not in {row[1] for row in conn.execute("PRAGMA table_info(call_records)")}

    monkeypatch.setattr(history, "MIGRATIONS", [*original, (next_version, migrate)])
    assert history.CallHistoryStore(db_path)._initialized
    with closing(sqlite3.connect(db_path)) as conn:
        assert history.current_schema_version(conn) == next_version
        assert "upgrade_probe" in {row[1] for row in conn.execute("PRAGMA table_info(call_records)")}


def test_concurrent_stores_apply_pending_migration_once(db_path, monkeypatch):
    assert history.CallHistoryStore(db_path)._initialized
    original = history.MIGRATIONS
    version = original[-1][0] + 1

    def migrate(conn):
        conn.execute("ALTER TABLE call_records ADD COLUMN concurrent_probe TEXT")

    monkeypatch.setattr(history, "MIGRATIONS", [*original, (version, migrate)])
    start = Barrier(4)

    def open_store(_):
        start.wait(timeout=10)
        return history.CallHistoryStore(db_path)._initialized

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(open_store, range(4)))
    with closing(sqlite3.connect(db_path)) as conn:
        assert history.current_schema_version(conn) == version
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=?", (version,)).fetchone() == (1,)


async def test_newer_additive_db_warns_once_and_keeps_recording(db_path, caplog):
    assert history.CallHistoryStore(db_path)._initialized
    future_version = history.MIGRATIONS[-1][0] + 1
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("ALTER TABLE call_records ADD COLUMN future_label TEXT DEFAULT 'future'")
        conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?,?)",
                     (future_version, datetime.now(timezone.utc).isoformat()))

    for _ in range(2):
        store = history.CallHistoryStore(db_path)
        now = datetime.now(timezone.utc)
        record = history.CallRecord(call_id=uuid4().hex, start_time=now, end_time=now)
        assert await store.save(record)
        assert (await store.get_by_call_id(record.call_id)).id == record.id
    with closing(sqlite3.connect(db_path)) as conn:
        assert history.current_schema_version(conn) == future_version
        assert conn.execute("SELECT future_label FROM call_records").fetchall() == [("future",), ("future",)]
    assert sum("newer" in entry.message.lower() for entry in caplog.records) == 1


def test_startup_retries_transient_wal_contention(db_path, monkeypatch):
    connect = history.CallHistoryStore._get_connection
    attempts = 0

    def contended_open(store):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return connect(store)

    monkeypatch.setattr(history.CallHistoryStore, "_get_connection", contended_open)
    assert history.CallHistoryStore(db_path)._initialized
    assert attempts == 2
