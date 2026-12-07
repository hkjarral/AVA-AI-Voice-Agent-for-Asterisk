# SPDX-License-Identifier: Elastic-2.0
"""Delivery polling resumes on its own after Core is briefly unavailable."""

import asyncio

import pytest

from ava_bot.channels.telegram import TelegramChannel
from ava_bot.core_client import CoreUnavailable
from ava_bot.runtime import Runtime
from ava_bot.scheduler import LIVE_PATH, PATH
from test_multi_runtime import Core
from test_telegram import Api, message


class FlakyCore(Core):
    def __init__(self):
        super().__init__()
        self.channels = {"telegram": {"token": "fixture"}}
        self.down = False

    async def post(self, path, payload):
        if self.down and (path != "/internal/chat/control" or self.down == "all"):
            raise CoreUnavailable()
        if path in (PATH, LIVE_PATH):
            self.posts.append((path, payload))
            return {"items": []}
        return await super().post(path, payload)


async def until(fn, seconds=2):
    async with asyncio.timeout(seconds):
        while not fn():
            await asyncio.sleep(0.005)


@pytest.mark.asyncio
@pytest.mark.parametrize("inbound", [False, True])
@pytest.mark.parametrize("down", ["all", "between_refreshes"])
async def test_delivery_polling_resumes_after_core_outage(monkeypatch, inbound, down):
    from ava_bot import runtime

    monkeypatch.setattr(runtime, "POLL_SECONDS", 0.06)
    monkeypatch.setattr(runtime, "LIVE_POLL_SECONDS", 0.02)
    core = FlakyCore()
    api = Api()
    bot = Runtime(
        core,
        make_channel=lambda token, connected: TelegramChannel(api=api, on_connected=connected, clock=lambda: 100),
        clock=lambda: 100,
    )
    stop = asyncio.Event()
    run = asyncio.create_task(bot.run(stop))

    def polls(path):
        return sum(1 for p, _ in core.posts if p == path)

    try:
        await until(lambda: polls(PATH) >= 2)
        core.down = down
        if inbound:
            # The operator writes while Core restarts, so the event handler fails once.
            api.incoming.put_nowait(message(20, 100))
        await asyncio.sleep(0.3)
        core.down = False
        before = polls(PATH), polls(LIVE_PATH)
        # Within a few poll periods both feeds are polled again, with no new inbound message.
        await until(lambda: polls(PATH) > before[0] + 1 and polls(LIVE_PATH) > before[1] + 1, 0.5)
        assert bot.sessions["telegram"].worker is not None
    finally:
        stop.set()
        await asyncio.wait_for(run, 3)
