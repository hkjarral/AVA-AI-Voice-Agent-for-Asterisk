import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from src.core import call_history as history


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("CALL_HISTORY_RETENTION_DAYS", "1")
    return history.CallHistoryStore(str(tmp_path / "history.db"))


def record(days_ago=0):
    stamp = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return history.CallRecord(call_id=uuid4().hex, start_time=stamp, end_time=stamp)


def turns(count, stack="generated"):
    return [{"turn_index": index, "total_ms": (index + 1) * 10, "stack": stack}
            for index in range(count)]


async def test_batched_turns_and_duplicate_save(store):
    call = record()
    batch = turns(3)
    batch[0]["stt_ms"] = 1
    assert await store.save(call, batch)
    assert await store.save(call, turns(2))
    rows = await store.get_turns(call.call_id)
    assert [row["total_ms"] for row in rows] == [10, 20, 30]
    assert [row["stt_ms"] for row in rows] == [1, None, None]
    assert all(row["llm_ms"] is None and row["tts_ms"] is None for row in rows)
    assert (await store.get(call.id)).record_version == 1


async def test_cap_no_samples_and_isolated_turn_failure(store):
    large, empty, invalid = record(), record(), record()
    assert await store.save(large, turns(220))
    assert [row["turn_index"] for row in await store.get_turns(large.call_id)] == list(range(200))
    assert await store.save(empty)
    assert await store.get_turns(empty.call_id) == []
    # A failed child batch is atomic while its parent remains available.
    assert await store.save(invalid, turns(1) * 2)
    assert (await store.get(invalid.id)).record_version == 1
    assert await store.get_turns(invalid.call_id) == []


async def test_latency_by_stack_uses_turn_samples_in_window(store):
    assert await store.latency_by_stack(since_ts=0) == []
    assert await store.save(record(5), turns(1))
    assert await store.save(record(), turns(4))
    assert await store.save(record(), turns(1, "other"))
    internal = record()
    internal.routing_method = "system_phone"
    assert await store.save(internal, turns(2))
    no_turns = record()
    no_turns.avg_turn_latency_ms = 987
    assert await store.save(no_turns)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).timestamp()
    assert await store.latency_by_stack(since_ts=cutoff) == [
        {"stack": "generated", "samples": 4, "median_ms": 25, "p95_ms": 38.5},
        {"stack": "other", "samples": 1, "median_ms": 10, "p95_ms": 10},
    ]


@pytest.mark.parametrize("method", ["delete", "delete_before", "cleanup_old_records"])
async def test_all_deletions_prune_only_deleted_call_turns(store, method):
    stale, keep = record(3), record()
    for call in (stale, keep):
        assert await store.save(call, turns(2))
    if method == "delete":
        assert await store.delete(stale.id)
    elif method == "delete_before":
        assert await store.delete_before(keep.start_time) == 1
    else:
        assert await store.cleanup_old_records() == 1
    assert await store.get_turns(stale.call_id) == []
    assert len(await store.get_turns(keep.call_id)) == 2


async def test_versions_cover_late_writes_and_concurrent_store_handles(store):
    call = record()
    other = history.CallHistoryStore(store._db_path)
    assert all(await asyncio.gather(store.save(call), other.save(call)))
    assert (await store.get(call.id)).record_version == 1
    assert await store.update_phase_tool(call.call_id, "post_call", "first", None, {"status": "ok"})
    assert (await store.get(call.id)).record_version == 2
    assert all(await asyncio.gather(
        store.append_phase_tool(call.call_id, "post_call", {"name": "second"}),
        other.update_phase_tool(call.call_id, "post_call", "third", None, {"status": "ok"}),
    ))
    assert await store.update_external_lifecycle(call.call_id, external_disposition="done", external_metadata={})
    latest = await store.get(call.id)
    assert latest.record_version == 5
    assert {tool["name"] for tool in latest.post_call_tool_calls} == {"first", "second", "third"}
    with closing(sqlite3.connect(store._db_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM call_records").fetchone() == (1,)


async def test_m0_to_m1_schema_steps_preserve_existing_history(tmp_path, monkeypatch):
    path = str(tmp_path / "upgrade.db")
    migrations = history.MIGRATIONS
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(history, "MIGRATIONS", [item for item in migrations if item[0] <= 1])
    assert history.CallHistoryStore(path)._initialized
    legacy = record()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO call_records(id,call_id,start_time,end_time) VALUES (?,?,?,?)",
                   (legacy.id, legacy.call_id, legacy.start_time.isoformat(), legacy.end_time.isoformat()))
    for version in (2, 3):
        monkeypatch.setattr(history, "MIGRATIONS", [item for item in migrations if item[0] <= version])
        upgraded = history.CallHistoryStore(path)
        with closing(sqlite3.connect(path)) as db:
            assert history.current_schema_version(db) == version
            assert db.execute("SELECT COUNT(*) FROM call_turns").fetchone() == (0,)
            assert ("record_version" in {row[1] for row in db.execute("PRAGMA table_info(call_records)")}) == (version == 3)
    assert (await upgraded.get(legacy.id)).record_version == 1


@pytest.mark.parametrize("pipeline", [None, "generated_pipeline"])
async def test_real_teardown_preserves_aggregate_and_stack(store, monkeypatch, pipeline):
    from src.core.models import CallSession
    from src.engine import Engine

    monkeypatch.setattr(history, "get_call_history_store", lambda: store)
    call_id = uuid4().hex
    session = CallSession(call_id=call_id, caller_channel_id=call_id, provider_name="generated_provider",
                          pipeline_name=pipeline, turn_latencies_ms=list(range(1, 202)))
    await Engine.__new__(Engine)._persist_call_history(session, call_id)
    row = await store.get_by_call_id(call_id)
    assert (row.avg_turn_latency_ms, row.max_turn_latency_ms, row.total_turns) == (101, 201, 201)
    stored = await store.get_turns(call_id)
    assert len(stored) == 200
    assert all(turn["stack"] == (pipeline or session.provider_name) for turn in stored)
    assert [turn["total_ms"] for turn in stored] == list(range(1, 201))


@pytest.mark.parametrize("failed_version", [2, 3])
async def test_optional_turn_or_version_upgrade_failure_preserves_call_writes(tmp_path, monkeypatch, failed_version):
    migrations = history.MIGRATIONS

    def fail(db):
        raise sqlite3.OperationalError("generated migration refusal")

    monkeypatch.setattr(
        history, "MIGRATIONS",
        [(v, fail if v == failed_version else apply) for v, apply in migrations],
    )
    path = str(tmp_path / "degraded.db")
    store = history.CallHistoryStore(path)
    call = record()
    assert await store.save(call, turns(2))
    assert await store.append_phase_tool(call.call_id, "post_call", {"name": "one"})
    assert await store.update_phase_tool(call.call_id, "post_call", "one", None, {"status": "ok"})
    assert await store.update_external_lifecycle(call.call_id, external_disposition="done", external_metadata={})
    saved = await store.get_by_call_id(call.call_id)
    assert saved.post_call_tool_calls[0]["status"] == "ok"
    assert saved.external_disposition == "done"
    assert len(await store.get_turns(call.call_id)) == (0 if failed_version == 2 else 2)
    assert bool(await store.latency_by_stack(since_ts=0)) == (failed_version == 3)
    with closing(sqlite3.connect(path)) as db:
        assert history.current_schema_version(db) == failed_version - 1
    monkeypatch.setattr(history, "MIGRATIONS", migrations)
    recovered = history.CallHistoryStore(path)
    assert await recovered.update_phase_tool(call.call_id, "post_call", "one", None, {"status": "done"})
    assert (await recovered.get(call.id)).record_version == 2
