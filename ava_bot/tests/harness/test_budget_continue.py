# SPDX-License-Identifier: Elastic-2.0
"""A budget stop summarises and leaves a carryover the next turn starts from; the subject check."""

from ava_bot.harness import budget, loop
from ava_bot.tests.harness.conftest import answer, context_block, tool_call

FOUND = "The AI engine has been degraded since 09:00 and two calls failed. Next I would read its error logs."


def reads(n, name="system_health"):
    return [answer("", [tool_call(name, {"n": i}, f"c{i}")]) for i in range(n)]


async def test_round_limit_reply_summarises_what_was_found(harness):
    harness.fake.completions = reads(5) + [answer(FOUND)]
    await harness.turn("Why are calls failing?")
    bodies = harness.fake.bodies("complete")
    assert len(bodies) == 6
    wrap = bodies[-1]
    assert [t["function"]["name"] for t in wrap["tools"]] == ["propose_setting_change", "request_action"]
    assert loop.WRAP_UP in wrap["messages"][0]["content"]
    text = harness.fake.replies()[-1]["text"]
    assert text.startswith(FOUND) and text.endswith(loop.CONTINUE)
    assert loop.TURN_STEPS not in text
    (carry,) = [e for e in harness.events() if e["kind"] == "carryover"]
    assert carry["payload"]["text"] == FOUND and carry["payload"]["stop"] == "turn_rounds"


async def test_round_limit_with_nothing_found_keeps_the_bare_text(harness):
    harness.fake.tool_handler = lambda name, args: {"error": "denied(unavailable)"}
    harness.fake.completions = reads(6)
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 6
    assert harness.fake.replies()[-1]["text"] == loop.TURN_STEPS
    assert not [e for e in harness.events() if e["kind"] == "carryover"]


async def test_tool_limit_reply_summarises_too(harness):
    harness.fake.completions = [answer("", [tool_call("system_health", {"n": i}, f"c{i}") for i in range(8)]),
                                answer("", [tool_call("system_health", {"m": i}, f"d{i}") for i in range(4)]),
                                answer(FOUND)]
    await harness.turn()
    last = harness.fake.bodies("complete")[-1]
    assert "system_health" not in [t["function"]["name"] for t in last["tools"]]
    assert loop.WRAP_UP in last["messages"][0]["content"]
    assert harness.fake.replies()[-1]["text"].endswith(loop.CONTINUE)


async def test_a_read_on_the_last_step_does_not_run(harness):
    harness.fake.completions = reads(6)
    await harness.turn()
    assert len(harness.fake.bodies("tool")) == 5
    assert harness.fake.replies()[-1]["text"].endswith(loop.CONTINUE)


async def test_a_model_failure_in_the_wrap_up_still_summarises_from_the_reads(harness):
    harness.fake.completions = reads(5) + [{"error": "model_unavailable"}]
    await harness.turn()
    text = harness.fake.replies()[-1]["text"]
    assert "system_health" not in text and text.endswith(loop.CONTINUE)
    assert [e for e in harness.events() if e["kind"] == "carryover"]


async def test_continue_starts_from_the_carryover(harness):
    harness.fake.completions = reads(5) + [answer(FOUND)]
    await harness.turn("Why are calls failing?")
    harness.fake.context = context_block(turn_id="t2")
    harness.fake.completions = [answer("same"), answer("The logs show a 401 from the trunk.")]
    await harness.turn("continue", turn_id="t2")
    check, real = harness.fake.bodies("complete")[-2:]
    assert check["tools"] == []
    messages = real["messages"]
    assert messages[1] == {"role": "system", "content": loop.view.CARRIED + FOUND}
    assert messages[2:] == [{"role": "user", "content": "continue"}]


async def test_subject_check_runs_on_every_later_turn_and_names_the_last_question(harness):
    harness.fake.completions = [answer("", [tool_call("query_calls", {"period": "today"}, "q1")]), answer("Five calls today.")]
    await harness.turn("How many calls today?")
    harness.fake.context = context_block(turn_id="t2")
    harness.fake.completions = [answer("new"), answer("All services are ready.")]
    await harness.turn("Is the phone system healthy?", turn_id="t2")
    check = harness.fake.bodies("complete")[2]
    assert check["tools"] == [] and "How many calls today?" in check["messages"][1]["content"]
    assert "query_calls" in check["messages"][1]["content"]
    (switch,) = harness.fake.bodies("investigation")
    assert switch["reason"] == "new_subject"
    assert harness.store.turn("t2")["investigation"] == "inv1-n1"


async def test_no_subject_check_on_the_first_turn(harness):
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    assert len(harness.fake.bodies("complete")) == 1


async def test_core_carryover_is_in_the_prompt(harness):
    harness.fake.context = context_block(carryover="Two calls failed on the trunk this morning.")
    harness.fake.completions = [answer("ok")]
    await harness.turn()
    system = harness.fake.bodies("complete")[0]["messages"][0]["content"]
    assert loop.view.CARRIED + "Two calls failed on the trunk this morning." in system


async def test_an_exhausted_investigation_moves_on_instead_of_refusing(harness):
    ctx = context_block()
    ctx["turn"]["budgets_remaining"]["rounds"] = 0
    fresh = context_block()
    harness.fake.context_handler = lambda body: ctx if body["investigation"] == "inv1" else fresh
    harness.fake.completions = [answer("Five calls today.")]
    await harness.turn()
    assert harness.fake.bodies("investigation")[0]["reason"] == "budget"
    assert harness.fake.replies()[-1]["text"] == "Five calls today."
    assert budget.EXHAUSTED not in harness.fake.replies()[-1]["text"]
