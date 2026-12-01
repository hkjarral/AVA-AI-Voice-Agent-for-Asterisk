"""A call card's token stands for its call in the chat it was sent to; a bad id is never a permission refusal."""
from datetime import datetime, timezone

import pytest

from assistant import dispatcher
from assistant.dispatcher import ToolError, call_tool
from assistant.tools import calls
from services import call_feed_actions, chat_authority, chat_links, chat_memory
from src.core.call_history import CallHistoryStore, CallRecord

from chat.installations import source

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture

PUBLIC = "1764000041.41:" + "ab" * 16


@pytest.fixture
def card(chat_site, tmp_path, monkeypatch):
    store, _, person, _ = chat_site
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    history = CallHistoryStore(str(path))
    end = datetime(2026, 11, 30, 18, 32, tzinfo=timezone.utc)
    import asyncio
    assert asyncio.run(history.save(CallRecord(id="record-1", call_id=PUBLIC, start_time=end, end_time=end,
                                               outcome="completed", context_name="front-desk")))

    async def opened():
        return history
    monkeypatch.setattr(calls, "get_call_history_store_async", opened)
    links = chat_links._store()
    with links.transaction() as db:
        token = call_feed_actions.bind_reference(db, person, "record-1", call_feed_actions.now())
    other = store.create("second-desk", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram", "desk2", chat_links.issue(other.id, "telegram")["code"], **source())
    stranger = chat_authority.resolve("telegram", "desk2", **source())
    chat_memory.snapshot(stranger, "desk2")
    return person, stranger, token


@pytest.mark.asyncio
async def test_a_card_token_reads_its_call_in_the_chat_it_was_sent_to(card):
    person, _, token = card
    assert call_feed_actions.card_call(person, token) == PUBLIC
    stages = await call_tool(person, "get_call_stages", {"call_id": token})
    assert stages["found"] is True and stages["stages"]
    detail = await call_tool(person, "get_call", {"call_id": token})
    assert detail["found"] is True and detail["call"]["call_id"] == PUBLIC


@pytest.mark.asyncio
async def test_the_same_token_names_nothing_for_another_viewer(card):
    _, stranger, token = card
    assert call_feed_actions.card_call(stranger, token) is None
    with pytest.raises(ToolError, match="not_found"):
        await call_tool(stranger, "get_call_stages", {"call_id": token})


@pytest.mark.asyncio
async def test_a_value_that_is_not_a_call_id_is_not_found_or_bad_args_never_forbidden(card):
    person, _, _ = card
    unknown = "cd" * 16  # The shape of a token, minted for no one.
    for name in ("get_call", "get_call_stages", "get_call_logs", "compare_calls"):
        with pytest.raises(ToolError, match="not_found"):
            await call_tool(person, name, {"call_id": unknown})
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(person, "search_logs", {"call_id": unknown})


def test_catalog_call_resources_take_the_token_too(card, monkeypatch):
    person, _, token = card
    seen = []
    original = dispatcher._card_tokens

    def spy(principal, name, raw):
        swapped = original(principal, name, raw)
        seen.append(swapped)
        return swapped
    monkeypatch.setattr(dispatcher, "_card_tokens", spy)
    import asyncio
    from catalog.adapters import calls as catalog_calls
    store = asyncio.run(calls.get_call_history_store_async())

    async def opened():
        return store
    monkeypatch.setattr(catalog_calls, "_store", opened)
    result = asyncio.run(call_tool(person, "ava_read", {"resource": "calls.stages", "params": {"call_id": token}}))
    assert seen[-1]["params"]["call_id"] == PUBLIC and result["data"]["found"] is True


def test_the_agent_route_reports_not_found_for_a_bad_id(agent, card):
    post, turn, _, _ = agent
    assert post("tool", env(turn, name="get_call_stages", arguments={"call_id": "ef" * 16})).json() == {"error": "not_found"}


def test_a_card_the_feed_sent_is_in_recent_with_its_call(card):
    from services import chat_conversation
    person, _, _ = card
    room = chat_memory.snapshot(person, "desk").epoch
    links = chat_links._store()
    with links.transaction() as db:
        assert chat_memory.record_feed_in(db, links, person, "desk", "record-1")
    assert chat_conversation.recent_exchanges(person, room) == [
        {"role": "assistant", "text": f"Sent a call card (calls: {PUBLIC})"}]
