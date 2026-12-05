# SPDX-License-Identifier: Elastic-2.0
"""Direct, self-chat and group messages and numbered selections on one Evolution API 2.3.8 instance."""

import asyncio
import ipaddress
import json
import logging
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp
import socketio

from . import feed, markup
from .base import ButtonPress, Capabilities, ChannelHealth, Message, SentRef, register_channel
from .managed import EventDelivery, ManagedChannel
from .delivery import DeliveryHeld, valid_template

BAILEYS = "WHATSAPP-BAILEYS"
CLOUD = "WHATSAPP-BUSINESS"
DIRECT = re.compile(r"[1-9][0-9]{1,19}@(s\.whatsapp\.net|lid)")
GROUP = re.compile(r"[0-9]{6,40}(-[0-9]{6,20})?@g\.us")
GROUP_EVENTS = ("groups.upsert", "group-participants.update")
MAX_REPLY = 256 * 1024
QR_DISPLAY_SECONDS = 45
# Anti-restriction pacing for linked-device sends: sliding one-minute windows.
ROOM_SENDS_PER_MINUTE = 10
SENDS_PER_MINUTE = 30
# Evolution shows "composing" for this long before a linked-device send.
COMPOSING_MS = 1000
# A typing signal while an answer is prepared; the bot repeats it every few seconds.
TYPING_MS = 3000
ECHO_SECONDS = 600
_SDK_LOG = logging.Logger("ava-bot.evolution.socket", level=logging.CRITICAL + 1)
_SDK_LOG.addHandler(logging.NullHandler())


class Unavailable(ConnectionError):
    def __init__(self):
        super().__init__("evolution_connection_unavailable")


@dataclass(frozen=True, repr=False)
class Installation:
    origin: str
    instance: str
    instance_id: str
    mode: str
    sending_number: str


async def _discard_redirect(*args):
    raise Unavailable()


async def _noop(*args):
    pass


def _bot_name(value):
    if isinstance(value, str):
        value = " ".join(value.split())
        if 0 < len(value) <= 60 and value.isprintable():
            return value
    return "AVA"


def _title(value):
    if isinstance(value, str):
        value = " ".join(value.split())
        if 0 < len(value) <= 200 and value.isprintable():
            return value
    return None


class SendPacer:
    """Wait for a free slot under the per-room and global per-minute caps."""

    def __init__(self, clock, sleep):
        self.clock, self.sleep = clock, sleep
        self.rooms = {}
        self.all = deque()

    async def wait(self, room):
        while True:
            now = self.clock()
            for window in (self.all, *self.rooms.values()):
                while window and window[0] <= now - 60:
                    window.popleft()
            for name in [name for name, window in self.rooms.items() if not window]:
                del self.rooms[name]
            mine = self.rooms.get(room, ())
            if len(mine) < ROOM_SENDS_PER_MINUTE and len(self.all) < SENDS_PER_MINUTE:
                self.rooms.setdefault(room, deque()).append(now)
                self.all.append(now)
                return
            due = []
            if len(mine) >= ROOM_SENDS_PER_MINUTE:
                due.append(mine[0] + 60)
            if len(self.all) >= SENDS_PER_MINUTE:
                due.append(self.all[0] + 60)
            await self.sleep(max(max(due) - now, 0.05))


class EvolutionPeer:
    def __init__(
        self,
        *,
        url,
        instance,
        api_key,
        mode,
        sending_number,
        on_verified,
        on_qr,
        on_ready,
        clock,
        sleep=asyncio.sleep,
        self_mode=False,
        bot_name=None,
        groups=(),
        on_group=_noop,
        on_sync=_noop,
    ):
        endpoint = urlsplit(url)
        local = endpoint.hostname in {"localhost", "evolution-api"}
        try:
            local = local or ipaddress.ip_address(endpoint.hostname).is_loopback
        except ValueError:
            pass
        if (
            not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
            or (endpoint.scheme != "https" and not (endpoint.scheme == "http" and local))
        ):
            raise ValueError("invalid_evolution_endpoint")
        if (
            not isinstance(instance, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", instance)
            or mode not in {BAILEYS, CLOUD}
            or not isinstance(sending_number, str)
            or not re.fullmatch(r"[1-9][0-9]{1,19}", sending_number)
            or not api_key
            or type(self_mode) is not bool
            or (self_mode and mode != BAILEYS)
        ):
            raise ValueError("invalid_evolution_installation")
        host = endpoint.hostname
        if ":" in host:
            host = "[" + host + "]"
        port = endpoint.port
        if port is not None and port != {"https": 443, "http": 80}[endpoint.scheme]:
            host += f":{port}"
        self.url = f"{endpoint.scheme}://{host}"
        self.instance, self.namespace = instance, "/" + instance
        self._key, self.mode, self.sending_number = api_key, mode, sending_number
        self._on_verified, self._on_qr, self.clock = on_verified, on_qr, clock
        self._on_ready = on_ready
        self.http = self.socket = self.queue = None
        self.identity = self.verified = self.instance_id = None
        self.choices = OrderedDict()
        self.qr_timer = None
        self.self_mode = self_mode
        self.own = sending_number + "@s.whatsapp.net" if mode == BAILEYS else None
        self.update(groups=groups, bot_name=bot_name)
        self._on_group, self._on_sync = on_group, on_sync
        self.sent = OrderedDict()
        self.pacer = SendPacer(clock, sleep)

    def update(self, *, groups, bot_name):
        # Core's handshake carries the business profile's bot name ("AVA" by default) and the
        # active WhatsApp groups; in self mode only the groups the owner picked are read.
        self.signature = _bot_name(bot_name) + ": "
        self.groups = frozenset(g for g in groups or () if isinstance(g, str) and GROUP.fullmatch(g))

    def _is_group(self, room):
        return self.mode == BAILEYS and isinstance(room, str) and GROUP.fullmatch(room) is not None

    def _can_send(self, room):
        if self._is_group(room):
            return not self.self_mode or room in self.groups
        return self._is_direct(room) and (not self.self_mode or room == self.own)

    def _signed(self, room):
        return self.self_mode or self._is_group(room)

    def _echo(self, room, mid):
        now = self.clock()
        while self.sent and next(iter(self.sent.values())) <= now:
            self.sent.popitem(last=False)
        return (room, mid) in self.sent

    def _is_direct(self, room):
        return (
            isinstance(room, str)
            and DIRECT.fullmatch(room) is not None
            and (self.mode == BAILEYS or room.endswith("@s.whatsapp.net"))
        )

    async def _request(self, method, path, **kwargs):
        if self.http is None:
            raise Unavailable()
        try:
            async with self.http.request(
                method,
                self.url + path,
                headers={"apikey": self._key},
                allow_redirects=False,
                **kwargs,
            ) as response:
                if response.status not in (200, 201):
                    raise Unavailable()
                data = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(data) + len(chunk) > MAX_REPLY:
                        raise Unavailable()
                    data.extend(chunk)
                return json.loads(data)
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError):
            raise Unavailable() from None

    async def _metadata(self, *, allow_unpaired=False):
        rows = await self._request(
            "GET", "/instance/fetchInstances", params={"instanceName": self.instance}
        )
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise Unavailable()
        row = rows[0]
        try:
            uid = str(UUID(row["id"]))
        except (ValueError, TypeError, KeyError, AttributeError):
            raise Unavailable() from None
        if self.instance_id is not None and uid != self.instance_id:
            raise Unavailable()
        if row.get("name") != self.instance or row.get("integration") != self.mode:
            raise Unavailable()
        if self.mode == BAILEYS:
            owner = row.get("ownerJid")
            if allow_unpaired and not owner:
                self.instance_id = uid
                return None
            number = (
                owner.removesuffix("@s.whatsapp.net")
                if isinstance(owner, str) and owner.endswith("@s.whatsapp.net")
                else None
            )
        else:
            # Evolution's configured 'number' for Cloud is the Meta phone-number ID.
            number = row.get("number")
        if number != self.sending_number:
            raise Unavailable()
        self.instance_id = uid
        return Installation(self.url, self.instance, uid, self.mode, number)

    async def check_identity(self):
        try:
            if self.identity is None or await self._metadata() != self.identity:
                raise Unavailable()
        except Exception:
            self.verified = None
            self._on_ready(False)
            self.choices.clear()
            raise Unavailable() from None

    async def _verify(self):
        if self.verified is None:
            await self.check_identity()
            await self._on_verified(self.identity)
            self.verified = self.identity
            self._on_ready(True)
            if self.mode == BAILEYS:
                await self._sync_groups()

    async def _sync_groups(self):
        # Leave events missed while disconnected: Core drops rows for groups not listed.
        try:
            rows = await self._request(
                "GET", "/group/fetchAllGroups/" + self.instance, params={"getParticipants": "false"}
            )
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                return
            ids = [row.get("id") for row in rows]
            if len(ids) > 10000 or not all(self._is_group(group) for group in ids):
                return
            await self._on_sync(sorted(set(ids)))
        except Exception:
            # A failed listing never removes a group and never stops receiving.
            pass

    def _enqueue(self, kind, value):
        if self.queue is None:
            return
        if self.queue.full():
            while not self.queue.empty():
                self.queue.get_nowait()
            kind, value = "disconnect", None
        self.queue.put_nowait((kind, value))

    async def connect(self):
        self.queue = asyncio.Queue(maxsize=32)
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_discard_redirect)
        self.http = aiohttp.ClientSession(
            trust_env=False,
            auto_decompress=False,
            trace_configs=[trace],
            timeout=aiohttp.ClientTimeout(total=8, connect=3),
        )
        # Verify native instance and mode before asking it to initiate pairing.
        await self._metadata(allow_unpaired=True)
        if self.mode == BAILEYS:
            reply = await self._request("GET", "/instance/connect/" + self.instance)
            if isinstance(reply, dict) and isinstance(reply.get("base64"), str):
                await self._qr(reply["base64"])
        self.socket = socketio.AsyncClient(
            reconnection=False,
            http_session=self.http,
            logger=_SDK_LOG,
            engineio_logger=_SDK_LOG,
            websocket_extra_options={"max_msg_size": MAX_REPLY},
        )
        for kind in ("connection.update", "qrcode.updated", "messages.upsert", *GROUP_EVENTS):

            def handler(value, event=kind):
                self._enqueue(event, value)

            self.socket.on(kind, handler, namespace=self.namespace)
        self.socket.on(
            "disconnect", lambda *args: self._enqueue("disconnect", None), namespace=self.namespace
        )
        await self.socket.connect(
            self.url,
            headers={"apikey": self._key},
            namespaces=[self.namespace],
            transports=["websocket"],
            wait_timeout=5,
        )
        if self.mode == BAILEYS:
            state = await self._request("GET", "/instance/connectionState/" + self.instance)
            if (state.get("instance") or {}).get("state") != "open":
                return
        await self._connected()

    async def _connected(self):
        observed = await self._metadata()
        if self.identity is not None and observed != self.identity:
            raise Unavailable()
        self.identity = observed
        if self.mode == BAILEYS:
            await self._clear_qr()
            await self._verify()

    async def _clear_qr(self):
        if self.qr_timer is not None:
            self.qr_timer.cancel()
            await asyncio.gather(self.qr_timer, return_exceptions=True)
            self.qr_timer = None
        await self._on_qr(None)

    async def _expire_qr(self):
        await asyncio.sleep(QR_DISPLAY_SECONDS)
        await self._on_qr(None)

    async def _qr(self, source):
        import base64

        if (
            self.mode != BAILEYS
            or self.verified is not None
            or not isinstance(source, str)
            or len(source) > 192 * 1024
        ):
            return
        prefix = "data:image/png;base64,"
        if not source.startswith(prefix):
            return
        try:
            png = base64.b64decode(source[len(prefix) :], validate=True)
        except ValueError:
            return
        if png.startswith(b"\x89PNG\r\n\x1a\n"):
            await self._clear_qr()
            await self._on_qr(png)
            self.qr_timer = asyncio.create_task(self._expire_qr())

    async def receive(self):
        while True:
            kind, payload = await self.queue.get()
            if kind == "disconnect":
                raise Unavailable()
            if (
                not isinstance(payload, dict)
                or payload.get("instance") != self.instance
                or payload.get("event") != kind
            ):
                continue
            data = payload.get("data")
            if kind in GROUP_EVENTS:
                await self._group_event(kind, data, payload.get("sender"))
                continue
            if not isinstance(data, dict):
                continue
            if kind == "qrcode.updated":
                await self._metadata(allow_unpaired=True)
                await self._qr((data.get("qrcode") or {}).get("base64"))
                continue
            if kind == "connection.update":
                if data.get("state") == "open":
                    await self._connected()
                elif data.get("state") == "close":
                    raise Unavailable()
                continue
            if self.identity is None or data.get("instanceId") != self.identity.instance_id:
                continue
            key, msg, at = data.get("key"), data.get("message"), data.get("messageTimestamp")
            if (
                not isinstance(key, dict)
                or not isinstance(msg, dict)
                or type(at) is not int
                or type(key.get("fromMe")) is not bool
            ):
                continue
            room, mid, mine = key.get("remoteJid"), key.get("id"), key.get("fromMe")
            if not isinstance(mid, str) or not 0 < len(mid) <= 128 or not mid.isprintable():
                continue
            extended = msg.get("extendedTextMessage") or {}
            if not isinstance(extended, dict):
                continue
            text = msg.get("conversation") or extended.get("text")
            if not isinstance(text, str) or not 0 < len(text) <= 4096:
                continue
            if self._is_group(room):
                # This account's own messages in a group are never input, in either mode.
                if mine or (self.self_mode and room not in self.groups):
                    continue
                user = next(
                    (
                        jid
                        for jid in (key.get("participantAlt"), key.get("participant"))
                        if isinstance(jid, str) and DIRECT.fullmatch(jid) and jid != self.own
                    ),
                    None,
                )
                if user is None:
                    continue
                group = room
            elif not self._is_direct(room):
                continue
            elif self.self_mode:
                # Only the owner's chat with themselves is read. Every other chat stays silent.
                if (
                    room != self.own
                    or not mine
                    or self.verified is None
                    or self._echo(room, mid)
                    or text.startswith(self.signature)
                ):
                    continue
                user, group = room, None
            elif mine:
                continue
            else:
                user, group = room, None
            context = extended.get("contextInfo") or data.get("contextInfo") or {}
            quoted = context.get("stanzaId") if isinstance(context, dict) else None
            return EventDelivery(
                room + "/" + mid, at, False, Message(user, room, group, text, quoted, occurred_at=at), _noop
            )

    def _includes_me(self, members):
        if not isinstance(members, list):
            return False
        for member in members:
            if isinstance(member, str) and member == self.own:
                return True
            if isinstance(member, dict) and self.own in (member.get("id"), member.get("phoneNumber")):
                return True
        return False

    def _actor(self, item):
        for jid in (item.get("authorPn"), item.get("author")):
            if isinstance(jid, str) and DIRECT.fullmatch(jid) and jid != self.own:
                return jid
        return None

    async def _group_event(self, kind, data, sender):
        # Group frames carry no instanceId; the sender is the paired account's own JID.
        if self.mode != BAILEYS or self.verified is None or sender != self.own:
            return
        items = data if kind == "groups.upsert" and isinstance(data, list) else [data]
        for item in items[:64]:
            if not isinstance(item, dict) or not self._is_group(item.get("id")):
                continue
            action = "add" if kind == "groups.upsert" else item.get("action")
            if not self._includes_me(item.get("participants")):
                continue
            if action == "add" and not self.self_mode:
                # Self mode never activates groups from events: only the owner's picks count.
                event = {
                    "op": "group_joined",
                    "group_id": item["id"],
                    "title": _title(item.get("subject")),
                    "added_by_external_id": self._actor(item),
                }
            elif action == "remove":
                event = {"op": "group_left", "group_id": item["id"]}
            else:
                continue
            try:
                await self._on_group(event)
            except Exception:
                # Core lists the group as pending or keeps it; a lost report never stops receiving.
                pass

    async def _before_delivery(self):
        if self.verified is None:
            raise DeliveryHeld()
        try:
            await self.check_identity()
        except Unavailable:
            # No message endpoint has been called.
            raise DeliveryHeld() from None

    async def send_template(self, room, *, name, language):
        if self.mode != CLOUD or not self._is_direct(room) or not valid_template(name, language):
            raise DeliveryHeld()
        await self._before_delivery()
        result = await self._request(
            "POST",
            "/message/sendTemplate/" + self.instance,
            json={
                "number": room.split("@", 1)[0],
                "name": name,
                "language": language,
                "components": [],
            },
        )
        if (
            isinstance(result, dict)
            and "key" not in result
            and (
                result.get("type") == "OAuthException"
                and type(result.get("code")) is int
                and isinstance(result.get("fbtrace_id"), str)
                and result["fbtrace_id"]
            )
        ):
            # 2.3.8 can return a precise Graph rejection in a successful HTTP
            # response. A generic 400 may instead follow an accepted native send.
            raise DeliveryHeld()
        if not isinstance(result, dict) or result.get("instanceId") != self.instance_id:
            raise Unavailable()
        return self._sent_ref(room, result)

    async def send(self, room, text):
        # WhatsApp shows markup literally: every message goes out as the chat style's plain version.
        text = markup.render_for_channel(text, "whatsapp") if isinstance(text, str) else text
        if not self._can_send(room) or not isinstance(text, str) or not 0 < len(text) <= 4096:
            raise ValueError("invalid_evolution_direct_message")
        if self._signed(room):
            # Members and the owner can tell the assistant's messages apart.
            text = self.signature + text
        body = {"number": room, "text": text}
        if self.mode == BAILEYS:
            await self.pacer.wait(room)
            body["delay"] = COMPOSING_MS
        await self._before_delivery()
        result = await self._request("POST", "/message/sendText/" + self.instance, json=body)
        ref = self._sent_ref(room, result)
        if self.mode == BAILEYS:
            self.sent[(room, ref.id)] = self.clock() + ECHO_SECONDS
            self.sent.move_to_end((room, ref.id))
            while len(self.sent) > 4096:
                self.sent.popitem(last=False)
        return ref

    async def typing(self, room):
        """Show "composing" on the linked device. The Cloud API has no typing indicator."""
        if self.mode != BAILEYS or self.verified is None or not self._can_send(room):
            return
        await self._request("POST", "/chat/sendPresence/" + self.instance,
                            json={"number": room, "presence": "composing", "delay": TYPING_MS})

    @staticmethod
    def _sent_ref(room, result):
        key = result.get("key") if isinstance(result, dict) else None
        if (
            not isinstance(key, dict)
            or key.get("remoteJid") != room
            or key.get("fromMe") is not True
            or not isinstance(key.get("id"), str)
            or not 0 < len(key["id"]) <= 128
        ):
            raise Unavailable()
        return SentRef(room, key["id"])

    async def close(self):
        self.verified = None
        self._on_ready(False)
        self.choices.clear()
        try:
            if self.socket:
                await self.socket.disconnect()
        finally:
            if self.http:
                await self.http.close()
            self.socket = self.http = self.queue = None
            if self.mode == BAILEYS:
                await self._clear_qr()


@register_channel
class EvolutionChannel(ManagedChannel):
    name = "whatsapp"

    cloud_live_tested = False
    on_group = on_membership_sync = None

    def __init__(
        self, *, clock=time.time, sleep=asyncio.sleep, on_verified=_noop, on_qr=_noop, **config
    ):
        config.setdefault("on_group", self._group)
        config.setdefault("on_sync", self._sync)
        self.capabilities = Capabilities(
            False,
            False,
            config.get("mode") == BAILEYS,
            False,
            proactive_claim_required=config.get("mode") == CLOUD,
        )
        peer = EvolutionPeer(
            clock=clock,
            sleep=sleep,
            on_verified=on_verified,
            on_qr=on_qr,
            on_ready=self._set_ready,
            **config,
        )
        super().__init__(peer, clock=clock, sleep=sleep)
        self._card_locks = tuple(asyncio.Lock() for _ in range(32))

    async def _group(self, event):
        # Set by the owner once Core has bound this connection, as for Telegram and Slack.
        if self.on_group is not None:
            await self.on_group(
                event["op"] == "group_joined",
                event["group_id"],
                event.get("title"),
                event.get("added_by_external_id"),
            )

    async def _sync(self, groups):
        if self.on_membership_sync is not None:
            await self.on_membership_sync(groups)

    def update(self, *, groups, bot_name):
        """Apply a later handshake's bot name and picked groups without reconnecting."""
        self._peer.update(groups=groups, bot_name=bot_name)

    def _set_ready(self, ready):
        self.capabilities = replace(self.capabilities, proactive=ready)

    def _room_lock(self, room):
        return self._card_locks[hash(room) % len(self._card_locks)]

    async def send_text(self, room, text):
        async with self._room_lock(room):
            # Clear before send: a transport timeout may still have delivered the message.
            self._peer.choices.pop(room, None)
            return await super().send_text(room, text)

    async def typing(self, room):
        await self._peer.typing(room)

    async def send_template(self, room, *, name, language):
        async with self._room_lock(room):
            self._peer.choices.pop(room, None)
            return await self._peer.send_template(room, name=name, language=language)

    @property
    def mode(self):
        """Configured Evolution integration. Readiness is reported separately."""
        return self._peer.mode

    def health(self):
        current = super().health()
        if current.state in {"ready", "degraded"} and self._peer.verified is None:
            return ChannelHealth("connecting", current.last_error)
        return current

    async def start(self, on_event):
        async def process(event):
            peer = self._peer
            await peer.check_identity()
            if peer.mode == CLOUD:
                # Only an actual current, human DM admitted by ManagedChannel establishes Cloud readiness.
                await peer._verify()
            if peer.verified is None:
                return
            digits = event.text.strip()
            if re.fullmatch(r"[0-9]+", digits) and not self.preboot_message(event):
                event = await self._numbered_event(event, digits)
                if event is None:
                    return
            await on_event(event)

        await super().start(process)

    async def _numbered_event(self, event, digits):
        async with self._room_lock(event.conversation):
            option = self._peer.choices.pop(event.conversation, None)
            if option is not None:
                expiry, ref, buttons, must_quote = option
                index = int(digits) - 1 if len(digits) <= 4 else -1
                if (
                    expiry <= self._clock()
                    or (must_quote and not event.reply_to)
                    or (event.reply_to and event.reply_to != ref.id)
                    or not 0 <= index < len(buttons)
                ):
                    await super().send_text(
                        event.conversation, "That card has expired. Ask again to get a new one."
                    )
                    return None
                button = buttons[index]
                return ButtonPress(
                    event.user,
                    event.conversation,
                    button.item_id,
                    button.version,
                    button.hash,
                    action=button.action,
                )
        return event

    async def send_numbered_card(self, room, card):
        async with self._room_lock(room):
            return await self._publish_card(room, card)

    async def _publish_card(self, room, card):
        if card.kind == "call_edit_fields":
            if {b.action for b in card.buttons} not in ({"call_edit_number","call_edit_greeting","call_edit_message","call_edit_prompt","call_edit_keep"},{"call_edit_keep"}) or len(card.buttons) not in (1,5):
                raise ValueError("invalid_call_edit_fields")
            self._peer.choices.pop(room, None)
            instruction = ("Reply directly with Number, Greeting, Message, Extra instruction or Keep current wording."
                           if len(card.buttons)>1 else "Reply directly with Keep current wording to leave the card unchanged.")
            return await super().send_text(room, "\n".join(f"{label}: {value}" for label,value in card.fields) + "\n" + instruction)
        if card.kind == "call_review_page":
            if {button.action for button in card.buttons}!={"call_page_next","call_page_retry"}:
                raise ValueError("invalid_call_review_page")
            self._peer.choices.pop(room,None)
            lines=[f"{label}: {value}" for label,value in card.fields]
            lines.append('If the next page is missing, reply directly to this message with "Send again" or "Next page".')
            return await super().send_text(room,"\n".join(lines))
        decision_actions = {"proposal_review": "apply", "change_applied": "undo", "action_review": "confirm"}
        if card.kind in decision_actions:
            action = decision_actions[card.kind]
            call_card=(card.kind=="action_review" and len(card.buttons) in (3,4)
                       and {button.action for button in card.buttons} in ({"confirm","call_edit","call_cancel"},{"confirm","call_edit","cancel"},{"confirm","call_edit","call_cancel","call_details"},{"confirm","call_edit","cancel","call_details"})
                       and len({(button.item_id,button.version,button.hash) for button in card.buttons})==1)
            generic_cancel=(len(card.buttons)==2 and card.buttons[0].action==action and card.buttons[1].action=="cancel"
                            and len({(button.item_id,button.version,button.hash) for button in card.buttons})==1)
            if not call_card and not generic_cancel and (len(card.buttons) != 1 or card.buttons[0].action != action):
                raise ValueError("invalid_decision_card")
            self._peer.choices.pop(room, None)
            lines = [f"{label}: {value}" for label, value in card.fields]
            lines.append('Reply directly to this message with "Approve and call", "Edit", "Cancel" or "Details". After confirmation expiry reply "Refresh".'
                         if call_card else f'Reply directly to this message with "{action}". You can also ask AVA to decline this pending request.' if generic_cancel else f'Reply directly to this message with "{action}".')
            return await super().send_text(room, "\n".join(lines))
        if len(card.buttons) > 24 or any(
            b.action != "pick_contact" and (card.kind not in feed.KINDS or not feed.command_for(b))
            for b in card.buttons
        ):
            raise ValueError("unsupported_numbered_action")
        old = self._peer.choices.pop(room, None)
        must_quote = old is not None and old[0] > self._clock()
        lines = [f"{label}: {value}" for label, value in card.fields]
        lines.extend(f"{n}. {button.label}" for n, button in enumerate(card.buttons, 1))
        if card.buttons and (must_quote or card.kind in feed.KINDS):
            lines.append("Reply to this message with the number of your choice.")
        result = await super().send_text(room, "\n".join(lines) or card.kind)
        if card.buttons:
            self._peer.choices[room] = (
                self._clock() + 600,
                result,
                tuple(card.buttons),
                must_quote,
            )
            while len(self._peer.choices) > 2048:
                self._peer.choices.popitem(last=False)
        return result

    async def send_card(self, room, card):
        return await self.send_numbered_card(room, card)
