# SPDX-License-Identifier: Elastic-2.0
"""Compaction inside the loop (messages, bytes, tokens) and the subject check."""

import json
import time

from ava_bot.harness import loop, request_safety
from ava_bot.tests.harness.conftest import answer, context_block, tool_call
from ava_bot.tests.harness.test_view import SUMMARY_OK


def seed_history(harness, n, size=20, at=None, investigation="inv1"):
    """Insert earlier events directly, with an optional old timestamp."""
    # These fixtures exercise evidence compaction after Core froze read intent.
    harness.fake.context["turn"]["declared_intent"]="read"
    at = at if at is not None else time.time()
    db = harness.store._db
    for i in range(n):
        kind = "user" if i % 2 == 0 else "assistant"
        payload = {"text": f"q{i} " + "x" * size} if kind == "user" else {"content": f"a{i} " + "y" * size, "tool_call_ids": []}
        db.execute(
            "INSERT INTO events(investigation, turn_id, seq, kind, at, payload_json, tokens, sensitive) VALUES (?,?,?,?,?,?,?,0)",
            (investigation, "old", i + 1, kind, at, json.dumps(payload), 1),
        )


def seed_pair(harness, seq, call_id="c_old"):
    db = harness.store._db
    rows = [
        ("assistant", {"content": "", "tool_call_ids": [call_id]}),
        ("tool_call", {"id": call_id, "name": "system_health", "arguments": {}, "args_hash": "h"}),
        ("tool_result", {"tool_call_id": call_id, "name": "system_health", "content": '{"ready":true}', "result_sha256": "r"}),
    ]
    for offset, (kind, payload) in enumerate(rows):
        db.execute(
            "INSERT INTO events(investigation, turn_id, seq, kind, at, payload_json, tokens, sensitive) VALUES (?,?,?,?,?,?,?,0)",
            ("inv1", "old", seq + offset, kind, time.time(), json.dumps(payload), 1),
        )


async def test_compaction_at_48_messages_then_answer(harness):
    seed_history(harness, 60)
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK), answer("Answer after summary.")]
    await harness.turn()
    _check, summary_call, real_call = harness.fake.bodies("complete")
    assert summary_call["tools"] == [] and "Goal" in summary_call["messages"][0]["content"]
    summary = harness.store.latest_summary("inv1")
    assert summary and summary["body"]["text"] == SUMMARY_OK
    assert len(real_call["messages"]) < 48
    assert SUMMARY_OK in real_call["messages"][0]["content"]
    assert real_call["messages"][-1]["content"] == "How are calls today?"
    assert harness.fake.replies()[-1]["text"] == "Answer after summary."


async def test_compaction_on_bytes(harness):
    seed_history(harness, 8, size=14000)
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK), answer("ok")]
    harness.fake.context = context_block(model={"context_tokens": 10**6, "max_messages": 64, "max_bytes": 131072})
    harness.fake.context["turn"]["declared_intent"]="read"
    await harness.turn()
    assert harness.store.latest_summary("inv1") is not None


async def test_compaction_on_tokens(harness):
    seed_history(harness, 6, size=1500)
    harness.fake.context = context_block(model={"context_tokens": 3000})
    harness.fake.context["turn"]["declared_intent"]="read"
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    assert harness.store.latest_summary("inv1") is not None


async def test_no_compaction_below_thresholds(harness):
    seed_history(harness, 10)
    harness.fake.completions = [answer("same"), answer("ok")]
    await harness.turn()
    assert harness.store.latest_summary("inv1") is None
    assert len(harness.fake.bodies("complete")) == 2


async def test_compaction_keeps_last_tool_pair_verbatim(harness):
    seed_history(harness, 60)
    seed_pair(harness, 61)
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    msgs = harness.fake.bodies("complete")[2]["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")]
    assert assistant and assistant[-1]["tool_calls"][0]["id"] == "c_old"
    assert any(m["role"] == "tool" and m["tool_call_id"] == "c_old" for m in msgs)
    assert harness.store.latest_summary("inv1")["seq_upto"] == 60


async def test_truncated_summary_retried_with_smaller_window(harness):
    seed_history(harness, 60)
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK, usage={"finish_reason": "length"}), answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    first, second = harness.fake.bodies("complete")[1:3]
    assert len(json.loads(second["messages"][1]["content"])["events"]) < len(json.loads(first["messages"][1]["content"])["events"])
    assert harness.store.latest_summary("inv1") is not None
    assert any(e["kind"] == "error" and e["payload"]["code"] == "summary_rejected" for e in harness.events())


async def test_summary_rejected_twice_finalises_honestly(harness):
    seed_history(harness, 60)
    harness.fake.completions = [answer("Goal: only"), answer("Goal: only"), answer("never")]
    await harness.turn()
    assert harness.fake.replies()[-1]["text"] == loop.NO_SUMMARY
    assert harness.store.latest_summary("inv1") is None


async def test_compaction_counts_against_round_budget(harness):
    seed_history(harness, 60)
    harness.fake.completions = [answer("same"), answer(SUMMARY_OK)] + [
        answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(9)]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6
    assert harness.fake.replies()[-1]["text"].endswith(loop.CONTINUE)


# -- subject check ------------------------------------------------------------------------


def seed_summary(harness, at):
    seed_history(harness, 4, at=at)
    harness.store._db.execute(
        "INSERT INTO summaries(investigation, seq_upto, body_json, at) VALUES (?,?,?,?)",
        ("inv1", 4, json.dumps({"text": "OLD SUMMARY"}), at),
    )


async def test_subject_check_includes_the_summary(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("same"), answer("ok")]
    await harness.turn()
    check, real = harness.fake.bodies("complete")
    assert check["tools"] == [] and "OLD SUMMARY" in check["messages"][1]["content"]
    assert "OLD SUMMARY" in real["messages"][0]["content"]  # fixture has already-frozen read intent


async def test_subject_new_starts_view_fresh(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("new"), answer("ok")]
    await harness.turn("Unrelated: what is the licence state?")
    real = harness.fake.bodies("complete")[1]["messages"]
    assert "OLD SUMMARY" not in real[0]["content"]
    assert [m["content"] for m in real[1:]] == ["Unrelated: what is the licence state?"]


async def test_subject_check_runs_even_when_recent(harness):
    seed_summary(harness, time.time() - 5 * 60)
    harness.fake.completions = [answer("same"), answer("ok")]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 2


async def test_subject_check_runs_without_a_summary(harness):
    seed_history(harness, 4, at=time.time() - 3 * 3600)
    harness.fake.completions = [answer("same"), answer("ok")]
    await harness.turn()
    check = harness.fake.bodies("complete")[0]
    assert check["tools"] == [] and "q2" in check["messages"][1]["content"]


async def test_subject_check_charged_to_rounds(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("same")] + [answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(9)]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6


# -- L1: investigation switch and tools from context ---------------------------------------


async def test_new_subject_closes_and_opens_via_core(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("new"), answer("ok")]
    await harness.turn("Unrelated question")
    (switch,) = harness.fake.bodies("investigation")
    assert switch["action"] == "close_and_open" and switch["reason"] == "new_subject" and switch["investigation"] == "inv1"
    turn = harness.store.turn("t1")
    assert turn["investigation"] == "inv1-n1"
    later = [b for b in harness.fake.bodies("complete")[1:]] + harness.fake.replies()
    assert all(b["investigation"] == "inv1-n1" for b in later)
    new_events = harness.store.events("inv1-n1")
    assert [e["kind"] for e in new_events][:1] == ["user"] and not any(e["kind"] == "carryover" for e in new_events)


async def test_budget_close_carries_summary_over(harness):
    seed_summary(harness, time.time())
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 0
    harness.fake.context = ctx
    await harness.turn()
    (switch,) = harness.fake.bodies("investigation")
    assert switch["reason"] == "budget"
    carry = [e for e in harness.store.events("inv1-n1") if e["kind"] == "carryover"]
    assert carry and carry[0]["payload"]["text"] == "OLD SUMMARY"
    assert harness.fake.replies()[-1]["investigation"] == "inv1-n1"


async def test_failed_switch_still_finalises(harness):
    harness.fake.investigation_result = {"error": "bad_request"}
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 0
    harness.fake.context = ctx
    await harness.turn()
    from ava_bot.harness import budget
    assert harness.fake.replies()[-1]["text"] == budget.EXHAUSTED
    assert harness.store.turn("t1")["investigation"] == "inv1"


async def test_tools_come_only_from_context(harness):
    harness.fake.completions = [answer("ok"), answer("ok")]
    await harness.turn()
    assert harness.fake.bodies("complete")[0]["tools"] == request_safety.schemas(context_block()["tools"])
    harness.fake.context = {k: v for k, v in context_block(turn_id="t2").items() if k != "tools"}
    await harness.turn("again", turn_id="t2")
    assert harness.fake.bodies("complete")[1]["tools"] == []


def test_verify_only_filters_writes_from_core_list():
    from ava_bot.harness import tools
    names = [tools.name(t) for t in tools.offered(context_block(), verify_only=True)]
    assert "request_action" not in names and "propose_setting_change" not in names and "system_health" in names
    assert tools.offered({"tools": "bad"}) == [] and tools.offered(None) == []
