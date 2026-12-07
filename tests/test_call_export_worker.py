import asyncio
import sqlite3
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


@pytest.mark.asyncio
async def test_one_hour_reporting_outage_drains_latest_sanitized_calls(tmp_path, monkeypatch):
    import json
    import sqlite3

    from src.core.call_export_worker import _deliver

    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    local = tmp_path / "calls.db"
    reporting = tmp_path / "reporting"
    offline = tmp_path / "offline"
    reporting.mkdir()
    target = reporting / "report.db"
    store = CallHistoryStore(str(local))
    env = {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "postgresql://fixture.invalid/report",
           "CALL_HISTORY_DB_PATH": str(local)}
    number = "+1-202-555-0148"
    phrase = "Synthetic private utterance"
    tool_payload = "Synthetic private payload"

    def call(call_id):
        row = record(call_id)
        row.caller_number = number
        row.conversation_history = [{"role": "user", "content": phrase}]
        return row

    assert await store.save(call("existing"))
    elapsed = None
    failures = []

    def deliver(settings, install_path, *batch):
        # The worker always uses its real delivery path. Removing the parent
        # directory makes SQLite reject connections to the reporting database.
        try:
            _deliver(dict(settings, url=f"sqlite:///{target}"), install_path, *batch)
        except Exception:
            failures.append(elapsed)
            raise

    async def tick(seconds):
        nonlocal elapsed
        if elapsed is None:
            with sqlite3.connect(target) as db:
                assert db.execute("SELECT call_id,record_version FROM ava_calls").fetchall() == [("existing", 1)]
            reporting.rename(offline)
            assert await store.save(call("early"))
            elapsed = 0
            return

        if not offline.exists():
            assert (await store.get_export_status())["backlog"] == 0
            raise asyncio.CancelledError()

        status = await store.get_export_status()
        assert status["last_error_at"] and status["backlog"] > 0
        end = elapsed + seconds
        if elapsed < 1800 <= end:
            assert await store.append_phase_tool("existing", "post_call", {
                "name": "synthetic_followup", "status": "completed", "payload": tool_payload,
            })
        if elapsed < 3500 <= end:
            assert await store.save(call("late"))
        if end >= 3600:
            # Restore at precisely one hour, during this backoff interval.
            elapsed = 3600
            pending = dict(await store.claim_export_batch())
            assert pending == {"existing": 2, "early": 1, "late": 1}
            offline.rename(reporting)
        elapsed = end

    with pytest.raises(asyncio.CancelledError):
        await run_export_loop(store, env, deliver=deliver, sleep=tick)

    assert elapsed >= 3600 and failures[0] == 0 and failures[-1] >= 3300
    assert await store.claim_export_batch() == []
    status = await store.get_export_status()
    assert status["last_success_at"] and not status["last_error"]
    with sqlite3.connect(target) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM ava_calls ORDER BY call_id").fetchall()
    assert [row["call_id"] for row in rows] == ["early", "existing", "late"]
    for row in rows:
        original, _, version = await store.read_export_record(row["call_id"])
        assert original["caller_number"] == number and original["conversation_history"][0]["content"] == phrase
        assert row["record_version"] == version
        assert row["caller_number"] == "***0148"
        assert json.loads(row["conversation_history"]) == [{"role": "user", "content": "[redacted]"}]
        assert all(value not in str(dict(row)) for value in (number, phrase, tool_payload))
    assert rows[1]["record_version"] == 2
    assert json.loads(rows[1]["post_call_tool_calls"]) == [{"name": "synthetic_followup", "status": "completed"}]


@pytest.mark.asyncio
async def test_one_invalid_record_is_quarantined_across_restarts_and_explicit_backfill_retries(tmp_path, monkeypatch):
    import sqlite3
    from src.core.call_export_worker import _deliver
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    path, target = tmp_path / "calls.db", tmp_path / "report.db"
    store = CallHistoryStore(str(path))
    for key in ("bad-row", "good-row"):
        assert await store.save(record(key))
    env = {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "postgresql://fixture/db",
           "CALL_HISTORY_DB_PATH": str(path)}
    def sink(settings, install_path, rows, turns, deleted):
        # Exercise a real reporting DB and its transaction rollback.
        _deliver(dict(settings, url=f"sqlite:///{target}"), install_path, rows, turns, deleted)
    with sqlite3.connect(target) as db:
        from src.core.call_export import CallExporter
        exporter = CallExporter(f"sqlite:///{target}", install_id="fixture", transcripts="mask", numbers="mask")
        exporter.ensure_schema()
        exporter.close()
        db.execute("""CREATE TRIGGER reject_one BEFORE INSERT ON ava_calls WHEN NEW.call_id='bad-row'
                      BEGIN SELECT RAISE(ABORT,'private synthetic driver detail'); END""")
    async def once(_):
        raise asyncio.CancelledError
    for _ in range(3):
        with pytest.raises(asyncio.CancelledError):
            await run_export_loop(CallHistoryStore(str(path)), env, deliver=sink, sleep=once)
    status = await store.get_export_status()
    assert status["quarantine_errors"] == {"IntegrityError": 1}
    assert "private synthetic" not in str(status)
    assert await store.claim_export_batch() == []
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT call_id FROM ava_calls").fetchall() == [("good-row",)]
        db.execute("DROP TRIGGER reject_one")
    now = datetime.now(timezone.utc).timestamp()
    await store.enqueue_range(now-100, now+100)
    with pytest.raises(asyncio.CancelledError):
        await run_export_loop(store, env, deliver=sink, sleep=once)
    assert (await store.get_export_status())["quarantine_errors"] == {}
    with sqlite3.connect(target) as db:
        assert {key for key, in db.execute("SELECT call_id FROM ava_calls")} == {"good-row","bad-row"}


@pytest.mark.asyncio
async def test_unresponsive_driver_sets_status_without_spawning_more_remote_workers(tmp_path, monkeypatch):
    from src.core import call_export_worker as worker
    monkeypatch.setattr(worker, "DELIVERY_TIMEOUT_SECONDS", 0.02, raising=False)
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    assert await store.save(record("waiting"))
    count = 0
    release = threading.Event()
    def pending(*_):
        nonlocal count
        count += 1
        release.wait(1)
    observations = []
    async def tick(_):
        observations.append(await store.get_export_status())
        if len(observations) == 2:
            raise asyncio.CancelledError()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(run_export_loop(store, {"AAVA_EXPORT_ENABLED": "true",
                                   "AAVA_EXPORT_DB_URL":"postgresql://fixture/report"},
                                   deliver=pending, sleep=tick), 0.6)
        assert all(s["last_error"] and s["backlog"] == 1 for s in observations)
        assert count == 1 and not observations[-1]["quarantine_errors"]
    finally:
        release.set()


@pytest.mark.asyncio
async def test_saved_metadata_and_provenance_survive_export_without_business_credentials(tmp_path, monkeypatch):
    import json
    import sqlite3

    from src.core.call_export_worker import _deliver

    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    call = record("synthetic-metadata")
    call.call_metadata = {"account_key": "private-account-fixture", "tier": "gold",
                          "api_token": "rejected-fixture"}
    call.call_metadata_updates = [{"field": field, "source": "agent_correction"} for field in call.call_metadata]
    call.external_metadata = {"result": [{"session_pwd": "private-session-fixture",
                                          "reference": "https://example.invalid/help?case=normal",
                                          "uri": "ftp://agent:private-uri-fixture@example.invalid/path"}]}
    assert await store.save(call)
    batch = await store.claim_export_batch()
    assert batch == [(call.call_id, 1)]
    saved, turns, version = await store.read_export_record(call.call_id)
    assert saved["call_metadata"] == {"account_key": "private-account-fixture", "tier": "gold"}
    assert saved["call_metadata_updates"] == call.call_metadata_updates[:2]

    target = tmp_path / "report.db"
    settings = dict(url=f"sqlite:///{target}", prefix="ava_", numbers="include", transcripts="include")
    _deliver(settings, tmp_path / "install_id", [saved], {call.call_id: turns}, [])
    await store.ack_export(batch)
    assert await store.claim_export_batch() == []
    with sqlite3.connect(target) as db:
        metadata, provenance, external, written_version = db.execute(
            "SELECT call_metadata, call_metadata_updates, external_metadata, record_version FROM ava_calls"
        ).fetchone()
    assert written_version == version
    assert json.loads(provenance) == saved["call_metadata_updates"]
    assert json.loads(metadata) == {"account_key": "<redacted>", "tier": "gold"}
    assert json.loads(external) == {"result": [{"session_pwd": "<redacted>",
                                               "reference": "https://example.invalid/help?case=normal",
                                               "uri": "ftp://agent:<redacted>@example.invalid/path"}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("exception", [RuntimeError, sqlite3.OperationalError])
async def test_unclassified_individual_failure_isolated_across_restart_but_shared_outage_preserves_all(tmp_path, monkeypatch, exception):
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "true")
    path = str(tmp_path / "calls.db")
    store = CallHistoryStore(path)
    for key in ("good", "bad"):
        await store.save(record(key))
    env = {"AAVA_EXPORT_ENABLED": "true", "AAVA_EXPORT_DB_URL": "postgresql://fixture.invalid/db"}
    outage = True
    delivered = []
    def sink(settings, identity, records, timing, deletions):
        keys = [r["call_id"] for r in records]
        if outage or "bad" in keys:
            raise exception("private-driver-fixture")
        delivered.extend(keys)
    async def stop(_):
        raise asyncio.CancelledError
    async def cycle():
        with pytest.raises(asyncio.CancelledError):
            await run_export_loop(CallHistoryStore(path), env, deliver=sink, sleep=stop)
    for _ in range(4):
        await cycle()
    assert len(await store.claim_export_batch()) == 2
    assert not (await store.get_export_status())["quarantine_errors"]
    outage = False
    for _ in range(3):
        await cycle()
    status = await store.get_export_status()
    assert delivered and set(delivered) == {"good"}
    assert await store.claim_export_batch() == []
    assert sum(status["quarantine_errors"].values()) == 1
    assert status["last_error"] is None and "private-driver-fixture" not in str(status)
