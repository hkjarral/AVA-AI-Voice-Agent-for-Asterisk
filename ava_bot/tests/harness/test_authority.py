# SPDX-License-Identifier: Elastic-2.0
"""What the assistant may do comes from the context's authority block, never from a tool."""

import pytest

from ava_bot.harness import render, view
from ava_bot.tests.harness.conftest import answer, context_block

AUTHORITY = {"role": "admin", "audience": "direct", "capabilities_hash": "h",
             "actions_available": [{"name": "service.restart", "title": "Restart a service"},
                                   {"name": "pbx.reload_dialplan", "title": "Reload the dialplan"}],
             "actions_off": [{"name": "call.place", "path": "Tools > AVA Bot > Actions"}],
             "alert_rules": [{"kind": "trunk_down", "on": True}], "feed": None}
SELF = ("I can read your calls, logs, providers and system health. I can propose Restart a service and Reload the "
        "dialplan, and each needs your approval card first. Placing calls is switched off under Tools > AVA Bot > "
        "Actions.")


def test_prompt_makes_the_authority_block_the_only_source():
    system = view.system_text(context_block(authority=AUTHORITY))
    assert view.AUTHORITY_RULES in system
    assert "Tools > AVA Bot > Actions" in system and "pbx.reload_dialplan" in system
    assert system.index(view.AUTHORITY_RULES) > system.index("You are AVA.")


def test_no_authority_rules_without_an_authority_block():
    assert view.AUTHORITY_RULES not in view.system_text({"rules": "Be accurate."})


async def test_self_description_is_answered_from_context_without_tools(harness):
    harness.fake.context = context_block(authority=AUTHORITY)
    harness.fake.completions = [answer(SELF)]
    await harness.turn("What tools do you have?")
    assert harness.fake.bodies("tool") == [] and len(harness.fake.bodies("complete")) == 1
    assert harness.fake.replies()[-1]["text"] == SELF


async def test_a_false_no_actions_claim_is_corrected_when_actions_are_on(harness):
    harness.fake.context = context_block(authority=AUTHORITY)
    harness.fake.completions = [answer("I can check calls and health. I can't perform changes or actions here.")]
    await harness.turn("What tools do you have?")
    text = harness.fake.replies()[-1]["text"]
    assert "can't perform" not in text
    assert text == ("I can check calls and health. I can propose these actions, and each one needs an approval card "
                    "first: Restart a service, Reload the dialplan.")


@pytest.mark.parametrize("claim", [
    "Changes aren't available to me here.", "I cannot take any actions.", "I'm not able to make changes.",
    "AVA can't perform actions from chat.",
])
def test_no_actions_claims_are_found(claim):
    text, changed = render.rewrite_false_inability(claim, AUTHORITY)
    assert changed and "approval card" in text


def test_the_claim_stands_when_no_action_is_available():
    claim = "I can't perform changes or actions here."
    assert render.rewrite_false_inability(claim, {**AUTHORITY, "actions_available": []}) == (claim, False)
    assert render.rewrite_false_inability("I can't see that call.", AUTHORITY) == ("I can't see that call.", False)
