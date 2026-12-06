# SPDX-License-Identifier: Elastic-2.0
import pytest

from ava_bot.pairing import BotPairing
from ava_bot.runtime import Runtime
from ava_bot.tests.test_runtime import Core, Channel
from ava_bot.channels.base import Message


@pytest.mark.parametrize("observe_future_via", ["handshake", "message"])
async def test_trial_and_grace_cannot_reopen_on_local_and_core_clock_rollback(
    tmp_path, observe_future_via
):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    pairing = BotPairing(state=state, public=public)
    pairing.ensure()
    peer = Core()
    peer.enabled = True
    peer.first = 100
    remote_clock = [100]
    wall = [100]
    original = peer.post

    async def post(path, body):
        reply = await original(path, body)
        if body.get("op") == "handshake":
            reply["core_time"] = remote_clock[0]
        return reply

    peer.post = post
    runtime = lambda: Runtime(
        peer, make_channel=Channel, clock=lambda: wall[0], observe_time=pairing.observe_time
    )
    r = runtime()
    await r.refresh()
    if observe_future_via == "handshake":
        remote_clock[0] += 45 * 86400
        await r.refresh()
    else:
        wall[0] += 45 * 86400
    message = Message("77", "77", None, "hello")
    await r.channel.handler(message)
    assert "lapsed" in r.channel.sent[-1][1]
    await r.close()
    wall[0] = remote_clock[0] = 101
    restarted = runtime()
    try:
        await restarted.refresh()
        assert peer.calls[-1][1]["license_state"] == "lapsed"
        await restarted.channel.handler(message)
        assert "lapsed" in restarted.channel.sent[-1][1]
        assert not any(body.get("kind") == "delivered" for _, body in peer.calls)
    finally:
        await restarted.close()
