from datetime import datetime, timedelta, timezone

import pytest

from services import chat_authority
from src.core.call_history import CallHistoryStore, CallRecord

from .test_call_feed_settings import site, link


@pytest.mark.asyncio
async def test_digest_uses_saved_outcomes_and_local_hour_without_private_text(site, tmp_path, monkeypatch):
    from services import call_notes, chat_call_digest

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(path))
    end = datetime(2026, 11, 22, 18, tzinfo=timezone.utc)
    for ident, hour, outcome, routing in (
        ("handled01", 17, "completed", None),
        ("failed001", 17, "error", None),
        ("missed001", 16, "abandoned", None),
        ("system001", 17, "completed", "system_phone"),
        ("old000001", 10, "completed", None),
    ):
        time = end.replace(hour=hour, minute=2)
        assert await store.save(CallRecord(
            id=ident, call_id=ident, start_time=time, end_time=time,
            outcome=outcome, routing_method=routing, caller_name="Synthetic private caller"
        ))
    for record_id in ("handled01", "missed001"):
        call_notes.add_note(actor.on_behalf_of, record_id, "Synthetic private note", kind="follow_up")
    call_notes.add_note(actor.on_behalf_of, "handled01", "Synthetic private callback",
                        kind="call_back", callback_number="+12025550110", due_at="2026-11-26T10:00:00Z")
    text = chat_call_digest.render(actor, int(end.replace(hour=15).timestamp()), int(end.timestamp()), "America/Los_Angeles")
    assert "3 calls" in text
    assert "1 handled, 1 missed, 1 failed" in text
    assert "09:00" in text
    assert "2 calls have open follow-ups" in text
    assert "2 follow-ups and 1 call-back request" in text
    assert "Synthetic private" not in text
    assert "+12025550110" not in text and "2026-11-26" not in text
    assert chat_authority.current(actor)


@pytest.mark.asyncio
async def test_digest_only_sends_one_scheduled_digest_to_the_current_link(site, tmp_path, monkeypatch):
    from services import chat_call_feed, chat_subscriptions
    from .installations import source

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    chat_call_feed.handle(actor, "/feed digest only")
    chat_call_feed.handle(actor, "/feed digest at 18:30")
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("TZ", "UTC")
    store = CallHistoryStore(str(path))
    start = datetime.fromtimestamp(chat_call_feed.settings(actor).started_at, timezone.utc)
    due = (start + timedelta(days=1)).replace(hour=18, minute=30, second=0, microsecond=0)
    ended = due - timedelta(hours=1)
    assert await store.save(CallRecord(call_id="call", start_time=ended, end_time=ended))
    clock = [int(due.timestamp()) + 1]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])

    async def signed_operation(op, **fields):
        return await chat_subscriptions.exchange({"channel": "telegram", **source(), "op": op, **fields})

    listing = await signed_operation("list")
    item, = listing["items"]
    attempt = await signed_operation("claim", handle=item["handle"])
    assert "text" not in attempt
    receipt = attempt["receipt"]
    reply = await signed_operation("attempt", receipt=receipt)
    assert "1 call. 1 handled" in reply["text"]
    assert reply["destination"] == "1234"
    assert await signed_operation("finish", receipt=receipt, outcome="sent") == {"state": "sent"}
    assert await signed_operation("list") == {"items": []}


@pytest.mark.asyncio
async def test_quiet_hours_keep_overnight_calls_in_digest_without_later_individual_cards(site, tmp_path, monkeypatch):
    from services import chat_call_feed, chat_subscriptions
    from .installations import source

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    chat_call_feed.handle(actor, "/feed quiet hours 22:00-06:00")
    chat_call_feed.handle(actor, "/feed digest at 10:30")
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("TZ", "UTC")
    store = CallHistoryStore(str(path))
    start = datetime.fromtimestamp(chat_call_feed.settings(actor).started_at, timezone.utc)
    day = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    overnight = day + timedelta(hours=2)
    assert await store.save(CallRecord(call_id="overnight", start_time=overnight, end_time=overnight))
    clock = [int((day + timedelta(hours=7)).timestamp())]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])

    async def exchange(op, **fields):
        return await chat_subscriptions.exchange({"channel": "telegram", **source(), "op": op, **fields})

    assert actor.link_id not in {item["handle"] for item in (await exchange("list"))["items"]}
    clock[0] = int((day + timedelta(hours=10, minutes=30)).timestamp())
    item, = (await exchange("list"))["items"]
    assert item["handle"] != actor.link_id
    claim = await exchange("claim", handle=item["handle"])
    result = await exchange("attempt", receipt=claim["receipt"])
    assert "1 call. 1 handled" in result["text"]
