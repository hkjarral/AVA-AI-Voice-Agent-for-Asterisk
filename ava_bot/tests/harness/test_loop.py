# SPDX-License-Identifier: Elastic-2.0
"""The per-turn loop against the fake Core: rounds, cuts, budgets, privacy, stale turns."""

import json
import sqlite3

import pytest

from ava_bot.harness import budget, loop, render
from ava_bot.tests.harness.conftest import answer, context_block, tool_call


def final(harness):
    replies = harness.fake.replies()
    assert replies and replies[-1]["kind"] == "final", replies
    return replies[-1]


async def test_plain_answer_is_final_reply(harness):
    harness.fake.completions = [answer("**Twelve** calls today.")]
    await harness.turn()
    reply = final(harness)
    assert reply["text"] == "*Twelve* calls today." and reply["reply_seq"] == 1  # Bold is the one allowed mark.
    assert harness.store.turn("t1")["state"] == "finished"
    assert [e["kind"] for e in harness.events()] == ["user", "assistant"]


async def test_context_fetched_once_and_messages_include_it(harness):
    harness.fake.completions = [answer(calls=[tool_call("system_health", call_id="c1")]), answer("ok")]
    await harness.turn()
    assert len(harness.fake.bodies("context")) == 1
    first = harness.fake.bodies("complete")[0]
    assert first["messages"][0]["role"] == "system" and "You are AVA." in first["messages"][0]["content"]
    assert first["messages"][-1] == {"role": "user", "content": "How are calls today?"}
    names = {t["function"]["name"] for t in first["tools"]}
    assert {"discover", "ava_read", "query_calls", "search_logs", "query_metrics", "request_action"} <= names


async def test_tool_round_then_answer_with_evidence_refs(harness):
    harness.fake.tool_handler = lambda n, a: {"result": {"calls": [{"call_id": "abc123"}], "revision": 4}, "sensitive": False}
    harness.fake.completions = [answer("", [tool_call("list_calls", {"period": "today"}, "c1")]), answer("One slow call.")]
    await harness.turn()
    assert harness.fake.bodies("tool")[0]["name"] == "list_calls"
    second = harness.fake.bodies("complete")[1]["messages"]
    assert second[-2]["tool_calls"][0]["id"] == "c1" and second[-1]["role"] == "tool"
    assert final(harness)["evidence_refs"] == ["call:abc123", "revision:4"]


async def test_more_than_eight_calls_cut_with_error_results(harness):
    calls = [tool_call("system_health", {"n": i}, f"c{i}") for i in range(10)]
    harness.fake.completions = [answer("", calls), answer("done")]
    await harness.turn()
    assert len(harness.fake.bodies("tool")) == 8
    results = [e for e in harness.events() if e["kind"] == "tool_result"]
    assert len(results) == 10
    cut = [r for r in results if r["payload"].get("error") == "too_many_calls"]
    assert [r["payload"]["tool_call_id"] for r in cut] == ["c8", "c9"]
    # The model is told, in the next round, that those calls did not run.
    tool_msgs = [m for m in harness.fake.bodies("complete")[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 10 and "too_many_calls" in tool_msgs[-1]["content"]


async def test_twelve_tool_executions_per_turn(harness):
    harness.fake.completions = [answer("", [tool_call("system_health", {"r": r, "n": i}, f"c{r}{i}") for i in range(8)]) for r in range(2)]
    harness.fake.completions.append(answer("done"))
    await harness.turn()
    assert len(harness.fake.bodies("tool")) == 12
    budget_cut = [e for e in harness.events() if e["kind"] == "tool_result" and e["payload"].get("error") == "tool_budget"]
    assert len(budget_cut) == 4


async def test_investigation_tool_budget_pre_check(harness):
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["tool_calls"] = 2
    harness.fake.context = ctx
    harness.fake.completions = [answer("", [tool_call("system_health", {"n": i}, f"c{i}") for i in range(4)]), answer("done")]
    await harness.turn()
    assert len(harness.fake.bodies("tool")) == 2


async def test_six_rounds_then_honest_stop(harness):
    harness.fake.completions = [answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(10)]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6
    assert final(harness)["text"].endswith(loop.CONTINUE)
    assert any(e["kind"] == "budget" and e["payload"]["limit"] == "turn_rounds" for e in harness.events())


async def test_investigation_budget_exhausted_before_any_completion(harness):
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 0
    harness.fake.context = ctx
    await harness.turn()
    assert harness.fake.bodies("complete") == []
    assert final(harness)["text"] == budget.EXHAUSTED


async def test_prompt_token_budget_pre_check(harness):
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["prompt_tokens"] = 10
    harness.fake.context = ctx
    await harness.turn()
    assert harness.fake.bodies("complete") == []
    assert final(harness)["text"] == budget.EXHAUSTED


async def test_no_budget_line_on_an_ordinary_answer(harness):
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 6
    ctx["turn"]["investigation_remaining"] = {"rounds": 30, "tool_calls": 100}
    ctx["turn"]["investigation_ceilings"] = {"rounds": 40, "tool_calls": 120}
    harness.fake.context = ctx
    harness.fake.completions = [answer("", [tool_call("system_health", call_id="c1")]), answer("Here you go.")]
    await harness.turn()
    assert final(harness)["text"] == "Here you go."
    assert not any(e["kind"] == "budget" for e in harness.events())


async def test_budget_line_when_the_topic_is_nearly_spent(harness):
    ctx = context_block()
    ctx["turn"]["investigation_remaining"] = {"rounds": 7, "tool_calls": 100}
    ctx["turn"]["investigation_ceilings"] = {"rounds": 40, "tool_calls": 120}
    harness.fake.context = ctx
    harness.fake.completions = [answer("", [tool_call("system_health", call_id="c1")]), answer("Here you go.")]
    await harness.turn()
    assert final(harness)["text"] == "Here you go.\n\n" + budget.TOPIC_WARNING
    assert not any(e["kind"] == "budget" and e["payload"]["limit"] == "warning" for e in harness.events())


async def test_a_stop_on_the_step_limit_names_it(harness):
    harness.fake.completions = [answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(5)] + [
        answer("The engine is degraded. Next I would read its logs.")]
    await harness.turn()
    assert final(harness)["text"] == ("The engine is degraded. Next I would read its logs.\n\n"
                                      + budget.STOP_LINES["turn_rounds"] + "\n" + loop.CONTINUE)


async def test_sensitive_result_used_in_turn_but_never_persisted(harness, tmp_path):
    secret = "caller said the gate code is 4471"
    harness.fake.tool_handler = lambda n, a: {"result": {"transcript": secret, "call_id": "k1"}, "sensitive": True}
    harness.fake.completions = [answer("", [tool_call("ava_read", {"resource": "call"}, "c1")]), answer("Summarised.")]
    await harness.turn()
    second = harness.fake.bodies("complete")[1]["messages"]
    assert secret in second[-1]["content"]
    db = sqlite3.connect(harness.state / "agent.db")
    dump = "\n".join(db.iterdump())
    assert secret not in dump and "4471" not in dump
    receipt = [e for e in harness.events() if e["kind"] == "tool_result"][0]
    assert receipt["sensitive"] and receipt["payload"]["receipt"] == loop.SENSITIVE_RECEIPT


async def test_sensitive_result_shown_as_receipt_in_later_turns(harness):
    harness.fake.tool_handler = lambda n, a: {"result": {"transcript": "private words"}, "sensitive": True}
    harness.fake.completions = [answer("", [tool_call("ava_read", {}, "c1")]), answer("ok"), answer("second")]
    await harness.turn()
    await harness.turn("And now?", turn_id="t2")
    later = harness.fake.bodies("complete")[-1]["messages"]
    assert not any("private words" in (m.get("content") or "") for m in later)
    # The new request's declaration sees conversation only, never prior tool data.
    assert not any(m.get("content") == loop.SENSITIVE_RECEIPT for m in later)
    assert any(e["payload"].get("receipt")==loop.SENSITIVE_RECEIPT for e in harness.events())


async def test_large_result_evicted_to_blob(harness):
    big = {"rows": ["x" * 100] * 120}
    harness.fake.tool_handler = lambda n, a: {"result": big}
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")]), answer("ok")]
    await harness.turn()
    ref = [e for e in harness.events() if e["kind"] == "tool_result_ref"][0]
    stored = harness.store.blob(ref["payload"]["blob_id"])
    assert json.loads(stored) == big and ref["payload"]["bytes"] > 8192
    tool_msg = harness.fake.bodies("complete")[1]["messages"][-1]
    assert tool_msg["content"].startswith("[stored result ")


async def test_small_result_kept_inline(harness):
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")]), answer("ok")]
    await harness.turn()
    assert not [e for e in harness.events() if e["kind"] == "tool_result_ref"]


@pytest.mark.parametrize("path", ["context", "complete", "tool"])
async def test_stale_turn_aborts_locally_without_reply(harness, path):
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")]), answer("ok")]
    harness.fake.stale_paths.add(path)
    await harness.turn()
    assert harness.fake.replies() == []
    assert harness.store.turn("t1")["state"] == "failed"
    assert any(e["kind"] == "error" and e["payload"]["code"] == "stale_turn" for e in harness.events())


async def test_stale_on_tool_error_body_aborts(harness):
    harness.fake.tool_handler = lambda n, a: {"error": "stale_turn"}
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")])]
    await harness.turn()
    assert harness.fake.replies() == [] and harness.store.turn("t1")["state"] == "failed"


async def test_tool_error_reported_to_model(harness):
    harness.fake.tool_handler = lambda n, a: (403, {"error": "forbidden"})
    harness.fake.completions = [answer("", [tool_call("search_logs", {"container": "x"}, "c1")]), answer("I can't read logs.")]
    await harness.turn()
    tool_msg = harness.fake.bodies("complete")[1]["messages"][-1]
    assert json.loads(tool_msg["content"]) == {"error": "forbidden"}
    assert final(harness)["text"] == "I can't read logs."


async def test_prepared_action_sends_interim_and_waits(harness):
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart", "inputs": {"service": "ai_engine"}}, "c1"),
                                           tool_call("system_health", {}, "c2")])]
    await harness.turn()
    replies = harness.fake.replies()
    assert [r["kind"] for r in replies] == ["interim"]
    assert "Restart a service" in replies[0]["text"]
    assert harness.store.turn("t1")["state"] == "awaiting"
    assert harness.fake.bodies("action")[0]["name"] == "service.restart"
    assert harness.fake.bodies("tool") == []
    kinds = [e["kind"] for e in harness.events()]
    assert "approval_requested" in kinds
    waiting = [e for e in harness.events() if e["kind"] == "tool_result" and e["payload"].get("error") == "awaiting_approval"]
    assert len(waiting) == 1


async def test_denied_action_is_an_error_result(harness):
    harness.fake.action_handler = lambda n, i: {"error": "denied(disabled)"}
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "pbx.reload_dialplan"}, "c1")]),
                                answer("That action is switched off.")]
    await harness.turn()
    assert final(harness)["text"] == "That action is switched off."
    assert harness.store.turn("t1")["state"] == "finished"


async def test_unverified_claim_rewritten(harness):
    harness.fake.completions = [answer("I've restarted the engine for you. Calls look fine.")]
    await harness.turn()
    text = final(harness)["text"]
    assert render.UNVERIFIED in text and "restarted" not in text and "Calls look fine." in text
    assert any(e["kind"] == "error" and e["payload"]["code"] == "unverified_claim" for e in harness.events())


async def test_lapsed_licence_yields_fixed_line_without_model(harness):
    ctx = context_block()
    ctx["entitlement"] = {"state": "lapsed", "days_left": 0, "expiring": False}
    harness.fake.context = ctx
    await harness.turn()
    assert final(harness)["text"] == render.LAPSED
    assert harness.fake.bodies("complete") == []


async def test_agent_never_reads_a_key_or_starts_a_trial(harness):
    harness.fake.completions = [answer("hi")]
    await harness.turn()
    paths = {p for p, _, _ in harness.fake.requests}
    assert paths <= {"/internal/agent/" + n for n in ("bootstrap", "health", "context", "complete", "reply")}


async def test_stuck_detector_finalises_with_evidence(harness):
    harness.fake.tool_handler = lambda n, a: {"result": {"call_id": "same1"}}
    harness.fake.completions = [answer("", [tool_call("list_calls", {"p": 1}, f"c{i}")]) for i in range(5)]
    await harness.turn()
    reply = final(harness)
    assert reply["text"].startswith("I'm going in circles")
    assert "call:same1" in reply["evidence_refs"]
    assert len(harness.fake.bodies("complete")) == 3
    assert any(e["kind"] == "stuck" for e in harness.events())


async def test_model_error_gives_honest_line(harness):
    harness.fake.completions = [{"error": "provider_unavailable"}]
    await harness.turn()
    assert final(harness)["text"] == loop.NO_MODEL


async def test_two_context_overflows_are_stuck(harness):
    harness.fake.completions = [{"error": "context_too_large"}, {"error": "context_too_large"}, answer("never")]
    await harness.turn()
    assert final(harness)["text"].startswith("I'm going in circles")


async def test_near_deadline_stops_with_timeout_line(harness, monkeypatch):
    monkeypatch.setattr(budget, "TURN_WALL_S", 30)
    harness.fake.completions = [answer("never")]
    await harness.turn()
    assert final(harness)["text"] == loop.TIMEOUT
    assert harness.fake.bodies("complete") == []


async def test_verify_only_context_offers_reads_only(harness):
    ctx = context_block()
    ctx["turn"]["verify_only"] = True
    harness.fake.context = ctx
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    names = {t["function"]["name"] for t in harness.fake.bodies("complete")[0]["tools"]}
    assert "request_action" not in names and "system_health" in names


async def test_final_reply_does_not_close_investigation(harness):
    harness.fake.completions = [answer("first"), answer("second")]
    await harness.turn()
    await harness.turn("follow up", turn_id="t2")
    msgs = harness.fake.bodies("complete")[-1]["messages"]
    assert [m["content"] for m in msgs[1:]] == ["How are calls today?", "first", "follow up"]


async def test_taint_note_added_to_view(harness):
    harness.fake.tool_handler = lambda n, a: {"result": {"name": "x"}, "taint_added": True}
    harness.fake.completions = [answer("", [tool_call("ava_read", {}, "c1")]), answer("ok")]
    await harness.turn()
    assert "caller details" in harness.fake.bodies("complete")[1]["messages"][0]["content"]


async def test_turn_envelope_seq_is_monotonic_and_persisted(harness):
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")]), answer("ok")]
    await harness.turn()
    seqs = [b["seq"] for p, b, _ in harness.fake.requests if p not in ("/internal/agent/bootstrap", "/internal/agent/health")]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert harness.store.turn("t1")["meta"]["seq"] == seqs[-1]
    assert all(b["conversation_epoch"] == 1 for p, b, _ in harness.fake.requests if p.endswith(("context", "complete", "reply")))


async def test_cancel_mid_turn_stops_without_reply(harness):
    import asyncio
    entered = asyncio.Event()

    async def hang(body):
        entered.set()
        await asyncio.sleep(30)
        return answer("late")
    harness.fake.completions = [hang]
    from ava_bot.harness.server import TurnBody
    await harness.agent.accept_turn(TurnBody(turn_id="t1", investigation="inv1", conversation="c", conversation_epoch=1, text="x"))
    await entered.wait()
    assert await harness.agent.cancel("t1", "core timeout")
    await harness.settle()
    assert harness.store.turn("t1")["state"] == "cancelled"
    assert harness.fake.replies() == []


async def test_two_senders_in_one_room_keep_their_own_turns(harness):
    harness.fake.completions = [answer("for alice"), answer("same"), answer("for bob")]
    await harness.turn("alice asks", turn_id="ta", epoch=3)
    await harness.turn("bob asks", turn_id="tb", epoch=3)
    replies = {r["turn_id"]: r["text"] for r in harness.fake.replies()}
    assert replies == {"ta": "for alice", "tb": "for bob"}
    assert all(r["reply_seq"] == 1 for r in harness.fake.replies())


async def test_epoch_bump_between_turns_uses_new_epoch(harness):
    harness.fake.completions = [answer("one"), answer("two")]
    await harness.turn("first", turn_id="t1", epoch=1)
    await harness.turn("second", turn_id="t2", epoch=2)
    epochs = {b["turn_id"]: b["conversation_epoch"] for b in harness.fake.bodies("context")}
    assert epochs == {"t1": 1, "t2": 2}


async def test_epoch_bump_mid_turn_is_stale(harness):
    def bump(body):
        harness.fake.stale_paths.add("tool")
        return answer("", [tool_call("list_calls", {}, "c1")])
    harness.fake.completions = [bump]
    await harness.turn()
    assert harness.fake.replies() == [] and harness.store.turn("t1")["state"] == "failed"


async def test_a_third_discover_in_one_turn_is_refused_with_a_hint(harness):
    harness.fake.completions = [answer("", [tool_call("discover", {}, "d1"), tool_call("discover", {"topic": "calls"}, "d2")]),
                                answer("", [tool_call("discover", {"topic": "system"}, "d3")]),
                                answer("Done.")]
    await harness.turn()
    assert [b["name"] for b in harness.fake.bodies("tool")] == ["discover", "discover"]
    (refused,) = [e for e in harness.events() if e["kind"] == "tool_result" and e["payload"].get("error") == "discover_limit"]
    assert refused["payload"]["tool_call_id"] == "d3" and "ava_read" in refused["payload"]["content"]


async def test_progress_is_sent_from_the_second_read_of_a_turn(harness):
    harness.fake.completions = [answer("", [tool_call("query_calls", {}, "c1")]),
                                answer("", [tool_call("search_logs", {}, "c2"), tool_call("system_health", {}, "c3")]),
                                answer("Done.")]
    await harness.turn()
    progress = harness.fake.progress
    assert [p["text"] for p in progress] == ["Checking the logs…", "Checking the system's health…"]
    assert all(len(p["text"]) <= 80 and p["turn_id"] == "t1" for p in progress)
    assert [r["kind"] for r in harness.fake.replies()] == ["final"]


async def test_a_lost_progress_line_never_stops_the_turn(harness):
    harness.fake.completions = [answer("", [tool_call("query_calls", {}, "c1")]),
                                answer("", [tool_call("search_logs", {}, "c2")]), answer("Done.")]
    harness.fake.unavailable_paths.add("reply")
    await harness.turn()
    harness.fake.unavailable_paths.discard("reply")
    await harness.agent.outbox.flush()
    assert harness.fake.replies()[-1]["text"] == "Done."
