# SPDX-License-Identifier: Elastic-2.0
"""A new investigation starts with the chat's last exchanges as a short block, never stored as events."""

import time

from ava_bot.harness import view
from ava_bot.tests.harness.conftest import answer, context_block
from ava_bot.tests.harness.test_compaction_subject import seed_history

RECENT = [{"role": "user", "text": "Tell me about the last missed call"},
          {"role": "assistant", "text": "Call 1764000041.41 rang for 30 seconds and nobody answered."}]


def test_the_block_comes_before_the_carryover():
    system = view.system_text(context_block(recent=RECENT, carryover="Five calls today."))
    assert view.RECENT in system and "AVA: Call 1764000041.41 rang" in system
    assert "Person: Tell me about the last missed call" in system
    assert system.index(view.RECENT) < system.index(view.CARRIED)
    assert view.RECENT not in view.system_text(context_block())


async def test_recent_is_shown_but_never_stored(harness):
    harness.fake.context = context_block(recent=RECENT)
    harness.fake.completions = [answer("That call was 1764000041.41; nobody answered it.")]
    await harness.turn("that call again")
    assert "1764000041.41 rang" in harness.fake.bodies("complete")[0]["messages"][0]["content"]
    assert not any("rang for 30 seconds" in str(e["payload"]) for e in harness.events())


async def test_after_a_new_subject_the_context_is_read_again(harness):
    seed_history(harness, 2, at=time.time() - 60)
    calls = []

    def context(body):
        calls.append(body["investigation"])
        fresh = body["investigation"] != "inv1"
        return context_block(investigation=body["investigation"], **({"recent": RECENT} if fresh else {}))
    harness.fake.context_handler = context
    harness.fake.completions = [answer("new"), answer("ok")]
    await harness.turn("Something else entirely")
    assert calls == ["inv1", "inv1-n1"]
    assert view.RECENT in harness.fake.bodies("complete")[1]["messages"][0]["content"]
