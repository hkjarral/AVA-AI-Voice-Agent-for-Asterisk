"""The chat's fixed commands, as the agent sees them, and the feed menu after an agent reply names /feed."""
from types import SimpleNamespace

import pytest

from services import agent_routing, chat_call_feed, chat_intro

from chat.installations import source

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture
from .test_agent_routing import ready  # noqa: F401


def _person(channel="telegram", group_id=None, content=True, audience="direct"):
    grants = {"calls.read", "calls.content"} if content else {"calls.read"}
    return SimpleNamespace(channel=channel, group_id=group_id, audience=audience, has=grants.__contains__)


def _names(person):
    return [c["command"] for c in chat_intro.commands(person)]


def test_commands_follow_the_channel_and_the_grants(monkeypatch):
    monkeypatch.setattr(chat_call_feed, "settings", lambda actor: object())
    assert _names(_person()) == ["/feed", "privacy", "/remember <text>", "list notes", "forget note <n>", "forget this conversation",
                                 "/call open <id>"]
    assert _names(_person("slack"))[0] == "feed" and "call open <id>" in _names(_person("slack"))
    assert "/call open <id>" not in _names(_person(content=False))
    group = _names(_person(group_id="g1", audience="counts"))
    assert "list notes" not in group and "forget note <n>" not in group and "/call open <id>" not in group
    monkeypatch.setattr(chat_call_feed, "settings", lambda actor: None)
    assert "/feed" not in _names(_person())
    feed = chat_intro.commands(_person())
    assert all(set(item) == {"command", "does"} and item["does"] for item in feed)


def test_context_lists_the_commands_for_this_chat(agent):
    post, turn, _, _ = agent
    commands = post("context", env(turn)).json()["commands"]
    assert commands[0]["command"] == "/feed" and "missed" in commands[0]["does"]
    assert {"privacy", "forget this conversation"} <= {c["command"] for c in commands}


def _dm(text):
    return {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
            "want_receipt": True, "text": text}


@pytest.mark.asyncio
async def test_an_agent_reply_naming_feed_comes_with_the_feed_menu(chat_site, ready, monkeypatch):
    from api import chat_gateway as gateway

    replies = iter(["Say /feed and pick Only missed and failed.", "Say privacy to see what I keep, or /feed to change cards.",
                    "Two calls were missed today."])

    async def route(*args, **kwargs):
        return agent_routing.Item("text", next(replies))
    monkeypatch.setattr(agent_routing, "route", route)
    menu = await gateway.handle_message(_dm("From now on only tell me about missed calls"))
    assert menu["kind"] == "card" and menu["card"]["fields"][0][1] == "Say /feed and pick Only missed and failed."
    assert [b["action"] for b in menu["card"]["buttons"]][:2] == ["feed_every", "feed_missed"]
    # Two commands named, or none: the reply stays text.
    assert (await gateway.handle_message(_dm("What do you keep and can I change cards?")))["kind"] == "text"
    assert (await gateway.handle_message(_dm("Missed calls today?")))["kind"] == "text"


def test_a_bare_word_command_counts_only_when_named_as_a_command(monkeypatch):
    monkeypatch.setattr(chat_call_feed, "settings", lambda actor: object())
    slack = _person("slack")
    for text in ("Say feed and pick Only missed and failed.", "Send “feed” to choose your cards.",
                 "feed lets you pick which cards arrive.", "To change it:\n- feed, then pick a level"):
        assert chat_intro.named_command(slack, text) == "feed", text
    for text in ("Your feed settings decide which cards you get.", "I can't feed that back to you."):
        assert chat_intro.named_command(slack, text) is None, text
    # The slash command on the other chat apps is named wherever it appears.
    assert chat_intro.named_command(_person(), "You can pick a level with /feed.") == "/feed"
