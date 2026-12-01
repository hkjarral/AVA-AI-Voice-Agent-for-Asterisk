# SPDX-License-Identifier: Elastic-2.0
"""The kernel's part in the chat action flows (AG1-H §H4): decline, undo, deferred across a restart, revoke."""

from ava_bot.harness import loop, render
from ava_bot.harness.agent import Agent
from ava_bot.tests.harness.conftest import answer, tool_call
from ava_bot.tests.harness.test_resume import awaiting, resume, run_resume


async def test_a_declined_card_keeps_the_topic_open(harness):
    await awaiting(harness)
    await run_resume(harness, resume("denied"))
    final = harness.fake.replies()[-1]
    assert final["text"] == loop.OUTCOME["denied"] and "subject_closed" not in final
    assert harness.fake.switches == 0


async def test_an_expired_card_says_so_and_offers_a_new_one(harness):
    await awaiting(harness)
    await run_resume(harness, resume("expired"))
    assert harness.fake.replies()[-1]["text"] == ("The approval card expired, so nothing changed. "
                                                  "Ask again and I'll prepare a new one.")


async def test_undo_from_chat_never_claims_the_change_was_undone(harness):
    harness.fake.action_handler = lambda name, inputs: {"error": "denied(undo_on_card)"}
    harness.fake.completions = [
        answer("", [tool_call("request_action", {"name": "proposal.undo", "inputs": {"id": "a" * 32}})]),
        answer("I've undone the change.")]
    await harness.turn("undo that")
    text = harness.fake.replies()[-1]["text"]
    assert "undone the change" not in text and text.startswith(render.UNVERIFIED)


async def test_a_deferred_turn_survives_an_agent_restart_and_resumes(harness):
    await awaiting(harness)
    await run_resume(harness, resume("deferred"))
    assert harness.fake.replies()[-1]["text"] == loop.OUTCOME["deferred"]
    assert harness.store.turn("t1")["state"] == "awaiting"
    # The container restarts: a new Agent on the same store reconciles with Core, which still awaits.
    restarted = Agent(harness.key, harness.store, harness.core)
    harness.fake.core_states["t1"] = "awaiting"
    await restarted.reconcile()
    assert harness.store.turn("t1")["state"] == "awaiting" and not restarted.tasks
    harness.fake.tool_handler = lambda n, a: {"result": {"components": []},
                                              "postcondition_result": {"ok": True, "observed": "verified"}}
    harness.fake.completions = [answer("", [tool_call("system_health", {}, "v1")]), answer("ok")]
    assert await restarted.accept_resume(resume("executed", resume_id="r2", outcome_seq=2)) == "accepted"
    for task in list(restarted.tasks.values()):
        await task
    assert harness.fake.replies()[-1]["text"].startswith(loop.VERDICT["verified"])


async def test_a_revoked_investigation_is_purged_and_its_turn_stops(harness):
    await awaiting(harness)
    deleted = await harness.agent.revoke(["inv1"], [])
    assert sum(deleted.values()) > 0 and harness.store.turn("t1") is None
    assert await run_resume(harness, resume("executed")) == "unknown_turn"
