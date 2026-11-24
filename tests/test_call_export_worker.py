import asyncio
import threading
import time
from unittest.mock import AsyncMock
from datetime import datetime, timezone

import pytest

from src.core.call_export_worker import export_enabled, export_settings, run_export_loop
from src.core.call_history import CallHistoryStore, CallRecord


def record(call_id):
    now = datetime.now(timezone.utc)
    return CallRecord(call_id=call_id, start_time=now, end_time=now)


def test_process_settings_hide_credentials_in_errors_and_disable_by_default():
    assert not export_enabled({})
    assert export_enabled({"AAVA_EXPORT_ENABLED": "true"})
    for value in ("sqlite:////tmp/demo", "https://bad:synthetic@elsewhere"):
        with pytest.raises(ValueError) as exc:
            export_settings({"AAVA_EXPORT_DB_URL": value})
        assert value not in str(exc.value)
    settings = export_settings({"AAVA_EXPORT_DB_URL": "postgresql://db.example/demo"})
    assert settings["transcripts"] == settings["numbers"] == "mask"


@pytest.mark.asyncio
async def test_unavailable_and_slow_target_leave_call_writes_independent(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    env = {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "postgresql://db.example/demo"}
    await store.save(record("first"))
    batches = []
    delays = []
    entering_slow_target = threading.Event()
    release_target = threading.Event()
    drained = asyncio.Event()

    def deliver(settings, install_path, records, turns, deletions):
        batches.append([r["call_id"] for r in records])
        if len(batches) == 1:
            raise OSError("synthetic credential must stay private")
        if len(batches) == 2:
            entering_slow_target.set()
            assert release_target.wait(3)

    async def tick(seconds):
        delays.append(seconds)
        if len(batches) == 1:
            status = await store.get_export_status()
            assert status["backlog"] == 1
            assert status["last_error_at"] and "synthetic" not in status["last_error"]
        if len(batches) >= 3:
            drained.set()
            await asyncio.Future()
        await asyncio.sleep(0)

    loop_task = asyncio.create_task(run_export_loop(store, env, deliver=deliver, sleep=tick))
    try:
        assert await asyncio.to_thread(entering_slow_target.wait, 2)
        started = time.monotonic()
        assert await store.save(record("while-sending"))
        assert time.monotonic() - started < .05
        release_target.set()
        await asyncio.wait_for(drained.wait(), 3)
        status = await store.get_export_status()
        assert status["backlog"] == 0 and status["last_success_at"] and not status["last_error"]
        assert batches == [["first"], ["first"], ["while-sending"]]
        assert delays[0] == 5
    finally:
        release_target.set()
        loop_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(loop_task, 2)


@pytest.mark.asyncio
async def test_disabled_worker_skips_all_access():
    store = AsyncMock()
    await run_export_loop(store, {})
    store.prepare_export_policy.assert_not_called()
    store.claim_export_batch.assert_not_called()


@pytest.mark.asyncio
async def test_shutdown_during_remote_write_keeps_unacknowledged_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    await store.save(record("in-flight"))
    remote_entered = threading.Event()
    release = threading.Event()

    def stalled(*_):
        remote_entered.set()
        release.wait(4)

    task = asyncio.create_task(run_export_loop(store, {"AAVA_EXPORT_ENABLED": "true",
                               "AAVA_EXPORT_DB_URL": "postgresql://db.example/demo"}, deliver=stalled))
    try:
        assert await asyncio.to_thread(remote_entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert await store.claim_export_batch() == [("in-flight", 1)]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_engine_only_accepts_authorized_explicit_backfill_ranges(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.engine import Engine
    from src.core import call_history

    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    monkeypatch.setattr(call_history, "get_call_history_store_async", AsyncMock(return_value=store))
    engine = Engine.__new__(Engine)
    request = SimpleNamespace(content_type="application/json", json=AsyncMock(return_value={}))
    engine._is_request_authorized = lambda _: False
    assert (await engine._export_status_handler(request)).status == 403
    assert (await engine._export_backfill_handler(request)).status == 403
    engine._is_request_authorized = lambda _: True
    assert (await engine._export_status_handler(request)).status == 200
    request.json.return_value = {"since": "2026-01-01", "until": "2026-02-01"}
    assert (await engine._export_backfill_handler(request)).status == 400
    request.json.return_value = {"since": "2026-01-01T00:00:00Z", "until": "2026-02-01T00:00:00Z"}
    assert (await engine._export_backfill_handler(request)).status == 200
    request.content_type = "text/plain"
    assert (await engine._export_backfill_handler(request)).status == 415
    request.content_type = "application/json"
    store._export_requested = False
    assert (await engine._export_backfill_handler(request)).status == 409


def test_only_disabled_partial_settings_can_have_an_empty_url():
    assert export_settings({}, require_url=False)["url"] == ""
    for url in ("postgresql://", "mysql://db:invalid/report", "postgresql://db:65536/report"):
        with pytest.raises(ValueError):
            export_settings({"AAVA_EXPORT_DB_URL": url}, require_url=False)
    with pytest.raises(ValueError):
        export_settings({"AAVA_EXPORT_TRANSCRIPTS": "unset"}, require_url=False)


@pytest.mark.asyncio
async def test_real_worker_delivery_uses_same_identity_and_erases_remote_children(tmp_path, monkeypatch):
    import sqlite3
    from src.core.call_export_worker import _deliver

    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    row = record("synced")
    assert await store.save(row)
    target = tmp_path / "report.db"
    env = {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "postgresql://fixture/db",
           "CALL_HISTORY_DB_PATH": str(tmp_path / "calls.db")}
    stopped = asyncio.Event()

    def deliver(settings, install_path, *batch):
        _deliver(dict(settings, url=f"sqlite:///{target}"), install_path, *batch)

    async def tick(_):
        with sqlite3.connect(target) as db:
            rows = db.execute("SELECT install_id,record_version,deleted_at FROM ava_calls").fetchall()
        assert len(rows) == 1 and rows[0][0] == (tmp_path / "install_id").read_text().strip()
        if rows[0][2]:
            assert rows[0][1] > 1
            stopped.set()
            await asyncio.Future()
        assert await store.delete(row.id)

    task = asyncio.create_task(run_export_loop(store, env, deliver=deliver, sleep=tick))
    try:
        done, _ = await asyncio.wait([task, asyncio.create_task(stopped.wait())], timeout=4,
                                     return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()
        assert stopped.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_remote_backoff_is_capped_and_never_stores_driver_text():
    store = AsyncMock()
    store.claim_export_batch.return_value = [("fixture", 1)]
    store.read_export_record.return_value = (None, [], 1)
    delays = []
    def broken(*args):
        raise ConnectionError("synthetic-private-text")
    async def tick(seconds):
        delays.append(seconds)
        if len(delays) == 9:
            raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await run_export_loop(store, {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "mysql://db/sample"},
                              deliver=broken, sleep=tick)
    assert delays == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    assert "synthetic-private-text" not in str(store.set_export_state.call_args_list)
    store.ack_export.assert_not_awaited()
