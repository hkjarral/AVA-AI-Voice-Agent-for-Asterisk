from datetime import datetime, timezone

import pytest

from services import chat_call_feed, chat_links, chat_subscriptions
from src.core.call_history import CallHistoryStore, CallRecord

from .installations import source
from .test_call_feed_settings import site, link


@pytest.mark.asyncio
async def test_current_direct_link_gets_each_same_second_call_under_a_separate_lease(site, tmp_path, monkeypatch):
    _, admin, viewer = site
    owner = link(admin, "telegram", "1234")
    link(viewer, "telegram", "5678")
    chat_links.allow_group("telegram", "-9876", owner=admin.id)
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(path))
    end = datetime.fromtimestamp(chat_call_feed.settings(owner).started_at + 1, timezone.utc)
    current = [int(end.timestamp() + 1)]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: current[0])
    prior = datetime.fromtimestamp(end.timestamp() - 3, timezone.utc)
    assert await store.save(CallRecord(id="older", call_id="earlier", start_time=prior, end_time=prior))
    for person in ("First caller", "Second caller"):
        assert await store.save(CallRecord(call_id=person, caller_name=person, start_time=end, end_time=end))

    async def exchange(op, **data):
        return await chat_subscriptions.exchange({"channel": "telegram", **source(), "op": op, **data})

    listing = await exchange("list")
    assert len(listing["items"]) == 1
    handle = listing["items"][0]["handle"]
    for person in ("First caller", "Second caller"):
        claim = await exchange("claim", handle=handle)
        assert "card" not in claim
        attempted = await exchange("attempt", receipt=claim["receipt"])
        assert attempted["destination_kind"] == "direct"
        assert attempted["destination"] == "1234"
        assert person in str(attempted["card"]["fields"])
        assert await exchange("finish", receipt=claim["receipt"], outcome="sent") == {"state": "sent"}
        current[0] += 15
    assert await exchange("list") == {"items": []}


@pytest.mark.asyncio
async def test_filtered_feed_scans_past_100_handled_calls(site, tmp_path, monkeypatch):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    chat_call_feed.handle(owner, "only tell me about missed calls")
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(path))
    end = datetime.fromtimestamp(chat_call_feed.settings(owner).started_at + 1, timezone.utc)
    for number in range(102):
        assert await store.save(CallRecord(call_id=f"call-{number}", start_time=end, end_time=end))
    assert await store.save(CallRecord(call_id="error", start_time=end, end_time=end, outcome="error"))
    payload = {"channel": "telegram", **source(), "op": "list"}
    assert not (await chat_subscriptions.exchange(payload))["items"]
    assert len((await chat_subscriptions.exchange(payload))["items"]) == 1


@pytest.mark.asyncio
async def test_claim_leaks_no_card_and_pausing_to_digest_stops_native_attempt(site, tmp_path, monkeypatch):
    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store = CallHistoryStore(str(path))
    end = datetime.fromtimestamp(chat_call_feed.settings(owner).started_at + 1, timezone.utc)
    assert await store.save(CallRecord(call_id="call", caller_name="Confidential", start_time=end, end_time=end))
    payload = {"channel": "telegram", **source()}
    claim = await chat_subscriptions.exchange({**payload, "op": "claim", "handle": owner.link_id})
    assert "card" not in claim and "Confidential" not in str(claim)
    chat_call_feed.handle(owner, "/feed digest only")
    assert await chat_subscriptions.exchange({**payload, "op": "attempt", "receipt": claim["receipt"]}) == {"state": "held"}


@pytest.mark.asyncio
async def test_only_acknowledged_card_enters_memory_as_a_scoped_reference(site, tmp_path, monkeypatch):
    from services import chat_memory

    _, admin, _ = site
    owner = link(admin, "telegram", "1234")
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    history = CallHistoryStore(str(path))
    end = datetime.fromtimestamp(chat_call_feed.settings(owner).started_at + 1, timezone.utc)
    assert await history.save(CallRecord(id="dispatch-record", call_id="sample", caller_name="Private caller",
                                         start_time=end, end_time=end))
    written = []
    monkeypatch.setattr(chat_memory, "record_feed_in",
                        lambda db, store, actor, room, item, *, grouped: written.append((actor.link_id, room, item, grouped)))
    payload = {"channel": "telegram", **source()}
    claim = await chat_subscriptions.exchange({**payload, "op": "claim", "handle": owner.link_id})
    event = {**payload, "receipt": claim["receipt"]}
    await chat_subscriptions.exchange({**event, "op": "attempt"})
    assert not written
    for _ in range(2):
        assert await chat_subscriptions.exchange({**event, "op": "finish", "outcome": "sent"}) == {"state": "sent"}
    assert written == [(owner.link_id, "1234", "dispatch-record", False)]
