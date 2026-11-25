from unittest.mock import AsyncMock
import pytest
from .test_apply import signed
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


@pytest.mark.asyncio
@pytest.mark.parametrize("text, weekdays, time", [
    ("every weekday at 6pm", [0, 1, 2, 3, 4], "18:00"),
    ("Send me the daily summary every Tuesday at 18:00", [1], "18:00"),
    ("Send me a daily report at 6 every day", [0, 1, 2, 3, 4, 5, 6], "06:00"),
    ("every Sunday at 6 pm", [6], "18:00"),
])
async def test_deterministic_schedule_accepts_natural_word_order(site, monkeypatch, text, weekdays, time):
    from api import chat_gateway as gateway
    from services import chat_subscriptions as subs

    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("unexpected model")))
    payload = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk",
               "is_group": False, "text": text}
    reply = await gateway.handle_message(payload)
    assert time in reply["text"]
    row, = subs.mine(site[1].id)
    assert row["weekdays"] == weekdays and row["local_time"] == time


def test_real_signed_counts_group_after_call_delivery_hides_private_content(site, signed, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import json
    import sqlite3

    from services import chat_links, chat_subscriptions
    from src.core.call_history import CallHistoryStore

    _, owner = site
    path = tmp_path / "calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    clock = [1700000000]
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: clock[0])
    CallHistoryStore(str(path))
    link_id = chat_links.list_links(owner.id)[0]["id"]
    chat_links.allow_group("telegram", "-2244", owner=owner.id, audience="counts")
    report = chat_subscriptions.ReportInput(link_id=link_id, group_id="-2244", kind="after_call")
    handle = chat_subscriptions.subscribe(owner.id, report)["handle"]

    clock[0] += 10
    timestamp = datetime.fromtimestamp(clock[0], timezone.utc).isoformat()
    canary = "Private synthetic topic"
    with sqlite3.connect(path) as db:
        db.execute(
            """INSERT INTO call_records(id,call_id,start_time,end_time,caller_name,conversation_history)
               VALUES(?,?,?,?,?,?)""",
            ("fixture", "fixture", timestamp, timestamp, "Private synthetic caller",
             json.dumps([{"role": "user", "content": canary}])),
        )
    clock[0] += 2

    def exchange(op, **fields):
        response = signed("/internal/chat/deliveries", {"channel": "telegram", **source(), "op": op, **fields})
        assert response.status_code == 200
        return response.json()

    assert any(item["handle"] == handle for item in exchange("list")["items"])
    result = exchange("claim", handle=handle)
    receipt = result["receipt"]
    for response in (result, exchange("attempt", receipt=receipt)):
        assert response["destination_kind"] == "group"
        assert response["destination"] == "-2244"
        assert response["text"].startswith("1 call finished.")
        assert "Private synthetic" not in repr(response)
    assert exchange("finish", receipt=receipt, outcome="sent") == {"state": "sent"}
