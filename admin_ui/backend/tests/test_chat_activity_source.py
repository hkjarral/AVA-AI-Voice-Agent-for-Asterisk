"""Synthetic ordinary history only; coverage attestations here are test producers."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import pytest

from services import chat_activity_source as source
from services import chat_alert_conditions as rules

UTC = timezone.utc
NOW = datetime(2026, 11, 20, 12, 15, tzinfo=UTC).timestamp()
KEY = b"synthetic-private-identity-key-000"
NUMBER = "+1 (555) 555-0123"


@pytest.fixture
def history(tmp_path):
    path = tmp_path / "history.db"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE call_records(id TEXT PRIMARY KEY,call_id TEXT,
            caller_number TEXT,start_time TEXT,routing_method TEXT,
            caller_name TEXT,conversation_history TEXT)""")
    return path


def add(path, ident, at, number=NUMBER, *, call_id=None, routing="ai_agent"):
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO call_records VALUES(?,?,?,?,?,?,?)",
            (
                ident,
                call_id or ident,
                number,
                (
                    at
                    if isinstance(at, str)
                    else datetime.fromtimestamp(at, UTC).isoformat()
                ),
                routing,
                "Private Name",
                "Private Transcript " * 10000,
            ),
        )


def read(path, now=NOW, **kwargs):
    return source.read_history(path, now=now, key=KEY, **kwargs)


def attest(snapshot, intervals, at=None):
    # Only a future trusted producer may make these in runtime. Rows alone do
    # not create this proof, even in a brand-new empty database.
    return source.CoverageProof(
        dataset=snapshot.dataset,
        snapshot_token=snapshot.token,
        observed_at=snapshot.observed_at if at is None else at,
        intervals=tuple(intervals),
    )


def test_missing_empty_partial_sources_never_create_zero_baseline(tmp_path, history):
    missing = tmp_path / "missing.db"
    assert not read(missing).available
    assert not missing.exists()
    snapshot = read(history)
    assert snapshot.available and snapshot.complete
    assert source.volume_evidence(snapshot, now=NOW, zone=ZoneInfo("UTC")) is None
    assert source.repeat_evidence(snapshot, now=NOW) == ()
    for n in range(3):
        add(history, str(n), NOW - n)
    assert source.repeat_evidence(read(history), now=NOW) == ()


def test_partial_positive_repeat_does_not_resolve_when_pruned(history):
    for n in range(5):
        add(history, str(n), NOW - 10 - n)
    signals = source.repeat_evidence(read(history), now=NOW)
    assert len(signals) == 1
    event = signals[0]
    assert event.counts_complete is False
    opened = rules.evaluate(event, now=NOW)
    assert opened.condition.active is True
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM call_records")
    after = source.repeat_evidence(
        read(history, NOW + 1), now=NOW + 1, previous_parties=(event.subject,)
    )
    assert after == ()  # Missing evidence remains unknown in the evaluator.
    partial = event.model_copy(update={"calls": (), "observed_at": NOW + 1})
    assert (
        rules.evaluate(partial, now=NOW + 1, previous=opened.memory).condition.active
        is None
    )


def test_partial_counts_never_resolve_under_a_changed_threshold(history):
    for n in range(5):
        add(history, str(n), NOW - n)
    event = source.repeat_evidence(read(history), now=NOW)[0]
    result = rules.evaluate(
        event, now=NOW, thresholds=rules.Thresholds(repeat_count=10)
    )
    assert result.condition.active is None


def test_complete_covered_repeat_can_recover_when_old_calls_age_out(history):
    for n in range(5):
        add(history, str(n), NOW - 590 - n)
    snap = read(history)
    event = source.repeat_evidence(snap, now=NOW)[0]
    opened = rules.evaluate(event, now=NOW)
    later = NOW + 20
    snap = read(history, later)
    proof = attest(snap, [(later - 600, later)])
    event = source.repeat_evidence(
        snap, now=later, coverage=proof, previous_parties=(event.subject,)
    )[0]
    assert event.counts_complete and event.calls == ()
    assert (
        rules.evaluate(event, now=later, previous=opened.memory).condition.active
        is False
    )


def test_stale_or_wrong_snapshot_proof_cannot_clear_pruned_records(history):
    for n in range(5):
        add(history, str(n), NOW - n)
    snap = read(history)
    event = source.repeat_evidence(snap, now=NOW)[0]
    proof = attest(snap, [(NOW - 600, NOW + 30)])
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM call_records")
    changed = read(history, NOW + 1)
    assert changed.token != snap.token
    assert (
        source.repeat_evidence(
            changed, now=NOW + 1, coverage=proof, previous_parties=(event.subject,)
        )
        == ()
    )
    current = attest(changed, [(NOW - 600, NOW + 30)], at=NOW - 20)
    assert (
        source.repeat_evidence(
            changed, now=NOW + 1, coverage=current, previous_parties=(event.subject,)
        )
        == ()
    )


def test_shared_dataset_is_stable_and_different_database_cannot_resolve(
    history, tmp_path
):
    for n in range(5):
        add(history, str(n), NOW - n)
    event = source.repeat_evidence(read(history), now=NOW)[0]
    assert source.repeat_evidence(read(history), now=NOW)[0].subject == event.subject
    other = tmp_path / "copy.db"
    with sqlite3.connect(history) as src, sqlite3.connect(other) as dst:
        src.backup(dst)
    snap = read(other, NOW + 1)
    proof = attest(snap, [(NOW - 600, NOW + 1)])
    subjects = {
        e.subject
        for e in source.repeat_evidence(
            snap, now=NOW + 1, coverage=proof, previous_parties=(event.subject,)
        )
    }
    assert event.subject not in subjects


def test_system_phone_duplicates_unknown_callers_and_non_phone_text(history):
    for n in range(4):
        add(history, str(n), NOW - n)
    add(history, "duplicate", NOW, call_id="0")
    for n in range(10):
        add(history, "system" + str(n), NOW, routing="system_phone")
    for n in range(10):
        add(history, "unknown" + str(n), NOW, number="Anonymous Person")
    assert source.repeat_evidence(read(history), now=NOW) == ()
    add(history, "fifth", NOW, number="15555550123")
    assert len(source.repeat_evidence(read(history), now=NOW)) == 1


def test_conflicting_native_call_id_is_not_two_calls(history):
    for n in range(4):
        add(history, str(n), NOW - n)
    add(history, "conflict", NOW - 100, call_id="0")
    snap = read(history)
    assert not snap.complete
    assert source.repeat_evidence(snap, now=NOW) == ()


def test_bounded_read_can_open_from_positive_lower_bound_but_not_claim_completeness(
    history,
):
    for n in range(8):
        add(history, str(n), NOW - n)
    snap = read(history, max_rows=5)
    assert not snap.complete and len(snap.calls) <= 5
    assert source.repeat_evidence(snap, now=NOW)[0].counts_complete is False


def test_privacy_projection_never_carries_or_persists_raw_identity(history):
    for n in range(5):
        add(history, str(n), NOW - n)
    snapshot = read(history)
    evidence = source.repeat_evidence(snapshot, now=NOW)
    text = repr(snapshot) + repr(evidence)
    for private in (NUMBER, "15555550123", "Private Name", "Private Transcript"):
        assert private not in text
    assert all(e.subject.startswith("party:") for e in evidence)
    assert all(c.verified and c.outcome == "unknown" for c in snapshot.calls)


def test_naive_and_invalid_timestamps_do_not_become_comparable_counts(history):
    add(history, "naive", "2026-11-20T12:00:00")
    add(history, "invalid", "not a date")
    snap = read(history)
    assert not snap.complete and not snap.calls


def seed_volume(history, now=NOW, zone=ZoneInfo("UTC")):
    windows = source.comparable_hours(now, zone, 7)
    assert windows is not None
    current, baseline = windows
    for day, (start, end) in enumerate(baseline):
        for n in range(3):
            add(history, f"old-{day}-{n}", start + n + 10)
    for n in range(10):
        add(history, f"current-{n}", current[0] + n + 10)
    snap = read(history, now)
    return snap, windows, attest(snap, [current, *baseline])


def test_same_closed_civil_hour_needs_every_coverage_interval(history):
    snap, windows, proof = seed_volume(history)
    assert source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC")) is None
    signal = source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC"), coverage=proof)
    assert signal.baseline == (3,) * 7 and len(signal.calls) == 10
    assert signal.period_start == windows[0][0]
    assert rules.evaluate(signal, now=NOW).condition.active is True
    incomplete = attest(snap, list(windows[1]))
    assert (
        source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC"), coverage=incomplete)
        is None
    )


def test_covered_normal_next_hour_resolves_volume_but_deletion_does_not(history):
    snap, windows, proof = seed_volume(history)
    event = source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC"), coverage=proof)
    opened = rules.evaluate(event, now=NOW)
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM call_records WHERE id LIKE 'current-%'")
    assert (
        source.volume_evidence(
            read(history, NOW + 1), now=NOW + 1, zone=ZoneInfo("UTC"), coverage=proof
        )
        is None
    )
    # Complete future coverage explicitly provided by a synthetic producer.
    later = NOW + 3600
    current, baseline = source.comparable_hours(later, ZoneInfo("UTC"), 7)
    for day, (start, _) in enumerate(baseline):
        for n in range(3):
            add(history, f"new-old-{day}-{n}", start + n + 10)
    snap = read(history, later)
    proof = attest(snap, [current, *baseline])
    event = source.volume_evidence(
        snap, now=later, zone=ZoneInfo("UTC"), coverage=proof
    )
    assert (
        rules.evaluate(event, now=later, previous=opened.memory).condition.active
        is False
    )


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-11-01T02:15:00-05:00",
        "2026-03-08T03:15:00-04:00",
        "2026-03-09T04:15:00-04:00",
    ],
)
def test_dst_ambiguous_missing_or_offset_changed_hours_are_not_compared(stamp):
    now = datetime.fromisoformat(stamp).timestamp()
    assert source.comparable_hours(now, ZoneInfo("America/New_York"), 7) is None


def test_different_timezone_does_not_recover_unrelated_volume_episode(history):
    snap, _, proof = seed_volume(history)
    first = source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC"), coverage=proof)
    windows = source.comparable_hours(NOW, ZoneInfo("America/Los_Angeles"), 7)
    second = source.volume_evidence(
        snap,
        now=NOW,
        zone=ZoneInfo("America/Los_Angeles"),
        coverage=attest(snap, [windows[0], *windows[1]]),
    )
    assert first.subject != second.subject


def test_reader_is_read_only_and_does_not_create_missing_tables(history):
    with sqlite3.connect(history) as db:
        before = db.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall()
    read(history)
    with sqlite3.connect(history) as db:
        assert (
            db.execute("SELECT sql FROM sqlite_schema ORDER BY name").fetchall()
            == before
        )


def test_symbolic_and_non_regular_sources_fail_closed(history, tmp_path):
    alias = tmp_path / "alias.db"
    alias.symlink_to(history)
    assert not read(alias).available
    assert not read(tmp_path).available


def test_runtime_adapter_uses_configured_repeat_threshold_and_respects_off(
    history, monkeypatch
):
    from services import chat_alert_sources as sources

    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(history))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    for n in range(3):
        add(history, str(n), NOW - n)
    assert sources._activity(NOW, KEY) == ()
    policy = {"enabled": {"unusual_activity": True}, "thresholds": {"repeat_count": 3}}
    events = sources._activity(NOW, KEY, policy)
    assert len(events) == 1 and events[0].driver == "history_repeat"
    assert len(events[0].evidence.calls) == 3
    policy["enabled"]["unusual_activity"] = False
    assert sources._activity(NOW, KEY, policy) == ()
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    assert sources._activity(NOW, KEY) == ()


@pytest.mark.asyncio
async def test_real_writer_to_durable_alert_is_private_idempotent_and_pruning_unknown(
    tmp_path, monkeypatch
):
    from services import (
        alerts,
        chat_alert_evaluator as evaluator,
        chat_alert_sources as sources,
    )
    from src.core.call_history import CallHistoryStore, CallRecord

    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    path = tmp_path / "real-history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(path))
    for n in range(5):
        assert await store.save(
            CallRecord(
                call_id="private-call-" + str(n),
                caller_number=NUMBER,
                caller_name="Private Name",
                context_name="desk",
                routing_method="ai_agent",
                start_time=datetime.fromtimestamp(NOW - 20 - n, UTC),
                end_time=datetime.fromtimestamp(NOW - 10 - n, UTC),
                conversation_history=[
                    {"role": "user", "content": "Private Transcript"}
                ],
            )
        )
    key = evaluator._key()
    for _ in range(2):
        evaluator.apply(sources.Batch(sources._activity(NOW, key)), now=NOW)
    assert len(evaluator.transitions()) == 1
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT state FROM alerts WHERE kind='unusual_activity'"
            ).fetchone()[0]
            == "open"
        )
        persisted = " ".join(
            str(tuple(r))
            for table in ("alerts", "chat_alert_rule_memory", "chat_alert_transitions")
            for r in db.execute("SELECT * FROM " + table)
        )
        for private in (
            NUMBER,
            "15555550123",
            "Private Name",
            "Private Transcript",
            "private-call-",
        ):
            assert private not in persisted
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM call_records")
    evaluator.apply(sources.Batch(sources._activity(NOW + 1, key)), now=NOW + 1)
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "open"
        memory = json.loads(
            db.execute("SELECT memory FROM chat_alert_rule_memory").fetchone()[0]
        )
        assert memory["unknown_since"] == NOW + 1
    assert len(evaluator.transitions()) == 1


def test_collector_keeps_repeat_source_independent_of_stage_schema(
    history, monkeypatch
):
    from services import chat_alert_sources as sources

    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(history))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(sources, "_roster", lambda: None)
    for n in range(5):
        add(history, str(n), NOW - n)
    _, events = sources._local(NOW, KEY)
    assert [event.driver for event in events] == ["history_repeat"]


def test_incomplete_and_future_coverage_never_proves_volume_or_zero_repeat(history):
    snap, windows, proof = seed_volume(history)
    partial = source.HistorySnapshot(
        observed_at=snap.observed_at,
        available=True,
        complete=False,
        parties_complete=True,
        dataset=snap.dataset,
        token=snap.token,
        calls=snap.calls,
    )
    assert (
        source.volume_evidence(partial, now=NOW, zone=ZoneInfo("UTC"), coverage=proof)
        is None
    )
    future = attest(snap, [windows[0], *windows[1]], at=NOW + 1)
    assert (
        source.volume_evidence(snap, now=NOW, zone=ZoneInfo("UTC"), coverage=future)
        is None
    )
