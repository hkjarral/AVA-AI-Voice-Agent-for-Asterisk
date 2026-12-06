"""Review findings: investigation escape, verification allowance, real postconditions, resume admission."""
import ast
import json
import time
from pathlib import Path

import pytest

from services import agent_routing, agent_store, agent_turns

from .test_agent_gateway import agent, env  # noqa: F401

BUDGET = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800}


def _investigation(ident):
    return dict(agent_store.read("SELECT * FROM agent_investigations WHERE id=?", (ident,))[0])


# 1. close_and_open cannot escape Core state ---------------------------------------------

@pytest.mark.parametrize("fields", [{"verify_only": 1}, {"state": "awaiting_approval"}, {"state": "awaiting_dispatch"}])
def test_close_and_open_is_refused_while_verifying_or_awaiting(agent, fields):
    post, turn, _, _ = agent
    agent_turns.set_investigation(turn.investigation, **fields)
    response = post("investigation", env(turn, action="close_and_open", reason="new_subject"))
    assert response.status_code == 409 and response.json() == {"error": "investigation_locked"}
    assert _investigation(turn.investigation)["state"] != "closed"


def test_new_investigation_inherits_taint_and_records_the_reason_once_per_turn(agent):
    post, turn, _, _ = agent
    agent_turns.set_investigation(turn.investigation, taint=1)
    opened = post("investigation", env(turn, action="close_and_open", reason="new_subject")).json()
    closed = _investigation(turn.investigation)
    assert (closed["state"], closed["close_reason"], closed["closed_by_turn"]) == ("closed", "new_subject", turn.turn_id)
    assert _investigation(opened["investigation"])["taint"] == 1
    again = post("investigation", env(turn, investigation=opened["investigation"], action="close_and_open",
                                      reason="new_subject"))
    assert again.status_code == 409 and again.json() == {"error": "reason_refused"}


def test_budget_reason_needs_core_accounting_at_eighty_percent(agent, monkeypatch):
    post, turn, _, _ = agent
    monkeypatch.setattr(agent_routing, "agent_config", lambda: {"enabled": True, "budget": {**BUDGET, "rounds": 5}})
    assert post("investigation", env(turn, action="close_and_open", reason="budget")).json() == {"error": "reason_refused"}
    for _ in range(4):
        agent_turns.charge(agent_turns.recheck(turn), rounds=1, budget={**BUDGET, "rounds": 5})
    assert "investigation" in post("investigation", env(turn, action="close_and_open", reason="budget")).json()


def test_user_reason_only_for_the_new_topic_command(agent, chat_site):
    post, turn, person, _ = agent
    assert post("investigation", env(turn, action="close_and_open", reason="user")).json() == {"error": "reason_refused"}
    agent_turns.set_state(turn.turn_id, "finished")
    commanded = agent_turns.admit_turn(person, chat_site[3], "r2", {"text": "New topic"}).turn
    assert agent_store.read("SELECT user_command FROM agent_turns WHERE turn_id=?", (commanded.turn_id,))[0][0] == "new_topic"
    assert "investigation" in post("investigation", env(commanded, action="close_and_open", reason="user")).json()


# 2. verification allowance (contract L1.5) ------------------------------------------------

def _executed(turn, ref="i1", name="service.restart", inputs=None):
    with agent_store.store().transaction() as db:
        db.execute("INSERT OR IGNORE INTO agent_action_refs VALUES(?,?,'action',?,?,0)",
                   (ref, turn.turn_id, name, json.dumps(inputs or {"service": "ai_engine"})))
        db.execute("""INSERT INTO agent_resumes(resume_id,turn_id,kind,ref_id,outcome,outcome_seq)
            VALUES(lower(hex(randomblob(16))),?,'action',?,'executed',1)""", (turn.turn_id, ref))
    agent_turns.set_investigation(turn.investigation, verify_only=1)


def test_a_turn_that_spent_its_executions_still_verifies(chat_site):
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    for _ in range(12):
        agent_turns.charge(turn, tool_calls=1, budget=BUDGET)
    for _ in range(6):
        agent_turns.charge(turn, rounds=1, budget=BUDGET)
    _executed(turn)
    verifying = agent_turns.recheck(turn)
    for _ in range(6):
        agent_turns.charge(verifying, tool_calls=1, budget=BUDGET)
    for _ in range(3):
        agent_turns.charge(verifying, rounds=1, budget=BUDGET)
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(verifying, tool_calls=1, budget=BUDGET)
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(verifying, rounds=1, budget=BUDGET)
    # Verification still counts toward the investigation ceilings.
    with pytest.raises(agent_turns.Exhausted):
        agent_turns.charge(verifying, tool_calls=1, budget={**BUDGET, "tool_calls": 18})
    assert agent_turns.remaining(verifying, BUDGET)["tool_calls"] == 0


# 3. postconditions over the real dispatch record ------------------------------------------

def _intent(store, person, ident, name, payload, state="done", result="Done."):
    with store.transaction() as db:
        db.execute("""INSERT INTO chat_action_intents(id,name,version,digest,account_id,payload,scope,link_id,room,channel,
            generation,binding,title,state,result,created,updated,deadline) VALUES(?,?,1,'d',?,?,'s',?,'desk','telegram',1,'b',
            't',?,?,0,0,0)""", (ident, name, person.on_behalf_of.id, json.dumps(payload), person.link_id, state, result))


@pytest.fixture
def agents_on_disk(chat_site):
    from agents_store import AgentsStore
    with AgentsStore() as store:
        store.create(slug="desk", display_name="Desk", provider="backup", prompt="p")
    return chat_site


def test_engine_switch_verdict_comes_from_the_bound_routes_and_a_fresh_core_read(agents_on_disk):
    from services.agent_postconditions import NOT_VERIFIED, VERIFIED, dispatch_record, evaluate
    from services import chat_actions
    store, _, person, _ = agents_on_disk
    condition = chat_actions.ACTIONS["engine.switch"].postcondition
    _intent(store, person, "e1", "engine.switch", {"agents": ["desk"], "routes": {"desk": "backup"}})
    _intent(store, person, "e2", "engine.switch_back", {"agents": ["desk"], "routes": {"desk": "primary"}, "revision": 4})
    assert evaluate(condition, {}, dispatch_record("e1", "engine.switch"), "get_agent", {"found": True}) == VERIFIED
    back = chat_actions.ACTIONS["engine.switch_back"].postcondition
    assert evaluate(back, {}, dispatch_record("e2", "engine.switch_back"), "list_agents", {"agents": []}) == NOT_VERIFIED


def test_proposal_and_call_verdicts_use_recorded_revision_and_call_id(chat_site, monkeypatch):
    from services.agent_postconditions import NOT_VERIFIED, VERIFIED, dispatch_record, evaluate
    from services import chat_actions
    store, _, person, _ = chat_site
    with store.transaction() as db:
        db.execute("""INSERT INTO chat_approval_results(item,action,version,digest,revision,account,channel,day)
            VALUES('p1','apply',1,'d',7,'a','telegram',0)""")
    apply = chat_actions.ACTIONS["proposal.apply"].postcondition
    record = dispatch_record("p1", "proposal.apply")
    assert record["revision"] == 7
    assert evaluate(apply, {"id": "p1"}, record, "get_change",
                    {"found": True, "revision": {"rev": 7, "state": "committed"}}) == VERIFIED
    assert evaluate(apply, {"id": "p1"}, record, "get_change", {"found": False}) == NOT_VERIFIED
    from src.core import oneshot_jobs
    monkeypatch.setattr(oneshot_jobs, "get", lambda job: {"attempt_id": "c-9", "state": "finished", "outcome": "failed"}
                        if job == "j1" else None)
    _intent(store, person, "k1", "call.place", {"job_id": "j1"})
    call = chat_actions.ACTIONS["call.place"].postcondition
    placed = dispatch_record("k1", "call.place")
    assert placed["call_id"] == "c-9"
    assert evaluate(call, {}, placed, "list_calls", {"calls": [{"call_id": "c-9"}]}) == VERIFIED
    assert evaluate(call, {}, placed, "list_active_calls", {"sessions": []}) == NOT_VERIFIED


def test_tool_response_carries_the_real_verdict(agent, agents_on_disk, monkeypatch):
    post, turn, person, _ = agent
    store = agents_on_disk[0]
    _intent(store, person, "e1", "engine.switch", {"agents": ["desk"], "routes": {"desk": "backup"}})
    _executed(turn, ref="e1", name="engine.switch", inputs={"agents": ["desk"]})
    from assistant import dispatcher
    async def call_tool(actor, name, args, *, turn=None):
        return {"found": True, "agent": {"slug": "desk", "provider": "backup"}}
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    data = post("tool", env(turn, name="get_agent", arguments={"slug": "desk"})).json()
    assert data["postcondition_result"] == {"ok": True, "observed": "verified"}


# 4. resumes are admitted --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resume_for_a_stale_turn_is_not_sent(chat_site, monkeypatch):
    from services import agent_client
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "a").turn
    _executed(turn)
    agent_turns.set_state(turn.turn_id, "finished")
    sent = []
    async def post(path, payload):
        sent.append(payload)
        return 202, {}
    monkeypatch.setattr(agent_client, "post", post)
    await agent_routing._resumes()
    assert sent == []
    assert agent_store.read("SELECT delivered_at FROM agent_resumes")[0][0] == -1


def test_resumes_call_admission_before_sending():
    source = (Path(__file__).resolve().parents[2] / "services/agent_routing.py").read_text()
    resumes = next(n for n in ast.parse(source).body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_resumes")
    calls = [ast.unparse(n) for n in ast.walk(resumes) if isinstance(n, ast.Call)]
    admitted = next(i for i, c in enumerate(calls) if "admit" in c and "resume" in c)
    sent = next(i for i, c in enumerate(calls) if "agent_client.resume" in c)
    assert admitted < sent


# 5. minor ---------------------------------------------------------------------------------

def test_invalid_policy_fails_closed_for_ask_too(chat_site, tmp_path):
    from services import agent_admission
    path = tmp_path / "p.yaml"
    path.write_text("deny: [{pattern: 'x', reason: r, match: ['y']}]")
    agent_admission.POLICY.ensure(path)
    try:
        assert agent_admission.admit(chat_site[2], "tool", "call_stats", {}).reason == "policy_invalid"
    finally:
        agent_admission.POLICY.ensure(Path(__file__).resolve().parents[4] / "config" / "agent-policy.yaml")


@pytest.mark.asyncio
async def test_still_working_is_not_the_setup_test(chat_site, monkeypatch):
    from api import chat_gateway as gateway
    from services import bot_control
    from chat.installations import source

    async def slow(principal, conversation, body):
        return agent_routing.Item("text", agent_routing.STILL_WORKING)
    monkeypatch.setattr(gateway, "_agent_answer", slow)
    dm = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
          "want_receipt": True}
    reply = await gateway.handle_message({**dm, "text": "How many calls today?"})
    assert reply["text"] == agent_routing.STILL_WORKING, reply
    for kind in ("check_delivery", "delivered"):
        event = {**dm, "kind": kind, "receipt": reply["receipt"]}
        event.pop("want_receipt")
        assert (await gateway.handle_message(event))["accepted"], kind
    assert bot_control.public(chat_site[1].id)["my_test_exchange_count"] == 0


def test_eval_capture_is_switched_from_the_activity_settings(chat_site):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import assistant_activity
    from services.principal import Principal, get_principal
    from services import agent_audit
    operator = chat_site[1]
    app = FastAPI()
    app.include_router(assistant_activity.router, prefix="/api/chat")
    admin = Principal("user", operator.id, operator.username, operator.capabilities, True)
    app.dependency_overrides[get_principal] = lambda: admin
    client = TestClient(app)
    assert client.put("/api/chat/activity/eval-capture", json={"enabled": True}).json() == {"enabled": True}
    assert client.get("/api/chat/activity/eval-capture").json() == {"enabled": True}
    agent_audit.record(chat_site[2], "tool", "call_stats", {}, "allow", result={"total": 1})
    assert agent_store.read("SELECT count(*) FROM agent_eval_capture")[0][0] == 1
