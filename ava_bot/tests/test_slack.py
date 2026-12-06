# SPDX-License-Identifier: Elastic-2.0
import asyncio
import copy

import pytest

from ava_bot.channels.base import Button, Card, Message
from ava_bot.channels.slack import SlackChannel, SlackInstallation

INSTALL = SlackInstallation("T00000001", "A00000001", "U00000002")
BOT = "B00000001"
ROOM = "C00000001"
STAMP = "2000.900000"
SCOPES = (
    "chat:write,app_mentions:read,im:history,users:read,"
    "channels:read,groups:read,channels:history,groups:history"
)


def envelope(case):
    user = "U00000001"
    if case == "bound-button":
        return {
            "type": "interactive",
            "envelope_id": "button-receipt",
            "payload": {
                "type": "block_actions", "api_app_id": INSTALL.app_id,
                "team": {"id": INSTALL.team_id}, "user": {"id": user, "team_id": INSTALL.team_id},
                "channel": {"id": ROOM}, "message": {"ts": STAMP, "bot_id": BOT},
                "container": {"type": "message", "channel_id": ROOM, "message_ts": STAMP},
                "actions": [{"type": "button", "action_id": "pick_contact",
                             "action_ts": "2001.999999", "value": "unknown"}],
            },
        }
    assert case in {"dm", "thread-mention"}
    group = case == "thread-mention"
    event = {
        "type": "app_mention" if group else "message", "ts": "2001.000001", "user": user,
        "channel_type": "channel" if group else "im", "channel": ROOM if group else "D00000001",
        "text": "fixture",
    }
    if group:
        event.update(text=f"<@{INSTALL.bot_user_id}> fixture", thread_ts="2000.800000")
    return {
        "type": "events_api", "envelope_id": case,
        "payload": {
            "type": "event_callback", "team_id": INSTALL.team_id, "api_app_id": INSTALL.app_id,
            "event_id": "EvMention" if group else "EvDirect", "event_time": 2001,
            "event": event, "authorizations": [{
                "team_id": INSTALL.team_id, "user_id": INSTALL.bot_user_id,
                "is_bot": True, "is_enterprise_install": False,
            }],
        },
    }


async def until(pred):
    async with asyncio.timeout(1):
        while not pred():
            await asyncio.sleep(0)


class Response(dict):
    def __init__(self, scopes=SCOPES, **values):
        super().__init__(ok=True, **values)
        self.headers = {"x-oauth-scopes": scopes}


class Transport:
    def __init__(self, *, scopes=SCOPES):
        self.auth_calls = 0
        self.hello_consumed = 0
        self.scopes = scopes
        self.frames = asyncio.Queue()
        self.acks = []
        self.writes = []
        self.opened = []
        self.ephemeral = []
        self.team = INSTALL.team_id
        self.app = INSTALL.app_id
        self.user = INSTALL.bot_user_id
        self.bots_app = INSTALL.app_id
        self.bots_calls = 0
        self.reject_ack = False
        self.closed = False

    async def auth_test(self):
        self.auth_calls += 1
        return Response(self.scopes, team_id=self.team, user_id=self.user, bot_id=BOT)

    async def bots_info(self, *, bot):
        self.bots_calls += 1
        return Response(bot={"id": bot, "app_id": self.bots_app, "user_id": self.user})

    async def conversations_info(self, *, channel):
        return Response(channel={"id": channel, "name": "ops-team"})

    async def users_conversations(self, *, types, limit, cursor=None):
        assert types == "public_channel,private_channel"
        if cursor is None:
            return Response(channels=[{"id": ROOM}, {"id": "D00000001"}],
                            response_metadata={"next_cursor": "page2"})
        return Response(channels=[{"id": "G00000002"}], response_metadata={"next_cursor": ""})

    async def connect(self):
        self.closed = False
        self.frames.put_nowait({"type": "hello", "connection_info": {"app_id": self.app}})

    async def receive(self):
        frame = await self.frames.get()
        if isinstance(frame, Exception):
            raise frame
        if frame.get("type") == "hello":
            self.hello_consumed += 1
        return frame

    async def ack(self, envelope_id):
        if self.reject_ack:
            raise ConnectionError("synthetic problem")
        self.acks.append(envelope_id)

    async def close(self):
        self.closed = True

    async def chat_postMessage(self, **params):
        self.writes.append(params)
        return Response(channel=params["channel"], ts=STAMP)

    async def chat_update(self, **params):
        return await self.chat_postMessage(**params)

    async def chat_postEphemeral(self, **params):
        assert self.acks
        self.ephemeral.append(params)
        return Response()

    async def conversations_open(self, *, users):
        self.opened.append(users)
        return Response(channel={"id": "D00000001"})


class Harness:
    def __init__(self, *, on_verified=None, installation=INSTALL, **kwargs):
        self.api = Transport(**kwargs)
        self.now = 2000
        self.retries = asyncio.Queue()
        self.events = []
        self.channel = SlackChannel(
            installation=installation,
            on_verified=on_verified,
            clients=lambda: (self.api, self.api),
            clock=lambda: self.now,
            sleep=lambda _: self.retries.get(),
        )

    async def start(self):
        async def dispatch(event):
            assert self.api.acks
            self.events.append(event)

        await self.channel.start(dispatch)
        await until(
            lambda: self.api.hello_consumed or self.channel.health().state == "reconnecting"
        )
        self.now = 2002

    async def feed(self, raw):
        count = len(self.api.acks)
        self.api.frames.put_nowait(raw)
        await until(lambda: len(self.api.acks) > count)
        await asyncio.sleep(0)

    async def bind(self):
        await self.feed(envelope("dm"))
        await until(lambda: self.channel.health().state == "ready" and self.events)

    async def stop(self):
        await self.channel.stop()


@pytest.mark.parametrize("kind", ["dm", "thread-mention"])
async def test_normalizes_messages_and_deduplicates_reissued_envelopes(kind):
    h = Harness()
    await h.start()
    try:
        raw = envelope(kind)
        await h.feed(raw)
        await h.feed(dict(raw, envelope_id="second-receipt"))
        room = ROOM if kind == "thread-mention" else "D00000001"
        group = ROOM if kind == "thread-mention" else None
        assert h.events == [Message("U00000001", room, group, "fixture",
                                    thread_ts="2000.800000" if group else None)]
        assert h.api.acks == [kind, "second-receipt"]
    finally:
        await h.stop()


@pytest.mark.parametrize(("field", "invalid"), [
    ("bot_id", BOT), ("bot_profile", {"id": BOT}), ("hidden", True),
    ("subtype", "message_changed"), ("subtype", "message_deleted"), ("user", INSTALL.bot_user_id),
    ("team", "TFOREIGN"), ("user_team", "TFOREIGN"), ("source_team", "TFOREIGN"),
    ("channel_type", "mpim"), ("channel_type", "channel"), ("channel", ROOM),
    ("ts", "yesterday"), ("thread_ts", "invalid"), ("text", ""), ("text", "a" * 4097),
])
async def test_ignores_nonhuman_or_out_of_scope_direct_events(field, invalid):
    h = Harness()
    await h.start()
    try:
        raw = envelope("dm")
        raw["payload"]["event"][field] = invalid
        await h.feed(raw)
        assert not h.events
    finally:
        await h.stop()


@pytest.mark.parametrize(("field", "invalid"), [
    ("event_id", ""), ("event_time", 1500), ("event_time", 8000),
    ("is_ext_shared_channel", True), ("team_id", "TFOREIGN"), ("api_app_id", "AOTHER"),
])
async def test_acknowledges_and_discards_ineligible_envelopes(field, invalid):
    h = Harness()
    await h.start()
    try:
        raw = envelope("dm")
        raw["payload"][field] = invalid
        await h.feed(raw)
        assert not h.events
    finally:
        await h.stop()


@pytest.mark.parametrize(
    "defect", ["team", "app", "bot", "mixed_pair", "no_authorizations", "enterprise"]
)
async def test_identity_mismatch_stops_connection_and_unauthorized_events_never_dispatch(defect):
    h = Harness(scopes=SCOPES + ",im:write")
    if defect in {"team", "app"}:
        setattr(h.api, defect, "T00000009" if defect == "team" else "A00000009")
    if defect == "bot":
        h.api.user = "U00000009"
    await h.start()
    try:
        raw = envelope("dm")
        if defect == "mixed_pair":
            raw["payload"]["authorizations"][0]["user_id"] = "U00000009"
        if defect == "no_authorizations":
            del raw["payload"]["authorizations"]
        if defect == "enterprise":
            raw["payload"]["authorizations"][0]["is_enterprise_install"] = True
        h.api.frames.put_nowait(raw)
        await until(lambda: h.api.acks or h.channel.health().state == "reconnecting")
        assert not h.events and not h.api.writes and not h.api.opened
        if defect not in {"team", "app", "bot"}:
            # These frames fail their own authorization. No business event reaches Core.
            assert h.api.acks and h.channel.health().state == "ready"
            return
        assert not h.channel.capabilities.proactive
        with pytest.raises((ValueError, ConnectionError)):
            await h.channel.send_text("D00000001", "private")
        with pytest.raises((ValueError, ConnectionError)):
            await h.channel.open_direct("U00000001")
        assert not h.api.writes and not h.api.opened
    finally:
        await h.stop()


async def test_thread_scope_and_optional_proactive_delivery():
    for additional in ("", ",im:write"):
        h = Harness(scopes=SCOPES + additional)
        await h.start()
        try:
            await h.bind()
            await h.feed(envelope("thread-mention"))
            event = h.events[-1]
            sent = await h.channel.send_text(
                event.conversation, "Value: <!channel> &", thread_ts=event.thread_ts
            )
            assert sent.conversation == ROOM and sent.id == STAMP
            posted = h.api.writes[-1]
            assert posted["thread_ts"] == "2000.800000" and posted["channel"] == ROOM
            # mrkdwn renders the chat style's bold and bullets; mentions stay escaped.
            assert posted["mrkdwn"] is True and posted["unfurl_links"] is False
            assert "<!channel>" not in posted["text"] and posted["text"] == "Value: &lt;!channel&gt; &amp;"
            assert all(b["text"]["type"] == "mrkdwn" and "<!channel>" not in b["text"]["text"] for b in posted["blocks"])
            assert h.channel.capabilities.proactive is bool(additional)
            if additional:
                assert await h.channel.open_direct("U00000001") == "D00000001"
                assert h.api.opened == ["U00000001"]
            else:
                with pytest.raises(ValueError):
                    await h.channel.open_direct("U00000001")
                assert h.api.opened == []
        finally:
            await h.stop()


async def test_start_and_reconnect_bind_before_receiving_any_customer_message():
    from unittest.mock import AsyncMock
    verified = AsyncMock()
    h = Harness(scopes=SCOPES + ",im:write", on_verified=verified)
    await h.start()
    try:
        for attempt in (1, 2):
            await until(lambda: h.api.hello_consumed == attempt)
            assert h.channel.health().state == "ready"
            assert h.channel.capabilities.proactive
            assert h.api.auth_calls == verified.await_count == attempt
            verified.assert_awaited_with(INSTALL, True)
            assert await h.channel.open_direct("U00000001") == "D00000001"
            assert not h.events and not h.api.acks
            h.api.frames.put_nowait({"type": "disconnect"})
            await until(lambda: h.channel.health().state == "reconnecting")
            assert not h.channel.capabilities.proactive
            with pytest.raises(ConnectionError):
                await h.channel.open_direct("U00000001")
            if attempt == 1:
                h.retries.put_nowait(None)
    finally:
        await h.stop()


async def test_reconnect_after_failed_ack_rechecks_identity_and_capability():
    h = Harness(scopes=SCOPES + ",im:write")
    await h.start()
    try:
        h.api.reject_ack = True
        h.api.frames.put_nowait(envelope("dm"))
        await until(lambda: h.channel.health().state == "reconnecting")
        assert h.events == [] and h.api.acks == []
        h.api.reject_ack = False
        h.api.scopes = SCOPES
        h.retries.put_nowait(None)
        await until(lambda: h.api.hello_consumed == 2)
        assert h.channel.health().state == "ready"
        assert not h.channel.capabilities.proactive
        with pytest.raises(ValueError):
            await h.channel.open_direct("U00000001")
    finally:
        await h.stop()


async def test_core_registration_failure_never_admits_native_output():
    from unittest.mock import AsyncMock
    h = Harness(scopes=SCOPES + ",im:write", on_verified=AsyncMock(side_effect=ValueError("refused")))
    await h.start()
    try:
        await until(lambda: h.channel.health().state == "reconnecting")
        assert not h.channel.capabilities.proactive
        with pytest.raises(ConnectionError):
            await h.channel.send_text(ROOM, "fixture")
        assert h.api.writes == []
    finally:
        await h.stop()


async def test_bounded_controls_keep_native_room_sender_thread_and_exact_card_then_expire():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        await h.feed(envelope("thread-mention"))
        source = h.events[-1]
        card = Card(
            "contacts",
            (("Name", "Example"),),
            (
                Button("First", "pick_contact", "p", 1, "a" * 64),
                Button("Second", "pick_contact", "q", 1, "b" * 64),
            ),
        )
        sent = await h.channel.reply(source, card)
        posted = h.api.writes[-1]
        assert posted["channel"] == source.group and posted["thread_ts"] == source.thread_ts
        for block in posted["blocks"]:
            ids = [e["action_id"] for e in block.get("elements", ())]
            assert len(ids) == len(set(ids))
        first = next(block["elements"][0] for block in posted["blocks"] if "elements" in block)
        assert first["value"] not in {"p", "q"}
        base = envelope("bound-button")
        base["payload"]["actions"][0]["value"] = first["value"]
        base["payload"]["message"]["thread_ts"] = source.thread_ts
        for bad in ("user", "channel", "message", "thread"):
            raw = copy.deepcopy(base)
            if bad == "user":
                raw["payload"]["user"]["id"] = "U00000009"
            if bad == "channel":
                raw["payload"]["channel"]["id"] = "C00000009"
            if bad == "thread":
                raw["payload"]["message"]["thread_ts"] = "2000.010000"
            if bad == "message":
                raw["payload"]["container"]["message_ts"] = "2000.010000"
            start = len(h.events)
            await h.feed(raw)
            assert len(h.events) == start
        await h.feed(base)
        assert h.events[-1].reply_to == sent.id and h.events[-1].thread_ts == source.thread_ts
        await h.feed(dict(base, envelope_id="reissued-envelope"))
        assert len(h.events) == 3
        edited = await h.channel.edit(sent, "Done")
        assert edited == sent
        await h.feed(base)
        assert len(h.events) == 3
        h.now += 700
        await h.feed(base)
        assert len(h.events) == 3
    finally:
        await h.stop()


async def test_other_group_member_receives_only_one_fixed_ephemeral_for_their_own_action():
    h = Harness()
    await h.start()
    try:
        await h.feed(envelope("thread-mention"))
        original = h.events[-1]
        card = Card("contacts", (("Secret", "private marker"),), (Button("Select","pick_contact","sensitive-id",1,"a"*64),))
        await h.channel.reply(original,card)
        token = next(b["elements"][0]["value"] for b in h.api.writes[0]["blocks"] if "elements" in b)
        press = envelope("bound-button")
        payload = press["payload"]
        payload["actions"][0]["value"] = token
        payload["message"]["thread_ts"] = original.thread_ts
        payload["user"]["id"] = "U00000009"
        for section,key,value in [
            ("team","id","TFOREIGN"), ("user","team_id","TFOREIGN"),
            ("container","message_ts","2000.400000"), ("message","bot_id","BOTHER"),
            ("message","thread_ts","2000.500000"), ("actions","action_ts","10.000000"),
        ]:
            forged = copy.deepcopy(press)
            item = forged["payload"][section]
            (item[0] if section == "actions" else item)[key] = value
            await h.feed(forged)
            assert not h.api.ephemeral
        await h.feed(press)
        await h.feed(dict(press,envelope_id="duplicate"))
        assert h.api.ephemeral == [{"channel": ROOM, "user":"U00000009",
            "text":"Only the person who requested this can use it. Send your own request in a direct message."}]
        assert len(h.events)==len(h.api.writes)==1 and not h.api.opened
        async def unavailable(**params):
            raise ConnectionError("private hint unavailable")
        h.api.chat_postEphemeral = unavailable
        failed = copy.deepcopy(press)
        failed["payload"]["actions"][0]["action_ts"] = "2002.000001"
        await h.feed(failed)
        assert h.channel.health().state == "ready"
        assert len(h.events) == len(h.api.writes) == 1
        payload["user"]["id"] = original.user
        await h.feed(press)
        assert len(h.events)==2 and len(h.api.ephemeral)==1
    finally:
        await h.stop()


async def test_disconnect_during_backoff_and_slow_dispatch_does_not_block_second_ack():
    h = Harness()
    frozen = asyncio.Event()
    seen = []

    async def work(e):
        if not seen:
            await frozen.wait()
        seen.append(e)

    await h.channel.start(work)
    try:
        await until(lambda: h.api.hello_consumed)
        h.now = 2002
        await h.feed(envelope("dm"))
        await h.feed(envelope("thread-mention"))
        assert h.api.acks == ["dm", "thread-mention"] and not seen
        frozen.set()
        await until(lambda: len(seen) == 2)
        h.api.frames.put_nowait(ConnectionError())
        await until(lambda: h.channel.health().state == "reconnecting")
        await asyncio.wait_for(h.stop(), 1)
        assert h.api.closed and h.channel.health().state == "stopped"
    finally:
        frozen.set()
        await h.stop()


async def test_pinned_sdk_socket_hello_ack_and_web_reply_over_isolated_loopback(monkeypatch):
    import os
    from importlib.metadata import version
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from slack_sdk.web.async_client import AsyncWebClient

    assert version("slack-sdk") == "3.46.0"
    for key in tuple(os.environ):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            monkeypatch.delenv(key)
    acks = asyncio.Queue()
    room = asyncio.Queue()
    accepted = asyncio.Event()

    async def auth(request):
        assert request.headers["Authorization"] == "Bearer xoxb-fixture"
        return web.json_response(
            {"ok": True, "team_id": INSTALL.team_id, "user_id": INSTALL.bot_user_id, "bot_id": BOT},
            headers={"X-OAuth-Scopes": SCOPES},
        )

    async def open_socket(request):
        assert request.headers["Authorization"] == "Bearer xapp-fixture"
        return web.json_response(
            {"ok": True, "url": str(server.make_url("/socket")).replace("http:", "ws:", 1)}
        )

    async def socket(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"type": "hello", "connection_info": {"app_id": INSTALL.app_id}})
        await ws.send_json(envelope("dm"))
        async for msg in ws:
            await acks.put(msg.json())
        return ws

    async def post(request):
        assert request.headers["Authorization"] == "Bearer xoxb-fixture"
        params = await request.json()
        await room.put(params)
        return web.json_response({"ok": True, "channel": params["channel"], "ts": STAMP})

    app = web.Application()
    app.add_routes(
        [
            web.post("/api/auth.test", auth),
            web.post("/api/apps.connections.open", open_socket),
            web.get("/socket", socket),
            web.post("/api/chat.postMessage", post),
        ]
    )
    async with TestServer(app, host="127.0.0.1") as server:
        orig = AsyncWebClient.__init__

        def local_web(self, *args, **kwargs):
            return orig(self, *args, base_url=str(server.make_url("/api/")), **kwargs)

        monkeypatch.setattr(AsyncWebClient, "__init__", local_web)
        channel = SlackChannel(
            installation=INSTALL,
            app_token="xapp-fixture",
            bot_token="xoxb-fixture",
            clock=lambda: 2000,
        )

        async def handle(e):
            await channel.reply(e, "safe reply")
            accepted.set()

        try:
            await channel.start(handle)
            await asyncio.wait_for(accepted.wait(), 3)
            assert await acks.get() == {"envelope_id": "dm"}
            assert (await room.get())["channel"] == "D00000001"
        finally:
            await channel.stop()


async def test_group_contact_card_needs_the_specific_approved_audience_and_edits_keep_it():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        card = Card(
            "contacts", (("Value", "example"),), (Button("Pick", "pick_contact", "p", 1, "a" * 64),)
        )
        with pytest.raises(ValueError, match="audience"):
            await h.channel.send_card(ROOM, card)
        ref = await h.channel.send_card(ROOM, card, audience_user="U00000001")
        await h.channel.edit(ref, card)
        value = h.api.writes[-1]["blocks"][-1]["elements"][0]["value"]
        raw = envelope("bound-button")
        raw["payload"]["actions"][0]["value"] = value
        stranger = copy.deepcopy(raw)
        stranger["payload"]["user"]["id"] = "U00000009"
        await h.feed(stranger)
        assert len(h.events) == 1
        await h.feed(raw)
        assert h.events[-1].item_id == "p"
    finally:
        await h.stop()


async def test_confirmation_button_requires_direct_room_and_exact_native_binding():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        card = Card("action_review", (("Action", "Update sample"),),
                    (Button("Confirm", "confirm", "e"*32, 1, "f"*64),))
        room = "D00000001"
        source = h.events[-1]
        sent = await h.channel.reply(source, card)
        controls = next(block["elements"] for block in h.api.writes[-1]["blocks"] if "elements" in block)
        press = envelope("bound-button")
        payload = press["payload"]
        payload["actions"][0].update(action_id="confirm", value=controls[0]["value"])
        payload["channel"]["id"] = room
        payload["container"]["channel_id"] = room
        await h.feed(press)
        assert h.events[-1].action == "confirm" and h.events[-1].reply_to == sent.id
        with pytest.raises(ValueError):
            await h.channel.send_card(ROOM, card, audience_user=source.user)
    finally:
        await h.stop()


def bot_event(event, key="EvMember"):
    raw = envelope("dm")
    raw["envelope_id"] = key
    raw["payload"]["event_id"] = key
    raw["payload"]["event"] = event
    return raw


async def test_unpinned_install_derives_identity_from_both_tokens():
    verified = []

    async def record(installation, proactive):
        verified.append(installation)

    h = Harness(installation=None, on_verified=record)
    await h.start()
    try:
        await h.bind()
        assert verified == [INSTALL] and h.api.bots_calls == 1
    finally:
        await h.stop()


async def test_unpinned_install_refuses_socket_of_another_app():
    verified = []

    async def record(installation, proactive):
        verified.append(installation)

    h = Harness(installation=None, on_verified=record)
    h.api.app = "A00000009"
    await h.start()
    try:
        await until(lambda: h.channel.health().state == "reconnecting")
        assert not verified and not h.channel._peer.bound
    finally:
        await h.stop()


async def test_pinned_install_keeps_configured_checks_without_bot_lookup():
    h = Harness()
    h.api.bots_app = "A00000009"
    await h.start()
    try:
        await h.bind()
        assert h.api.bots_calls == 0
    finally:
        await h.stop()


async def test_only_own_membership_changes_are_reported():
    h = Harness()
    changes = []

    async def record(*change):
        changes.append(change)

    h.channel.on_group = record
    await h.start()
    try:
        await h.bind()
        joined = {"type": "member_joined_channel", "user": INSTALL.bot_user_id,
                  "channel": ROOM, "channel_type": "C", "team": INSTALL.team_id,
                  "inviter": "U00000001"}
        await h.feed(bot_event(dict(joined, user="U00000005", inviter=INSTALL.bot_user_id), "EvOther"))
        await h.feed(bot_event(joined, "EvJoin"))
        await h.feed(bot_event({"type": "member_left_channel", "user": INSTALL.bot_user_id,
                                "channel": ROOM, "channel_type": "C"}, "EvLeave"))
        await h.feed(bot_event({"type": "channel_left", "channel": ROOM, "actor_id": "U00000001"},
                               "EvRemoved"))
        assert changes == [
            (True, ROOM, "ops-team", "U00000001"),
            (False, ROOM, None, None),
            (False, ROOM, None, None),
        ]
        assert len(h.events) == 1
    finally:
        await h.stop()


async def test_channel_message_and_its_mention_dispatch_once():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        mention = envelope("thread-mention")
        plain = copy.deepcopy(mention)
        plain["envelope_id"] = "plain"
        plain["payload"]["event_id"] = "EvPlain"
        plain["payload"]["event"]["type"] = "message"
        await h.feed(plain)
        await h.feed(mention)
        other = copy.deepcopy(plain)
        other["envelope_id"] = "other"
        other["payload"]["event_id"] = "EvOtherPost"
        other["payload"]["event"].update(ts="2001.000002", text="no mention")
        await h.feed(other)
        assert h.events[1:] == [
            Message("U00000001", ROOM, ROOM, "fixture", thread_ts="2000.800000"),
            Message("U00000001", ROOM, ROOM, "no mention", thread_ts="2000.800000"),
        ]
    finally:
        await h.stop()


async def test_each_connection_reports_the_channels_the_bot_is_in():
    h = Harness()
    syncs = []

    async def record(groups):
        syncs.append(groups)

    h.channel.on_membership_sync = record
    await h.start()
    try:
        await h.bind()
        h.api.frames.put_nowait(ConnectionError("synthetic drop"))
        await until(lambda: h.channel.health().state == "reconnecting")
        h.retries.put_nowait(None)
        await until(lambda: len(syncs) == 2)
        assert syncs == [[ROOM, "G00000002"]] * 2
    finally:
        await h.stop()


async def test_user_locale_is_cached_for_a_day_and_null_on_failure():
    h = Harness()
    calls = []

    async def users_info(*, user):
        calls.append(user)
        if user == "U00000009":
            raise ConnectionError("synthetic")
        return Response(user={"id": user, "locale": "fr-CA"})

    h.api.users_info = users_info
    await h.start()
    try:
        await h.bind()
        assert await h.channel.language("U00000001") == "fr-CA"
        assert await h.channel.language("U00000001") == "fr-CA"
        assert await h.channel.language("U00000009") is None
        h.now += 86401
        assert await h.channel.language("U00000001") == "fr-CA"
        assert calls == ["U00000001", "U00000009", "U00000001"]
    finally:
        await h.stop()


async def test_unknown_pre_restart_confirmation_replies_expired_without_handoff():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        card = Card('action_review', (('Action', 'Synthetic action'),),
                    (Button('Confirm', 'confirm', 'e' * 32, 1, 'f' * 64),))
        await h.channel.reply(h.events[-1], card)
        controls = next(block['elements'] for block in h.api.writes[-1]['blocks'] if 'elements' in block)
        token = controls[0]['value']
        await h.stop()
        await h.start()
        await until(lambda: h.channel.health().state == 'ready')
        before = len(h.events)
        press = envelope('bound-button')
        payload = press['payload']
        payload['channel']['id'] = 'D00000001'
        payload['container']['channel_id'] = 'D00000001'
        payload['actions'][0].update(action_id='confirm', value=token)
        await h.feed(press)
        assert h.api.writes[-1]['channel'] == 'D00000001'
        assert h.api.writes[-1]['text'] == 'That card is for another chat or has expired. Repeat your request to get a new one.'
        assert len(h.events) == before
    finally:
        await h.stop()


async def test_unknown_confirmation_refusal_failure_still_acks_and_keeps_receiving():
    h = Harness()
    await h.start()
    try:
        await h.bind()
        async def broken(**params):
            raise ConnectionError('synthetic post failure')
        h.api.chat_postMessage = broken
        press = envelope('bound-button')
        payload = press['payload']
        payload['channel']['id'] = 'D00000001'
        payload['container']['channel_id'] = 'D00000001'
        payload['actions'][0].update(action_id='confirm', value='Z' * 24)
        await h.feed(press)
        assert press['envelope_id'] in h.api.acks
        assert h.channel.health().state == 'ready'
        before = len(h.events)
        follow = envelope('dm')
        follow['envelope_id'] = 'dm-after-refusal'
        follow['payload']['event_id'] = 'EvDirectAfterRefusal'
        follow['payload']['event']['ts'] = '2001.500000'
        await h.feed(follow)
        await until(lambda: len(h.events) > before)
    finally:
        await h.stop()
