"""D137: cards, the first message and notices follow the chat style (voice, bold label, numbers)."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from services import agent_routing, business_profile, call_cards, call_feed_actions, chat_conversation, chat_intro
from .test_call_cards import actor, row

NOTICES = [agent_routing.STILL_WORKING, agent_routing.TIMED_OUT, agent_routing.QUEUED, agent_routing.QUEUE_FULL,
           agent_routing.DROPPED, agent_routing.CARD_LATE, chat_conversation.memory_notice(),
           chat_conversation.memory_notice(agent=True), chat_intro.CLOSING]


@pytest.fixture
def chicago(monkeypatch):
    monkeypatch.setattr(business_profile, "report_zone", lambda: (ZoneInfo("America/Chicago"), "America/Chicago", False))


def _card(record, viewer):
    return call_cards.build_card(record, viewer, zone="UTC")


def test_card_snapshot_for_a_call_content_viewer(chicago):
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=3)
    card = _card(row(start_time=start, end_time=start, duration_seconds=130, called_number="+15550100199"), actor())
    assert card["fields"] == [
        ["Call", "Call finished"],
        ["Time", start.astimezone(ZoneInfo("America/Chicago")).strftime("%H:%M")],  # Business zone set: not named.
        ["Caller", "*Mina Hale · +1 555 010 0200*"],
        ["Agent", "front-desk"],
        ["Duration", "2 min 10 s"],
        ["Recorded outcome", card["fields"][5][1]],
        ["AI summary", call_cards.Guidance.TRANSCRIPT],
    ]


def test_card_snapshot_without_call_content_and_for_counts(chicago):
    viewer = actor(caps=frozenset({"calls.read"}))
    fields = dict(_card(row(), viewer)["fields"])
    assert set(fields) == {"Call", "Time", "Agent", "Duration", "Recorded outcome"}
    assert fields["Duration"] == "1 min 5 s" and "Caller" not in fields
    assert _card(row(), actor(audience="counts"))["fields"] == [["Calls", "1 call"]]


def test_open_again_only_where_buttons_are_missing(monkeypatch):
    monkeypatch.setattr(call_feed_actions, "bind_reference", lambda *a, **k: "a" * 32)
    for channel, expected in (("telegram", False), ("slack", False), ("whatsapp", True)):
        person = SimpleNamespace(channel=channel, audience="direct", has=lambda name: True)
        card = call_feed_actions.for_delivery(None, person, {"fields": [["Call", "Call finished"]], "_record_id": "r1"},
                                              None, 0)
        assert any(label == "Open again" for label, _ in card["fields"]) is expected
        assert card["buttons"]  # The buttons still carry the actions.


@pytest.mark.parametrize("text", NOTICES)
def test_fixed_texts_are_in_the_voice(text):
    assert "Note:" not in text and "Please" not in text and "sorry" not in text.lower()
    assert not text.startswith(("AVA keeps", "Core stores", "A confirmation"))


def test_intro_bolds_the_one_figure():
    assert chat_intro.today_line(5, {"handled": 4, "missed": 1, "failed": 0}) == (
        "Today so far: *5 calls*, 4 answered, 1 missed.")
