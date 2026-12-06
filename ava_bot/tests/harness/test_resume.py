# SPDX-License-Identifier: Elastic-2.0
"""Resume after an approval card: outcomes, dedupe, and the read-only verification phase."""

import pytest

from ava_bot.harness import loop
from ava_bot.harness.server import ResumeBody
from ava_bot.tests.harness.conftest import answer, tool_call

ACTION_ROUND = answer("", [tool_call("request_action", {"name": "service.restart", "inputs": {"service": "ai_engine"}}, "c1")])


async def awaiting(harness):
    harness.fake.completions = [ACTION_ROUND]
    await harness.turn("Restart the engine")
    assert harness.store.turn("t1")["state"] == "awaiting"


def resume(outcome="executed", resume_id="r1", outcome_seq=1, **kw):
    body = {"resume_id": resume_id, "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
            "outcome": outcome, "outcome_seq": outcome_seq, "observe": {"exit": 0},
            "postcondition": "system_health.components[ai_engine].state == ready"}
    body.update(kw)
    return ResumeBody.model_validate(body)


async def run_resume(harness, body):
    result = await harness.agent.accept_resume(body)
    await harness.settle()
    return result


async def test_executed_resume_relays_cores_verified_result(harness):
    await awaiting(harness)
    harness.fake.tool_handler = lambda n, a: {"result": {"components": {"ai_engine": {"state": "ready"}}},
                                              "postcondition_result": {"ok": True, "observed": "ai_engine ready"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")]), answer("It definitely worked!")]
    assert await run_resume(harness, resume()) == "accepted"
    reply = harness.fake.replies()[-1]
    assert reply["kind"] == "final" and reply["text"].startswith(loop.VERDICT["verified"])
    assert "ai_engine ready" in reply["text"] and "I checked the system's health." in reply["text"]
    assert "definitely" not in reply["text"]
    verification = [e for e in harness.events() if e["kind"] == "verification"][0]["payload"]
    assert verification["result"] == "verified" and verification["reads"] == ["system_health"]
    assert harness.store.turn("t1")["state"] == "finished"
    # The phase stops as soon as Core returns a post-condition result.
    assert len(harness.fake.bodies("complete")) == 2


async def test_not_verified_is_relayed(harness):
    await awaiting(harness)
    harness.fake.tool_handler = lambda n, a: {"result": {}, "postcondition_result": {"ok": False, "observed": "starting"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    await run_resume(harness, resume())
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["not_verified"])


async def test_core_string_verdict_is_relayed(harness):
    await awaiting(harness)
    harness.fake.tool_handler = lambda n, a: {"result": {}, "postcondition_result": {"ok": "inconclusive", "observed": None}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    await run_resume(harness, resume())
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["inconclusive"])


async def test_model_claim_without_core_result_is_inconclusive(harness):
    await awaiting(harness)
    harness.fake.completions = [answer("Verified: everything is fine, ok true.")]
    await run_resume(harness, resume())
    reply = harness.fake.replies()[-1]["text"]
    assert reply.startswith(loop.VERDICT["inconclusive"]) and "everything is fine" not in reply


async def test_verification_is_at_most_three_read_rounds(harness):
    await awaiting(harness)
    harness.fake.completions = [answer("", [tool_call("system_health", {"n": i}, f"v{i}")]) for i in range(6)]
    await run_resume(harness, resume())
    assert len(harness.fake.bodies("complete")) == 1 + 3
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["inconclusive"])


async def test_verification_offers_reads_only_and_refuses_actions(harness):
    await awaiting(harness)
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart"}, "v1")]), answer("done")]
    await run_resume(harness, resume())
    tools = {t["function"]["name"] for t in harness.fake.bodies("complete")[1]["tools"]}
    assert "request_action" not in tools
    assert len(harness.fake.bodies("action")) == 1
    refused = [e for e in harness.events() if e["kind"] == "tool_result" and e["payload"].get("error") == "verify_only"]
    assert len(refused) == 1


async def test_verification_note_names_postcondition(harness):
    await awaiting(harness)
    harness.fake.completions = [answer("ok")]
    await run_resume(harness, resume())
    system = harness.fake.bodies("complete")[1]["messages"][0]["content"]
    assert "system_health.components[ai_engine].state == ready" in system


@pytest.mark.parametrize("outcome", ["denied", "expired", "failed"])
async def test_other_outcomes_give_fixed_plain_reply(harness, outcome):
    await awaiting(harness)
    await run_resume(harness, resume(outcome))
    reply = harness.fake.replies()[-1]
    assert reply["kind"] == "final" and reply["text"] == loop.OUTCOME[outcome]
    assert len(harness.fake.bodies("complete")) == 1
    assert not [e for e in harness.events() if e["kind"] == "verification"]


async def test_deferred_keeps_waiting_then_executed_verifies(harness):
    await awaiting(harness)
    await run_resume(harness, resume("deferred", resume_id="r1", outcome_seq=1))
    assert harness.fake.replies()[-1]["kind"] == "interim"
    assert harness.store.turn("t1")["state"] == "awaiting"
    harness.fake.tool_handler = lambda n, a: {"result": {}, "postcondition_result": {"ok": True, "observed": "ready"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    assert await run_resume(harness, resume("executed", resume_id="r2", outcome_seq=2)) == "accepted"
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["verified"])


async def test_resume_is_acknowledged(harness):
    await awaiting(harness)
    await run_resume(harness, resume("denied"))
    assert harness.fake.bodies("ack")[-1]["resume_id"] == "r1"


async def test_duplicate_resume_is_ignored(harness):
    await awaiting(harness)
    await run_resume(harness, resume("denied"))
    replies = len(harness.fake.replies())
    assert await run_resume(harness, resume("denied")) == "duplicate"
    assert len(harness.fake.replies()) == replies


async def test_out_of_order_outcome_is_ignored(harness):
    await awaiting(harness)
    await run_resume(harness, resume("deferred", resume_id="r2", outcome_seq=2))
    assert await run_resume(harness, resume("denied", resume_id="r3", outcome_seq=1)) == "duplicate"


async def test_resume_for_unknown_turn(harness):
    assert await harness.agent.accept_resume(resume(turn_id="nope")) == "unknown_turn"


async def test_stale_turn_during_verification_aborts(harness):
    await awaiting(harness)
    harness.fake.stale_paths.add("tool")
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    before = len(harness.fake.replies())
    await run_resume(harness, resume())
    assert len(harness.fake.replies()) == before
    assert harness.store.turn("t1")["state"] == "failed"


async def test_no_unverified_rewrite_needed_after_executed(harness):
    await awaiting(harness)
    harness.fake.tool_handler = lambda n, a: {"result": {}, "postcondition_result": {"ok": True, "observed": "ready"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    await run_resume(harness, resume())
    assert not any(e["kind"] == "error" and e["payload"]["code"] == "unverified_claim" for e in harness.events())


async def test_verification_has_its_own_three_rounds_before_read_only_wrap_up(harness):
    rounds = [answer("", [tool_call("system_health", {"n": i}, f"p{i}")]) for i in range(4)]
    harness.fake.completions = rounds + [ACTION_ROUND]
    await harness.turn("Check, then restart")
    assert len(harness.fake.bodies("complete")) == 5 and harness.store.turn("t1")["state"] == "awaiting"
    harness.fake.completions = [answer("", [tool_call("system_health", {"v": i}, f"v{i}")]) for i in range(5)]
    await run_resume(harness, resume())
    assert len(harness.fake.bodies("complete")) == 5 + 3


async def test_verification_rounds_still_count_toward_investigation_ceiling(harness):
    await awaiting(harness)
    from ava_bot.tests.harness.conftest import context_block
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 1
    harness.fake.context = ctx
    harness.fake.completions = [answer("", [tool_call("system_health", {"v": i}, f"v{i}")]) for i in range(5)]
    await run_resume(harness, resume())
    assert len(harness.fake.bodies("complete")) == 1 + 1
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["inconclusive"])


async def test_verification_after_turn_used_all_twelve_executions(harness):
    harness.fake.completions = [
        answer("", [tool_call("system_health", {"a": i}, f"a{i}") for i in range(8)]),
        answer("", [tool_call("system_health", {"b": i}, f"b{i}") for i in range(3)]
               + [tool_call("request_action", {"name": "service.restart"}, "act")]),
    ]
    await harness.turn("Check everything, then restart")
    # 11 reads plus the action: all 12 turn executions are used before the card.
    assert len(harness.fake.bodies("tool")) == 11 and len(harness.fake.bodies("action")) == 1
    assert harness.store.turn("t1")["state"] == "awaiting"
    harness.fake.tool_handler = lambda n, a: {"result": {}, "postcondition_result": {"ok": True, "observed": "ready"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")])]
    await run_resume(harness, resume())
    assert len(harness.fake.bodies("tool")) == 12
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["verified"])


async def test_verification_tool_allowance_is_six(harness):
    await awaiting(harness)
    harness.fake.completions = [answer("", [tool_call("system_health", {"v": i}, f"v{i}") for i in range(8)]), answer("ok")]
    await run_resume(harness, resume())
    assert len(harness.fake.bodies("tool")) == 6
    cut = [e for e in harness.events() if e["kind"] == "tool_result" and e["payload"].get("error") == "tool_budget"]
    assert len(cut) == 2


async def test_a_verdict_word_from_core_is_not_repeated_as_an_observation(harness):
    from ava_bot.tests.harness.conftest import answer, tool_call
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart",
                                                                        "inputs": {"service": "ai_engine"}})])]
    await harness.turn("Restart the AI engine")
    harness.fake.context = {**harness.fake.context, "turn": {**harness.fake.context["turn"], "verify_only": True}}
    harness.fake.tool_handler = lambda name, args: {"result": {"components": []}, "sensitive": False,
                                                    "postcondition_result": {"ok": True, "observed": "verified"}}
    harness.fake.completions = [answer("", [tool_call("system_health")]), answer("ok")]
    from ava_bot.harness.server import ResumeBody
    await harness.agent.accept_resume(ResumeBody(resume_id="r1", turn_id="t1", investigation="inv1", kind="action",
                                                 ref_id="a1", outcome="executed", outcome_seq=1))
    await harness.settle()
    assert harness.fake.replies()[-1]["text"] == "It ran and AVA confirmed the result. I checked the system's health."
