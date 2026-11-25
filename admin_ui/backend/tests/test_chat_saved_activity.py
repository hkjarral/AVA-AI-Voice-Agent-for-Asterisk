"""Real writer -> prospective aggregate -> typed rule -> durable episode."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pytest
from services import (
    alerts,
    chat_activity_source as source,
    chat_alert_conditions as rules,
)
from services import chat_alert_evaluator as evaluator, chat_alert_sources as sources
from src.core.call_history import CallHistoryStore, CallRecord

START = datetime(2026, 10, 10, tzinfo=timezone.utc).timestamp()
KEY = b"x" * 32


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    clock = [START]
    original = CallHistoryStore._get_connection

    def connect(self):
        db = original(self)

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
    return path, CallHistoryStore(str(path)), clock


async def save(store, clock, ident):
    assert await store.save(
        CallRecord(
            call_id=ident,
            caller_number="+15555550123",
            caller_name="Private Name",
            context_name="desk",
            routing_method="ai_agent",
            start_time=datetime.fromtimestamp(clock[0] - 86400, timezone.utc),
            end_time=datetime.fromtimestamp(clock[0] - 1, timezone.utc),
        )
    )


async def seed(site):
    path, store, clock = site
    for day in range(8):
        clock[0] = START + day * 86400 + 10
        for n in range(3 if day < 7 else 10):
            await save(store, clock, f"private-{day}-{n}")
    clock[0] += 3600
    return path, clock[0]


@pytest.mark.asyncio
async def test_prospective_full_sequence_opens_and_next_covered_hour_recovers(site):
    path, now = await seed(site)
    event = source.saved_volume_evidence(path, now=now, key=KEY, zone=ZoneInfo("UTC"))
    assert event is not None and event.calls == ()
    assert (
        event.basis == "save_receipt"
        and event.saved_count == 10
        and event.baseline == (3,) * 7
    )
    assert rules.evaluate(event, now=now).condition.active is True
    for _ in range(2):
        evaluator.apply(
            sources.Batch((sources.Observation(event, "history_saved_volume"),)),
            now=now,
        )
    assert len(evaluator.transitions()) == 1
    later = source.saved_volume_evidence(
        path, now=now + 3600, key=KEY, zone=ZoneInfo("UTC")
    )
    assert later.saved_count == 0 and later.baseline == (0,) * 7
    evaluator.apply(
        sources.Batch((sources.Observation(later, "history_saved_volume"),)),
        now=now + 3600,
    )
    assert [t["phase"] for t in evaluator.transitions()] == ["opened", "resolved"]
    with alerts._db() as db:
        text = repr([tuple(r) for r in db.execute("SELECT * FROM alerts")])
        assert "saved" in text.lower()
        assert all(
            private not in text
            for private in ("15555550123", "Private Name", "private-")
        )


@pytest.mark.asyncio
async def test_no_coverage_before_enable_and_no_deleted_baseline(site):
    path, store, clock = site
    await save(store, clock, "old")
    assert (
        source.saved_volume_evidence(
            path, now=START + 3600, key=KEY, zone=ZoneInfo("UTC")
        )
        is None
    )
    path, now = await seed(site)
    with store._get_connection() as db:
        db.execute("DELETE FROM call_records WHERE call_id='private-0-0'")
    assert (
        source.saved_volume_evidence(path, now=now, key=KEY, zone=ZoneInfo("UTC"))
        is None
    )


@pytest.mark.asyncio
async def test_trigger_gap_is_unknown(site):
    path, now = await seed(site)
    with site[1]._get_connection() as db:
        db.execute("DROP TRIGGER activity_saved_insert")
    assert (
        source.saved_volume_evidence(path, now=now, key=KEY, zone=ZoneInfo("UTC"))
        is None
    )


@pytest.mark.asyncio
async def test_collector_policy_keeps_save_and_event_time_bases_separate(
    site, monkeypatch
):
    path, now = await seed(site)
    monkeypatch.setenv("TZ", "UTC")
    policy = {"enabled": {"unusual_activity": True}, "thresholds": {}}
    events = sources._activity(now, KEY, policy)
    volume = [e.evidence for e in events if e.driver == "history_saved_volume"]
    assert len(volume) == 1 and volume[0].basis == "save_receipt"
    assert (
        source.repeat_evidence(source.read_history(path, now=now, key=KEY), now=now)
        == ()
    )
    policy["enabled"]["unusual_activity"] = False
    assert sources._activity(now, KEY, policy) == ()


def test_saved_volume_never_uses_partial_count_or_reuses_receipts_for_repeat():
    event = rules.Activity(
        subject="volume:opaque",
        observed_at=100.0,
        known=True,
        mode="volume",
        calls=(),
        basis="save_receipt",
        saved_count=10,
        period_start=0.0,
        baseline=(3,) * 7,
        comparable=True,
        counts_complete=False,
    )
    assert rules.evaluate(event, now=100.0).condition.active is None
    event = event.model_copy(update={"mode": "repeat", "subject": "party:opaque"})
    assert rules.evaluate(event, now=100.0).condition.active is None
