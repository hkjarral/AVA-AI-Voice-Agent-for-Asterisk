"""Delayed native notices keep only safe measurements from their own transition."""

import json
import pytest

from services import (
    alerts,
    chat_alert_evaluator as evaluator,
    chat_call_feed,
    chat_subscriptions,
)
from services.chat_alert_conditions import Waiter
from services.chat_alert_sources import Batch, Observation
from .test_call_feed_settings import link, site
from .test_operator_alert_delivery import claim_one, exchange


@pytest.mark.asyncio
async def test_wait_notice_survives_recovery_before_delivery(site, monkeypatch):
    _, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 90
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    for stamp, reason in ((now - 2, "ringing"), (now - 1, "ended")):
        waiter = Waiter(
            known=True,
            subject="wait:private",
            reason=reason,
            observed_at=float(stamp),
            start_at=float(stamp - 83),
            coverage_since=float(stamp - 83),
        )
        evaluator.apply(
            Batch((Observation(waiter, "ava_owned_wait"),)), now=float(stamp)
        )
    with alerts._db() as db:
        db.execute("UPDATE alerts SET detail='private-edit-canary'")
    for expected in ("83 seconds", "Resolved: Caller waiting"):
        claim = await claim_one()
        attempted = await exchange("attempt", receipt=claim["receipt"])
        assert expected in attempted["text"]
        assert "private" not in str(attempted)
        if expected == "83 seconds":
            assert "ringing" in attempted["text"]
        else:
            assert "83 seconds" not in attempted["text"]
        await exchange("finish", receipt=claim["receipt"], outcome="sent")


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "wait", "reason": "ringing", "seconds": "private-canary"},
        {"kind": "wait", "reason": "private-canary", "seconds": 83},
        {"kind": "wait", "reason": "ringing", "seconds": 83, "name": "private-canary"},
        {"kind": "wait", "reason": "ringing", "seconds": True},
        {"kind": "wait", "reason": "ringing", "seconds": 1234567890},
    ],
)
def test_malformed_or_mismatched_facts_never_render(bad):
    from services.chat_alert_facts import read

    assert read(json.dumps(bad), "caller_waiting", "opened") is None
    assert (
        read(
            json.dumps({"kind": "wait", "reason": "ringing", "seconds": 83}),
            "phone_line_down",
            "opened",
        )
        is None
    )


def test_volume_and_repeat_keep_each_transition_measurement(site):
    from services import chat_alert_conditions as r, chat_alert_facts as facts

    def push(evidence, driver):
        evaluator.apply(
            Batch((Observation(evidence, driver),)), now=evidence.observed_at
        )

    first = r.Activity(
        known=True,
        subject="volume:fixture",
        observed_at=1000.0,
        mode="volume",
        calls=(),
        comparable=True,
        baseline=(1, 2, 3, 4, 5, 6, 7),
        basis="save_receipt",
        saved_count=24,
        period_start=0.0,
    )
    push(first, "history_saved_volume")
    push(
        first.model_copy(update={"observed_at": 1010.0, "saved_count": 2}),
        "history_saved_volume",
    )
    calls = tuple(
        r.Call(
            id=f"fixture:{i}",
            at=700.0,
            stage="saved",
            verified=True,
            outcome="unknown",
            party="party:fixture",
        )
        for i in range(5)
    )
    outside = calls[0].model_copy(update={"id": "fixture:old", "at": 5.0})
    push(
        r.Activity(
            known=True,
            subject="party:fixture",
            observed_at=1000.0,
            mode="repeat",
            calls=(*calls, calls[0], outside),
            period_start=0.0,
        ),
        "history_repeat",
    )
    with alerts._db() as db:
        rows = db.execute(
            "SELECT phase,facts FROM chat_alert_transitions ORDER BY seq"
        ).fetchall()
    assert len(rows) == 3

    def description(row):
        phase, raw = row
        value = facts.read(raw, "unusual_activity", phase)
        return facts.describe(value, "unusual_activity", phase)

    assert "24 calls" in description(rows[0]) and "was 4" in description(rows[0])
    assert "2 calls" in description(rows[1])
    assert "at least 5 distinct saved calls in 600 seconds" in description(rows[2])
    assert all("fixture" not in row["facts"] for row in rows)


@pytest.mark.parametrize("gap", [False, True])
def test_registration_recovery_measures_to_first_good_sample_and_refuses_gap(site, gap):
    from services import chat_alert_conditions as r, chat_alert_facts as facts

    def push(stamp, state):
        line = r.Line(
            known=True,
            subject="line:fixture",
            source="registration",
            state=state,
            observed_at=float(stamp),
        )
        evaluator.apply(
            Batch((Observation(line, "pjsip_registration"),)), now=float(stamp)
        )

    push(0, "good")
    push(60, "bad")
    push(120, "bad")
    if gap:
        evaluator.apply(Batch(()), now=130.0)
    push(180, "good")
    push(240, "good")
    with alerts._db() as db:
        phase, raw = db.execute(
            "SELECT phase,facts FROM chat_alert_transitions ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    assert phase == "resolved"
    value = facts.read(raw, "phone_line_down", phase)
    if gap:
        assert value is None
    else:
        text = facts.describe(value, "phone_line_down", phase)
        assert "120 seconds" in text and "first observed" in text
