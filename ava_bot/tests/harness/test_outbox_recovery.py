# SPDX-License-Identifier: Elastic-2.0
"""Reply outbox retry, restart recovery against Core /health, bootstrap revoke and purge."""

import asyncio

from ava_bot.harness.agent import Agent
from ava_bot.harness.core_client import CoreClient
from ava_bot.harness.store import Store
from ava_bot.tests.harness.conftest import answer, tool_call


async def test_reply_persisted_before_delivery_and_retried(harness):
    harness.fake.reply_failures = 2
    harness.fake.completions = [answer("final words")]
    await harness.turn()
    turn = harness.store.turn("t1")
    assert turn["state"] == "finished"
    assert [p["text"] for p in turn["meta"]["pending"]] == ["final words"]
    assert await harness.agent.outbox.flush() is False
    assert await harness.agent.outbox.flush() is True
    replies = harness.fake.replies()
    assert len(replies) == 1 and replies[0]["reply_seq"] == 1
    attempts = harness.fake.bodies("reply")
    assert len(attempts) == 3 and {a["reply_seq"] for a in attempts} == {1}
    assert harness.store.turn("t1")["meta"]["pending"] == []


async def test_outbox_run_loop_retries_with_backoff(harness):
    harness.fake.reply_failures = 3
    harness.fake.completions = [answer("eventually")]
    await harness.turn()
    stop = asyncio.Event()
    task = asyncio.create_task(harness.agent.outbox.run(stop, base=0.01, ceiling=0.05))
    for _ in range(100):
        if harness.fake.replies():
            break
        await asyncio.sleep(0.02)
    stop.set()
    await task
    assert harness.fake.replies()[-1]["text"] == "eventually"


async def test_restart_resends_same_reply_seq(harness, tmp_path):
    harness.fake.reply_failures = 1
    harness.fake.completions = [answer("survives restart")]
    await harness.turn()
    assert harness.fake.replies() == []
    restarted = Agent(harness.key, Store(harness.state / "agent.db"), harness.core)
    await restarted.bootstrap()
    await restarted.outbox.flush()
    reply = harness.fake.replies()[-1]
    assert reply["reply_seq"] == 1 and reply["text"] == "survives restart"
    restarted.store.sync.close()


async def test_interim_then_final_reply_seqs_increase(harness):
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart"}, "c1")])]
    await harness.turn()
    from ava_bot.harness.server import ResumeBody
    await harness.agent.accept_resume(ResumeBody.model_validate({
        "resume_id": "r1", "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
        "outcome": "denied", "outcome_seq": 1}))
    await harness.settle()
    assert [(r["reply_seq"], r["kind"]) for r in harness.fake.replies()] == [(1, "interim"), (2, "final")]


async def test_stale_reply_drops_pending(harness):
    harness.fake.stale_paths.add("reply")
    harness.fake.completions = [answer("x")]
    await harness.turn()
    assert harness.store.turn("t1")["meta"]["pending"] == []
    assert any(e["kind"] == "error" and e["payload"].get("at") == "reply" for e in harness.events())


async def test_rejected_reply_is_not_retried_forever(harness):
    harness.fake.reply_status = 400
    harness.fake.completions = [answer("x")]
    await harness.turn()
    assert harness.store.turn("t1")["meta"]["pending"] == []
    assert await harness.agent.outbox.flush() is True


async def test_core_unreachable_mid_turn_queues_honest_reply(harness):
    harness.fake.unavailable_paths.add("complete")
    await harness.turn()
    from ava_bot.harness import loop
    assert harness.fake.replies()[-1]["text"] == loop.NO_CORE
    assert any(e["kind"] == "error" and e["payload"]["code"] == "core_unavailable" for e in harness.events())


# -- restart recovery ---------------------------------------------------------------------


async def new_agent(harness):
    agent = Agent(harness.key, Store(harness.state / "agent.db"), harness.core)
    await agent.bootstrap()
    return agent


async def drain(agent):
    for _ in range(50):
        tasks = list(agent.tasks.values())
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_recovery_drops_turns_core_finished(harness):
    harness.store.accept_turn("t1", "inv1", {"conversation_epoch": 1}, {"text": "hi"})
    harness.store.set_state("t1", "running")
    harness.fake.core_states["t1"] = "finished"
    agent = await new_agent(harness)
    await agent.reconcile()
    assert agent.store.sync.turn("t1")["state"] == "finished"
    assert harness.fake.bodies("complete") == []
    assert harness.fake.bodies("health")[-1]["turns"] == [{"turn_id": "t1", "state": "running"}]


async def test_recovery_marks_revoked_and_unknown(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "a"})
    harness.store.accept_turn("t2", "inv2", {}, {"text": "b"})
    harness.fake.core_states.update({"t1": "revoked", "t2": "unknown"})
    agent = await new_agent(harness)
    await agent.reconcile()
    assert agent.store.sync.turn("t1")["state"] == "revoked"
    assert agent.store.sync.turn("t2")["state"] == "failed"


async def test_recovery_resumes_live_running_turn_from_last_event(harness):
    harness.store.accept_turn("t1", "inv1", {"conversation_epoch": 1}, {"text": "Check the engine"})
    harness.store.set_state("t1", "running")
    harness.store.append("inv1", "t1", "assistant", {"content": "", "tool_call_ids": ["c1"]})
    harness.store.append("inv1", "t1", "tool_call", {"id": "c1", "name": "system_health", "arguments": {}, "args_hash": "h"})
    harness.store.append("inv1", "t1", "tool_result", {"tool_call_id": "c1", "name": "system_health", "content": "{}", "result_sha256": "r"})
    harness.fake.completions = [answer("Engine is fine.")]
    agent = await new_agent(harness)
    await agent.reconcile()
    await drain(agent)
    msgs = harness.fake.bodies("complete")[0]["messages"]
    assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "c1"
    assert harness.fake.replies()[-1]["text"] == "Engine is fine."


async def test_recovery_counts_rounds_already_used(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "go"})
    for i in range(6):
        harness.store.append("inv1", "t1", "assistant", {"content": "", "tool_call_ids": []})
    agent = await new_agent(harness)
    await agent.reconcile()
    await drain(agent)
    assert harness.fake.bodies("complete") == []


async def test_recovery_leaves_awaiting_turns_waiting(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "restart"})
    harness.store.set_state("t1", "awaiting")
    agent = await new_agent(harness)
    await agent.reconcile()
    await drain(agent)
    assert agent.store.sync.turn("t1")["state"] == "awaiting" and harness.fake.bodies("context") == []


async def test_recovery_reruns_persisted_resume(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "restart"})
    harness.store.update_meta("t1", state="running", resume={
        "resume_id": "r1", "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
        "outcome": "expired", "outcome_seq": 1, "observe": None, "postcondition": None})
    agent = await new_agent(harness)
    await agent.reconcile()
    await drain(agent)
    assert harness.fake.replies()[-1]["text"].startswith("The approval card expired")
    assert agent.store.sync.turn("t1")["meta"]["resume"] is None


async def test_bootstrap_deletes_revoked_and_purged(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "a"})
    harness.store.accept_turn("t2", "inv2", {}, {"text": "b"})
    harness.store.accept_turn("t3", "inv3", {}, {"text": "c"})
    harness.fake.bootstrap_result = {**harness.fake.bootstrap_result, "revoked": ["inv1"], "purge": ["inv2"]}
    agent = await new_agent(harness)
    assert agent.status == "bootstrapped" and agent.agent_id == "agent-1"
    assert agent.store.sync.events("inv1") == [] and agent.store.sync.events("inv2") == []
    assert len(agent.store.sync.events("inv3")) == 1


async def test_health_loop_marks_degraded_when_core_down(harness):
    agent = Agent(harness.key, harness.store, CoreClient(harness.key, origin="http://127.0.0.1:9"))
    agent.status = "bootstrapped"
    stop = asyncio.Event()

    async def stopper():
        await asyncio.sleep(0.2)
        assert agent.status == "degraded"
        stop.set()
    asyncio.create_task(stopper())
    await agent.run(stop)
    assert agent.status == "stopping"
    assert not agent.ready
    await agent.core.close()


async def test_bootstrap_retries_until_core_answers(harness):
    agent = Agent(harness.key, harness.store, CoreClient(harness.key, origin="http://127.0.0.1:9"))
    stop = asyncio.Event()

    async def stopper():
        await asyncio.sleep(0.3)
        stop.set()
    asyncio.create_task(stopper())
    await agent.run(stop, backoff=(0.05,))
    assert agent.status == "starting"
    await agent.core.close()


async def test_entitlement_refreshed_from_health(harness):
    harness.fake.bootstrap_result["entitlement"] = {"state": "grace", "days_left": 3, "expiring": True}
    await harness.agent.reconcile()
    assert harness.agent.runner.entitlement["state"] == "grace"
