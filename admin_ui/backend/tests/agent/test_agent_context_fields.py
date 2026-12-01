"""Optional /context fields: the current time in the report zone."""
from datetime import datetime, timedelta, timezone

from services import business_profile

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture


def test_context_states_now_in_the_business_zone(agent, monkeypatch):
    post, turn, _, _ = agent
    monkeypatch.setattr(business_profile, "for_assistant",
                        lambda: business_profile.Profile(time_zone="America/New_York"))
    data = post("context", env(turn)).json()
    now = datetime.fromisoformat(data["now"])
    assert data["time_zone"] == "America/New_York" and now.utcoffset() in (timedelta(hours=-5), timedelta(hours=-4))
    assert abs(now - datetime.now(timezone.utc)) < timedelta(seconds=30)


def _exchange(person, epoch, number):
    from services import chat_memory
    assert chat_memory.append(person, "desk", epoch, f"Question {number}?", f"Answer {number}.")


def test_recent_exchanges_come_only_on_the_first_turn_of_an_investigation(agent):
    from services import agent_turns
    post, turn, person, _ = agent
    for number in range(1, 9):
        _exchange(person, turn.conversation, number)
    recent = post("context", env(turn)).json()["recent"]
    assert len(recent) == 12 and recent[0] == {"role": "user", "text": "Question 3?"}
    assert recent[-1] == {"role": "assistant", "text": "Answer 8."}
    post("reply", env(turn, seq=2, reply_seq=1, kind="final", text="Answer 9."))
    later = agent_turns.admit_turn(person, turn.conversation, "r2").turn
    assert later.investigation == turn.investigation and "recent" not in post("context", env(later)).json()


def test_no_recent_block_for_a_new_chat(agent):
    post, turn, _, _ = agent
    assert "recent" not in post("context", env(turn)).json()


def test_context_carries_the_chat_style_apart_from_the_character(agent):
    from assistant.character import CHARACTER, VOICE
    from services.chat_style import STYLE
    post, turn, _, _ = agent
    data = post("context", env(turn)).json()
    assert data["style"] == STYLE and data["character"] == VOICE
    assert STYLE not in VOICE and CHARACTER == VOICE + "\n\n" + STYLE  # Ask AVA keeps one prompt with both.
    assert "numbered list" not in CHARACTER and "four short lines" not in CHARACTER


def test_tool_results_carry_display_fields_for_the_agent(agent, monkeypatch):
    from assistant import dispatcher
    post, turn, _, _ = agent
    raw = {"calls": [{"call_id": "a", "start_time": "2026-11-30T20:32:00+00:00", "duration_seconds": 130,
                      "caller_number": "••••0101"}]}

    async def call_tool(actor, name, args, *, turn=None):
        return raw
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    row = post("tool", env(turn, name="list_calls", arguments={})).json()["result"]["calls"][0]
    assert row["duration_display"] == "2 min 10 s" and row["caller_display"] == "…0101" and row["time_display"]
    assert row["duration_seconds"] == 130  # The raw field stays beside it.
