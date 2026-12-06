# SPDX-License-Identifier: Elastic-2.0
"""Typing while Core names a chat as working, and one progress message the answer replaces."""

import pytest

from ava_bot.channels.base import Message, SentRef
from ava_bot.channels.evolution import BAILEYS, CLOUD, EvolutionPeer
from ava_bot.runtime import Runtime
from ava_bot.scheduler import TYPING_EVERY, TYPING_LIMIT, DeliveryScheduler
from ava_bot.tests import test_runtime
from ava_bot.tests.test_scheduler import AUTH, Channel, Core


class Typist(Channel):
    def __init__(self, name="telegram"):
        super().__init__(name)
        self.typed = []
        self.edits = []

    async def typing(self, chat):
        self.typed.append(chat)

    async def edit(self, ref, value):
        self.edits.append((ref, value))
        return ref


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def tick(scheduler, core, channel):
    await scheduler.poll(channel, {**AUTH, "channel": channel.name}, current=lambda: True, licensed=lambda: True)


def working_core(chat="9876"):
    core = Core()
    core.state = "sent"  # nothing to deliver
    listed = core.post

    async def post(path, body):
        result = await listed(path, body)
        if body["op"] == "list" and core.working is not None:
            result["working"] = core.working
        return result
    core.post = post
    core.working = [{"channel": "telegram", "chat_id": chat, "since": 1}]
    return core


async def test_typing_follows_the_working_list_and_stops_after_220_seconds():
    clock, channel = Clock(), Typist()
    core, scheduler = working_core(), DeliveryScheduler(None, clock=clock)
    scheduler.core = core
    await tick(scheduler, core, channel)
    await scheduler.typing(channel)
    assert channel.typed == ["9876"]
    clock.now += TYPING_LIMIT + 1
    await tick(scheduler, core, channel)
    await scheduler.typing(channel)
    assert channel.typed == ["9876"], "no typing past 220 seconds"
    core.working = [{"channel": "telegram", "chat_id": "1234", "since": 1}, {"channel": "slack", "chat_id": "U1"},
                    {"channel": "telegram", "chat_id": 5}, "bad"]
    await tick(scheduler, core, channel)
    await scheduler.typing(channel)
    assert channel.typed == ["9876", "1234"]
    core.working = None
    await tick(scheduler, core, channel)
    assert not scheduler.busy("telegram")


async def test_typing_repeats_every_four_seconds_until_the_reply():
    clock, channel = Clock(), Typist()
    core, scheduler = working_core(), DeliveryScheduler(None, clock=clock)
    scheduler.core = core
    await tick(scheduler, core, channel)
    delays = []

    async def sleep(seconds):
        delays.append(seconds)
        clock.now += seconds
        if len(delays) == 3:
            scheduler.working.stop("telegram", "9876")

    await scheduler.keep_typing(channel, lambda: True, owned=lambda: len(delays) < 5, sleep=sleep)
    assert channel.typed == ["9876"] * 3 and delays[:3] == [TYPING_EVERY] * 3


async def test_a_typing_failure_is_ignored():
    channel = Typist()

    async def broken(chat):
        raise ConnectionError()
    channel.typing = broken
    core, scheduler = working_core(), DeliveryScheduler(None)
    scheduler.core = core
    await tick(scheduler, core, channel)
    await scheduler.typing(channel)


async def test_progress_is_one_message_edited_in_place_then_replaced_by_the_answer():
    channel, core = Typist(), Core()
    scheduler = DeliveryScheduler(core)
    core.attempt.update(text="Checking the call records…", progress="show")
    await tick(scheduler, core, channel)
    assert channel.calls == [("text", "8765", "Checking the call records…")]
    core.state, core.attempt["text"] = "due", "Checking the logs…"
    await tick(scheduler, core, channel)
    assert channel.edits == [(SentRef("8765", "42"), "Checking the logs…")]
    core.state = "due"
    core.attempt.update(text="The trunk rejects calls with 401.", progress="replace")
    await tick(scheduler, core, channel)
    assert channel.edits[-1] == (SentRef("8765", "42"), "The trunk rejects calls with 401.")
    assert len(channel.calls) == 1
    core.state = "due"
    await tick(scheduler, core, channel)
    assert channel.calls[-1] == ("text", "8765", "The trunk rejects calls with 401."), "nothing left to replace"


async def test_the_answer_stops_typing_in_that_chat():
    channel, core = Typist(), working_core("8765")
    core.state = "due"
    scheduler = DeliveryScheduler(core)
    core.attempt.update(progress="replace")
    await tick(scheduler, core, channel)
    await scheduler.typing(channel)
    assert channel.typed == []


async def test_a_channel_without_edits_never_shows_progress():
    channel, core = Channel("whatsapp"), Core()
    channel.capabilities = channel.capabilities.__class__(False, True, False, False)
    core.attempt.update(text="Checking…", progress="show", destination="15550100")
    await tick(DeliveryScheduler(core), core, channel)
    assert channel.calls == [] and core.state == "held"


@pytest.mark.parametrize("mode, sent", [(BAILEYS, True), (CLOUD, False)])
async def test_whatsapp_shows_composing_only_on_the_linked_device(mode, sent):
    calls = []
    peer = EvolutionPeer.__new__(EvolutionPeer)
    peer.mode, peer.instance, peer.verified = mode, "ava", object()

    async def request(method, path, **kwargs):
        calls.append((method, path, kwargs.get("json")))
        return {}
    peer._request = request
    peer._can_send = lambda room: True
    await peer.typing("15550100@s.whatsapp.net")
    assert bool(calls) is sent
    if sent:
        assert calls[0][1] == "/chat/sendPresence/ava"
        assert calls[0][2]["presence"] == "composing" and calls[0][2]["number"] == "15550100@s.whatsapp.net"


async def test_the_sync_answer_replaces_a_shown_progress_message():
    class Editable(test_runtime.Channel):
        edits = []

        async def edit(self, ref, value):
            self.edits.append((ref, value))
            return ref

    core = test_runtime.Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Editable, clock=lambda: 100)
    await runtime.refresh()
    runtime.scheduler.remember_progress("telegram", "77", SentRef("77", "5"))
    runtime.scheduler.working.chats[("telegram", "77")] = runtime.scheduler.clock()
    await runtime.channel.handler(Message("77", "77", None, "How many calls today?"))
    assert Editable.edits == [(SentRef("77", "5"), "3 calls today.")]
    assert runtime.channel.sent == [] and not runtime.scheduler.busy("telegram")
    assert core.calls[-1][1].get("kind") == "delivered"


async def test_telegram_typing_is_a_chat_action():
    from ava_bot.channels.telegram import TelegramChannel

    class Api:
        calls = []

        async def call(self, method, **params):
            self.calls.append((method, params))
            return True

        async def close(self):
            pass
    channel = TelegramChannel(api=Api())
    await channel.typing("9876")
    await channel.typing("-100123")
    with pytest.raises(ValueError):
        await channel.typing("9876; drop")
    assert Api.calls == [("sendChatAction", {"chat_id": "9876", "action": "typing"}),
                         ("sendChatAction", {"chat_id": "-100123", "action": "typing"})]


async def test_new_working_chat_gets_immediate_typing_without_four_second_phase_delay():
    clock, channel = Clock(), Typist()
    core, scheduler = working_core(), DeliveryScheduler(None, clock=clock)
    scheduler.core=core
    await tick(scheduler,core,channel)
    assert channel.typed==['9876']
    await scheduler.typing(channel)
    assert channel.typed==['9876']  # Immediate poll and keeper share the same cadence.
    clock.now+=TYPING_EVERY-.1
    await scheduler.typing(channel)
    assert channel.typed==['9876']
    core.working.append({'channel':'telegram','chat_id':'1234','since':1})
    await tick(scheduler,core,channel)
    assert channel.typed==['9876','1234']
    clock.now+=.1
    await scheduler.typing(channel)
    assert channel.typed==['9876','1234','9876']


async def test_typing_keeper_survives_temporary_unready_but_sends_only_while_current():
    clock, channel = Clock(), Typist()
    scheduler=DeliveryScheduler(None,clock=clock)
    scheduler.working.update('telegram',[{'channel':'telegram','chat_id':'9876'}])
    ready, owned, rounds=[False],[True],[]
    async def sleep(seconds):
        rounds.append(seconds);clock.now+=seconds
        if len(rounds)==1:ready[0]=True
        elif len(rounds)==2:ready[0]=False
        else:owned[0]=False
    await scheduler.keep_typing(channel,lambda:ready[0],owned=lambda:owned[0],sleep=sleep)
    assert rounds==[TYPING_EVERY]*3 and channel.typed==['9876']


async def test_late_working_listing_for_retired_authority_cannot_start_typing():
    core, channel=working_core(),Typist()
    scheduler=DeliveryScheduler(core)
    current=[True]
    baseline=core.post
    async def post(path,body):
        result=await baseline(path,body)
        current[0]=False
        return result
    core.post=post
    await scheduler.poll(channel,AUTH,current=lambda:current[0],licensed=lambda:True)
    assert not scheduler.busy('telegram') and channel.typed==[]


async def test_typing_checks_current_before_each_native_room_and_license_before_first_signal():
    channel,clock=Typist(),Clock()
    core=working_core();core.working.append({'channel':'telegram','chat_id':'1234'})
    scheduler=DeliveryScheduler(core,clock=clock)
    await scheduler.poll(channel,AUTH,current=lambda:True,licensed=lambda:False)
    assert channel.typed==[]
    current=[True]
    async def send(room):
        channel.typed.append(room);current[0]=False
    channel.typing=send
    await scheduler.typing(channel,current=lambda:current[0])
    assert len(channel.typed)==1


async def test_immediate_and_keeper_typing_cannot_overlap_a_slow_native_send():
    import asyncio
    channel,clock=Typist(),Clock()
    scheduler=DeliveryScheduler(None,clock=clock)
    scheduler.working.update('telegram',[{'channel':'telegram','chat_id':'9876'}])
    entered,release=asyncio.Event(),asyncio.Event()
    async def send(room):
        channel.typed.append(room);entered.set();await release.wait()
    channel.typing=send
    first=asyncio.create_task(scheduler.typing(channel))
    await entered.wait()
    try:
        clock.now+=TYPING_EVERY
        await scheduler.typing(channel)
        assert channel.typed==['9876']
    finally:
        release.set();await first
    await scheduler.typing(channel)
    assert channel.typed==['9876','9876']
