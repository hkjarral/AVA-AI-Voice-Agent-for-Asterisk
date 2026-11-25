import pytest

from services import (
    alerts,
    chat_alert_evaluator,
    chat_call_feed,
    chat_subscriptions,
    chat_links,
)
from .test_call_feed_settings import link, site
from .test_operator_alert_delivery import claim_one, exchange


@pytest.mark.asyncio
@pytest.mark.parametrize("supported", [False, True])
async def test_failure_buttons_open_scoped_review_only_for_current_recipient(
    site, monkeypatch, supported
):
    from services import chat_actions, chat_notice_actions

    store, admin, _ = site
    person = link(admin, "telegram", "owner")
    now = int(chat_call_feed.settings(person).started_at) + 5
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    monkeypatch.setattr(chat_notice_actions, "_clock", lambda: now)
    with store.transaction() as db:
        for name in ("service.restart", "engine.switch"):
            db.execute(
                "INSERT OR REPLACE INTO chat_action_switches VALUES(?,1,1)", (name,)
            )
    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
        alerts._episode(db, "agent_failing", "desk", True, now - 1)
        incident = db.execute(
            "SELECT id FROM alerts WHERE kind='agent_failing'"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,?,?)",
            (incident, "opened", now - 1),
        )
    claim = await claim_one()
    attempted = await exchange(
        "attempt",
        receipt=claim["receipt"],
        **(
            {"operator_buttons": ["alert_switch", "alert_restart"]} if supported else {}
        ),
    )
    if not supported:
        assert "card" not in attempted and "Agent calls failing" in attempted["text"]
        return
    card = attempted["card"]
    assert card["kind"] == "operator_alert" and "text" not in attempted
    assert {b["action"] for b in card["buttons"]} == {"alert_restart", "alert_switch"}
    tokens = {b["action"]: b["item_id"] for b in card["buttons"]}
    assert len(set(tokens.values())) == 2
    # The normal inbound route issues only a Stage 4 draft. The host probes are
    # synthetic and execution would fail this test.
    from api import chat_gateway
    from services import chat_service_restart
    from .installations import source

    monkeypatch.setattr(
        chat_service_restart,
        "_container",
        lambda _: {"id": "a" * 64, "running": True, "started": "2026-01-01T00:00:00Z"},
    )
    monkeypatch.setattr(chat_service_restart, "_calls", lambda: {"active_calls": 0})
    inbound = {
        "channel": "telegram",
        **source(),
        "external_id": "owner",
        "conversation_id": "owner",
        "is_group": False,
        "text": "/alertreview restart " + tokens["alert_restart"],
        "want_receipt": True,
    }
    response = await chat_gateway.handle_message(inbound)
    assert response.get("receipt") and response.get("card")
    with store.transaction() as db:
        assert [
            tuple(r) for r in db.execute("SELECT name,state FROM chat_action_intents")
        ] == [("service.restart", "draft")]
    calls = []
    monkeypatch.setattr(
        chat_actions,
        "request",
        lambda *args: calls.append(args)
        or ({"kind": "text", "text": "Review prepared"}, None),
    )

    def review(actor, action):
        return chat_notice_actions.review(
            actor,
            actor.external_id,
            f"/alertreview {action} {tokens['alert_' + action]}",
            now=now,
        )

    other = link(
        store.create("second-admin", "synthetic-password", "admin", ()),
        "telegram",
        "other",
    )
    assert review(other, "switch")[0]["text"] != "Review prepared"
    assert not calls
    assert review(person, "switch")[0]["text"] == "Review prepared"
    assert calls[-1][2:] == ("engine.switch", {"agents": ["desk"]})
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_action_switches SET enabled=0 WHERE name='service.restart'"
        )
    assert review(person, "restart")[0]["text"] != "Review prepared"
    assert len(calls) == 1
    with alerts._db() as db:
        alerts._episode(db, "agent_failing", "desk", False, now)
    assert review(person, "switch")[0]["text"] != "Review prepared"
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "peer"),
    [
        ("telegram", "12345"),
        ("slack", "UOWNER"),
        ("whatsapp", "1" * 11 + "@s.whatsapp.net"),
    ],
)
async def test_native_scheduler_delivers_review_card_once(
    site, monkeypatch, channel, peer
):
    from ava_bot.channels.base import SentRef
    from ava_bot.channels.feed import command_for
    from ava_bot.scheduler import DeliveryScheduler
    from ava_bot.tests.test_scheduler import Channel
    from .installations import source

    store, admin, _ = site
    person = link(admin, channel, peer)
    now = int(chat_call_feed.settings(person).started_at) + 3
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    native = Channel(channel)
    with store.transaction() as db:
        db.execute(
            "INSERT OR REPLACE INTO chat_action_switches VALUES('service.restart',1,1)"
        )
        if channel == "whatsapp":
            native.mode = "WHATSAPP-BAILEYS"
            db.execute(
                "UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'",
                ('{"mode":"WHATSAPP-BAILEYS"}',),
            )
    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
        alerts._episode(db, "agent_failing", "desk", True, now - 1)
        incident = db.execute(
            "SELECT id FROM alerts WHERE kind='agent_failing'"
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,?,?)",
            (incident, "opened", now - 1),
        )

    class Core:
        async def post(self, path, body):
            assert path == "/internal/chat/deliveries"
            return await chat_subscriptions.exchange(body)

    delivered = []

    async def send_card(room, card):
        delivered.append((room, card))
        return SentRef(room, "42")

    native.send_card = send_card
    scheduler = DeliveryScheduler(Core())
    for _ in range(2):
        await scheduler.poll(
            native,
            {"channel": channel, **source(channel)},
            current=lambda: True,
            licensed=lambda: True,
            operator_buttons=["alert_switch", "alert_restart"],
        )
    assert len(delivered) == 1
    room, card = delivered[0]
    assert room == ("D1234" if channel == "slack" else peer)
    assert card.kind == "operator_alert" and len(card.buttons) == 1
    assert command_for(card.buttons[0]).startswith("/alertreview restart ")
    with store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM chat_action_intents").fetchone()[0] == 0
