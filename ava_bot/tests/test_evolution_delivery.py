# SPDX-License-Identifier: Elastic-2.0
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from ava_bot.channels.delivery import DeliveryHeld
from ava_bot.channels.evolution import BAILEYS, CLOUD, Unavailable
from ava_bot.tests.test_evolution import Fixture, JID, only_loopback, until


class DeliveryFixture(Fixture):
    reply = "accepted"

    async def http(self, req):
        if req.path != "/message/sendTemplate/fixture":
            return await super().http(req)
        assert req.headers["apikey"] == self.key
        self.calls.append(req.path)
        self.messages.append(await req.json())
        accepted = {
            "instanceId": self.chan._peer.instance_id,
            "key": {"id": "native-id", "fromMe": True, "remoteJid": JID},
        }
        if self.reply == "accepted":
            return web.json_response(accepted, status=201)
        if self.reply == "rejected":
            return web.json_response(
                {
                    "type": "OAuthException",
                    "code": 132001,
                    "message": "synthetic private provider text",
                    "fbtrace_id": "example",
                },
                status=201,
            )
        if self.reply == "wrong_target":
            accepted["key"]["remoteJid"] = "8009999@s.whatsapp.net"
        if self.reply == "wrong_instance":
            accepted["instanceId"] = "other-installation"
        if self.reply == "missing_id":
            accepted["key"]["id"] = None
        if self.reply == "gateway_error":
            return web.json_response({"message": "unavailable"}, status=502)
        if self.reply == "bad_request":
            return web.json_response({"status": 400, "error": "Bad Request"}, status=400)
        return web.json_response(accepted, status=201)


@pytest_asyncio.fixture
async def native():
    f = DeliveryFixture()
    async with TestServer(f.app, host="127.0.0.1") as server:
        f.url = str(server.make_url("/")).rstrip("/")
        try:
            yield f
        finally:
            if hasattr(f, "chan"):
                await f.chan.stop()
            await f.ws.shutdown()


async def test_only_verified_cloud_sends_content_free_named_template(native):
    f = native
    f.mode = CLOUD
    c = await f.channel(f.url)
    assert not c.capabilities.proactive
    with pytest.raises(DeliveryHeld):
        await c.send_template(JID, name="ava_report_ready", language="en_US")
    assert not f.messages
    await f.emit(f.payload("inbound"))
    await until(lambda: bool(f.received))
    assert c.capabilities.proactive
    ref = await c.send_template(JID, name="ava_report_ready", language="en_US")
    assert ref.conversation == JID and ref.id == "native-id"
    assert f.messages == [
        {
            "number": JID.split("@")[0],
            "name": "ava_report_ready",
            "language": "en_US",
            "components": [],
        }
    ]
    f.mode = BAILEYS
    with pytest.raises(DeliveryHeld):
        await c.send_template(JID, name="ava_report_ready", language="en_US")
    assert not c.capabilities.proactive and len(f.messages) == 1


@pytest.mark.parametrize(
    "reply",
    ["rejected", "wrong_target", "wrong_instance", "missing_id", "gateway_error", "bad_request"],
)
async def test_remote_rejection_is_distinct_from_an_unverified_native_acknowledgement(
    native, reply
):
    f = native
    f.mode = CLOUD
    f.reply = reply
    c = await f.channel(f.url)
    await f.emit(f.payload("inbound"))
    await until(lambda: bool(f.received))
    with pytest.raises(DeliveryHeld if reply == "rejected" else Unavailable) as error:
        await c.send_template(JID, name="ava_report_ready", language="en_US")
    assert "synthetic private" not in str(error.value)
    assert len(f.messages) == 1


async def test_linked_device_can_send_regular_due_message_but_never_a_cloud_template(native):
    c = await native.channel(native.url)
    await until(lambda: c.health().state == "ready")
    assert c.capabilities.proactive
    sent = await c.send_text(JID, "Synthetic totals")
    assert sent.conversation == JID
    with pytest.raises(DeliveryHeld):
        await c.send_template(JID, name="ava_report_ready", language="en_US")
    assert len(native.messages) == 1


async def test_native_cloud_template_invalidates_previous_numbered_card(native):
    from ava_bot.channels.base import Button, Card, Message

    f = native
    f.mode = CLOUD
    channel = await f.channel(f.url)
    await f.emit(f.payload("hello"))
    await until(lambda: bool(f.received))
    await channel.send_card(
        JID, Card("contacts", (), (Button("Select", "pick_contact", "item", 1, "hash"),))
    )
    await channel.send_template(JID, name="ava_report_ready", language="en_US")
    await f.emit(f.payload("1", "after-template"))
    await f.emit(f.payload("sentinel", "end"))
    await until(lambda: getattr(f.received[-1], "text", None) == "sentinel")
    assert f.received[-2] == Message(JID, JID, None, "1", occurred_at=f.clock)
