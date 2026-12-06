# SPDX-License-Identifier: Elastic-2.0
"""The prompt states the current time so relative windows become absolute ones."""

from ava_bot.harness import view
from ava_bot.tests.harness.conftest import context_block


def test_the_prompt_carries_now_and_the_zone():
    system = view.system_text(context_block(now="2026-11-30T14:05:00-08:00", time_zone="America/Los_Angeles"))
    assert "The current time is 2026-11-30T14:05:00-08:00 (America/Los_Angeles)." in system
    assert "last 2 hours" in system and "since/until" in system


def test_no_time_line_without_now():
    assert "The current time is" not in view.system_text(context_block())
