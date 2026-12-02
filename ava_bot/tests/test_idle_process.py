# SPDX-License-Identifier: Elastic-2.0
"""The packaged entry point may poll only Core while no channel is configured."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.asyncio
async def test_unconfigured_main_pairs_and_polls_only_core(monkeypatch):
    from ava_bot.main import run
    from ava_bot.runtime import POLL_SECONDS, Runtime

    stop = asyncio.Event()
    core = AsyncMock()
    core.signing_diagnostic = None
    core.clock_diagnostic = None  # This Core-only fixture has no local pairing metadata.

    async def reply(path, body):
        assert path == "/internal/chat/control" and body == {"op": "handshake", "api_version": 2, "supported_channels":["telegram","slack","whatsapp"]}
        stop.set()
        return {"compatible": True, "api_version": 2, "channels": {}}

    core.post.side_effect = reply
    pairing = Mock()
    channel = Mock(side_effect=AssertionError("Unexpected channel connection"))
    monkeypatch.delenv("AVA_BOT_ENABLED", raising=False)
    await run(
        pairing=pairing,
        stop=stop,
        core_factory=lambda _: core,
        runtime_factory=lambda client: Runtime(client, make_channel=channel),
    )
    assert POLL_SECONDS >= 15
    pairing.ensure.assert_called_once_with()
    core.post.assert_awaited_once()
    core.close.assert_awaited_once()
    channel.assert_not_called()


@pytest.mark.asyncio
async def test_explicit_disabled_runtime_waits_without_publishing_identity(monkeypatch):
    from ava_bot.main import run

    pairing, stop, core = Mock(), AsyncMock(), Mock()
    monkeypatch.setenv("AVA_BOT_ENABLED", "false")
    await run(pairing=pairing, stop=stop, core_factory=core)
    pairing.ensure.assert_not_called()
    core.assert_not_called()
    stop.wait.assert_awaited_once()
