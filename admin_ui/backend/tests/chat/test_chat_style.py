"""D137: the chat style's number formatters and the light markup cleaner."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from services import chat_style
from services.chat_style import clean, format_duration, format_offset, format_phone, format_time, plain

CHICAGO = ZoneInfo("America/Chicago")
NOW = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)  # Mon 30 Nov, 14:00 in Chicago


@pytest.mark.parametrize("number, full, shown", [
    ("5550101234", True, "+1 555 010 1234"),
    ("15550101234", True, "+1 555 010 1234"),
    ("+1 (555) 010-1234", True, "+1 555 010 1234"),
    ("+15550101234", False, "…1234"),
    ("+445550101234", True, "+44 555 010 1234"),
    ("00445550101234", True, "+44 555 010 1234"),
    ("+33555010123", True, "+33 555 010 123"),
    ("+3535550109", True, "+353 555 0109"),
    ("555-010-1234 x12", True, "+1 555 010 1234 ext 12"),
    ("+15550101234;ext=7", True, "+1 555 010 1234 ext 7"),
    ("555-010-1234 ext. 12", False, "…1234"),
    ("1001", True, "1001"),
    ("555-0199", True, "555-0199"),
    ("", True, ""),
    (None, True, ""),
    ("anonymous", True, ""),
    ("••••1234", False, "…1234"),
])
def test_format_phone(number, full, shown):
    assert format_phone(number, full=full) == shown


@pytest.mark.parametrize("value, shown", [
    ("2026-11-30T20:32:00+00:00", "14:32"),
    ("2026-11-30T20:32:00", "14:32"),  # Naive values are UTC, as call history stores them.
    (datetime(2026, 11, 29, 20, 32, tzinfo=timezone.utc), "Sun 14:32"),
    ("2026-11-24T20:32:00Z", "Tue 14:32"),
    ("2026-11-23T20:32:00Z", "23 Nov 14:32"),  # A week ago would repeat today's weekday.
    ("2026-11-12T20:32:00Z", "12 Nov 14:32"),
    ("2025-11-12T20:32:00Z", "12 Nov 2025 14:32"),
    ("not a time", ""),
    (None, ""),
])
def test_format_time(value, shown):
    assert format_time(value, CHICAGO, now=NOW) == shown


@pytest.mark.parametrize("seconds, shown", [
    (0, "0 s"), (45, "45 s"), (59.6, "1 min"), (130, "2 min 10 s"), (120, "2 min"),
    (3900, "1 h 05 min"), (7322, "2 h 02 min"), (-1, ""), (None, ""), (float("nan"), ""), (True, ""),
])
def test_format_duration(seconds, shown):
    assert format_duration(seconds) == shown


def test_format_offset():
    assert format_offset(3900) == "3.9 s"
    assert format_offset(125000) == "2 min 5 s"
    assert format_offset(None) == ""


def test_zone_label_names_the_zone_at_that_time():
    assert chat_style.zone_label(CHICAGO, NOW) == "CST"


CORPUS = [
    ("**12 calls** today", "*12 calls* today"),
    ("*12 calls* today", "*12 calls* today"),
    ("# Status\nAll good", "Status\nAll good"),
    ("```\nai_engine ready\n```", "ai_engine ready"),
    ("Use `ai_engine` now", "Use ai_engine now"),
    ("See [Call History](https://example.com/calls)", "See Call History (https://example.com/calls)"),
    ("> quoted line\nanswer", "quoted line\nanswer"),
    ("| Agent | Calls |\n|---|---|\n| Desk | 4 |", "Agent, Calls\nDesk, 4"),
    ("* one\n+ two\n• three\n- four", "- one\n- two\n- three\n- four"),
    ("__done__ and _maybe_ but ai_engine stays", "done and maybe but ai_engine stays"),
    ("Line one\n\n\n\nLine two", "Line one\n\nLine two"),
    ("Top\n---\nBottom", "Top\nBottom"),
    ("1. Open AVA\n2. Pick Calls", "1. Open AVA\n2. Pick Calls"),
    ("2 * 3 = 6", "2 * 3 = 6"),
]


@pytest.mark.parametrize("raw, cleaned", CORPUS)
def test_clean_keeps_the_light_markup_only(raw, cleaned):
    assert clean(raw) == cleaned


def test_plain_removes_the_bold_markers():
    assert plain("**12 calls** today\n- *Desk*: 4") == "12 calls today\n- Desk: 4"
    assert clean(None) == "" and plain(None) == ""


def test_style_states_the_rules_once():
    for phrase in ("first person", "one to three lines", "more", "*bold*", "- ", "_display", "Never use tables"):
        assert phrase in chat_style.STYLE
