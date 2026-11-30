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
        self.scope = "c" * 32

    async def post(self, path, body):
        self.calls.append((path, body))
        if path.endswith("/control"):
            if body["op"] == "handshake":
                return {
                    "compatible": self.compatible,
                    "api_version": 2,
                    "core_time": 100,
                    "core_version": "fixture",
                    "install_id": "a" * 32,
                    "generation": self.generation,
                    "channels": {"telegram": {"token": "fixture"}} if self.enabled else {},
                    "first_connected_at": self.first,
                }
            if body["op"] == "connected":
                self.first = self.first or 100
                return {"first_connected_at": self.first, "installation_binding": self.scope}
            return {"ok": True}
        if path.endswith("/redeem"):
            return {"linked": True}
        if body.get("kind") in {"check_delivery", "delivered"}:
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
        await self.ack("fixturebot", 12345)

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
            result["api_version"] = 1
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
    assert core.calls[-1][1]["kind"] == "check_delivery"
    assert core.calls[-2][1] == {
        "channel": "telegram",
        "external_id": "12",
        "generation": 0,
        "installation_binding": core.scope,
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
            body.get("bot_username") == "fixture_bot"
            and body.get("bot_id") == "12345"
            and body["op"] == "connected"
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
    api.call.side_effect = [{"is_bot": True, "id": 12345, "username": "unusable"}, []]
    connected = AsyncMock()
    await TelegramPeer(api, clock=lambda: 100, on_connected=connected).connect()
    connected.assert_awaited_once_with(None, 12345)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, True, "12345", 0, -1, 2**52])
async def test_unusable_native_bot_identity_never_polls_or_acknowledges(value):
    from unittest.mock import AsyncMock
    from ava_bot.channels.telegram import TelegramPeer

    api = AsyncMock()
    api.call.return_value = {"is_bot": True, "id": value, "username": "fixturebot"}
    connected = AsyncMock()
    with pytest.raises(ConnectionError, match="identity"):
        await TelegramPeer(api, clock=lambda: 100, on_connected=connected).connect()
    assert api.call.await_count == 1
    connected.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_business_operation_binds_installation_and_generation():
    core = Core()
    core.enabled = True
    core.generation = 4
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    chan = runtime.channel
    await chan.handler(Message("77", "77", None, "/start avl_" + "a" * 22))
    await chan.handler(Message("77", "77", None, "question"))
    bodies = [(p.rsplit("/", 1)[1], b) for p, b in core.calls if not p.endswith("/control")]
    assert [p for p, _ in bodies] == ["redeem", "message", "message", "message"]
    assert all(b["installation_binding"] == core.scope and b["generation"] == 4 for _, b in bodies)
    assert bodies[-1][1]["kind"] == "delivered"
    assert all("bot_id" not in b and "install_id" not in b for _, b in bodies)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["redeem", "message", "send"])
async def test_pending_operations_cannot_complete_after_reconnection(operation):
    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    chan = runtime.channel
    started, release = asyncio.Event(), asyncio.Event()
    post = core.post

    async def delayed(path, body):
        if path.endswith("/" + operation):
            started.set()
            await release.wait()
        return await post(path, body)

    core.post = delayed
    original = chan.send_text
    if operation == "send":

        async def sending(room, text):
            started.set()
            await release.wait()
            return await original(room, text)

        chan.send_text = sending
    text = "/start avl_" + "a" * 22 if operation == "redeem" else "question"
    task = asyncio.create_task(chan.handler(Message("77", "77", None, text)))
    await asyncio.wait_for(started.wait(), 1)
    core.scope = "d" * 32
    await chan.ack("fixturebot", 12345)
    release.set()
    await task
    if operation != "send":
        assert not chan.sent
    assert not any(b.get("kind") == "delivered" for _, b in core.calls)


@pytest.mark.asyncio
async def test_failed_binding_ack_invalidates_prior_connection_until_confirmed():
    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    chan = runtime.channel
    core.scope = ""
    with pytest.raises(ValueError):
        await chan.ack("fixturebot", 12345)
    before = len(core.calls)
    await chan.handler(Message("77", "77", None, "question"))
    assert len(core.calls) == before and not chan.sent


@pytest.mark.asyncio
async def test_replaced_channel_cannot_ack_or_finish_pending_reply():
    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    previous = runtime.channel
    started, release = asyncio.Event(), asyncio.Event()
    post = core.post

    async def delayed(path, body):
        if body.get("text") == "pending":
            started.set()
            await release.wait()
        return await post(path, body)

    core.post = delayed
    task = asyncio.create_task(previous.handler(Message("77", "77", None, "pending")))
    await asyncio.wait_for(started.wait(), 1)
    core.generation += 1
    core.scope = "d" * 32
    await runtime.refresh()
    before = len(core.calls)
    with pytest.raises(ValueError):
        await previous.ack("oldbot", 12345)
    assert len(core.calls) == before
    release.set()
    await task
    assert previous.stopped and not previous.sent and not runtime.channel.sent
    assert not any(b.get("kind") == "delivered" for _, b in core.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["stale", "missing", "malformed"])
async def test_current_core_delivery_admission_is_required_for_private_replies(result):
    core = Core()
    core.enabled = True
    post = core.post

    async def reply(path, body):
        data = await post(path, body)
        if "text" in body:
            data["text"] = "private synthetic account data"
            if result == "missing":
                data.pop("receipt")
            elif result == "malformed":
                data["receipt"] = "invalid"
        if body.get("kind") == "check_delivery":
            return {"accepted": False}
        return data

    core.post = reply
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    await runtime.channel.handler(Message("77", "77", None, "question"))
    assert not any("private" in text for _, text in runtime.channel.sent)
    assert not any(body.get("kind") == "delivered" for _, body in core.calls)
    assert any(body.get("kind") == "check_delivery" for _, body in core.calls) == (
        result == "stale"
    )


@pytest.mark.parametrize("notice, expected", [
    ("The assistant model did not finish. Try your question again. Check the chosen model on the Providers page.",
     "The assistant model did not finish. Try your question again. Check the chosen model on the Providers page."),
    ("AVA cannot read its call history right now. Open AVA, go to System and check the connection list.",
     "AVA cannot read its call history right now. Open AVA, go to System and check the connection list."),
    ("That card is for another chat or has expired. Repeat your request to get a new one.", "That card is for another chat or has expired. Repeat your request to get a new one."),
    ("Searching contacts by name requires the call content permission.",
     "Searching contacts by name requires the call content permission."),
    ("That card is for another chat or has expired. Repeat your request to get a new one. Contact: private fixture", "AVA could not confirm this request. Try again, or open AVA and check System."),
])
async def test_runtime_relays_only_fixed_contact_permission_and_stale_card_notices(notice, expected):
    core=Core()
    core.enabled=True
    post=core.post
    async def response(path, body):
        if path.endswith("/message"):
            return {"kind":"text","text":notice}
        return await post(path,body)
    core.post=response
    r=Runtime(core,make_channel=Channel,clock=lambda:100)
    await r.refresh()
    try:
        await r.channel.handler(Message("12","12",None,"find contact"))
        assert r.channel.sent==[("12",expected)]
    finally:
        await r.close()


async def test_unconfirmed_native_audio_gets_an_actionable_fallback():
    import base64

    core = Core()
    core.enabled = True
    prior = core.post

    async def post(path, body):
        if path.endswith("/message") and body.get("text") == "/call listen " + "a" * 32:
            wav = b"RIFF" + b"abcd" + b"WAVE" + b"\0" * 50
            return {"kind": "audio", "filename": "call.wav", "mime_type": "audio/wav",
                    "data": base64.b64encode(wav).decode(), "receipt": "k" * 32}
        return await prior(path, body)

    core.post = post
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        channel = runtime.channel

        async def upload(room, data):
            raise ConnectionError("synthetic failure")

        channel.send_call_recording = upload
        await channel.handler(Message("77", "77", None, "/call listen " + "a" * 32))
        assert "Open the call in AVA Call History" in channel.sent[-1][1]
    finally:
        await runtime.close()


def _feed_welcome_card():
    """The exact /feed welcome response Core's gateway returns for a newly linked admin."""
    import hashlib

    def button(action, label):
        digest = hashlib.sha256(f"{action}:{'0' * 32}".encode()).hexdigest()
        return {"action": action, "label": label, "item_id": "0" * 32, "version": 1, "hash": digest}

    intro = (
        "Hi Frontdesk, I’m AVA, your assistant. Your AVA account is linked. This chat will receive "
        "a card when each new call finishes. AVA records the call outcome, and AI writes the summary "
        "from the conversation.\n1. Show call counts. Try Calls today or Live calls.\n2. Check the phone "
        "system. Ask for System status. Your chat provider receives the Asterisk measurements you "
        "request here.\n3. Save a personal note when you say “remember that …” or review a "
        "pending change on its approval card.\nAlerts follow your notification settings. Choose a feed "
        "level below or set quiet hours."
    )
    memory = (
        "AVA keeps the last 10 exchanges in this conversation for 24 hours after your last message. "
        "Core stores personal notes until you delete them or unlink your last chat. For model-assisted "
        "answers, AVA sends relevant history to the configured model and includes your saved notes in "
        "direct chats. 1. Send “list notes” in your direct chat to see saved notes. 2. Send "
        "“forget note” and its number to delete one. 3. Send “forget this conversation” "
        "to clear recent messages."
    )
    return {
        "kind": "card",
        "card": {
            "kind": "feed_settings",
            "fields": [["Call feed", intro], ["Conversation memory", memory]],
            "buttons": [
                button("feed_every", "Every call"),
                button("feed_missed", "Only missed and failed"),
                button("feed_digest", "Digest only"),
                button("feed_quiet", "Quiet hours"),
            ],
        },
        "receipt": "byEZFy3AUwd2FNQHIZeUe3RSsTpcV7TC",
    }


@pytest.mark.asyncio
async def test_telegram_start_link_redeems_then_delivers_the_feed_welcome_card():
    from ava_bot.channels.telegram import TelegramChannel
    from ava_bot.tests.telegram_contract import NativeAPI

    core = Core()
    core.enabled = True
    post = core.post

    async def gateway(path, body):
        result = await post(path, body)
        if path.endswith("/control") and body["op"] == "handshake":
            result["features"] = ["call_boot_id", "operator_alert_buttons_v1", "operator_alert_buttons_v2"]
        if path.endswith("/redeem"):
            return {"linked": True, "memory_welcome": True, "feed_welcome": True}
        if path.endswith("/message") and body.get("text") == "/feed welcome":
            return _feed_welcome_card()
        return result

    core.post = gateway
    peer = NativeAPI()
    runtime = Runtime(
        core,
        make_channel=lambda token, on_connected: TelegramChannel(
            api=peer, clock=lambda: 100, on_connected=on_connected
        ),
        clock=lambda: 100,
    )
    await runtime.refresh()
    try:
        peer.offer("native", 100, False, Message("77", "77", None, "/start avl_" + "a" * 22))
        async with asyncio.timeout(0.5):
            while not peer.sent and runtime.channel.health().state != "degraded":
                await asyncio.sleep(0.002)
        assert runtime.channel.health().state == "ready", runtime.channel.health()
        assert peer.sent and peer.sent[0][1].startswith("Call feed: Hi Frontdesk")
        keyboard = peer.messages[0]["reply_markup"]["inline_keyboard"]
        assert [row[0]["text"] for row in keyboard] == [
            "Every call", "Only missed and failed", "Digest only", "Quiet hours"
        ]
        assert [body["kind"] for _, body in core.calls if body.get("kind")] == [
            "check_delivery", "delivered"
        ]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_core_receives_the_bare_handler_failure_code():
    from ava_bot.channels.base import ChannelHealth

    core = Core()
    core.enabled = True
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        runtime.channel.health = lambda: ChannelHealth("degraded", "handler_failed:KeyError")
        await runtime.refresh()
        health = [body for _, body in core.calls if body.get("op") == "health"][-1]
        assert health["state"] == "degraded" and health["last_error"] == "handler_failed"
    finally:
        await runtime.close()
