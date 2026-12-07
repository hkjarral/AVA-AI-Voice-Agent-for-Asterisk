# SPDX-License-Identifier: Elastic-2.0
"""Exercise native startup and the actual runtime scheduler without inbound conversations."""

import asyncio

import pytest

from ava_bot.channels.slack import SlackChannel
from ava_bot.channels.telegram import TelegramChannel
from ava_bot.runtime import Runtime
from test_multi_runtime import Core, SLACK
from test_slack import INSTALL, SCOPES, Transport
from test_telegram import Api
from test_evolution import fixture, only_loopback, until


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["WHATSAPP-BAILEYS", "WHATSAPP-BUSINESS"])
async def test_native_handshakes_start_only_verified_delivery_workers_after_restart(
    fixture, mode, monkeypatch
):
    from ava_bot import runtime

    monkeypatch.setattr(runtime, "POLL_SECONDS", 0.02)
    fixture.mode = mode
    core = Core()
    core.channels["slack"] = {
        **SLACK,
        "team_id": INSTALL.team_id,
        "app_id": INSTALL.app_id,
        "bot_user_id": INSTALL.bot_user_id,
    }
    core.channels["whatsapp"].update(
        url=fixture.url,
        instance="fixture",
        api_key=fixture.key,
        mode=mode,
        sending_number="12025550198" if mode == "WHATSAPP-BAILEYS" else "80000001",
    )
    for _ in range(2):
        polled = set()
        api = Api()
        native = Transport(scopes=SCOPES + ",im:write")

        def slack(**options):
            return SlackChannel(**options, clients=lambda: (native, native))

        def telegram(token, connected):
            return TelegramChannel(api=api, on_connected=connected)

        class Scheduler:
            async def poll(self, channel, authority, *, current, licensed):
                assert current() and licensed()
                polled.add(channel.name)

        bot = Runtime(
            core,
            make_channel=telegram,
            make_slack=slack,
            scheduler=Scheduler(),
            clock=lambda: 100,
        )
        stop = asyncio.Event()
        run = asyncio.create_task(bot.run(stop))
        try:
            expected = {"telegram", "slack"}
            if mode == "WHATSAPP-BAILEYS":
                expected.add("whatsapp")
            await until(
                lambda: polled == expected and fixture.sid and len(bot.sessions) == 3
            )
            if mode == "WHATSAPP-BUSINESS":
                # Metadata and transport alone do not meet Cloud's customer-event proof.
                await until(
                    lambda: bot.sessions["whatsapp"].channel._peer.identity is not None
                )
                assert bot.sessions["whatsapp"].channel.health().state == "connecting"
                assert bot.sessions["whatsapp"].worker is None
            assert not native.acks and api.incoming.empty() and not fixture.messages
        finally:
            stop.set()
            await asyncio.wait_for(run, 3)
