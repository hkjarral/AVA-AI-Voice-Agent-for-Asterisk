from services import chat_alert_sources as sources


def event(attempt, state, **extra):
    return {"kind": "attended_transfer", "attempt": attempt, "state": state, **extra}


def test_attempts_remain_distinct_and_only_correlated_terminal_evidence_is_used():
    observations = [
        event(1, "requested"), event(1, "failed", source="asterisk", outcome="unanswered"),
        event(2, "requested"), event(2, "failed", source="engine"),
        event(3, "failed", source="asterisk", outcome="unanswered"),
        event(4, "requested"), event(4, "answered", source="asterisk"),
    ]
    rows = sources.transfer_observations({"observations": observations}, "private-call", b"x" * 32, 100.)
    assert [r.evidence.outcome for r in rows] == ["unanswered", "answered"]
    assert len({r.evidence.subject for r in rows}) == 2
    assert "private-call" not in str(rows)
    assert sources.transfer_observations({"observations": observations * 60}, "private-call", b"x" * 32, 100.) == []


async def test_history_roundtrip_from_engine_recorder_creates_one_unanswered_episode(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from services import alerts, chat_alert_evaluator
    from src.core.call_history import CallHistoryStore, CallRecord
    from src.core.stage_events import StageRecorder

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    recorder = StageRecorder(clock=lambda: 1.)
    recorder.transfer("attended_transfer", "requested", evidence="started", attempt_id="first")
    recorder.transfer("attended_transfer", "failed", source="asterisk", outcome="unanswered",
                      evidence="Destination leg ended before answering", attempt_id="first")
    history = CallHistoryStore(str(tmp_path / "history.db"))
    assert await history.save(CallRecord(
        call_id="fixture", context_name="desk", routing_method="ai_agent",
        start_time=datetime.fromtimestamp(100, timezone.utc), end_time=datetime.fromtimestamp(101, timezone.utc),
        diagnostics_snapshot={"stage_events": recorder.to_dict()},
    ))
    key = chat_alert_evaluator._key()
    for stamp in (102., 103.):
        rows, complete = sources._history(stamp, [{"slug": "desk"}], key)
        assert complete
        chat_alert_evaluator.apply(sources.Batch(rows), now=stamp)
    with alerts._db() as db:
        assert [tuple(row) for row in db.execute(
            "SELECT kind,state FROM alerts WHERE kind='unanswered_transfer'"
        )] == [("unanswered_transfer", "open")]
    assert len(chat_alert_evaluator.transitions()) == 1
