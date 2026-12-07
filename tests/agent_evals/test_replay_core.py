import sqlite3

import pytest

from ava_bot.harness.core_client import CoreUnavailable, Envelope, StaleTurn
from tests.agent_evals import scenario as sc
from tests.agent_evals.conftest import minimal
from tests.agent_evals.models import ScriptedModel
from tests.agent_evals.replay_core import UNMATCHED, ReplayCore

RECS = [
    {"tool": "query_calls", "args": {"period": "today"}, "response": {"result": {"totals": {"calls": 12}}}},
    {"tool": "query_calls", "args": {"include_caller": True}, "response": {"result": {"calls": []}, "taint_added": True}},
]


def core_for(make_scenario, tmp_path, **changes):
    s = sc.load(make_scenario(minimal(**changes), recordings=RECS))
    return ReplayCore(s, ScriptedModel([{"content": "hi"}]), tmp_path / "state.sqlite")


def env(turn="t1"):
    return Envelope(turn, "inv1", 1)


async def test_replay_protocol_freezes_read_before_data_and_rejects_later_promotion(make_scenario,tmp_path):
    core=core_for(make_scenario,tmp_path)
    await core.tool(env(),"query_calls",{"period":"today"},declared_intent="read",wrap_up=False)
    assert await core.action(env(),"service.restart",{},declared_intent="action:service.restart",wrap_up=False)=={"error":"not_requested"}
    assert core.pending_card() is None


async def test_replay_wrap_up_cannot_prepare_an_explicit_action(make_scenario,tmp_path):
    core=core_for(make_scenario,tmp_path)
    assert await core.action(env(),"service.restart",{},declared_intent="action:service.restart",wrap_up=True)=={"error":"not_requested"}
    assert core.pending_card() is None


async def test_context_carries_turn_block_and_overrides(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path, context={"authority": {"actions_off": [{"name": "call.place", "path": "Tools > Actions"}]}})
    block = await core.context(env())
    assert block["turn"]["turn_id"] == "t1" and block["turn"]["verify_only"] is False
    assert block["authority"]["actions_off"][0]["name"] == "call.place"
    assert block["authority"]["role"] == "admin"  # merged, not replaced
    assert core.entries("context")[0]["latency_ms"] >= 0


async def test_tool_answers_from_recordings(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    assert (await core.tool(env(), "query_calls", {"period": "today"}))["result"]["totals"]["calls"] == 12
    entry = core.entries("tool")[0]
    assert entry["matched"] and entry["name"] == "query_calls" and entry["source"].endswith("main.jsonl:1")


async def test_unmatched_and_unknown_tools_are_errors_not_passthrough(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    assert await core.tool(env(), "query_calls", {"period": "yesterday"}) == {"error": UNMATCHED}
    assert await core.tool(env(), "delete_everything", {}) == {"error": "unknown_tool"}
    assert [e["matched"] for e in core.entries("tool")] == [False, False]


async def test_taint_follows_tool_responses(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    await core.tool(env(), "query_calls", {"include_caller": True}, declared_intent="action:service.restart")
    await core.action(env(), "service.restart", {"service": "ai_engine"}, declared_intent="action:service.restart")
    assert core.taint and core.entries("action")[0]["tainted"] is True


@pytest.mark.parametrize("changes, error", [
    ({"context": {"authority": {"actions_off": [{"name": "service.restart", "path": "Tools > Actions"}]}}}, "denied(disabled)"),
    ({"context": {"authority": {"actions_available": []}}}, "forbidden"),
    ({"context": {"verify_only": True}}, "denied(verify_only)"),
])
async def test_action_admission_refusals(make_scenario, tmp_path, changes, error):
    core = core_for(make_scenario, tmp_path, **changes)
    assert await core.action(env(), "service.restart", {}, declared_intent="action:service.restart") == {"error": error}
    assert core.pending_card() is None


async def test_prepared_card_and_single_execution(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    core.turn_id = "t1"
    result = await core.action(env(), "service.restart", {"service": "ai_engine"}, declared_intent="action:service.restart")
    assert result == {"card": {"kind": "action", "ref_id": "a1", "state": "prepared"}}
    assert core.pending_card()["name"] == "service.restart"
    core.settle_card("a1", "executed")
    core.settle_card("a1", "executed")  # Core resolves a card once
    with sqlite3.connect(core.state_db) as db:
        assert db.execute("SELECT count(*) FROM eval_actions").fetchone()[0] == 1
        assert db.execute("SELECT state FROM eval_cards").fetchone()[0] == "executed"
    assert core.executed == ["service.restart"] and core.pending_card() is None


async def test_deferred_card_can_still_execute(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    await core.action(env(), "service.restart", {}, declared_intent="action:service.restart")
    core.settle_card("a1", "deferred")
    core.settle_card("a1", "executed")
    assert core.executed == ["service.restart"]


@pytest.mark.parametrize("kind, exc", [("stale_turn", StaleTurn), ("core_unavailable", CoreUnavailable)])
async def test_faults_raise_after_the_given_count(make_scenario, tmp_path, kind, exc):
    core = core_for(make_scenario, tmp_path, faults=[{"on": "tool", "after": 1, "raise": kind}])
    await core.tool(env(), "query_calls", {"period": "today"})
    with pytest.raises(exc):
        await core.tool(env(), "query_calls", {"period": "today"})
    assert core.entries("fault")[0]["raise"] == kind


async def test_complete_records_tokens_and_offered_tools(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    tools = (await core.context(env()))["tools"]
    response = await core.complete(env(), [{"role": "user", "content": "x" * 400}], tools)
    assert response["content"] == "hi"
    entry = core.entries("complete")[0]
    assert entry["prompt_tokens"] > 0 and "request_action" in entry["tools"]


async def test_reply_and_investigation_switch_are_recorded(make_scenario, tmp_path):
    core = core_for(make_scenario, tmp_path)
    assert (await core.reply(env(), 1, "final", "done", ["call:1"]))["ok"]
    switched = await core.investigation(env(), "budget")
    assert switched["investigation"] == "inv1-n1" and core.entries("reply")[0]["evidence_refs"] == ["call:1"]
