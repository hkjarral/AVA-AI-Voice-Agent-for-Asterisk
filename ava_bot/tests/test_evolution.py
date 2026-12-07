# SPDX-License-Identifier: Elastic-2.0
"""Local Socket.IO and REST fixture for the Evolution 2.3.8 channel contract."""

import asyncio
import socket

import pytest
import pytest_asyncio
import socketio
from aiohttp import web
from aiohttp.test_utils import TestServer

from ava_bot.channels.base import Button, ButtonPress, Card, Message, send_reply
from ava_bot.channels.evolution import EvolutionChannel

JID = "12025550199@s.whatsapp.net"
DEVICE = "12025550198@s.whatsapp.net"
INSTANCE = "fixture"
UID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


class Fixture:
    def __init__(self):
        self.mode = "WHATSAPP-BAILEYS"
        self.key = "synthetic-instance-key"
        self.sender = DEVICE
        self.messages = []
        self.sid = None
        self.prime = False
        self.calls = []
        self.state = "open"
        self.paired = []
        self.qrs = []
        self.clock = 3000
        self.ws = socketio.AsyncServer(async_mode="aiohttp", transports=["websocket"])
        self.app = web.Application()
        self.ws.attach(self.app)
        self.ws.on("connect", self.accept, namespace="/fixture")
        self.app.router.add_route("*", "/{tail:.*}", self.http)
        self.sequence = 0

    async def accept(self, sid, environ, auth):
        assert environ["HTTP_APIKEY"] == self.key
        if self.mode == "WHATSAPP-BAILEYS" and not self.prime:
            return False
        self.prime = False
        self.sid = sid
        self.calls.append("subscribe")

    async def http(self, req):
        assert req.headers["apikey"] == self.key
        self.calls.append(req.path)
        if req.path == "/instance/fetchInstances":
            assert req.query.get("instanceName") == INSTANCE
            return web.json_response(
                [
                    {
                        "name": INSTANCE,
                        "id": UID,
                        "integration": self.mode,
                        "number": "80000001",
                        "ownerJid": self.sender,
                        "token": self.key,
                    }
                ]
            )
        if req.path == "/instance/connect/fixture":
            self.prime = True
            return web.json_response({"instance": {"instanceName": INSTANCE, "state": self.state}})
        if req.path == "/instance/connectionState/fixture":
            return web.json_response({"instance": {"instanceName": INSTANCE, "state": self.state}})
        if req.path == "/message/sendText/fixture":
            body = await req.json()
            self.messages.append(body)
            self.sequence += 1
            return web.json_response(
                {"key": {"remoteJid": body["number"], "id": str(self.sequence), "fromMe": True}},
                status=201,
            )
        return web.Response(status=404)

    def payload(self, text, key="one", *, when=None):
        return {
            "instance": INSTANCE,
            "event": "messages.upsert",
            "apikey": self.key,
            "sender": "private-label",
            "data": {
                "instanceId": UID,
                "key": {"id": key, "remoteJid": JID, "fromMe": False},
                "messageTimestamp": self.clock if when is None else when,
                "message": {"conversation": text},
            },
        }

    async def emit(self, payload):
        await self.ws.emit("messages.upsert", payload, to=self.sid, namespace="/fixture")

    async def channel(self, url):
        async def verified(identity):
            self.paired.append(identity)

        async def qr(data):
            self.qrs.append(data)

        self.chan = EvolutionChannel(
            url=url,
            instance=INSTANCE,
            api_key=self.key,
            mode=self.mode,
            sending_number="12025550198" if self.mode == "WHATSAPP-BAILEYS" else "80000001",
            clock=lambda: self.clock,
            on_verified=verified,
            on_qr=qr,
        )
        self.received = []

        async def on_event(event):
            self.received.append(event)

        await self.chan.start(on_event)
        await until(lambda: "subscribe" in self.calls)
        return self.chan


async def until(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(0.005)


@pytest.fixture(autouse=True)
def only_loopback(monkeypatch):
    connect = socket.socket.connect
    lookup = socket.getaddrinfo

    def local_connect(sock, address):
        if not isinstance(address, tuple) or address[0] != "127.0.0.1":
            raise AssertionError("Non-loopback connection")
        return connect(sock, address)

    def local_dns(host, *args, **kwargs):
        if host != "127.0.0.1":
            raise AssertionError("Non-loopback resolution")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", local_connect)
    monkeypatch.setattr(socket, "getaddrinfo", local_dns)


@pytest_asyncio.fixture
async def fixture():
    f = Fixture()
    async with TestServer(f.app, host="127.0.0.1") as server:
        f.url = str(server.make_url("/")).rstrip("/")
        try:
            yield f
        finally:
            if hasattr(f, "chan"):
                await f.chan.stop()
            await f.ws.shutdown()


@pytest.mark.asyncio
async def test_baileys_dm_filters_echo_group_stale_duplicate_and_other_install(fixture):
    f = fixture
    channel = await f.channel(f.url)
    await until(lambda: len(f.paired) == 1)
    assert f.calls.index("/instance/connect/fixture") < f.calls.index("subscribe")
    old = f.payload("old", "old", when=2980)
    echo = f.payload("echo", "echo")
    echo["data"]["key"]["fromMe"] = True
    group = f.payload("group", "group")
    group["data"]["key"]["remoteJid"] = "123@g.us"
    wrong = f.payload("wrong", "wrong")
    wrong["data"]["instanceId"] = "elsewhere"
    for item in (old, echo, group, wrong, f.payload("hello"), f.payload("hello")):
        await f.emit(item)
    await until(lambda: len(f.received) == 1)
    assert f.received == [Message(JID, JID, None, "hello", occurred_at=f.clock)]
    # Linked-device groups are supported; a group frame without a participant is not input.
    assert channel.capabilities.groups and not channel.capabilities.buttons
    await channel.send_text(JID, "reply")
    assert f.messages[-1] == {"number": JID, "text": "reply", "delay": 1000}
    await f.ws.disconnect(f.sid, namespace="/fixture")
    await until(lambda: f.calls.count("subscribe") == 2)
    assert f.calls.count("/instance/connect/fixture") == 2
    await f.emit(f.payload("hello"))
    await f.emit(f.payload("new", "two"))
    await until(lambda: len(f.received) == 2)
    assert [m.text for m in f.received] == ["hello", "new"]
    assert f.key not in repr(channel.health())


@pytest.mark.asyncio
async def test_numbered_contact_reply_binds_destination_card_and_version(fixture):
    f = fixture
    c = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    card = Card(
        "contacts",
        (("Contact", "Example"),),
        (Button("Select", "pick_contact", "choice", 3, "hash"),),
    )
    sent = await send_reply(c, JID, card)
    assert "1." in f.messages[-1]["text"]
    wrong = f.payload("1", "other")
    wrong["data"]["key"]["remoteJid"] = "12025550197@s.whatsapp.net"
    await f.emit(wrong)
    stale = f.payload("1", "stale-ref")
    stale["data"]["message"] = {
        "extendedTextMessage": {"text": "1", "contextInfo": {"stanzaId": "old"}}
    }
    await f.emit(stale)
    await until(lambda: f.messages[-1]["text"].startswith("That card has expired"))
    sent = await send_reply(c, JID, card)
    choice = f.payload("1", "choice")
    choice["data"]["message"] = {
        "extendedTextMessage": {"text": "1", "contextInfo": {"stanzaId": sent.id}}
    }
    await f.emit(choice)
    await f.emit(f.payload("hello", "end"))
    await until(
        lambda: f.received
        and isinstance(f.received[-1], Message)
        and f.received[-1].text == "hello"
    )
    assert (
        Message(
            "12025550197@s.whatsapp.net",
            "12025550197@s.whatsapp.net",
            None,
            "1",
            occurred_at=f.clock,
        )
        in f.received
    )
    assert [e for e in f.received if e.conversation == JID] == [
        ButtonPress(JID, JID, "choice", 3, "hash", action="pick_contact"),
        Message(JID, JID, None, "hello", occurred_at=f.clock),
    ]


@pytest.mark.asyncio
async def test_cloud_is_unverified_until_current_inbound_and_new_identity_stops_send(fixture):
    f = fixture
    f.mode = "WHATSAPP-BUSINESS"
    c = await f.channel(f.url)
    assert not f.paired and c.health().state == "connecting"
    assert "/instance/connect/fixture" not in f.calls
    await f.emit(f.payload("Hello"))
    await until(lambda: bool(f.received))
    assert len(f.paired) == 1 and f.paired[0].sending_number == "80000001"
    assert f.paired[0].mode == "WHATSAPP-BUSINESS" and f.paired[0].instance_id == UID
    assert c.health().state == "ready" and not c.cloud_live_tested
    await c.send_text(JID, "Cloud fixture reply")
    delivered = list(f.messages)
    assert delivered == [{"number": JID, "text": "Cloud fixture reply"}]
    f.mode = "WHATSAPP-BAILEYS"
    with pytest.raises(ConnectionError):
        await c.send_text(JID, "private fixture")
    assert f.messages == delivered


@pytest.mark.asyncio
async def test_unpaired_qr_never_verifies_and_open_requires_real_owner(fixture):
    f = fixture
    f.state = "close"
    f.sender = None
    c = await f.channel(f.url)
    assert not f.paired and c.health().state == "connecting"
    import base64

    sample = b"\x89PNG\r\n\x1a\nfixture"
    qr = {
        "instance": INSTANCE,
        "event": "qrcode.updated",
        "data": {
            "qrcode": {"base64": "data:image/png;base64," + base64.b64encode(sample).decode()}
        },
    }
    await f.ws.emit("qrcode.updated", qr, to=f.sid, namespace="/fixture")
    await until(lambda: sample in f.qrs)
    f.state = "open"
    f.sender = DEVICE
    await f.ws.emit(
        "connection.update",
        {"instance": INSTANCE, "event": "connection.update", "data": {"state": "open"}},
        to=f.sid,
        namespace="/fixture",
    )
    await until(lambda: len(f.paired) == 1)
    assert f.qrs[-1] is None


@pytest.mark.asyncio
async def test_qr_for_wrong_mode_never_prompts_even_while_unpaired(fixture):
    f = fixture
    f.mode = "WHATSAPP-BUSINESS"
    f.state = "close"
    qrs = []

    async def qr(value):
        qrs.append(value)

    chan = EvolutionChannel(
        url=f.url,
        instance=INSTANCE,
        api_key=f.key,
        mode="WHATSAPP-BAILEYS",
        sending_number="12025550198",
        on_qr=qr,
    )
    await chan.start(lambda e: None)
    try:
        await until(lambda: chan.health().state == "reconnecting" or "subscribe" in f.calls)
        assert "/instance/connect/fixture" not in f.calls and "subscribe" not in f.calls
        assert not any(qrs) and f.key not in repr(chan.health())
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_scope_filters_group_stale_cloud_and_denies_UNSUPPORTED_sends(fixture):
    f = fixture
    f.mode = "WHATSAPP-BUSINESS"
    c = await f.channel(f.url)
    await f.emit(f.payload("old", "old", when=1000))
    echo = f.payload("own", "echo")
    echo["data"]["key"]["fromMe"] = True
    await f.emit(echo)
    group = f.payload("group", "group")
    group["data"]["key"]["remoteJid"] = "12025550197@g.us"
    await f.emit(group)
    await asyncio.sleep(0.04)
    assert not f.paired and not f.received
    with pytest.raises(ConnectionError):
        await c.send_text(JID, "unverified")
    await f.emit(f.payload("now"))
    await until(lambda: len(f.received) == 1)
    with pytest.raises(ValueError):
        await c.send_text("123@g.us", "never")
    with pytest.raises(ValueError):
        await send_reply(c, JID, "never", proactive=True)
    assert not f.messages


@pytest.mark.asyncio
async def test_mismatched_sending_number_blocks_replies_and_clears_choice(fixture):
    f = fixture
    channel = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    before = list(f.messages)
    f.sender = "12025550191@s.whatsapp.net"
    with pytest.raises(ConnectionError) as error:
        await channel.send_text(JID, "not for other install")
    assert f.messages == before
    assert f.key not in str(error.value) and channel.health().state != "ready"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.invalid",
        "https://embedded:credential@example.invalid",
        "https://example.invalid/path",
        "https://example.invalid/?key=test",
    ],
)
def test_endpoint_is_scoped_without_embedded_credentials(url):
    with pytest.raises(ValueError, match="endpoint"):
        EvolutionChannel(
            url=url,
            instance=INSTANCE,
            mode="WHATSAPP-BAILEYS",
            sending_number="12025550198",
            api_key="dummy",
        )


@pytest.mark.asyncio
async def test_qr_expires_without_subsequent_socket_event(fixture, monkeypatch):
    from ava_bot.channels import evolution

    f = fixture
    f.state, f.sender = "close", None
    monkeypatch.setattr(evolution, "QR_DISPLAY_SECONDS", 0.04)
    await f.channel(f.url)
    await f.ws.emit(
        "qrcode.updated",
        {
            "instance": INSTANCE,
            "event": "qrcode.updated",
            "data": {"qrcode": {"base64": "data:image/png;base64,iVBORw0KGgpmaXh0dXJl"}},
        },
        to=f.sid,
        namespace="/fixture",
    )
    await until(lambda: any(f.qrs))
    await until(lambda: f.qrs[-1] is None)
    assert not f.paired


@pytest.mark.asyncio
async def test_expired_number_does_not_select_and_configured_mode_is_public(fixture):
    f = fixture
    c = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    assert c.mode == "WHATSAPP-BAILEYS"
    card = Card("contacts", (), (Button("First", "pick_contact", "choice", 2, "hash"),))
    await send_reply(c, JID, card)
    f.clock += 601
    await f.emit(f.payload("1", "after-expiration"))
    await f.emit(f.payload("hello", "sentinel"))
    await until(lambda: bool(f.received))
    assert f.received == [Message(JID, JID, None, "hello", occurred_at=f.clock)]


@pytest.mark.asyncio
async def test_ambiguous_bare_number_cannot_select_a_replacement_card(fixture):
    f = fixture
    c = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    first = Card("contacts", (), (Button("First", "pick_contact", "old", 1, "old-hash"),))
    second = Card("contacts", (), (Button("Next", "pick_contact", "new", 2, "new-hash"),))
    await send_reply(c, JID, first)
    sent = await send_reply(c, JID, second)
    await f.emit(f.payload("1", "unquoted-ambiguous"))
    await f.emit(f.payload("mark", "sentinel"))
    await until(lambda: any(isinstance(x, Message) for x in f.received))
    assert f.received == [Message(JID, JID, None, "mark", occurred_at=f.clock)]
    assert f.messages[-1]["text"] == "That card has expired. Ask again to get a new one."
    sent = await send_reply(c, JID, second)
    selection = f.payload("1", "quoted")
    selection["data"]["message"] = {
        "extendedTextMessage": {"text": "1", "contextInfo": {"stanzaId": sent.id}}
    }
    await f.emit(selection)
    await until(lambda: len(f.received) == 2)
    assert f.received[-1] == ButtonPress(JID, JID, "new", 2, "new-hash", action="pick_contact")


@pytest.mark.parametrize(
    ("entered", "origin"),
    [
        ("HTTPS://Fake.Example:443/", "https://fake.example"),
        ("http://[::1]:8071/", "http://[::1]:8071"),
    ],
)
def test_equivalent_endpoint_spelling_yields_stable_installation_origin(entered, origin):
    c = EvolutionChannel(
        url=entered,
        instance=INSTANCE,
        mode="WHATSAPP-BAILEYS",
        sending_number="12025550198",
        api_key="dummy",
    )
    assert c._peer.url == origin


@pytest.mark.asyncio
async def test_cloud_never_interprets_linked_device_identity_as_a_phone_number(fixture):
    f = fixture
    f.mode = "WHATSAPP-BUSINESS"
    c = await f.channel(f.url)
    item = f.payload("unconfirmed", "unmapped")
    item["data"]["key"]["remoteJid"] = "12025550199@lid"
    await f.emit(item)
    await f.emit(f.payload("verified", "sentinel"))
    await until(lambda: any(event.text == "verified" for event in f.received))
    assert [m.text for m in f.received] == ["verified"]
    with pytest.raises(ValueError):
        await c.send_text("12025550199@lid", "never")
    assert not f.messages


async def test_delayed_customer_message_keeps_native_timestamp(fixture):
    f = fixture
    await f.channel(f.url)
    await until(lambda: bool(f.paired))
    original = f.clock
    f.clock += 180
    await f.emit(f.payload("delayed fixture", when=original))
    await until(lambda: bool(f.received))
    assert f.received[0].occurred_at == original


@pytest.mark.asyncio
async def test_digits_without_a_card_go_to_core_and_intervening_report_clears_only_its_room(
    fixture,
):
    f = fixture
    channel = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    await f.emit(f.payload("1", "no-card"))
    await f.emit(f.payload("sentinel", "sentinel-a"))
    await until(lambda: any(getattr(e, "text", None) == "sentinel" for e in f.received))
    assert [e.text for e in f.received] == ["1", "sentinel"]
    card = Card("contacts", (), (Button("Select", "pick_contact", "item", 1, "hash"),))
    await send_reply(channel, JID, card)
    await channel.send_text("12025550197@s.whatsapp.net", "Other room report")
    await f.emit(f.payload("1", "valid"))
    await until(lambda: any(isinstance(e, ButtonPress) for e in f.received))
    await send_reply(channel, JID, card)
    await channel.send_text(JID, "Scheduled report")
    await f.emit(f.payload("1", "after-report"))
    await f.emit(f.payload("end", "sentinel-b"))
    await until(lambda: getattr(f.received[-1], "text", None) == "end")
    assert f.received[-2] == Message(JID, JID, None, "1", occurred_at=f.clock)
    assert sum(isinstance(e, ButtonPress) for e in f.received) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("choice,elapsed", [("2", 0), ("1", 601), ("32323", 0)])
async def test_unavailable_numbered_choice_gets_actionable_native_reply(fixture, choice, elapsed):
    f = fixture
    channel = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    await send_reply(
        channel, JID, Card("contacts", (), (Button("Select", "pick_contact", "item", 2, "hash"),))
    )
    f.clock += elapsed
    await f.emit(f.payload(choice, "attempt"))
    await f.emit(f.payload("end", "end"))
    await until(lambda: f.received and getattr(f.received[-1], "text", None) == "end")
    assert f.messages[-1] == {
        "number": JID,
        "text": "That card has expired. Ask again to get a new one.",
        "delay": 1000,
    }
    assert len(f.received) == 1


@pytest.mark.asyncio
async def test_action_card_quotes_native_confirmation_and_never_numbers_it(fixture):
    f = fixture
    c = await f.channel(f.url)
    await until(lambda: bool(f.paired))
    card = Card("action_review", (("Action", "Update sample"),),
                (Button("Confirm", "confirm", "e"*32, 1, "f"*64),))
    sent = await send_reply(c, JID, card)
    assert 'Reply directly to this message with "confirm".' in f.messages[-1]["text"]
    assert "1." not in f.messages[-1]["text"]
    event = f.payload("confirm", "reply")
    event["data"]["message"] = {"extendedTextMessage": {"text":"confirm", "contextInfo":{"stanzaId": sent.id}}}
    await f.emit(event)
    await until(lambda: bool(f.received))
    assert f.received[-1] == Message(JID, JID, None, "confirm", reply_to=sent.id, occurred_at=f.clock)
