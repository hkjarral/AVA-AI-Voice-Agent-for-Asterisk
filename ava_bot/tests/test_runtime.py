# SPDX-License-Identifier: Elastic-2.0
import asyncio
import pytest

from ava_bot.channels.base import ButtonPress, Message, SentRef
from ava_bot.runtime import Runtime
from ava_bot.tests.test_license import issuer


class Core:
    def __init__(self):
        self.generation = 0
        self.enabled = False
        self.compatible = True
        self.first = None
        self.calls = []

    async def post(self, path, body):
        self.calls.append((path, body))
        if path.endswith("/control"):
            if body["op"] == "handshake":
                return {
                    "compatible": self.compatible,
                    "api_version": 1,
                    "core_version": "fixture",
                    "install_id": "a" * 32,
                    "generation": self.generation,
                    "channels": {"telegram": {"token": "fixture"}} if self.enabled else {},
                    "first_connected_at": self.first,
                }
            if body["op"] == "connected":
                self.first = self.first or 100
                return {"first_connected_at": self.first}
            return {"ok": True}
        if path.endswith("/redeem"):
            return {"linked": True}
        if body.get("kind") == "delivered":
            return {"accepted": True}
        return {"kind": "text", "text": "3 calls today.", "receipt": "a" * 32}


class Channel:
    name = "telegram"

    def __init__(self, token, on_connected):
        self.ack = on_connected
        self.sent = []
        self.stopped = False

    def health(self):
        from ava_bot.channels.base import ChannelHealth

        return ChannelHealth("ready")

    async def start(self, handler):
        self.handler = handler
        await self.ack("fixturebot")

    async def stop(self):
        self.stopped = True

    async def send_text(self, room, text):
        self.sent.append((room, text))
        return SentRef(room, str(len(self.sent)))

    async def send_card(self, room, card):
        self.sent.append((room, card))
        return SentRef(room, str(len(self.sent)))


@pytest.mark.asyncio
async def test_idle_activation_deep_link_real_ack_and_lapse_are_bot_only():
    core = Core()
    now = [100]
    runtime = Runtime(core, make_channel=Channel, clock=lambda: now[0])
    await runtime.refresh()
    assert runtime.channel is None and all(p.endswith("/control") for p, _ in core.calls)
    core.enabled = True
    core.generation = 1
    await runtime.refresh()
    chan = runtime.channel
    assert chan and core.first == 100
    await chan.handler(Message("77", "77", None, "/start avl_aaaaaaaaaaaaaaaaaaaaaa"))
    assert any(
        path.endswith("/redeem") and d["code"] == "avl_aaaaaaaaaaaaaaaaaaaaaa"
        for path, d in core.calls
    )
    await chan.handler(Message("77", "77", None, "How many calls today?"))
    assert chan.sent[-1] == ("77", "3 calls today.")
    assert core.calls[-1][1].get("kind") == "delivered"
    now[0] += 40 * 86400
    before = len(core.calls)
    await chan.handler(Message("77", "77", None, "How many calls today?"))
    assert len(core.calls) == before and "lapsed" in chan.sent[-1][1]
    core.enabled = False
    core.generation = 2
    await runtime.refresh()
    assert chan.stopped and runtime.channel is None


@pytest.mark.asyncio
async def test_mismatch_or_failed_handshake_stops_the_active_adapter():
    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    original = runtime.channel
    core.compatible = False
    await runtime.refresh()
    assert original.stopped and runtime.channel is None
    core.compatible = True
    await runtime.refresh()
    original = runtime.channel

    async def offline(*args):
        raise ConnectionError

    core.post = offline
    await runtime.refresh()
    assert original.stopped and runtime.channel is None


@pytest.mark.asyncio
async def test_restart_reloads_install_trial_without_sending_while_lapsed():
    core = Core()
    core.enabled = True
    first = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await first.refresh()
    await first.close()
    assert first.channel is None
    resumed = Runtime(core, make_channel=Channel, clock=lambda: 100 + 42 * 86400)
    await resumed.refresh()
    assert resumed.channel and core.first == 100
    count = len(core.calls)
    await resumed.channel.handler(Message("77", "77", None, "Hello"))
    assert "lapsed" in resumed.channel.sent[-1][1]
    assert len(core.calls) == count


@pytest.mark.asyncio
async def test_false_version_number_cannot_connect_even_when_compatible_flag_is_true():
    core = Core()
    core.enabled = True
    post = core.post

    async def mismatch(path, body):
        result = await post(path, body)
        if body.get("op") == "handshake":
            result["api_version"] = 2
        return result

    core.post = mismatch
    runtime = Runtime(core, make_channel=Channel)
    await runtime.refresh()
    assert runtime.channel is None and core.first is None


@pytest.mark.asyncio
async def test_delivery_receipt_requires_successful_send_to_the_original_room():
    from unittest.mock import AsyncMock

    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    runtime.channel.send_text = AsyncMock(side_effect=ConnectionError())
    with pytest.raises(ConnectionError):
        await runtime.channel.handler(Message("12", "-18", "-18", "Question"))
    assert not any(body.get("kind") == "delivered" for _, body in core.calls)
    assert core.calls[-1][1] == {
        "channel": "telegram",
        "external_id": "12",
        "conversation_id": "-18",
        "is_group": True,
        "group_id": "-18",
        "text": "Question",
        "want_receipt": True,
    }


@pytest.mark.asyncio
async def test_card_and_bound_contact_selection_forward_no_other_actions():
    import hashlib

    core = Core()
    core.enabled = True
    post = core.post
    handle = "cc_" + "a" * 24
    digest = hashlib.sha256(handle.encode()).hexdigest()

    async def cards(path, body):
        result = await post(path, body)
        if result.get("kind") == "text":
            return {
                "kind": "card",
                "card": {
                    "kind": "contact_candidates",
                    "fields": [["1", "Lake"]],
                    "buttons": [
                        {
                            "label": "1",
                            "action": "pick_contact",
                            "item_id": handle,
                            "version": 1,
                            "hash": digest,
                        }
                    ],
                },
                "receipt": "b" * 32,
            }
        return result

    core.post = cards
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    channel = runtime.channel
    await channel.handler(Message("1", "1", None, "Find Lake"))
    card = channel.sent[-1][1]
    assert card.kind == "contact_candidates" and card.buttons[0].item_id == handle
    await channel.handler(ButtonPress("1", "1", handle, 1, digest, action="pick_contact"))
    assert any(body.get("text") == "pick " + handle for _, body in core.calls)
    before = len(core.calls)
    await channel.handler(ButtonPress("1", "1", handle, 1, digest, action="approve"))
    assert len(core.calls) == before


@pytest.mark.asyncio
async def test_native_offline_adapter_acks_verified_connection_and_uses_normal_test_chat():
    from ava_bot.channels.telegram import TelegramChannel
    from ava_bot.tests.telegram_contract import NativeAPI

    core = Core()
    core.enabled = True
    peer = NativeAPI()
    native_call = peer.call

    async def identified(method, **args):
        result = await native_call(method, **args)
        if method == "getMe":
            result["username"] = "fixture_bot"
        return result

    peer.call = identified

    def make_channel(token, on_connected):
        return TelegramChannel(api=peer, clock=lambda: 100, on_connected=on_connected)

    runtime = Runtime(core, make_channel=make_channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        peer.offer("native", 100, False, Message("77", "77", None, "/start ava_test_calls"))
        async with asyncio.timeout(0.3):
            while not peer.sent:
                await asyncio.sleep(0.002)
        assert peer.sent == [("77", "3 calls today.")]
        assert any(
            body.get("bot_username") == "fixture_bot" and body["op"] == "connected"
            for _, body in core.calls
        )
        assert any(body.get("text") == "How many calls today?" for _, body in core.calls)
        assert any(body.get("kind") == "delivered" for _, body in core.calls)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_telegram_length_and_receipt_cover_all_parts():
    core = Core()
    core.enabled = True
    post = core.post

    async def long_reply(path, body):
        result = await post(path, body)
        if result.get("kind") == "text":
            result["text"] = "a" * 4098
        return result

    core.post = long_reply
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    await runtime.channel.handler(Message("1", "1", None, "Explain"))
    assert [len(part) for _, part in runtime.channel.sent] == [4096, 2]
    assert core.calls[-1][1]["kind"] == "delivered"


@pytest.mark.asyncio
async def test_restart_cannot_use_a_license_for_another_install(monkeypatch, issuer):
    from ava_bot import license

    # Exercise the public verifier with a freshly generated in-memory test issuer.
    issue, keys = issuer
    for kid, key in keys.items():
        monkeypatch.setitem(license.PUBLIC_KEYS, kid, key)
    core = Core()
    core.enabled = True
    core.first = 100
    signed = issue(install_id="b" * 32)
    post = core.post

    async def configured(path, body):
        response = await post(path, body)
        if body.get("op") == "handshake":
            response["license_key"] = signed
        return response

    core.post = configured
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100 + 40 * 86400)
    await runtime.refresh()
    assert core.calls[-1][1]["last_error"] == "invalid_license"
    assert core.calls[-1][1]["license_state"] == "lapsed"
    await runtime.channel.handler(Message("77", "77", None, "Hello"))
    assert "lapsed" in runtime.channel.sent[-1][1]
    signed = issue(install_id="a" * 32)
    core.generation += 1
    await runtime.refresh()
    assert core.calls[-1][1]["license_state"] == "licensed"
    assert all(signed not in str(command) for _, command in core.calls)
    await runtime.channel.handler(Message("77", "77", None, "Hello"))
    assert core.calls[-1][1]["kind"] == "delivered"


@pytest.mark.asyncio
async def test_shutdown_cancels_an_inflight_control_read_and_stops_telegram():
    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    channel = runtime.channel
    waiting, stop = asyncio.Event(), asyncio.Event()

    async def stuck(*args):
        waiting.set()
        await asyncio.Event().wait()

    core.post = stuck
    task = asyncio.create_task(runtime.run(stop))
    await waiting.wait()
    stop.set()
    done, _ = await asyncio.wait({task}, timeout=0.1)
    try:
        assert task in done and channel.stopped
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_connected_ack_omits_an_unusable_bot_username():
    from unittest.mock import AsyncMock
    from ava_bot.channels.telegram import TelegramPeer

    api = AsyncMock()
    api.call.side_effect = [{"is_bot": True, "username": "unusable"}, []]
    connected = AsyncMock()
    await TelegramPeer(api, clock=lambda: 100, on_connected=connected).connect()
    connected.assert_awaited_once_with(None)
