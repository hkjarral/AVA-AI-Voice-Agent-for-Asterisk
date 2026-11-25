"""Exercise generated card summaries through both signed feed entry points."""

import json
import re
import sqlite3

import pytest

from .installations import source
from .test_apply import signed
from .test_call_feed_actions import stage
from .test_call_feed_burst import feed
from .test_call_feed_settings import site


@pytest.mark.asyncio
async def test_signed_cards_and_overflow_use_the_whole_redacted_conversation(feed, signed, monkeypatch):
    from assistant import runtime
    from services.chat_report_events import _history_path
    from src.core.assistant_model import _validate

    _, actor, _, clock, seed, _ = feed
    sentence = "The caller lost a blue scarf. AVA arranged collection at the front desk."
    model_text = []
    async def complete(body):
        _validate(body)
        model_text.append(body["messages"][1]["content"])
        if len(model_text) == 2:
            raise TimeoutError()
        return {"provider": "local", "model": "fixture", "message": {"role": "assistant", "content": sentence}}

    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": True, "provider": "local"})
    monkeypatch.setattr(runtime, "_complete", complete)
    turns = [
        {"role": "user", "content": "A blue scarf is missing. <private seed>"},
        {"role": "assistant", "content": "Which scarf? " + "Wool, cotton, and silk. " * 1550},
        {"role": "user", "content": "The lost property desk has the one with a green stripe."},
        {"role": "assistant", "content": "I checked. " * 3020 + "Collection is at the front desk."},
    ]
    assert len(json.dumps(turns)) > 65536
    for i in range(6):
        await seed(i)
    with sqlite3.connect(_history_path()) as db:
        db.execute("UPDATE call_records SET conversation_history=?,call_metadata=?",
                   (json.dumps(turns), json.dumps({"api_key": "<private seed>"})))

    def exchange(operation, **params):
        response = signed("/internal/chat/deliveries", {"channel": "telegram", **source(), "op": operation, **params})
        assert response.status_code == 200
        return response.json()

    for i in range(4):
        handles = [item["handle"] for item in exchange("list")["items"]]
        assert actor.link_id in handles
        receipt = exchange("claim", handle=actor.link_id)["receipt"]
        card = exchange("attempt", receipt=receipt)["card"]
        exchange("finish", receipt=receipt, outcome="sent")
        if i < 3:
            summary = dict(card["fields"])["AI summary"]
            assert summary == ("Summary could not be written. Tap Full summary and transcript." if i == 1 else sentence)
            assert "green stripe" not in str(card) and "<private seed>" not in str(card)
        clock[0] += 15
    assert card["kind"] == "feed_overflow"
    listed = stage(signed, "/call list " + card["buttons"][0]["item_id"], peer=actor.external_id).json()
    command = re.search(r"/call open [0-9a-f]{32}", listed["text"]).group()
    opened = stage(signed, command, peer=actor.external_id).json()["card"]
    assert dict(opened["fields"])["AI summary"] == sentence
    assert len(model_text) == 4
    for text in model_text:
        assert "blue scarf" in text and "green stripe" in text and "front desk" in text
        assert "<private seed>" not in text
