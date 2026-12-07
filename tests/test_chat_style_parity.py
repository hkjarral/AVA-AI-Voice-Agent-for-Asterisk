"""D137: the agent's and the bot's copies of Core's markup cleaner give the same text for the same input.

Core's and the bot's modules are loaded by path, so neither product imports the other.
"""
import importlib.util
from pathlib import Path

import pytest

from ava_bot.harness import render

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CORE = _load("parity_core_chat_style", "admin_ui/backend/services/chat_style.py")
BOT = _load("parity_bot_markup", "ava_bot/channels/markup.py")
FIXTURES = [
    "**12 calls** today, *3 missed*",
    "# Status\n## Detail\nAll good ###",
    "```json\n{\"a\": 1}\n```\nafter `code`",
    "See [Call History](https://example.com/calls) and ![img](https://example.com/a.png)",
    "> quoted\n>> nested",
    "| Agent | Calls |\n|:---|---:|\n| Desk | 4 |\n| Sales | |",
    "* one\n+ two\n• three\n  - nested four\n-- not a bullet",
    "__strong__ _soft_ snake_case_name *bold* 2 * 3",
    "Top\n***\n---\n___\nBottom\n\n\n\nEnd   ",
    "1. Open AVA\n2. Pick Calls\r\nWindows line",
    "",
    "plain words only",
]


@pytest.mark.parametrize("text", FIXTURES)
def test_agent_clean_matches_core(text):
    assert render.clean(text) == CORE.clean(text)


@pytest.mark.parametrize("text", FIXTURES)
def test_bot_clean_and_plain_match_core(text):
    assert BOT.clean(text) == CORE.clean(text) and BOT.plain(text) == CORE.plain(text)
