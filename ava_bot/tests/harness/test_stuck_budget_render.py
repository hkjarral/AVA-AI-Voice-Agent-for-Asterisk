# SPDX-License-Identifier: Elastic-2.0
"""Stuck patterns, budget pre-checks, plain rendering, evidence ids and the licence line."""

import pytest

from ava_bot.harness import budget, render, stuck
from ava_bot.harness.budget import Budget


def ev(seq, kind, payload):
    return {"seq": seq, "turn_id": "t", "kind": kind, "at": 0.0, "payload": payload}


def round_(seq, name, args_hash, result=None, error=None):
    call_id = f"c{seq}"
    out = [ev(seq, "assistant", {"tool_call_ids": [call_id]}),
           ev(seq + 1, "tool_call", {"id": call_id, "name": name, "arguments": {"h": args_hash}, "args_hash": args_hash})]
    payload = {"tool_call_id": call_id, "result_sha256": result or "r"}
    if error:
        payload["error"] = error
    out.append(ev(seq + 2, "tool_result", payload))
    return out


def rounds(spec):
    events, seq = [ev(0, "user", {"text": "go"})], 1
    for item in spec:
        events.extend(round_(seq, *item))
        seq += 3
    return events


def test_identical_call_identical_result_three_times():
    found = stuck.detect(rounds([("list_calls", "a", "r1")] * 3))
    assert found.pattern == "repeated_result" and "list_calls" in found.tried


def test_two_repeats_are_not_stuck():
    assert stuck.detect(rounds([("list_calls", "a", "r1")] * 2)) is None


def test_identical_call_error_three_times():
    found = stuck.detect(rounds([("ava_read", "a", None, "bad_args")] * 3))
    assert found.pattern == "repeated_error" and "bad_args" in found.got


def test_different_arguments_are_not_repeats():
    assert stuck.detect(rounds([("list_calls", "a", "r1"), ("list_calls", "b", "r1"), ("list_calls", "c", "r1")])) is None


def test_ab_alternation_three_cycles():
    found = stuck.detect(rounds([("a", "1", "x1"), ("b", "2", "x2")] * 3))
    assert found.pattern == "alternation"


def test_ab_two_cycles_not_stuck():
    assert stuck.detect(rounds([("a", "1", "x1"), ("b", "2", "x2")] * 2)) is None


def test_three_assistant_events_without_progress():
    events = [ev(0, "user", {}), ev(1, "assistant", {"content": "a"}), ev(2, "assistant", {"content": "b"}),
              ev(3, "assistant", {"content": "c"})]
    assert stuck.detect(events).pattern == "no_progress"


def test_question_resets_no_progress_run():
    events = [ev(0, "user", {}), ev(1, "assistant", {"content": "a"}), ev(2, "assistant", {"content": "which one?"}),
              ev(3, "assistant", {"content": "c"})]
    assert stuck.detect(events) is None


def test_two_context_overflows():
    events = [ev(0, "user", {}), ev(1, "error", {"code": "context_overflow"}), ev(2, "error", {"code": "context_overflow"})]
    assert stuck.detect(events).pattern == "context_overflow"


def test_reset_on_next_user_message():
    events = rounds([("list_calls", "a", "r1")] * 3) + [ev(100, "user", {"text": "try again"})]
    assert stuck.detect(events) is None


def test_window_is_last_twenty_events():
    events = rounds([("list_calls", "a", "r1")] * 3) + rounds([("x", str(i), f"q{i}") for i in range(7)])[1:]
    assert stuck.detect(events) is None


def test_stuck_message_shape():
    found = stuck.detect(rounds([("list_calls", "a", "r1")] * 3))
    assert found.message().startswith("I'm going in circles: tried list_calls")
    assert found.message().endswith("Want me to try a different approach or stop?")


# -- budget ------------------------------------------------------------------------------


def test_turn_limits_match_contract():
    assert (budget.TURN_ROUNDS, budget.TURN_TOOL_CALLS, budget.CALLS_PER_ROUND, budget.TURN_WALL_S) == (6, 12, 8, 220)
    assert budget.CEILINGS == {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800}


def test_six_rounds_per_turn():
    b = Budget()
    for _ in range(6):
        assert b.exhausted() is None
        b.take_round()
    assert b.exhausted() == "turn_rounds"


@pytest.mark.parametrize("remaining,reason", [
    ({"rounds": 0}, "rounds"), ({"model_wall_s": 0}, "model_wall_s"), ({"prompt_tokens": 50}, "prompt_tokens"),
])
def test_investigation_pre_checks(remaining, reason):
    assert Budget(remaining).exhausted(prompt_tokens=100) == reason


def test_tool_allowance_is_min_of_turn_and_investigation():
    assert Budget().tool_allowance() == 12
    assert Budget({"tool_calls": 5}).tool_allowance() == 5
    b = Budget()
    for _ in range(10):
        b.take_tool()
    assert b.tool_allowance() == 2


def test_missing_or_bad_remaining_defaults_to_ceilings():
    b = Budget({"rounds": "x", "tool_calls": -1})
    assert b.remaining["rounds"] == 40 and b.remaining["tool_calls"] == 120


def test_investigation_exhausted():
    assert Budget({"tool_calls": 0}).investigation_exhausted()
    assert not Budget().investigation_exhausted()


def test_near_limit_uses_the_investigation_budget_only():
    # The per-turn caps in budgets_remaining never make an investigation look nearly spent.
    assert not Budget({"rounds": 6, "tool_calls": 12}).near_limit()
    b = Budget(investigation={"rounds": 7, "tool_calls": 100}, investigation_ceilings={"rounds": 40, "tool_calls": 120})
    assert not b.near_limit()
    b.take_round()
    b.take_round()
    assert b.near_limit()  # 5 of 40 rounds left: under 15 %


def test_near_limit_on_tool_calls():
    b = Budget(investigation={"rounds": 40, "tool_calls": 18}, investigation_ceilings={"rounds": 40, "tool_calls": 120})
    assert not b.near_limit()
    b.take_tool()
    assert b.near_limit()


def test_restart_counts_carry_over():
    b = Budget(rounds_used=6, tool_calls_used=12)
    assert b.exhausted() == "turn_rounds" and b.tool_allowance() == 0


# -- render ------------------------------------------------------------------------------


def test_finish_keeps_light_markup_and_strips_markdown():
    text = "# Title\n**Bold** and `code` and [link](https://example.com)\n\n\n\n```py\nx\n```"
    out = render.finish(text)
    assert "#" not in out and "**" not in out and "`" not in out and "\n\n\n" not in out
    assert "*Bold*" in out and "link (https://example.com)" in out


def test_finish_caps_model_content():
    assert len(render.finish("x" * 40000)) == 32000


def test_finish_keeps_two_bold_spans_and_drops_later_markers():
    out = render.finish("*12 calls* today, **3 missed**, *1 failed* and *0 queued*.")
    assert out == "*12 calls* today, *3 missed*, 1 failed and 0 queued."


def test_finish_cuts_a_dash_list_after_eight_items():
    items = "\n".join(f"* item {n}" for n in range(1, 12))
    out = render.finish("Calls:\n" + items + "\n\nNext list:\n- a\n- b")
    lines = out.split("\n")
    assert lines[1:9] == [f"- item {n}" for n in range(1, 9)] and lines[9] == "- …"
    assert "- item 9" not in out and lines[-2:] == ["- a", "- b"]  # A later list starts its own count.


def test_finish_strips_tables_and_headings_but_keeps_dashes():
    out = render.finish("## Calls\n| Agent | Calls |\n|---|---|\n| Desk | 4 |\n- one")
    assert out == "Calls\nAgent, Calls\nDesk, 4\n- one"


@pytest.mark.parametrize("claim", [
    "I've restarted the engine.", "I restarted the engine.", "The dialplan has been reloaded.",
    "Queue member is now paused.", "Successfully applied the change.", "We have switched the pipeline.",
    "The agent has now been enabled.",
])
def test_unverified_claims_rewritten(claim):
    text, changed = render.rewrite_unverified(f"Sure. {claim} Anything else?")
    assert changed and render.UNVERIFIED in text and "Anything else?" in text and claim not in text


@pytest.mark.parametrize("neutral", [
    "Restarting the engine needs approval first.",
    "Calls today: 12. Average latency 900 ms.",
    "I can restart it if you approve the card.",
])
def test_neutral_text_untouched(neutral):
    assert render.rewrite_unverified(neutral) == (neutral, False)


def test_multiple_claims_collapse_to_one_line():
    text, _ = render.rewrite_unverified("I restarted it. I reloaded the dialplan. Done?")
    assert text.count(render.UNVERIFIED) == 1


def test_collect_refs_nested_dedup_and_cap():
    result = {"calls": [{"call_id": "a1"}, {"call_id": "a1"}, {"call_id": "b2"}], "revision": 7,
              "alerts": [{"alert_id": "al1"}], "nested": {"deep": {"change_id": "ch1"}}, "call_ids": ["c3", "c4"]}
    refs = render.collect_refs(result, [])
    assert refs == ["call:a1", "call:b2", "revision:7", "alert:al1", "change:ch1", "call:c3", "call:c4"]
    many = {"calls": [{"call_id": f"id{i}"} for i in range(50)]}
    assert len(render.collect_refs(many, [])) == render.MAX_REFS


def test_collect_refs_ignores_bad_ids_and_bools():
    assert render.collect_refs({"call_id": "bad id with spaces", "revision": True}, []) == []


def test_licence_line_matches_bot_verbatim():
    runtime = pytest.importorskip("ava_bot.runtime")
    assert render.LAPSED == runtime.LAPSED


def test_lapsed_detection_is_display_only():
    assert render.lapsed({"state": "lapsed", "days_left": 0})
    assert not render.lapsed({"state": "grace", "days_left": 2})
    assert not render.lapsed(None)
