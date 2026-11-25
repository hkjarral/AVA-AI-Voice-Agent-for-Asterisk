"""Actual scheduled evaluator/cache/subscription paths; no live calls or probes."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
import sqlite3
import pytest
from services import (
    alerts,
    chat_alert_evaluator as evaluator,
    chat_alert_sources as sources,
)
from services import (
    chat_daily_health as daily,
    chat_alert_settings as settings,
    pbx_commands,
    pbx_registration_monitor as monitor,
)
from services import (
    chat_call_feed,
    chat_subscriptions,
    chat_operator_notices as notices,
)
from services.principal import Principal
from .test_call_feed_settings import site, link
from .test_operator_alert_delivery import exchange, claim_one


@pytest.fixture
def scheduled(site, monkeypatch):
    store, admin, viewer = site
    owner = link(admin, "telegram", "owner")
    link(viewer, "telegram", "reader")
    current = datetime.fromtimestamp(
        chat_call_feed.settings(owner).started_at, timezone.utc
    )
    due = (
        (current + timedelta(days=1))
        .replace(hour=9, minute=0, second=10, microsecond=0)
        .timestamp()
    )
    clock = [due]
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    monkeypatch.setattr(sources, "_bounded_local", AsyncMock(return_value=(set(), ())))
    monkeypatch.setattr(sources._client, "read", AsyncMock(return_value=None))
    # Other daily checks are explicitly unavailable, never a synthetic all-clear.
    monkeypatch.setattr(daily, "collect", AsyncMock(return_value=None))
    monkeypatch.setattr(evaluator, "reconcile_history", lambda: None)
    actor = Principal("user", admin.id, admin.username, admin.capabilities, True)

    def configure(enabled):
        value = settings.read()
        version = value.pop("version")
        value.update(daily_time="09:00", registration_reads=True)
        value["enabled"]["daily_all_is_well"] = enabled
        settings.configure(value, expected=version, actor=actor)

    configure(True)
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_subscriptions SET paused=1 WHERE json_extract(event_spec,'$.kind') IN ('operator_feed','operator_digest')"
        )

    async def tick(status="unregistered", publish=True):
        if publish:
            holder = monitor.claim(clock[0])
            assert holder
            sample = pbx_commands.RegistrationObservation(
                observed_at=clock[0],
                coverage="known",
                registrations=[{"registration_id": "a" * 24, "status": status}],
            )
            assert monitor.publish(holder, sample, clock[0])
        await evaluator.evaluate(now=clock[0])
        clock[
            0
        ] += 1  # Evaluation records its cycle-finish instant after the integer bot clock.

    return clock, due, owner, tick, configure


async def send():
    claim = await claim_one()
    body = await exchange("attempt", receipt=claim["receipt"])
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    return body


@pytest.mark.asyncio
async def test_daily_neutral_once_restart_bad_polls_and_bound_working_hold(
    scheduled, monkeypatch
):
    clock, due, _, tick, _ = scheduled
    clock[0] = due - 600
    await tick()
    assert await exchange("list") == {"items": []}
    clock[0] = due
    await tick()
    body = await send()
    text = body["text"]
    assert body["destination"] == "owner" and "Line not verified" in text
    assert all(
        step in text
        for step in [
            "1.",
            "2.",
            "3.",
            "test call",
            "Home",
            "Phone lines",
            "Connection Check",
        ]
    )
    assert "Daily checks passed" not in text and "started at" not in text
    evaluator.initialize()
    clock[0] = due + 60
    await tick()
    await tick(publish=False)
    assert await exchange("list") == {"items": []}
    clock[0] = due + 86400
    await tick()
    assert "Line not verified" in (await send())["text"]
    clock[0] = due + 86460
    await tick("registered")
    assert await exchange("list") == {
        "items": []
    }, "ordinary recovery hold is preserved"
    clock[0] = due + 86520
    await tick("registered")
    working = (await send())["text"]
    assert "line check is now passing" in working.lower()
    assert "outage" not in working.lower() and "Daily checks passed" not in working
    clock[0] = due + 86580
    await tick("registered")
    assert await exchange("list") == {"items": []}
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM alerts WHERE kind='phone_line_down'"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM chat_alert_transitions WHERE phase='notice'"
            ).fetchone()[0]
            == 3
        )
        # Older daily consumers select opened only: they cannot turn a neutral into an all-clear.
        assert (
            db.execute(
                "SELECT count(*) FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE a.kind='daily_all_is_well' AND t.phase='opened'"
            ).fetchone()[0]
            == 0
        )

    async def positive(*, now, **kwargs):
        return daily.Readings(now, "fixture", tuple(sorted(daily.CHECKS)))

    monkeypatch.setattr(daily, "collect", positive)
    monkeypatch.setattr(daily, "scope_current", lambda _: True)
    clock[0] = due + 2 * 86400
    await tick("registered")
    assert "Daily checks passed" in (await send())["text"]


@pytest.mark.asyncio
async def test_daily_global_and_recipient_optout_and_no_replay_after_verification(
    scheduled,
):
    clock, due, owner, tick, configure = scheduled
    configure(False)
    await tick()
    assert await exchange("list") == {"items": []}
    configure(True)
    await tick(publish=False)
    notices.handle(owner, "/alerts mute daily")
    assert await exchange("list") == {"items": []}
    notices.handle(owner, "/alerts unmute daily")
    old = await claim_one()
    configure(False)
    assert await exchange("attempt", receipt=old["receipt"]) == {"state": "held"}
    clock[0] = due + 60
    await tick("registered")
    clock[0] = due + 120
    await tick("registered")
    configure(True)
    clock[0] += chat_subscriptions.LEASE + 1
    await tick(publish=False)
    assert await exchange("list") == {
        "items": []
    }, "opted-out verification is not replayed as an obsolete neutral"


@pytest.mark.asyncio
async def test_recovery_requires_new_continuous_exact_target_samples(scheduled):
    clock, due, _, tick, _ = scheduled
    await tick()
    await send()
    clock[0] = due + 60
    await tick("registered")
    clock[0] = due + 120
    await tick(publish=False)
    assert await exchange("list") == {
        "items": []
    }, "cached good is not a new recovery observation"
    # A gap invalidates continuity even though the next sample is positive.
    clock[0] = due + 180
    await tick("registered")
    assert await exchange("list") == {"items": []}
    clock[0] = due + 240
    holder = monitor.claim(clock[0])
    assert holder
    other = pbx_commands.RegistrationObservation(
        observed_at=clock[0],
        coverage="known",
        registrations=[{"registration_id": "b" * 24, "status": "registered"}],
    )
    assert monitor.publish(holder, other, clock[0])
    await tick(publish=False)
    assert await exchange("list") == {
        "items": []
    }, "replacement/deleted target does not prove recovery"
    clock[0] = due + 300
    await tick("registered")
    assert await exchange("list") == {"items": []}
    clock[0] = due + 360
    await tick("registered")
    assert "line check is now passing" in (await send())["text"].lower()


def test_neutral_protocol_cannot_be_relabelled_as_daily_healthy():
    import json
    from services import chat_alert_facts as facts

    value = {
        "kind": "line_verification",
        "state": "unverified",
        "main": True,
        "key": "a" * 64,
    }
    raw = json.dumps(value)
    assert facts.read(raw, "daily_all_is_well", "notice") == value
    assert facts.read(raw, "daily_all_is_well", "opened") is None
    assert facts.read(raw, "phone_line_down", "notice") is None
    assert (
        notices.text(
            {"notice": {"alert_kind": "daily_all_is_well", "phase": "notice", "at": 0}}
        )
        is None
    )
