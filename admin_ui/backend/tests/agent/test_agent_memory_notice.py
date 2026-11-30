"""One memory notice with a branch: what applies to the chat's current path."""
from types import SimpleNamespace

import pytest

from services import agent_routing, assistant_models, chat_conversation, chat_intro


def _person(channel="telegram"):
    return SimpleNamespace(channel=channel)


@pytest.mark.parametrize("routed", [False, True])
def test_privacy_describes_the_path_this_chat_takes(monkeypatch, routed):
    monkeypatch.setattr(agent_routing, "available", lambda principal=None: routed)
    text = chat_intro.privacy(_person())
    assert ("working log of each topic for 30 days" in text) is routed
    assert ("last 10 exchanges" in text) and ("for replies it answers itself" in text) is routed
    # The notes sentences and the commands list stay in both variants.
    assert "Core stores personal notes" in text and "3. Send “forget this conversation”" in text
    assert text.endswith("Say /feed to change what I send.")
    assert text.startswith(chat_conversation.memory_notice(agent=routed))


def test_the_core_variant_is_unchanged():
    assert chat_conversation.memory_notice() == chat_conversation.MEMORY_NOTICE
    assert "caller details are never kept there" in chat_conversation.memory_notice(agent=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", [False, True])
async def test_the_browser_preview_follows_the_agent_switch(monkeypatch, switch):
    from services import business_profile
    monkeypatch.setattr(assistant_models, "agent_enabled", lambda: switch)
    monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile())
    viewer = SimpleNamespace(is_admin=False, name="Sam", has=lambda name: False)
    text = await chat_intro.preview(viewer)
    assert ("working log" in text) is switch and ("for a day" in text) is not switch
