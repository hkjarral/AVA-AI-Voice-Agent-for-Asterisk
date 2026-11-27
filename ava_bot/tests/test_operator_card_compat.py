# SPDX-License-Identifier: Elastic-2.0
"""Old/new presentation contracts on each fake transport; no provider I/O."""

import hashlib
import pytest
from ava_bot.runtime import Runtime, MESSAGE
from ava_bot.channels.base import Message, SentRef
from ava_bot.channels.feed import operator_buttons, command_for
from ava_bot.scheduler import DeliveryScheduler
from ava_bot.tests.test_multi_runtime import Core as RuntimeCore, Builder
from ava_bot.tests.test_scheduler import Core, Channel, AUTH


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [False, True])
async def test_old_or_new_core_preserves_all_transport_message_contracts(advertised):
    core = RuntimeCore()
    baseline = core.post

    async def post(path, body):
        if path == MESSAGE and not advertised:
            assert "operator_buttons" not in body
        result = await baseline(path, body)
        if body.get("op") == "handshake" and advertised:
            result["features"] = ["operator_alert_buttons_v1"]
        return result

    core.post = post
    b = Builder()
    runtime = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        clock=lambda: 100,
    )
    await runtime.refresh()
    try:
        for native in b.adapters.values():
            await native.connect()
        for channel, user, room in [
            ("telegram", "123", "123"),
            ("slack", "U222", "D123"),
            ("whatsapp", "111@s.whatsapp.net", "111@s.whatsapp.net"),
        ]:
            await b.adapters[channel].handler(Message(user, room, None, "hello"))
        messages = [
            body for path, body in core.posts if path == MESSAGE and "text" in body
        ]
        assert {body["channel"] for body in messages} == {
            "telegram",
            "slack",
            "whatsapp",
        }
        assert all(("operator_buttons" in body) == advertised for body in messages)
        if advertised:
            assert all(
                body["operator_buttons"] == operator_buttons() for body in messages
            )
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_name", ["telegram", "slack", "whatsapp"])
@pytest.mark.parametrize(
    "action", ["alert_restart", "wait_details", "call_alert_details"]
)
@pytest.mark.parametrize("new_bot", [False, True])
async def test_operator_offer_old_bot_text_new_bot_known_buttons(
    channel_name, action, new_bot
):
    core = Core()
    channel = Channel(channel_name)
    target = {
        "telegram": "123",
        "slack": "U123",
        "whatsapp": "15555550123@s.whatsapp.net",
    }[channel_name]
    core.claim["destination"] = target
    baseline = core.post

    async def post(path, body):
        result = await baseline(path, body)
        if body.get("op") == "attempt":
            result["destination"] = target
            if action in body.get("operator_buttons", []):
                result.pop("text", None)
                token = "a" * 32
                result["card"] = {
                    "kind": "operator_alert",
                    "fields": [["Notice", "Generic recorded notice"]],
                    "buttons": [
                        {
                            "action": action,
                            "label": "View or review",
                            "item_id": token,
                            "version": 1,
                            "hash": hashlib.sha256(
                                (action + ":" + token).encode()
                            ).hexdigest(),
                        }
                    ],
                }
            else:
                result["text"] = "Generic recorded notice"
        return result

    core.post = post

    async def send_card(room, card):
        channel.calls.append(("card", room, card))
        return SentRef(room, "42")

    channel.send_card = send_card
    await DeliveryScheduler(core).poll(
        channel,
        {**AUTH, "channel": channel_name},
        current=lambda: True,
        licensed=lambda: True,
        **({"operator_buttons": operator_buttons()} if new_bot else {})
    )
    delivered = [item for item in channel.calls if item[0] in {"text", "card"}]
    assert len(delivered) == 1 and delivered[0][0] == ("card" if new_bot else "text")
    if new_bot:
        command = command_for(delivered[0][2].buttons[0])
        assert command.startswith(
            "/call details "
            if action == "call_alert_details"
            else (
                "/waitdetails " if action == "wait_details" else "/alertreview restart "
            )
        )
