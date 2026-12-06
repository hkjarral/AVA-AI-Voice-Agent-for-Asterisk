"""The AVA Bot's first message: plain text, no card, no numbered list."""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import business_profile, chat_intro
from services.chat_conversation import MEMORY_NOTICE

from .installations import source
from .test_call_feed_settings import link, site

CLOSING = "What would you like to know first? Calls, trunks, settings, anything in your own words."


def actor(channel="telegram", name="jane.doe", capabilities=("calls.read",)):
    return SimpleNamespace(channel=channel, on_behalf_of=SimpleNamespace(name=name),
                           has=lambda capability: capability in capabilities)


@pytest.fixture
def profile(monkeypatch):
    def use(**fields):
        monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(**fields))
    use(bot_name="Max", business_name="Tahoe Tram")
    return use


@pytest.fixture
def feed(monkeypatch):
    def use(level):
        monkeypatch.setattr(chat_intro.chat_call_feed, "settings",
                            lambda principal: SimpleNamespace(level=level) if level else None)
    use("every_call")
    return use


@pytest.fixture
def calls(monkeypatch):
    def use(total, **outcomes):
        tool = AsyncMock(return_value={"total": total})
        monkeypatch.setattr(chat_intro.dispatcher, "call_tool", tool)
        monkeypatch.setattr(chat_intro, "_outcomes", lambda start: Counter(outcomes))
        return tool
    return use


@pytest.mark.asyncio
async def test_full_profile_with_calls(profile, feed, calls):
    tool = calls(12, handled=9, missed=2, failed=1, unknown=0)
    principal = actor()
    assert await chat_intro.intro(principal) == (
        "Hi Jane, I’m Max. I look after the phones for Tahoe Tram.\n"
        "Today so far: *12 calls*, 9 answered, 2 missed, 1 failed.\n"
        "I’ll send you a short note when a call ends. Say /feed to change that, or privacy to see what I keep.\n"
        + CLOSING)
    tool.assert_awaited_once_with(principal, "call_stats", {"period": "today"})


@pytest.mark.asyncio
@pytest.mark.parametrize("fields,name,first", [
    ({"bot_name": "Max", "business_name": "Tahoe Tram"}, "", "Hi, I’m Max. I look after the phones for Tahoe Tram."),
    ({"bot_name": "Max"}, "Jane Doe", "Hi Jane, I’m Max. I look after your phones."),
    ({}, "", "Hi, I’m AVA. I look after your phones."),
])
async def test_first_line_variants(profile, feed, calls, fields, name, first):
    profile(**fields)
    calls(0)
    text = await chat_intro.intro(actor(name=name))
    assert text.split("\n")[0] == first


@pytest.mark.asyncio
@pytest.mark.parametrize("total,outcomes,line", [
    (0, {}, "No calls yet today, I’m listening."),
    (1, {"handled": 1}, "Today so far: *1 call*, 1 answered, 0 missed."),
    (3, {"handled": 1, "missed": 2}, "Today so far: *3 calls*, 1 answered, 2 missed."),
    (4, {"handled": 1, "missed": 1, "failed": 2}, "Today so far: *4 calls*, 1 answered, 1 missed, 2 failed."),
])
async def test_today_line(profile, feed, calls, total, outcomes, line):
    calls(total, **outcomes)
    assert (await chat_intro.intro(actor())).split("\n")[1] == line


@pytest.mark.asyncio
async def test_today_line_is_omitted_without_permission_or_when_unreadable(profile, feed, calls, monkeypatch):
    tool = calls(5, handled=5)
    assert len((await chat_intro.intro(actor(capabilities=()))).split("\n")) == 3
    tool.assert_not_awaited()
    monkeypatch.setattr(chat_intro.dispatcher, "call_tool",
                        AsyncMock(side_effect=chat_intro.ToolError("forbidden")))
    assert len((await chat_intro.intro(actor())).split("\n")) == 3
    calls(5)
    monkeypatch.setattr(chat_intro, "_outcomes", lambda start: None)
    assert len((await chat_intro.intro(actor())).split("\n")) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("level,line", [
    ("every_call", "I’ll send you a short note when a call ends."),
    ("missed_failed", "I’ll send you a note about missed and failed calls."),
    ("digest_only", "I’ll send you a daily digest."),
])
@pytest.mark.parametrize("channel,command", [("telegram", "/feed"), ("whatsapp", "/feed"), ("slack", "feed")])
async def test_feed_line_follows_level_and_channel(profile, feed, calls, level, line, channel, command):
    feed(level)
    calls(0)
    lines = (await chat_intro.intro(actor(channel=channel))).split("\n")
    assert lines[2] == f"{line} Say {command} to change that, or privacy to see what I keep."
    assert lines[3] == CLOSING


@pytest.mark.asyncio
async def test_viewer_without_calls_read_on_slack(profile, feed):
    feed(None)
    assert await chat_intro.intro(actor(channel="slack", name="sam", capabilities=())) == (
        "Hi Sam, I’m Max. I look after the phones for Tahoe Tram.\n"
        "I keep this conversation for a day; say privacy for details.\n" + CLOSING)


@pytest.mark.asyncio
async def test_link_welcome_hello_and_privacy_through_the_gateway(site, monkeypatch):
    from api import chat_gateway

    store, admin, _ = site
    monkeypatch.setattr(chat_gateway, "ask", AsyncMock(side_effect=AssertionError("reached model")))
    monkeypatch.setattr(chat_intro, "_today", AsyncMock(return_value="No calls yet today, I’m listening."))
    for channel, peer, room, command in (("telegram", "desk", "desk", "/feed"), ("slack", "UDESK", "DDESK", "feed")):
        link(admin, channel, peer)
        payload = {"channel": channel, "external_id": peer, "conversation_id": room, "is_group": False,
                   "want_receipt": True, **source(channel)}

        async def send(text):
            return await chat_gateway.handle_message({**payload, "text": text})

        welcome = await send("/feed welcome")
        assert welcome["kind"] == "text" and "card" not in welcome and "receipt" in welcome
        assert "1. " not in welcome["text"] and MEMORY_NOTICE not in welcome["text"]
        assert "\nNo calls yet today, I’m listening.\n" in welcome["text"]
        assert f"Say {command} to change that, or privacy to see what I keep." in welcome["text"]
        assert welcome["text"].endswith(CLOSING)
        for greeting in ("hello", "Hi", "hey"):
            assert (await send(greeting))["text"] == welcome["text"]
        for word in ("privacy", "Privacy", "/privacy"):
            assert (await send(word))["text"] == f"{MEMORY_NOTICE}\nSay {command} to change what I send."
        assert (await send("feed"))["card"]["kind"] == "feed_settings"
        assert "1. " in (await send("/help"))["text"]
