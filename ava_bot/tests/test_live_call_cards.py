# SPDX-License-Identifier: Elastic-2.0
"""Live call cards: one-liners from Core, edited in place, then replaced by the final card."""

import pytest

from ava_bot.channels.base import Capabilities, SentRef
from ava_bot.core_client import CoreRejected
from ava_bot.scheduler import LIVE_PATH, PATH, DeliveryScheduler

from ava_bot.tests.test_scheduler import AUTH, RECEIPT, Core

ITEM = "b" * 32


class LiveCore(Core):
    def __init__(self, items):
        super().__init__()
        self.items = items
        self.live = []
        self.state = "none"

    async def post(self, path, body):
        if path == PATH:
            return await super().post(path, body)
        assert path == LIVE_PATH
        self.live.append(dict(body))
        if body["op"] == "list":
            items, self.items = self.items, []
            return {"items": items}
        return {"state": "sent"}


class Channel:
    def __init__(self, name="telegram", *, edit=True):
        self.name = name
        self.capabilities = Capabilities(True, True, name != "whatsapp", edit)
        self.mode = "WHATSAPP-BAILEYS"
        self.calls = []
        self.edit_error = None

    async def open_direct(self, user):
        return "D1234"

    async def send_text(self, room, text):
        self.calls.append(("text", room, text))
        return SentRef(room, str(len(self.calls)))

    async def send_card(self, room, card):
        self.calls.append(("card", room, card.kind))
        return SentRef(room, str(len(self.calls)))

    async def edit(self, ref, value):
        self.calls.append(("edit", ref.conversation, ref.id, value if isinstance(value, str) else value.kind))
        if self.edit_error:
            raise self.edit_error
        return ref


def _item(text, **extra):
    return {"item": ITEM, "destination": "9876", "destination_kind": "direct", "text": text, **extra}


async def live(core, channel, scheduler=None):
    await (scheduler or DeliveryScheduler(core)).poll_live(
        channel, {**AUTH, "channel": channel.name}, current=lambda: True, licensed=lambda: True)


async def test_one_liner_is_sent_then_edited_and_the_written_message_is_reported():
    core, channel = LiveCore([_item("📞 Ringing · A caller")]), Channel()
    await live(core, channel)
    assert channel.calls == [("text", "9876", "📞 Ringing · A caller")]
    assert core.live[-1] == {**AUTH, "op": "sent", "item": ITEM, "conversation": "9876", "id": "1"}
    core.items = [_item("📞 14:05 · A caller · AVA answering", replace={"conversation": "9876", "id": "1"})]
    await live(core, channel)
    assert channel.calls[-1] == ("edit", "9876", "1", "📞 14:05 · A caller · AVA answering")


async def test_failed_edit_sends_a_new_message_and_foreign_refs_are_never_edited():
    core, channel = LiveCore([_item("📞 answering", replace={"conversation": "9876", "id": "5"})]), Channel()
    channel.edit_error = ValueError("message to edit not found")
    await live(core, channel)
    assert [call[0] for call in channel.calls] == ["edit", "text"]
    core.items = [_item("📞 answering", replace={"conversation": "1111", "id": "5"})]
    await live(core, channel)
    assert channel.calls[-1][0] == "text"


async def test_slack_writes_in_the_direct_conversation():
    core, channel = LiveCore([_item("📞 Ringing", destination="U12345")]), Channel("slack")
    await live(core, channel)
    assert channel.calls == [("text", "D1234", "📞 Ringing")]
    assert core.live[-1]["conversation"] == "D1234"


async def test_older_core_without_the_lane_is_left_alone_for_a_while():
    class Old(LiveCore):
        async def post(self, path, body):
            if path == LIVE_PATH:
                self.live.append(body)
                raise CoreRejected()
            return await super().post(path, body)

    core, channel = Old([]), Channel()
    scheduler = DeliveryScheduler(core, clock=lambda: 0)
    await live(core, channel, scheduler)
    await live(core, channel, scheduler)
    assert len(core.live) == 1 and not channel.calls


@pytest.mark.parametrize("bad", [{"text": ""}, {"text": "x" * 600}, {"destination_kind": "group"}, {"item": "bad"}])
async def test_malformed_items_are_skipped(bad):
    core, channel = LiveCore([{**_item("📞 Ringing"), **bad}]), Channel()
    await live(core, channel)
    assert not channel.calls


async def test_final_card_edits_the_live_card_where_the_channel_can_edit():
    core, channel = Core(), Channel()
    core.state = "due"
    core.attempt = {"receipt": RECEIPT, "destination_kind": "direct", "destination": "9876", "mode": "text",
                    "card": {"kind": "call_feed", "fields": [["Call", "Call finished"]], "buttons": []},
                    "replace": {"conversation": "9876", "id": "1"}}
    await DeliveryScheduler(core).poll(channel, {**AUTH}, current=lambda: True, licensed=lambda: True)
    assert channel.calls == [("edit", "9876", "1", "call_feed")]
    assert core.state == "sent"
    whatsapp = Channel("whatsapp", edit=False)
    core = Core()
    core.attempt = {**core.attempt, "card": {"kind": "call_feed", "fields": [["Call", "Call finished"]],
                                             "buttons": []}, "text": None,
                    "destination": "15550100", "replace": {"conversation": "15550100@s.whatsapp.net", "id": "1"}}
    core.attempt.pop("text")
    await DeliveryScheduler(core).poll(whatsapp, {**AUTH, "channel": "whatsapp"},
                                       current=lambda: True, licensed=lambda: True)
    assert whatsapp.calls == [("card", "15550100@s.whatsapp.net", "call_feed")]


def test_the_live_lane_is_a_signed_path():
    from ava_bot import pairing

    assert LIVE_PATH in pairing.PATHS
