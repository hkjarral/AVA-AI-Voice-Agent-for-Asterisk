# SPDX-License-Identifier: Elastic-2.0
"""Run this suite for each registered transport using its local, scripted peer."""

import asyncio
import pytest
from ava_bot.channels.base import Button, ButtonPress, Capabilities, Card, Message, send_reply
from ava_bot.channels.fake import FakePeer
from ava_bot.channels.registry import CHANNELS
from ava_bot.tests.telegram_contract import telegram_harness
from ava_bot.tests.slack_contract import slack_harness
from ava_bot.tests.evolution_contract import evolution_harness


def fake_harness(clock):
    peer = FakePeer()
    channel = CHANNELS["fake"](peer=peer, clock=lambda: clock[0], sleep=peer.sleep)
    return channel, peer


# A real-channel case returns its actual adapter and a local native-protocol driver.
HARNESSES = {"fake": fake_harness, "telegram": telegram_harness, "slack": slack_harness, "whatsapp": evolution_harness}


def native_room(channel, number):
    if channel.name == "whatsapp":
        return number.lstrip("-") + ("@g.us" if number.startswith("-") else "@s.whatsapp.net")
    if channel.name != "slack":
        return number
    return "C" + number[1:] if number.startswith("-") else "D" + number


def native_message(channel, user, room, group, text, reply=None):
    if channel.name == "whatsapp":
        jid = native_room(channel, room)
        return Message(jid, jid, jid if group else None, text, reply, occurred_at=100)
    if channel.name == "slack":
        return Message("U" + user, native_room(channel, room),
                       native_room(channel, group) if group else None, text)
    return Message(user, room, group, text, reply)



@pytest.fixture(params=HARNESSES)
def harness(request):
    clock = [100.0]
    channel, peer = HARNESSES[request.param](clock)
    return channel, peer, clock


async def until(condition):
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0)


async def test_delivery_filters_acknowledgement_and_exact_button_binding(harness):
    channel, peer, clock = harness
    message = native_message(channel, "1001", "2001", None, "hello", "42")
    action = "pick_contact" if channel.name == "whatsapp" else "apply"
    received = []

    async def work(event):
        expected_id = "msg" if isinstance(event, Message) else "click"
        if channel.name == "telegram":
            assert expected_id not in peer.acks, "Telegram keeps its offset until terminal handling"
        else:
            assert expected_id in peer.acks, "early-ACK transports acknowledge before dispatch"
        received.append((event, expected_id))

    await channel.start(work)
    try:
        await until(lambda: channel.health().state == "ready")
        sent = await channel.send_card(message.conversation, Card("review", (("Status","pending"),),
                                (Button("Apply", action, "proposal-3", 7, "a" * 64),)))
        press = ButtonPress(message.user, message.conversation, "proposal-3", 7, "a" * 64,
                            action=action, reply_to=sent.id if channel.name in {"slack", "telegram"} else None)
        for key, t, bot, event in [
            ("old", 99, False, message),
            ("bot", 100, True, message),
            ("msg", 100, False, message),
            ("msg", 100, False, message),
            ("click", 100, False, press),
        ]:
            peer.offer(key, t, bot, event)
        await until(lambda: len(peer.acks) == (4 if channel.name == "telegram" else 5) and len(received) == 2)
        assert received == [(message, "msg"), (press, "click")]
        assert channel.health().state == "ready"
    finally:
        await channel.stop()
    assert channel.health().state == "stopped"
    await channel.stop()


async def test_reconnect_reports_safe_error_and_retains_dedupe(harness):
    channel, peer, clock = harness
    peer.fail_connections(3, "private-token-example")
    received = []

    async def work(event):
        received.append(event)

    await channel.start(work)
    try:
        for expected in [1, 2, 4]:
            await until(lambda: len(peer.delays) > 0 and peer.delays[-1] == expected)
            assert channel.health().state == "reconnecting"
            assert channel.health().last_error == "connection_failed"
            assert "private-token-example" not in repr(channel.health())
            peer.retry()
        await until(lambda: channel.health().state == "ready")
        event = native_message(channel, "1002", "2002", None, "text")
        peer.offer("id", 100, False, event)
        await until(lambda: len(received) == 1)
        peer.disconnect()
        await until(lambda: channel.health().state == "reconnecting")
        peer.retry()
        peer.offer("id", 100, False, event)
        await until(lambda: peer.acks == (["id"] if channel.name == "telegram" else ["id", "id"]))
        assert received == [event]
    finally:
        await channel.stop()
    assert peer.connected is False


async def test_send_refs_cards_edits_and_capability_fallbacks(harness):
    channel, peer, clock = harness
    await channel.start(lambda event: asyncio.sleep(0))
    try:
        await until(lambda: channel.health().state == "ready")
        room = native_room(channel, "2004")
        action = "pick_contact" if channel.name == "whatsapp" else "apply"
        card = Card("review", (("Status", "ready"),), (Button("Apply", action, "p", 2, "b" * 64),))
        sent = await send_reply(channel, room, card)
        assert sent.conversation == room and sent.id
        if channel.capabilities.buttons:
            if channel.name == "telegram":
                assert peer.messages[-1]["text"] == "Status: ready"
                assert peer.messages[-1]["reply_markup"]["inline_keyboard"][0][0]["text"] == "Apply"
            elif channel.name == "slack":
                assert peer.messages[-1]["blocks"][-1]["elements"][0]["action_id"] == action
            else:
                assert peer.sent[-1][1] == card
        else:
            assert "1. Apply" in peer.sent[-1][1]
        edited = await send_reply(channel, room, "updated", replace=sent)
        if channel.capabilities.edit_message:
            assert edited == sent and peer.edits[-1] == (sent, "updated")
        else:
            assert edited != sent and peer.sent[-1][1] == "updated"
        sent_count, edit_count = len(peer.sent), len(peer.edits)
        channel.capabilities = Capabilities(
            buttons=False, proactive=False, groups=False, edit_message=False
        )
        ref = await send_reply(channel, room, card, replace=sent)
        assert ref != sent and "1. Apply" in peer.sent[-1][1]
        assert "Status: ready" in peer.sent[-1][1]
        for opts in [{"group": "2001"}, {"proactive": True}]:
            with pytest.raises(ValueError):
                await send_reply(channel, room, "restricted", **opts)
        with pytest.raises(ValueError):
            await send_reply(channel, "elsewhere", "edited", replace=sent)
        assert len(peer.sent) == sent_count + 1 and len(peer.edits) == edit_count
    finally:
        await channel.stop()


async def test_stop_cancels_backoff_and_reactivation_rejects_old_deliveries(harness):
    channel, peer, clock = harness
    peer.fail_connections(1, "closed")
    received = []

    async def handle(e):
        received.append(e)

    await channel.start(handle)
    await until(lambda: peer.delays)
    await asyncio.wait_for(channel.stop(), 1)
    clock[0] = 120
    await channel.start(handle)
    try:
        peer.offer("old", 105, False, native_message(channel, "1003", "2003", None, "past"))
        peer.offer("new", 120, False, native_message(channel, "1003", "2003", None, "new"))
        await until(lambda: len(peer.acks) == 2 and received)
        assert [e.text for e in received] == ["new"]
    finally:
        await channel.stop()


async def test_native_ack_order_preserves_telegram_cutoff_and_early_ack_transports(harness):
    channel, peer, clock = harness
    slow = asyncio.Event()
    entered = asyncio.Event()
    rendered = []

    async def work(event):
        if event.text == "slow":
            entered.set()
            await slow.wait()
        rendered.append(event.text)

    await channel.start(work)
    try:
        peer.offer("1", 100, False, native_message(channel, "1003", "2002", None, "slow"))
        await asyncio.wait_for(entered.wait(), 1)
        peer.offer("2", 100, False, native_message(channel, "1003", "2002", None, "next"))
        peer.offer("2", 100, False, native_message(channel, "1003", "2002", None, "next"))
        if channel.name == "telegram":
            assert not peer.acks  # A later cumulative offset cannot acknowledge the pending update.
        else:
            await until(lambda: peer.acks == ["1", "2", "2"])
        assert not rendered
        slow.set()
        await until(lambda: rendered == ["slow", "next"] and peer.acks == (["1", "2"] if channel.name == "telegram" else ["1", "2", "2"]))
    finally:
        slow.set()
        await channel.stop()


async def test_group_and_handler_health(harness, caplog):
    channel, peer, clock = harness
    received = []

    async def work(event):
        received.append(event)
        if event.text == "failure":
            raise RuntimeError("synthetic private text")

    await channel.start(work)
    try:
        channel.capabilities = Capabilities(
            buttons=True, proactive=True, groups=False, edit_message=True
        )
        peer.offer("group", 100, False, native_message(channel, "1003", "-333", "-333", "ignored"))
        peer.offer("work", 100, False, native_message(channel, "1003", "2001", None, "failure"))
        await until(lambda: channel.health().state == "degraded")
        assert [m.text for m in received] == ["failure"]
        assert channel.health().last_error == "handler_failed:RuntimeError"
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1 and warnings[0].endswith("failed: RuntimeError")
        assert "synthetic" not in warnings[0] and "2001" not in warnings[0]
        peer.offer("next", 100, False, native_message(channel, "1003", "2001", None, "good"))
        await until(lambda: channel.health().state == "ready")
    finally:
        await channel.stop()


def test_named_channel_registration_has_no_transport_side_effects():
    assert set(HARNESSES) == set(CHANNELS)
    from ava_bot.channels.base import register_channel
    from unittest.mock import patch

    with patch("socket.socket", side_effect=AssertionError("offline only")):
        instance = CHANNELS["fake"]()
        assert instance.health().state == "stopped"
        with pytest.raises(ValueError, match="duplicate_channel_name"):
            register_channel(type(instance))
