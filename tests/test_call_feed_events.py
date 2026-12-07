from datetime import datetime, timezone
import sqlite3

import pytest

from src.core.call_history import CallHistoryStore, CallRecord


@pytest.mark.asyncio
async def test_feed_records_same_second_and_late_ordinary_calls_once(tmp_path):
    from src.core.call_feed_events import scan

    store = CallHistoryStore(str(tmp_path / "calls.db"))
    moment = datetime(2026, 1, 1, 20, tzinfo=timezone.utc)
    first = CallRecord(id="first", call_id="call-one", start_time=moment, end_time=moment)
    second = CallRecord(id="second", call_id="call-two", start_time=moment, end_time=moment)
    earlier = CallRecord(id="earlier", call_id="late-call", start_time=moment.replace(hour=19), end_time=moment.replace(hour=19))
    diagnostic = CallRecord(id="system", call_id="diagnostic", start_time=moment, routing_method="system_phone", end_time=moment)
    assert await store.save(first)
    assert await store.save(first)
    assert await store.save(diagnostic)
    with sqlite3.connect(store._db_path) as db:
        page = scan(db, after=0, limit=5)
        assert [event.record_id for event in page] == ["first"]

    assert await store.save(second)
    assert await store.save(earlier)
    with sqlite3.connect(store._db_path) as db:
        page = scan(db, after=page[-1].sequence, limit=5)
        assert [event.record_id for event in page] == ["second", "earlier"]
        db.execute("DELETE FROM call_records WHERE id='second'")
        assert [event.record_id for event in scan(db, after=0, limit=5)] == ["first", "earlier"]


@pytest.mark.asyncio
async def test_upgraded_feed_starts_with_new_calls_after_v8(tmp_path, monkeypatch):
    from src.core.call_feed_events import scan

    from src.core import call_history

    with monkeypatch.context() as prior:
        prior.setattr(call_history, "MIGRATIONS", [migration for migration in call_history.MIGRATIONS if migration[0] <= 8])
        store = CallHistoryStore(str(tmp_path / "calls.db"))
    moment = datetime(2026, 1, 1, 20, tzinfo=timezone.utc)
    assert await store.save(CallRecord(id="history", call_id="old-call", start_time=moment, end_time=moment))
    upgraded = CallHistoryStore(str(tmp_path / "calls.db"))
    with sqlite3.connect(store._db_path) as db:
        assert scan(db, after=0, limit=5) == []
    assert await upgraded.save(CallRecord(id="new", call_id="new-call", start_time=moment, end_time=moment))
    with sqlite3.connect(store._db_path) as db:
        db.execute("UPDATE call_records SET duration_seconds=55 WHERE id='new'")
        assert [event.record_id for event in scan(db, after=0, limit=5)] == ["new"]
