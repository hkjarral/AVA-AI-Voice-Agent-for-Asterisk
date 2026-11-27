# SPDX-License-Identifier: Elastic-2.0
"""Every continuation is separately admitted, delivered and native-bound."""

import pytest
from ava_bot.channels.base import Message, ButtonPress, Card
from ava_bot.runtime import Runtime, MESSAGE, DECIDE
from ava_bot.runtime import _card
from ava_bot.tests.test_runtime import Core, Channel

ID = "a" * 32
HASH = "b" * 64


def page(number, receipt):
    return {
        "kind": "card",
        "receipt": receipt,
        "card": {
            "kind": "call_review_page",
            "fields": [
                ["Review", f"Page {number} of 2"],
                ["Text", "Full instructions"],
            ],
            "buttons": [
                {
                    "label": label,
                    "action": action,
                    "item_id": ID,
                    "version": 1,
                    "hash": HASH,
                }
                for label, action in [
                    ("Next page", "call_page_next"),
                    ("Send again", "call_page_retry"),
                ]
            ],
        },
    }


def test_readonly_page_never_accepts_an_approval_button():
    forged = page(1, "x" * 32)["card"]
    forged["buttons"][0]["action"] = "confirm"
    with pytest.raises(ValueError, match="invalid_call_review_page"):
        _card(forged)


@pytest.mark.asyncio
async def test_all_pages_have_separate_receipts_and_native_ids_before_final_confirmation():
    core = Core()
    core.enabled = True
    baseline = core.post
    seen = []

    async def post(path, payload):
        seen.append((path, payload))
        if path == MESSAGE and payload.get("text") == "long review":
            return page(1, "x" * 32)
        if path == MESSAGE and payload.get("kind") == "delivered":
            if payload["receipt"] in {"x" * 32, "y" * 32, "z" * 32}:
                assert payload.get("native_ref")
            if payload["receipt"] == "x" * 32:
                return {"accepted": True, "next": page(2, "y" * 32)}
            if payload["receipt"] == "y" * 32:
                return {
                    "accepted": True,
                    "next": {
                        "kind": "card",
                        "receipt": "z" * 32,
                        "card": {
                            "kind": "action_review",
                            "fields": [
                                [
                                    "Confirmation",
                                    "You are approving the full text shown in pages 1 to 2",
                                ]
                            ],
                            "buttons": [
                                {
                                    "label": "Confirm",
                                    "action": "confirm",
                                    "item_id": ID,
                                    "version": 1,
                                    "hash": HASH,
                                }
                            ],
                        },
                    },
                }
        if path == DECIDE:
            return {"kind": "text", "text": "Sent again", "receipt": "s" * 32}
        return await baseline(path, payload)

    core.post = post
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        channel = runtime.channel
        await channel.handler(Message("11", "11", None, "long review"))
        assert [value.kind for _, value in channel.sent if isinstance(value, Card)] == [
            "call_review_page",
            "call_review_page",
            "action_review",
        ]
        checks = [
            body["receipt"]
            for path, body in seen
            if path == MESSAGE and body.get("kind") == "check_delivery"
        ]
        assert checks == ["x" * 32, "y" * 32, "z" * 32]
        await channel.handler(
            ButtonPress("11", "11", ID, 1, HASH, action="call_page_retry", reply_to="1")
        )
        assert any(
            path == DECIDE
            and body.get("action") == "call_page_retry"
            and body["native"] == "1"
            for path, body in seen
        )
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_missing_or_budget_held_page_stops_the_chain_without_confirmation():
    core = Core()
    core.enabled = True
    baseline = core.post

    async def post(path, payload):
        if path == MESSAGE and payload.get("text") == "long review":
            return page(1, "x" * 32)
        if (
            path == MESSAGE
            and payload.get("kind") == "delivered"
            and payload["receipt"] == "x" * 32
        ):
            return {"accepted": True, "next": page(2, "y" * 32)}
        if (
            path == MESSAGE
            and payload.get("kind") == "check_delivery"
            and payload["receipt"] == "y" * 32
        ):
            return {"accepted": False}
        return await baseline(path, payload)

    core.post = post
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        channel = runtime.channel
        await channel.handler(Message("11", "11", None, "long review"))
        assert [value.kind for _, value in channel.sent if isinstance(value, Card)] == [
            "call_review_page"
        ]
    finally:
        await runtime.close()
