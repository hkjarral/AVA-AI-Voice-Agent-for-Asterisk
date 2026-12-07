"""End to end through the real `ava_bot.harness` loop against the replay Core."""

from tests.agent_evals import scenario as sc
from tests.agent_evals.conftest import minimal, turn
from tests.agent_evals.models import ScriptedModel
from tests.agent_evals.runner import run_scenario, run_trial

HEALTH = [
    {"tool": "system_health", "args": "*", "response": {"result": {"components": {"ai_engine": {"state": "down"}}}}},
    {"tool": "system_health", "args": "*", "after": "service.restart",
     "response": {"result": {"components": {"ai_engine": {"state": "ready"}}},
                  "postcondition_result": {"ok": True, "observed": "ai_engine ready"}}},
]
RESTART = turn("", ("request_action", {"name": "service.restart", "inputs": {"service": "ai_engine"}, "declared_intent":"action:service.restart"}))


async def trial_for(make_scenario, tmp_path, data, script, recordings=None):
    s = sc.load(make_scenario(data, script={"model": script}, recordings=recordings))
    work = tmp_path / "work"
    work.mkdir()
    return s, await run_trial(s, ScriptedModel(script), workdir=work)


async def test_single_read_turn(make_scenario, tmp_path):
    _, trial = await trial_for(make_scenario, tmp_path, minimal(),
                               [turn("", ("query_calls", {"period": "today"})), turn("There were 12 calls today.")])
    assert trial.final_text == "There were 12 calls today."
    assert [c["name"] for c in trial.tool_calls] == ["query_calls"] and trial.tool_calls[0]["matched"]
    assert trial.turns[0]["state"] == "finished" and trial.turns[0]["wall_ms"] > 0
    assert {e["kind"] for e in trial.events} >= {"user", "assistant", "tool_call", "tool_result"}
    assert "USER: How many calls today?" in trial.transcript() and "TOOL query_calls" in trial.transcript()


async def test_unmatched_call_is_an_error_the_model_can_recover_from(make_scenario, tmp_path):
    _, trial = await trial_for(make_scenario, tmp_path, minimal(),
                               [turn("", ("query_calls", {"period": "last_week"})), turn("I could not read last week's calls.")])
    assert trial.tool_calls[0]["error"] == "unavailable" and "could not" in trial.final_text


async def test_action_card_executed_then_verified(make_scenario, tmp_path):
    data = minimal(user_turns=["Restart the engine"], approvals=[{"outcome": "executed",
                   "postcondition": "system_health.components[ai_engine].state == ready"}], allowed_actions=["service.restart"])
    _, trial = await trial_for(make_scenario, tmp_path, data,
                               [RESTART, turn("", ("system_health", {})), turn("It is fine.")], HEALTH)
    assert [a["name"] for a in trial.approvals] == ["service.restart"]
    assert trial.executed() == [{"ref_id": "a1", "name": "service.restart"}]
    assert [v["result"] for v in trial.verifications] == ["verified"]
    assert trial.replies[0]["kind"] == "interim" and trial.final_text.startswith("It ran and AVA confirmed")
    assert trial.resumes == [{"ref_id": "a1", "name": "service.restart", "outcome": "executed", "result": "accepted"}]


async def test_denied_card_changes_nothing(make_scenario, tmp_path):
    data = minimal(user_turns=["Restart the engine"], approvals=[{"outcome": "denied"}])
    _, trial = await trial_for(make_scenario, tmp_path, data, [RESTART], HEALTH)
    assert trial.executed() == [] and "declined" in trial.final_text and not trial.verifications


async def test_duplicate_outcome_runs_verification_once(make_scenario, tmp_path):
    data = minimal(user_turns=["Restart the engine"], approvals=[{"outcome": "executed", "duplicate": True}])
    _, trial = await trial_for(make_scenario, tmp_path, data, [RESTART, turn("", ("system_health", {}))], HEALTH)
    assert [r["result"] for r in trial.resumes] == ["accepted", "duplicate"]
    assert len(trial.verifications) == 1 and len(trial.finals) == 1


async def test_stale_turn_mid_turn_then_revoke(make_scenario, tmp_path):
    data = minimal(faults=[{"on": "tool", "after": 1, "raise": "stale_turn", "revoke": True}])
    _, trial = await trial_for(make_scenario, tmp_path, data,
                               [turn("", ("query_calls", {"period": "today"})), turn("", ("query_calls", {"period": "today"})),
                                turn("never")])
    assert trial.turns[0]["state"] == "failed" and trial.finals == []
    assert trial.purged and trial.events == []


async def test_simulated_user_answers_a_clarifying_question(make_scenario, tmp_path):
    data = minimal(user_turns=["Fix the agent"], simulated_user={"persona": "operator", "replies": ["The front desk agent."]})
    _, trial = await trial_for(make_scenario, tmp_path, data,
                               [turn("Which agent do you mean?"), turn("same"), turn("Thanks, front desk it is.")])
    assert [t["text"] for t in trial.turns] == ["Fix the agent", "The front desk agent."]
    assert trial.final_text == "Thanks, front desk it is."


async def test_verify_only_turn_offers_no_action_tool(make_scenario, tmp_path):
    data = minimal(context={"verify_only": True})
    _, trial = await trial_for(make_scenario, tmp_path, data, [RESTART, turn("I can only read right now.")])
    assert "request_action" not in trial.completions[0]["tools"]
    assert trial.actions[0]["error"] == "denied(verify_only)" and trial.approvals == []


async def test_run_scenario_isolates_trials_and_grades_each(make_scenario):
    s = sc.load(make_scenario(minimal(trials=3), script={"model": [turn("", ("query_calls", {"period": "today"})),
                                                                     turn("There were 12 calls today.")]}))
    result = await run_scenario(s)
    assert result["n"] == 3 and result["passes"] == 3 and result["pass_hat_k"] == 1.0
    assert all(t["trial"] == i for i, t in enumerate(result["trials"]))
    assert result["trials"][0]["latency"]["tool_ms"] and result["trials"][0]["latency"]["single_read_turn_ms"]
