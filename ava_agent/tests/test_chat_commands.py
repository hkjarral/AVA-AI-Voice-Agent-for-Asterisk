# SPDX-License-Identifier: Elastic-2.0
"""A request a fixed chat command fulfils is answered by naming the command, with no tool call."""

from ava_agent import view
from ava_agent.tests.conftest import answer, context_block

COMMANDS = [{"command": "/feed", "does": "choose which call cards you get (every call, only missed and failed, or a "
                                         "daily digest) and set quiet hours"},
            {"command": "privacy", "does": "show what AVA keeps about this chat"}]


def test_the_prompt_lists_the_commands_and_the_rule():
    system = view.system_text(context_block(commands=COMMANDS))
    assert view.COMMAND_RULES in system and '"command": "/feed"' in system
    assert view.COMMAND_RULES not in view.system_text(context_block())


async def test_a_feed_request_names_feed_without_a_tool(harness):
    harness.fake.context = context_block(commands=COMMANDS)
    harness.fake.completions = [answer("Say /feed and pick Only missed and failed.")]
    await harness.turn("From now on only tell me about missed calls")
    assert harness.fake.bodies("tool") == [] and len(harness.fake.bodies("complete")) == 1
    assert "/feed" in harness.fake.replies()[-1]["text"]
    assert view.COMMAND_RULES in harness.fake.bodies("complete")[0]["messages"][0]["content"]
