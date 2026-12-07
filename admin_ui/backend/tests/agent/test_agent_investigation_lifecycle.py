"""Investigations end by themselves: idle and near-ceiling closes, carryover and subject_closed."""
import time

from services import agent_routing, agent_store, agent_turns

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture

BUDGET = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800, "idle_close_minutes": 30}


def _finish(turn, text):
    agent_routing.store_reply(turn.turn_id, 1, "final", text, [])
    agent_turns.set_state(turn.turn_id, "finished")


def _age(investigation, seconds):
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_investigations SET last_turn_at=last_turn_at-?, opened_at=opened_at-? WHERE id=?",
                   (seconds, seconds, investigation))


def _row(investigation):
    return agent_store.read("SELECT state,close_reason,taint FROM agent_investigations WHERE id=?", (investigation,))[0]


def test_an_idle_investigation_closes_and_the_next_message_opens_a_new_one(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a", budget=BUDGET).turn
    _finish(first, "Five calls today, two missed.")
    agent_turns.set_investigation(first.investigation, taint=1)
    _age(first.investigation, 29 * 60)
    same = agent_turns.admit_turn(person, room, "b", budget=BUDGET).turn
    assert same.investigation == first.investigation
    agent_turns.set_state(same.turn_id, "finished")
    _age(first.investigation, 31 * 60)
    later = agent_turns.admit_turn(person, room, "c", budget=BUDGET).turn
    assert later.investigation != first.investigation and later.taint is True
    assert tuple(_row(first.investigation)) == ("closed", "idle", 1)
    assert agent_turns.carryover(later) == "Five calls today, two missed."


def test_the_idle_close_follows_the_configured_minutes(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a", budget={**BUDGET, "idle_close_minutes": 5}).turn
    agent_turns.set_state(first.turn_id, "finished")
    _age(first.investigation, 6 * 60)
    assert agent_turns.admit_turn(person, room, "b", budget={**BUDGET, "idle_close_minutes": 5}).turn.investigation \
        != first.investigation


def test_an_investigation_awaiting_a_card_is_not_closed_for_a_short_idle_gap(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a", budget=BUDGET).turn
    agent_turns.set_state(first.turn_id, "finished")
    agent_turns.set_investigation(first.investigation, state="awaiting_approval")
    _age(first.investigation, 40 * 60)
    assert agent_turns.admit_turn(person, room, "b", budget=BUDGET).turn.investigation == first.investigation


def test_an_investigation_near_its_ceiling_is_replaced_instead_of_refusing(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a", budget=BUDGET).turn
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET tool_calls=103 WHERE turn_id=?", (first.turn_id,))
    _finish(first, "The trunk rejected calls with 401 since 09:12.")
    fresh = agent_turns.admit_turn(person, room, "b", budget=BUDGET).turn
    assert fresh.investigation != first.investigation
    assert tuple(_row(first.investigation))[:2] == ("closed", "budget")
    assert agent_turns.carryover(fresh) == "The trunk rejected calls with 401 since 09:12."
    # Not near the ceiling: the same investigation goes on.
    agent_turns.set_state(fresh.turn_id, "finished")
    assert agent_turns.admit_turn(person, room, "c", budget=BUDGET).turn.investigation == fresh.investigation


def test_no_carryover_after_a_user_or_finished_close_and_it_is_bounded(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a", budget=BUDGET).turn
    _finish(first, "x" * 900)
    _age(first.investigation, 31 * 60)
    second = agent_turns.admit_turn(person, room, "b", budget=BUDGET).turn
    assert len(agent_turns.carryover(second)) == 600
    agent_turns.set_state(second.turn_id, "finished")
    agent_turns.set_investigation(second.investigation, state="closed", close_reason="finished", closed_at=time.time())
    third = agent_turns.admit_turn(person, room, "c", budget=BUDGET).turn
    assert third.investigation != second.investigation and agent_turns.carryover(third) is None


def test_context_hands_the_carryover_and_subject_closed_finishes_the_investigation(agent, chat_site):
    post, turn, person, _ = agent
    room = chat_site[3]
    assert "carryover" not in post("context", env(turn)).json()
    reply = post("reply", env(turn, seq=2, reply_seq=1, kind="final", text="Two calls failed on the trunk.",
                               subject_closed=True))
    assert reply.json()["turn_state"] == "finished"
    assert tuple(_row(turn.investigation))[:2] == ("closed", "finished")
    nxt = agent_turns.admit_turn(person, room, "r2", budget=BUDGET).turn
    assert nxt.investigation != turn.investigation and agent_turns.carryover(nxt) is None
    _finish(nxt, "Five calls today.")
    _age(nxt.investigation, 31 * 60)
    last = agent_turns.admit_turn(person, room, "r3", budget=BUDGET).turn
    data = post("context", env(last)).json()
    assert data["carryover"] == "Five calls today."


def test_reply_without_subject_closed_keeps_the_investigation_open(agent):
    post, turn, _, _ = agent
    post("reply", env(turn, reply_seq=1, kind="final", text="ok"))
    assert _row(turn.investigation)["state"] == "active"


def test_context_reports_the_investigation_budget_on_its_own(agent):
    post, turn, _, _ = agent
    data = post("context", env(turn)).json()["turn"]
    assert data["budgets_remaining"]["rounds"] == 6
    assert data["investigation_remaining"] == {"rounds": 40, "tool_calls": 120}
    assert data["investigation_ceilings"] == {"rounds": 40, "tool_calls": 120}
