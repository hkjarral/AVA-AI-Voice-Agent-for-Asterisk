"""Core-owned turns, investigations, revocation, resumes and audit (AG1 §2, §7)."""
import sqlite3

import pytest

from services import agent_audit, agent_revocation, agent_store, agent_turns, chat_authority, chat_memory
from services.accounts import _SCHEMA_VERSION


def test_schema_v46_creates_every_contract_table(chat_site):
    store = chat_site[0]
    with store.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == _SCHEMA_VERSION == 48
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"agent_investigations", "agent_turns", "agent_resumes", "agent_install", "agent_audit",
            "agent_eval_capture"} <= names


def test_turn_admission_binds_sender_epoch_and_authority(chat_site):
    _, _, person, room = chat_site
    admitted = agent_turns.admit_turn(person, room, "req-1")
    turn = admitted.turn
    assert turn.conversation == room and turn.state == "admitted" and turn.sender_link_id == person.link_id
    fresh, actor = agent_turns.resolve(turn.turn_id, turn.investigation, turn.conversation_epoch)
    assert actor == person and fresh.turn_id == turn.turn_id
    for args in ((turn.turn_id, "other", turn.conversation_epoch), (turn.turn_id, turn.investigation, turn.conversation_epoch + 1),
                 ("guess", turn.investigation, turn.conversation_epoch), (turn.turn_id, turn.investigation, "1")):
        with pytest.raises(agent_turns.Stale):
            agent_turns.resolve(*args)
    # One idempotent request id per gateway message.
    with pytest.raises(sqlite3.IntegrityError):
        agent_turns.set_state(turn.turn_id, "finished")
        agent_turns.admit_turn(person, room, "req-1")


def test_one_live_turn_per_conversation_and_queue_cap(chat_site):
    _, _, person, room = chat_site
    first = agent_turns.admit_turn(person, room, "a")
    assert isinstance(first, agent_turns.Admitted)
    assert [type(agent_turns.admit_turn(person, room, f"q{i}", {"text": str(i)})).__name__ for i in range(4)] == \
        ["Queued", "Queued", "Queued", "Full"]
    assert agent_turns.next_queued(room)[0] is None
    agent_turns.set_state(first.turn.turn_id, "finished")
    assert agent_turns.next_queued(room)[0] == {"text": "0"}
    second = agent_turns.admit_turn(person, room, "b")
    assert second.turn.investigation == first.turn.investigation, "an investigation persists across ordinary turns"


def test_access_change_revokes_investigation_and_makes_the_turn_stale(chat_site):
    store, operator, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    with store.transaction() as db:
        db.execute("UPDATE accounts SET role='viewer' WHERE id=?", (operator.id,))
    with pytest.raises(agent_turns.Stale):
        agent_turns.resolve(turn.turn_id, turn.investigation, turn.conversation_epoch)
    rows = agent_store.read("SELECT state,conversation_epoch FROM agent_investigations WHERE id=?", (turn.investigation,))
    assert (rows[0]["state"], rows[0]["conversation_epoch"]) == ("revoked", turn.conversation_epoch + 1)
    assert agent_store.read("SELECT state FROM agent_turns WHERE turn_id=?", (turn.turn_id,))[0][0] == "revoked"
    assert agent_revocation.pending() == [turn.investigation]
    assert agent_revocation.bootstrap_lists()[0] == [turn.investigation]
    agent_revocation.mark_sent([turn.investigation])
    assert agent_revocation.pending() == []


def test_unlink_and_forget_also_revoke(chat_site):
    store, operator, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    with store.transaction() as db:
        db.execute("DELETE FROM chat_links WHERE id=?", (person.link_id,))
    assert agent_revocation.pending() == [turn.investigation]


def test_two_senders_in_one_room_are_bound_to_their_own_authority(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET capabilities_hash=? WHERE turn_id=?", ("0" * 64, turn.turn_id))
    with pytest.raises(agent_turns.Stale):
        agent_turns.recheck(turn)


def test_turn_and_investigation_budgets(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    budget = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800}
    for _ in range(6):
        agent_turns.charge(turn, rounds=1, budget=budget)
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(turn, rounds=1, budget=budget)
    for _ in range(12):
        agent_turns.charge(turn, tool_calls=1, budget=budget)
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(turn, tool_calls=1, budget=budget)
    assert agent_turns.remaining(turn, budget)["rounds"] == 0
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(turn, tool_calls=1, budget={**budget, "tool_calls": 5})


def test_audit_is_append_only_with_one_retention_path(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    agent_audit.record(person, "tool", "call_stats", {"period": "today"}, "allow", turn=turn, result={"total": 3})
    with agent_store.store().transaction() as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE agent_audit SET decision='deny'")
    with agent_store.store().transaction() as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM agent_audit")
    assert agent_audit.rows(turn.turn_id)[0]["result_bytes"] == len(b'{"total":3}')
    assert agent_audit.retain() == []
    assert agent_audit.retain(now=agent_audit._now() + 400 * 86400) != []
    assert agent_audit.rows(turn.turn_id) == []


def test_eval_capture_only_when_an_administrator_enables_it(chat_site):
    _, operator, person, room = chat_site
    from services.principal import Principal
    turn = agent_turns.admit_turn(person, room, "a").turn
    agent_audit.record(person, "tool", "call_stats", {}, "allow", turn=turn, result={"total": 1})
    assert agent_store.read("SELECT count(*) FROM agent_eval_capture")[0][0] == 0
    with pytest.raises(PermissionError):
        agent_audit.set_eval_capture(person, True)
    admin = Principal("user", operator.id, operator.username, operator.capabilities, True)
    agent_audit.set_eval_capture(admin, True)
    agent_audit.record(person, "tool", "call_stats", {}, "allow", turn=turn, result={"total": 2})
    rows = agent_store.read("SELECT expires_at - at FROM agent_eval_capture")
    assert len(rows) == 1 and rows[0][0] == agent_audit.CAPTURE_SECONDS
    agent_audit.set_eval_capture(admin, False)
    assert agent_store.read("SELECT count(*) FROM agent_eval_capture")[0][0] == 0


def test_action_outcomes_become_monotonic_resumes(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    with agent_store.store().transaction() as db:
        db.execute("""INSERT INTO chat_action_intents(id,name,version,digest,account_id,payload,scope,link_id,room,channel,
            generation,binding,title,state,created,updated,deadline) VALUES('i1','service.restart',1,'d',?,'{}','s',?,
            'desk','telegram',1,'b','Restart','draft',0,0,0)""", (person.on_behalf_of.id, person.link_id))
        db.execute("INSERT INTO agent_action_refs VALUES('i1',?,'action','service.restart','{}',0)", (turn.turn_id,))
        for state in ("reserved", "deferred", "dispatching", "done", "done"):
            db.execute("UPDATE chat_action_intents SET state=? WHERE id='i1'", (state,))
    rows = agent_store.read("SELECT outcome,outcome_seq FROM agent_resumes ORDER BY outcome_seq")
    assert [tuple(r) for r in rows] == [("deferred", 1), ("executed", 2)]
