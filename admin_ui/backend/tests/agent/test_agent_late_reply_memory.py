"""An agent answer delivered by the poll is remembered like a synchronous one, so `recent` has both sides."""
import asyncio

import pytest

from services import agent_client, agent_routing, agent_store, agent_turns, chat_memory

from chat.installations import source

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture
from .test_agent_routing import ready  # noqa: F401

LATE = "Call 1764000041.41 was missed at 15:02."


def _late_turn(person, conversation, monkeypatch):
    async def accepted(path, payload):
        return 202, {"accepted": True}
    monkeypatch.setattr(agent_client, "post", accepted)
    monkeypatch.setattr(agent_routing, "SYNC_WINDOW", 0.05)
    budget = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800, "idle_close_minutes": 30}
    monkeypatch.setattr(agent_routing, "agent_config", lambda: {"enabled": True, "budget": budget})
    item = asyncio.run(agent_routing.route(person, conversation, "m1", "Which call was missed?", None))
    assert item.text == agent_routing.STILL_WORKING
    row = agent_store.read("SELECT turn_id,investigation,conversation_epoch FROM agent_turns WHERE request_id='m1'")[0]
    return {"turn_id": row["turn_id"], "investigation": row["investigation"], "conversation_epoch": row["conversation_epoch"]}


def test_a_late_final_reply_is_in_the_next_investigations_recent(agent, ready, monkeypatch):
    post, first, person, _ = agent
    agent_turns.set_state(first.turn_id, "finished")
    late = _late_turn(person, first.conversation, monkeypatch)
    post("reply", {**late, "seq": 1, "reply_seq": 1, "kind": "progress", "text": "Checking the call records…"})
    post("reply", {**late, "seq": 2, "reply_seq": 2, "kind": "final", "text": LATE, "subject_closed": True})
    nxt = agent_turns.admit_turn(person, first.conversation, "r3").turn
    recent = post("context", env(nxt)).json()["recent"]
    assert recent == [{"role": "user", "text": "Which call was missed?"}, {"role": "assistant", "text": LATE}]


@pytest.mark.asyncio
async def test_the_chat_does_not_record_the_still_working_notice(chat_site, ready, monkeypatch):
    from api import chat_gateway as gateway
    _, _, person, room = chat_site

    async def route(*args, **kwargs):
        return agent_routing.Item("text", agent_routing.STILL_WORKING)
    monkeypatch.setattr(agent_routing, "route", route)
    dm = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
          "text": "Which call was missed?"}
    assert (await gateway.handle_message(dm))["text"] == agent_routing.STILL_WORKING
    assert chat_memory.snapshot(person, "desk").turns == []


def test_the_question_survives_an_admin_restart_and_is_not_kept_after_the_answer(agent, ready, monkeypatch):
    post, first, person, _ = agent
    agent_turns.set_state(first.turn_id, "finished")
    late = _late_turn(person, first.conversation, monkeypatch)
    # The question lives with the turn, not in the process: nothing in memory to lose on a restart.
    assert not hasattr(agent_routing, "_questions")
    assert agent_store.read("SELECT question FROM agent_turns WHERE turn_id=?", (late["turn_id"],))[0][0] == \
        "Which call was missed?"
    post("reply", {**late, "seq": 1, "reply_seq": 1, "kind": "final", "text": LATE})
    assert chat_memory.snapshot(person, "desk").turns[-1]["question"] == "Which call was missed?"
    assert agent_store.read("SELECT question FROM agent_turns WHERE turn_id=?", (late["turn_id"],))[0][0] is None
