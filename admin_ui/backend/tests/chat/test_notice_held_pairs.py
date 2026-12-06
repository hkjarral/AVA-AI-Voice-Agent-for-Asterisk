"""Closed held episodes collapse without cursor loss across interleaved subjects."""

from datetime import datetime, timezone
import json
import pytest
from services import (
    alerts,
    chat_alert_evaluator as evaluator,
    chat_call_feed,
    chat_subscriptions,
)
from services import chat_operator_notices as notices
from .test_call_feed_settings import site, link
from .test_operator_alert_delivery import exchange, claim_one


def event(subject, stamp, resolved=False):
    with alerts._db() as db:
        evaluator._tables(db)
        alerts._episode(db, "extension_offline", subject, not resolved, stamp)
        row = db.execute(
            "SELECT id FROM alerts WHERE kind=? AND subject=? ORDER BY rowid DESC LIMIT 1",
            ("extension_offline", subject),
        ).fetchone()
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,?,?)",
            (row[0], "resolved" if resolved else "opened", stamp),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["quiet", "mute"])
async def test_closed_pairs_interleave_restart_uncertain_send_and_later_episode(
    site, monkeypatch, hold
):
    store, admin, _ = site
    owner = link(admin, "telegram", "owner")
    monkeypatch.setenv("TZ", "UTC")
    base = (int(chat_call_feed.settings(owner).started_at) // 3600 + 1) * 3600
    clock = [base + 180]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    chat_call_feed.handle(owner, "/feed digest only")
    if hold == "quiet":
        begin = datetime.fromtimestamp(base, timezone.utc).strftime("%H:%M")
        end = datetime.fromtimestamp(base + 3600, timezone.utc).strftime("%H:%M")
        chat_call_feed.handle(owner, f"/feed quiet hours {begin}-{end}")
    else:
        assert "silenced" in notices.handle(owner, "/alerts mute extension").lower()
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_subscriptions SET paused=1 WHERE json_extract(event_spec,'$.kind')='operator_digest'"
        )
    event("fixture-a", base + 60)
    event("fixture-b", base + 70)
    event("fixture-a", base + 80, True)
    event("fixture-b", base + 90, True)
    assert await exchange("list") == {"items": []}
    clock[0] = base + 3660
    if hold == "mute":
        notices.handle(owner, "/alerts unmute extension")
    event("fixture-c", base + 3630)
    for index in range(2):
        claim = await claim_one()
        payload = await exchange("attempt", receipt=claim["receipt"])
        assert "Earlier:" in payload["text"] and "reachable again" in payload["text"]
        assert payload["text"].count("Recorded at") == 2
        assert "fixture-" not in json.dumps(payload)
        await exchange(
            "finish",
            receipt=claim["receipt"],
            outcome="uncertain" if index == 0 else "sent",
        )
        clock[0] += 11
        notices.stage(clock[0])  # Fresh account/store objects read durable receipts.
    claim = await claim_one()
    current = await exchange("attempt", receipt=claim["receipt"])
    assert current["text"].startswith("Observed:") and "Earlier:" not in current["text"]
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    clock[0] += 11
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_recovery_after_opening_claim_invalidates_old_payload_then_collapses(
    site, monkeypatch
):
    _, admin, _ = site
    owner = link(admin, "telegram", "owner")
    clock = [int(chat_call_feed.settings(owner).started_at) + 10]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    chat_call_feed.handle(owner, "/feed digest only")
    event("fixture", clock[0] - 1)
    old = await claim_one()
    event("fixture", clock[0], True)
    assert await exchange("attempt", receipt=old["receipt"]) == {"state": "held"}
    clock[0] += chat_subscriptions.LEASE + 1
    fresh = await claim_one()
    assert "Earlier:" in (await exchange("attempt", receipt=fresh["receipt"]))["text"]
