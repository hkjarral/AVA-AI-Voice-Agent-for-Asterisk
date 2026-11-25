# SPDX-License-Identifier: Elastic-2.0
import asyncio

import pytest

from ava_bot.channels.base import Message
from ava_bot.channels.fake import FakeChannel, FakePeer
from ava_bot.runtime import Runtime
from ava_bot.tests.test_runtime import Core, Channel


async def test_slow_sender_cannot_fill_other_lanes_and_each_sender_stays_ordered():
    peer = FakePeer()
    channel = FakeChannel(peer, clock=lambda: 100)
    active, blocked, second = set(), asyncio.Event(), asyncio.Event()
    rendered = []

    async def handle(event):
        assert event.user not in active
        active.add(event.user)
        try:
            if event.user == "slow" and event.text == "0":
                await blocked.wait()
            rendered.append((event.user, event.text))
            if event.user == "second":
                second.set()
        finally:
            active.remove(event.user)

    await channel.start(handle)
    try:
        for i in range(25):
            peer.offer(str(i), 100, False, Message("slow", "DM1", None, str(i)))
        peer.offer("other", 100, False, Message("second", "DM2", None, "ok"))
        await asyncio.wait_for(second.wait(), 0.3)
        assert rendered == [("second", "ok")]
        blocked.set()
        async with asyncio.timeout(0.3):
            while not any(u == "slow" and t == "3" for u, t in rendered):
                await asyncio.sleep(0)
        assert [t for u, t in rendered if u == "slow"] == ["0", "1", "2", "3"]
        assert len(peer.acks) == 26
    finally:
        blocked.set()
        await channel.stop()


async def test_fixed_dm_refusal_is_brief_and_link_redemption_bypasses_it():
    core = Core()
    core.enabled = True
    base = core.post
    linked = False

    async def denied(path, body):
        nonlocal linked
        result = await base(path, body)
        if path.endswith("/redeem"):
            linked = True
        if path.endswith("/message") and not linked:
            return {
                "kind": "text",
                "text": "This chat has no access. Link your account in AVA or ask your administrator.",
            }
        return result

    core.post = denied
    now = [100.0]
    r = Runtime(core, make_channel=Channel, clock=lambda: 100, monotonic=lambda: now[0])
    await r.refresh()
    try:
        channel = r.channel
        msg = Message("10", "10", None, "question")
        await channel.handler(Message("10", "10", None, "/start"))
        instructions = channel.sent[-1][1]
        for step in ("1. Open AVA", "2. Choose Telegram", "3. Select Link in Telegram", "4. Tap Start"):
            assert step in instructions
        start_len = len(core.calls)
        await channel.handler(msg)
        assert len(core.calls) == start_len and len(channel.sent) == 1
        now[0] += 6
        await channel.handler(msg)
        assert len(core.calls) == start_len + 1 and len(channel.sent) == 2
        await channel.handler(Message("10", "10", None, "avl_" + "a" * 22))
        await channel.handler(msg)
        assert channel.sent[-1][1] == "3 calls today."
    finally:
        await r.close()


async def test_global_capacity_waits_for_a_worker_before_acknowledging_another_sender():
    peer = FakePeer()
    channel = FakeChannel(peer, clock=lambda: 100)
    waiting = asyncio.Event()
    started = []

    async def slow(event):
        started.append(event)
        await waiting.wait()

    await channel.start(slow)
    try:
        for i in range(66):
            peer.offer(str(i), 100, False, Message(str(i), str(i), None, "question"))
        async with asyncio.timeout(0.3):
            while len(peer.acks) < 64 or len(started) < 4:
                await asyncio.sleep(0)
        assert len(peer.acks) == 64
        assert len(started) == 4
        waiting.set()
        async with asyncio.timeout(0.3):
            while len(started) < 66:
                await asyncio.sleep(0)
        assert len(peer.acks) == 66
    finally:
        waiting.set()
        await channel.stop()
