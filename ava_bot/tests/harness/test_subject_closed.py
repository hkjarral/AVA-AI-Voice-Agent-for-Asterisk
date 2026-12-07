# SPDX-License-Identifier: Elastic-2.0
"""A one-shot answer with no open thread closes its investigation (`subject_closed` on the final reply)."""

import time

from ava_bot.tests.harness.conftest import answer, context_block, tool_call
from ava_bot.tests.harness.test_compaction_subject import seed_history


def _final(harness):
    return [r for r in harness.fake.replies() if r["kind"] == "final"][-1]


async def test_a_one_shot_answer_closes_the_subject(harness):
    harness.fake.completions = [answer("", [tool_call("query_calls", {"period": "today"})]),
                                answer("Five calls came in today, all answered.")]
    await harness.turn("How many calls today?")
    assert _final(harness)["subject_closed"] is True


async def test_an_answer_that_asks_the_person_something_stays_open(harness):
    harness.fake.completions = [answer("Five calls came in today. Want the missed one's details?")]
    await harness.turn("How many calls today?")
    assert "subject_closed" not in _final(harness)


async def test_a_second_turn_in_the_investigation_stays_open(harness):
    seed_history(harness, 2, at=time.time() - 60)
    harness.fake.completions = [answer("same"), answer("Two of them were missed.")]
    await harness.turn("And how many were missed?")
    assert "subject_closed" not in _final(harness)


async def test_a_pending_card_or_verification_stays_open(harness):
    pending = {"kind": "action", "ref_id": "a1", "state": "awaiting_approval"}
    for turn in ({"pending_card": pending}, {"verify_only": True}):
        harness.fake.context = context_block(turn={**context_block()["turn"], **turn})
        harness.fake.completions = [answer("The restart is still waiting for approval.")]
        await harness.turn("Is it done?", turn_id="t-" + next(iter(turn)))
        assert "subject_closed" not in _final(harness)


async def test_a_budget_stop_offering_to_continue_stays_open(harness):
    harness.fake.completions = [answer("", [tool_call("query_calls", {"n": i}, f"c{i}")]) for i in range(6)]
    harness.fake.completions.append(answer("So far five calls failed on the backup trunk. Next I'd read its log."))
    await harness.turn("Go through every failed call this week.")
    final = _final(harness)
    assert "continue" in final["text"].lower() and "subject_closed" not in final


async def test_the_short_tier_of_a_longer_answer_stays_open(harness):
    rows = [{"call_id": f"1764000041.{i}", "outcome": "abandoned"} for i in range(6)]
    harness.fake.tool_handler = lambda name, args: {"result": {"calls": rows}, "sensitive": False}
    harness.fake.completions = [answer("", [tool_call("query_calls", {"period": "today", "include_calls": True})]),
                                answer("*6 calls* were missed today.")]
    await harness.turn("How many calls were missed today?")
    assert "subject_closed" not in _final(harness)


async def test_a_few_rows_answered_in_full_still_close(harness):
    groups = [{"group": "completed", "calls": 4}, {"group": "abandoned", "calls": 1}]
    harness.fake.tool_handler = lambda name, args: {"result": {"groups": groups}, "sensitive": False}
    harness.fake.completions = [answer("", [tool_call("query_calls", {"period": "today"})]),
                                answer("5 calls today: 4 answered, 1 missed.")]
    await harness.turn("How many calls today?")
    assert _final(harness)["subject_closed"] is True


def test_offer_markers_are_the_kernels_own():
    from ava_bot.harness import budget, loop, render
    for text in ("Five calls.\nWant the missed one?", f"So far five.\n\n{loop.CONTINUE}", loop.TURN_STEPS,
                 f"Five calls.\n\n{budget.TOPIC_WARNING}", budget.EXHAUSTED, "Which day do you mean?"):
        assert render.offers_more(text), text
    assert not render.offers_more("Five calls came in today, all answered.")
