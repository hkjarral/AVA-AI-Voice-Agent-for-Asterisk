# SPDX-License-Identifier: Elastic-2.0
"""A bad call id is a wrong id, not a permission problem; the kernel points at the latest call it knows."""

import json

from ava_bot.harness import render, view
from ava_bot.tests.harness.conftest import answer, context_block, tool_call

TOKEN = "ab" * 16
LATEST = "1764000041.41:" + "cd" * 16
RECENT = [{"role": "assistant", "text": f"Sent a call card (calls: {LATEST})"}]


def _result(harness, name):
    return [json.loads(e["payload"]["content"]) for e in harness.events()
            if e["kind"] == "tool_result" and e["payload"].get("name") == name]


async def test_a_bad_id_error_names_the_latest_call_from_recent(harness):
    harness.fake.context = context_block(recent=RECENT)
    harness.fake.tool_handler = lambda name, args: (
        {"error": "not_found"} if args.get("call_id") == TOKEN
        else {"result": {"found": True, "stages": [{"name": "greeting", "status": "ok"}]}, "sensitive": False})
    harness.fake.completions = [answer("", [tool_call("get_call_stages", {"call_id": TOKEN})]),
                                answer("", [tool_call("get_call_stages", {"call_id": LATEST})]),
                                answer("The last call went through every stage.")]
    await harness.turn(f"Why did call {TOKEN} go wrong?")
    first, second = _result(harness, "get_call_stages")
    assert first == {"error": "not_found", "hint": "That doesn't look like a call id. Use latest_call, or a call id "
                                                    "from a tool result.", "latest_call": LATEST}
    assert second["found"] is True
    assert harness.fake.replies()[-1]["text"] == "The last call went through every stage."


async def test_permission_wording_after_a_bad_id_is_replaced(harness):
    harness.fake.tool_handler = lambda name, args: {"error": "bad_args"}
    harness.fake.completions = [answer("", [tool_call("search_logs", {"call_id": TOKEN})]),
                                answer("I don't have permission to read that call's logs.")]
    await harness.turn("Logs for that call?")
    assert harness.fake.replies()[-1]["text"] == render.NOT_A_CALL_ID
    assert any(e["kind"] == "error" and e["payload"].get("code") == "false_permission" for e in harness.events())


async def test_a_real_refusal_keeps_its_permission_wording(harness):
    harness.fake.tool_handler = lambda name, args: {"error": "forbidden"}
    text = "I don't have permission to read call content in this chat."
    harness.fake.completions = [answer("", [tool_call("get_call_stages", {"call_id": LATEST})]), answer(text)]
    await harness.turn("Stages of that call?")
    assert harness.fake.replies()[-1]["text"] == text


def test_the_rule_is_in_the_system_text():
    assert view.ID_ERROR_RULE in view.system_text(context_block())
