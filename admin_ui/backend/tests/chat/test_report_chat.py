from unittest.mock import AsyncMock
import pytest
from .test_authority import site
from .installations import source


@pytest.mark.asyncio
async def test_personal_report_commands_create_list_pause_resume_and_cancel_without_model(site, monkeypatch):
    from api import chat_gateway as gateway
    from services import chat_subscriptions as subscriptions
    monkeypatch.setenv("TZ","America/Los_Angeles")
    monkeypatch.setattr(gateway,"ask", AsyncMock(side_effect=AssertionError("unexpected model")))
    data = {**source(),"channel":"telegram","external_id":"desk","conversation_id":"desk","is_group":False}
    async def say(text):
        return (await gateway.handle_message({**data,"text":text}))["text"]
    assert "18:00" in await say("Send me the day's summary at 6pm on weekdays")
    row, = subscriptions.mine(site[1].id)
    assert row["weekdays"] == [0,1,2,3,4]
    handle = row["handle"]
    assert handle in await say("/reports")
    assert "paused" in (await say("/reports pause "+handle)).lower()
    assert subscriptions.mine(site[1].id)[0]["paused"]
    assert "resumed" in (await say("/reports resume "+handle)).lower()
    assert "cancelled" in (await say("/reports cancel "+handle)).lower()
    assert not subscriptions.mine(site[1].id)


@pytest.mark.asyncio
async def test_group_cannot_enumerate_or_mutate_a_private_report(site,monkeypatch):
    from api import chat_gateway as gateway
    from services import chat_links, chat_subscriptions as subs
    owner = site[1].id
    link = chat_links.list_links(owner)[0]["id"]
    handle = subs.subscribe(owner,subs.ReportInput(link_id=link,weekdays=[0],local_time="10:00"))["handle"]
    chat_links.allow_group("telegram","room",owner=owner)
    data = {**source(),"channel":"telegram","external_id":"desk","conversation_id":"room","is_group":True,"group_id":"room"}
    monkeypatch.setattr(gateway,"ask",AsyncMock(side_effect=AssertionError("unexpected model")))
    for text in ("/reports","/reports cancel "+handle):
        result = await gateway.handle_message({**data,"text":text})
        assert handle not in result["text"]
    assert subs.mine(owner)[0]["handle"] == handle
