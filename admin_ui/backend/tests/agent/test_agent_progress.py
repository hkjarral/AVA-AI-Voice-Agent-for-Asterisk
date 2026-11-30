"""Typing and progress: the working list, one progress line per turn and the still-working fallback."""
from types import SimpleNamespace

import pytest

from services import agent_client, agent_routing, agent_store, agent_turns, chat_subscriptions

from chat.installations import source

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture
from .test_agent_routing import ready  # noqa: F401


@pytest.fixture
def scope(monkeypatch):
    from services import chat_operator_notices
    monkeypatch.setattr(chat_operator_notices, "stage", lambda now, scope=None: True)
    return {"channel": "telegram", **source()}


def _age(turn, seconds):
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET admitted_at=admitted_at-? WHERE turn_id=?", (seconds, turn.turn_id))


async def _deliver(scope, handle):
    claimed = await chat_subscriptions.exchange({**scope, "op": "claim", "handle": handle})
    attempt = await chat_subscriptions.exchange({**scope, "op": "attempt", "receipt": claimed["receipt"]})
    await chat_subscriptions.exchange({**scope, "op": "finish", "receipt": claimed["receipt"], "outcome": "sent"})
    return attempt


@pytest.mark.asyncio
async def test_the_listing_names_chats_with_an_open_turn(chat_site, scope):
    _, _, person, room = chat_site
    assert "working" not in await chat_subscriptions.exchange({**scope, "op": "list"})
    turn = agent_turns.admit_turn(person, room, "m1").turn
    listed = await chat_subscriptions.exchange({**scope, "op": "list"})
    (entry,) = listed["working"]
    assert entry["channel"] == "telegram" and entry["chat_id"] == "desk" and type(entry["since"]) is int
    agent_turns.set_state(turn.turn_id, "awaiting")
    assert "working" not in await chat_subscriptions.exchange({**scope, "op": "list"})
    agent_turns.set_state(turn.turn_id, "running", from_states=("awaiting",))
    _age(turn, 221)
    assert "working" not in await chat_subscriptions.exchange({**scope, "op": "list"})


@pytest.mark.asyncio
async def test_progress_waits_five_seconds_then_one_message_is_edited_and_replaced(agent, scope):
    post, turn, _, _ = agent
    assert post("reply", env(turn, reply_seq=1, kind="progress", text="Checking the call records…")).json()["ok"]
    assert post("reply", env(turn, seq=2, reply_seq=2, kind="progress", text="Checking the logs…")).json()["ok"]
    rows = agent_store.read("SELECT reply_seq,text FROM agent_replies WHERE turn_id=?", (turn.turn_id,))
    assert [tuple(r) for r in rows] == [(0, "Checking the logs…")], "one progress row per turn, the latest text"
    assert (await chat_subscriptions.exchange({**scope, "op": "list"}))["items"] == []
    _age(turn, 6)
    (item,) = (await chat_subscriptions.exchange({**scope, "op": "list"}))["items"]
    shown = await _deliver(scope, item["handle"])
    assert shown["text"] == "Checking the logs…" and shown["progress"] == "show"
    # A later progress is delivered again, as an edit of the same message.
    post("reply", env(turn, seq=3, reply_seq=3, kind="progress", text="Checking the trunk…"))
    (item,) = (await chat_subscriptions.exchange({**scope, "op": "list"}))["items"]
    assert (await _deliver(scope, item["handle"]))["progress"] == "show"
    post("reply", env(turn, seq=4, reply_seq=1, kind="final", text="The trunk rejects calls with 401."))
    (item,) = (await chat_subscriptions.exchange({**scope, "op": "list"}))["items"]
    final = await _deliver(scope, item["handle"])
    assert final["text"] == "The trunk rejects calls with 401." and final["progress"] == "replace"


@pytest.mark.asyncio
async def test_a_progress_not_yet_shown_is_dropped_by_the_final_reply(agent, scope):
    post, turn, _, _ = agent
    post("reply", env(turn, reply_seq=1, kind="progress", text="Checking the call records…"))
    _age(turn, 6)
    post("reply", env(turn, seq=2, reply_seq=1, kind="final", text="Five calls today."))
    items = (await chat_subscriptions.exchange({**scope, "op": "list"}))["items"]
    assert len(items) == 1
    assert (await _deliver(scope, items[0]["handle"]))["text"] == "Five calls today."
    assert agent_store.read("SELECT delivery FROM agent_replies WHERE turn_id=? AND reply_seq=0",
                            (turn.turn_id,))[0][0] == "withheld"


@pytest.mark.asyncio
async def test_progress_never_reaches_whatsapp(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "m1").turn
    agent_routing.store_progress(turn.turn_id, "Checking the logs…")
    _age(turn, 6)
    binding = source()["installation_binding"]
    with agent_store.store().transaction() as db:
        due = agent_routing.notice_items(db, SimpleNamespace(channel="telegram", installation_binding=binding))
        db.execute("UPDATE chat_memory_rooms SET channel='whatsapp' WHERE epoch=?", (room,))
        none = agent_routing.notice_items(db, SimpleNamespace(channel="whatsapp", installation_binding=binding))
    assert len(due) == 1 and none == []


@pytest.mark.asyncio
async def test_still_working_is_only_the_fallback_when_no_progress_was_shown(chat_site, ready, monkeypatch):
    _, _, person, room = chat_site

    async def accept(path, payload):
        if path == "/turn":
            turn_id = payload["turn_id"]
            agent_routing.store_progress(turn_id, "Checking the call records…")
            with agent_store.store().transaction() as db:
                db.execute("UPDATE agent_replies SET delivery='sent' WHERE turn_id=? AND reply_seq=0", (turn_id,))
        return 202, {"accepted": True}
    monkeypatch.setattr(agent_client, "post", accept)
    monkeypatch.setattr(agent_routing, "SYNC_WINDOW", 0.05)
    assert (await agent_routing.route(person, room, "m1", "hello", None)).kind == "none"
    agent_turns.set_state(agent_store.read("SELECT turn_id FROM agent_turns WHERE request_id='m1'")[0][0], "finished")

    async def plain(path, payload):
        return 202, {"accepted": True}
    monkeypatch.setattr(agent_client, "post", plain)
    assert (await agent_routing.route(person, room, "m2", "hello", None)).text == agent_routing.STILL_WORKING


@pytest.mark.asyncio
async def test_gateway_stays_silent_when_progress_already_shows(chat_site, ready, monkeypatch):
    from api import chat_gateway as gateway

    async def route(*args, **kwargs):
        return agent_routing.Item("none")
    monkeypatch.setattr(agent_routing, "route", route)
    dm = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
          "want_receipt": True}
    assert await gateway.handle_message({**dm, "text": "Why did calls fail?"}) == gateway.SILENT


def test_progress_text_is_bounded(agent):
    post, turn, _, _ = agent
    post("reply", env(turn, reply_seq=1, kind="progress", text="x" * 300))
    assert len(agent_store.read("SELECT text FROM agent_replies WHERE turn_id=?", (turn.turn_id,))[0][0]) == 80
