import pytest
from unittest.mock import AsyncMock

from .installations import source
from .test_authority import site


@pytest.mark.asyncio
async def test_help_and_first_feed_card_describe_only_available_operations(site, monkeypatch):
    from api import chat_gateway
    from services import chat_approval_settings, chat_authority, chat_links

    _, owner = site
    no_model = AsyncMock(side_effect=AssertionError("Capability help should work offline"))
    monkeypatch.setattr(chat_gateway, "ask", no_model)
    body = {**source(), "channel":"telegram", "external_id":"desk", "conversation_id":"desk", "is_group":False}
    async def send(text, **context):
        return await chat_gateway.handle_message({**body, **context, "text":text})

    help_text = (await send("What can you do for me?"))["text"]
    assert "1. " in help_text and "Calls today" in help_text and "System status" in help_text
    assert "approval card" in help_text
    assert "restart" not in help_text and "outbound" not in help_text
    first = await send("/feed welcome")
    assert first["kind"] == "text" and "card" not in first
    assert "1. " not in first["text"] and "approval card" not in first["text"]
    assert "approval card" in (await send("/help"))["text"]
    actor = chat_authority.resolve("telegram", "desk", **source()).on_behalf_of
    chat_approval_settings.configure(False, expected=1, actor=actor)
    assert "approval card" not in (await send("What can you do?"))["text"]
    chat_links.allow_group("telegram","crew",owner=owner.id,audience="call_content")
    group = (await send("What can you do?", is_group=True, conversation_id="crew", group_id="crew"))["text"]
    assert "Calls today" in group and "System status" not in group
    assert "approval card" not in group and "Save a personal note" not in group
    no_model.assert_not_awaited()
