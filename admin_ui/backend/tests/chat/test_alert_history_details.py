from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

import pytest

from services import alerts, call_feed_actions, chat_alert_evaluator as evaluator
from services import chat_alert_sources as sources, chat_call_feed, chat_subscriptions
from .test_call_feed_settings import link, site
from .test_operator_alert_delivery import claim_one, exchange


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["callback_requested", "unanswered_transfer"])
@pytest.mark.parametrize("supported", [False, True])
async def test_recipient_details_follow_the_live_history_row_and_grants(
    site, tmp_path, monkeypatch, kind, supported
):
    from src.core.call_history import CallRecord, CallHistoryStore

    store, admin, viewer = site
    actor = link(admin, "telegram", "owner")
    other = link(viewer, "telegram", "reader")
    now = int(chat_call_feed.settings(actor).started_at) + 30
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: now)
    monkeypatch.setattr(call_feed_actions, "now", lambda: now)
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "calls.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    # Do not deliver the unrelated regular feed item during this alert check.
    chat_call_feed.handle(actor, "/feed digest only")
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    snapshot = (
        {
            "stage_events": {
                "v": 1,
                "events": {},
                "transfer": {
                    "observations": [
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "requested",
                        },
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "failed",
                            "outcome": "unanswered",
                            "source": "asterisk",
                        },
                    ]
                },
            }
        }
        if kind == "unanswered_transfer"
        else {}
    )
    record = CallRecord(
        call_id="fixture-leg",
        caller_name="Morgan Rivers",
        caller_number="+12025550199",
        context_name="desk",
        routing_method="ai_agent",
        diagnostics_snapshot=snapshot,
        start_time=datetime.fromtimestamp(now - 20, timezone.utc),
        end_time=datetime.fromtimestamp(now - 10, timezone.utc),
    )
    assert await history.save(record)
    with sqlite3.connect(tmp_path / "calls.db") as db:
        if kind == "callback_requested":
            db.execute(
                """INSERT INTO call_notes(id,record_id,author_id,author_name,text,kind,origin,follow_up,done,created_at,updated_at,version)
                VALUES(?,?,'agent:desk','AVA agent','Callback requested: Change pickup time. password=synthetic-private-value','call_back','agent',1,0,'today','today',1)""",
                (uuid4().hex, record.id),
            )
    batch, _ = sources._history(float(now), [{"slug": "desk"}], evaluator._key())
    evaluator.apply(sources.Batch(batch), now=float(now))
    claim = await claim_one()
    notice = await exchange(
        "attempt",
        receipt=claim["receipt"],
        **({"operator_buttons": ["call_alert_details"]} if supported else {})
    )
    assert "Morgan" not in json.dumps(notice) and "pickup" not in json.dumps(notice)
    if not supported:
        assert "card" not in notice and "text" in notice
        with store.transaction() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM call_feed_references WHERE purpose='alert_history'"
                ).fetchone()[0]
                == 0
            )
        return
    card = notice["card"]
    button = next(b for b in card["buttons"] if b["action"] == "call_alert_details")
    token = button["item_id"]
    await exchange("finish", receipt=claim["receipt"], outcome="sent")
    command = "/call details " + token
    notice = await call_feed_actions.dispatch(actor, command)
    assert notice.protection == "notice" and "Morgan" not in str(notice.body)
    assert "Morgan" not in str((await call_feed_actions.dispatch(other, command)).body)
    with store.transaction() as db:
        call_feed_actions.stage_reply(db, actor, "intro", "notice", now)
        assert call_feed_actions.check_reply(db, actor, "intro", delivered=True)
    reply = await call_feed_actions.dispatch(actor, command)
    encoded = str(reply.body)
    assert "Morgan Rivers" in encoded and "fixture-leg" not in encoded
    assert "synthetic-private-value" not in encoded
    assert ("Change pickup time" in encoded) == (kind == "callback_requested")
    from api import chat_gateway
    from .installations import source

    payload = {
        "channel": "telegram",
        "external_id": "owner",
        "conversation_id": "owner",
        "is_group": False,
        **source(),
    }
    issued = await chat_gateway.handle_message(
        {**payload, "text": command, "want_receipt": True}
    )
    assert issued.get("receipt") and "Morgan Rivers" in str(issued)
    assert (
        await chat_gateway.handle_message(
            {**payload, "kind": "check_delivery", "receipt": issued["receipt"]}
        )
    )["accepted"]
    # A second issued response remains unadmitted while the record changes.
    stale = await chat_gateway.handle_message(
        {**payload, "text": command, "want_receipt": True}
    )
    assert stale.get("receipt")
    with store.transaction() as db:
        call_feed_actions.stage_reply(db, actor, "private", reply.protection, now)
        assert call_feed_actions.check_reply(db, actor, "private", delivered=False)
    with sqlite3.connect(tmp_path / "calls.db") as db:
        if kind == "callback_requested":
            db.execute("UPDATE call_notes SET done=1 WHERE record_id=?", (record.id,))
        else:
            db.execute("DELETE FROM call_records WHERE id=?", (record.id,))
    with store.transaction() as db:
        assert not call_feed_actions.check_reply(db, actor, "private", delivered=False)
    assert "Morgan" not in str((await call_feed_actions.dispatch(actor, command)).body)
    assert not (
        await chat_gateway.handle_message(
            {**payload, "kind": "check_delivery", "receipt": stale["receipt"]}
        )
    )["accepted"]
    assert record.id not in str(evaluator.transitions())
