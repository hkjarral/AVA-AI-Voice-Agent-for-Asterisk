# SPDX-License-Identifier: Elastic-2.0
"""Compaction inside the loop (messages, bytes, tokens) and the throttled subject check."""

import json
import time

from ava_agent import loop
from ava_agent.tests.conftest import answer, context_block, tool_call
from ava_agent.tests.test_view import SUMMARY_OK


def seed_history(harness, n, size=20, at=None, investigation="inv1"):
    """Insert earlier events directly, with an optional old timestamp."""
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
    harness.fake.completions = [answer(SUMMARY_OK), answer("Answer after summary.")]
    await harness.turn()
    summary_call, real_call = harness.fake.bodies("complete")
    assert summary_call["tools"] == [] and "Goal" in summary_call["messages"][0]["content"]
    summary = harness.store.latest_summary("inv1")
    assert summary and summary["body"]["text"] == SUMMARY_OK
    assert len(real_call["messages"]) < 48
    assert SUMMARY_OK in real_call["messages"][0]["content"]
    assert real_call["messages"][-1]["content"] == "How are calls today?"
    assert harness.fake.replies()[-1]["text"] == "Answer after summary."


async def test_compaction_on_bytes(harness):
    seed_history(harness, 8, size=14000)
    harness.fake.completions = [answer(SUMMARY_OK), answer("ok")]
    harness.fake.context = context_block(model={"context_tokens": 10**6, "max_messages": 64, "max_bytes": 131072})
    await harness.turn()
    assert harness.store.latest_summary("inv1") is not None


async def test_compaction_on_tokens(harness):
    seed_history(harness, 6, size=1500)
    harness.fake.context = context_block(model={"context_tokens": 3000})
    harness.fake.completions = [answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    assert harness.store.latest_summary("inv1") is not None


async def test_no_compaction_below_thresholds(harness):
    seed_history(harness, 10)
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    assert harness.store.latest_summary("inv1") is None
    assert len(harness.fake.bodies("complete")) == 1


async def test_compaction_keeps_last_tool_pair_verbatim(harness):
    seed_history(harness, 60)
    seed_pair(harness, 61)
    harness.fake.completions = [answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    msgs = harness.fake.bodies("complete")[1]["messages"]
    assistant = [m for m in msgs if m["role"] == "assistant" and m.get("tool_calls")]
    assert assistant and assistant[-1]["tool_calls"][0]["id"] == "c_old"
    assert any(m["role"] == "tool" and m["tool_call_id"] == "c_old" for m in msgs)
    assert harness.store.latest_summary("inv1")["seq_upto"] == 60


async def test_truncated_summary_retried_with_smaller_window(harness):
    seed_history(harness, 60)
    harness.fake.completions = [answer(SUMMARY_OK, usage={"finish_reason": "length"}), answer(SUMMARY_OK), answer("ok")]
    await harness.turn()
    first, second = harness.fake.bodies("complete")[:2]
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
    harness.fake.completions = [answer(SUMMARY_OK)] + [answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(9)]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6
    assert harness.fake.replies()[-1]["text"] == loop.TURN_STEPS


# -- subject check ------------------------------------------------------------------------


def seed_summary(harness, at):
    seed_history(harness, 4, at=at)
    harness.store._db.execute(
        "INSERT INTO summaries(investigation, seq_upto, body_json, at) VALUES (?,?,?,?)",
        ("inv1", 4, json.dumps({"text": "OLD SUMMARY"}), at),
    )


async def test_subject_check_runs_after_thirty_idle_minutes(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("same"), answer("ok")]
    await harness.turn()
    check, real = harness.fake.bodies("complete")
    assert check["tools"] == [] and "OLD SUMMARY" in check["messages"][1]["content"]
    assert "OLD SUMMARY" in real["messages"][0]["content"]


async def test_subject_new_starts_view_fresh(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("new"), answer("ok")]
    await harness.turn("Unrelated: what is the licence state?")
    real = harness.fake.bodies("complete")[1]["messages"]
    assert "OLD SUMMARY" not in real[0]["content"]
    assert [m["content"] for m in real[1:]] == ["Unrelated: what is the licence state?"]


async def test_no_subject_check_when_recent(harness):
    seed_summary(harness, time.time() - 5 * 60)
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 1


async def test_no_subject_check_without_summary(harness):
    seed_history(harness, 4, at=time.time() - 3 * 3600)
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 1


async def test_subject_check_charged_to_rounds(harness):
    seed_summary(harness, time.time() - 31 * 60)
    harness.fake.completions = [answer("same")] + [answer("", [tool_call("system_health", {"n": i}, f"c{i}")]) for i in range(9)]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6
