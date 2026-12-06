# SPDX-License-Identifier: Elastic-2.0
"""Workspace-scoped Slack DMs and mentions. Core owns current audience grants."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
import re
import secrets
import time

from . import feed, markup
from .base import (
    EXPIRED_CARD,
    Button,
    ButtonPress,
    Capabilities,
    Card,
    ChannelHealth,
    Message,
    SentRef,
    register_channel,
)
from .managed import EventDelivery, ManagedChannel
from .slack_transport import sdk_clients


def _id(value, prefixes):
    return (
        isinstance(value, str) and re.fullmatch(f"[{prefixes}][A-Z0-9]{{1,31}}", value) is not None
    )


def _ts(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}\.[0-9]{6}", value) is not None


def _sections(text, limit=3000):
    """Section texts within Slack's limit, never cutting an escaped entity such as &amp; in two."""
    parts = []
    while text:
        cut = min(limit, len(text))
        if cut < len(text):
            amp = text.rfind("&", max(0, cut - 5), cut)
            if amp != -1 and ";" not in text[amp:cut]:
                cut = amp
        parts.append(text[:cut])
        text = text[cut:]
    return parts


@dataclass(frozen=True)
class SlackInstallation:
    team_id: str
    app_id: str
    bot_user_id: str

    def __post_init__(self):
        for value, prefix in ((self.team_id, "T"), (self.app_id, "A"), (self.bot_user_id, "U")):
            if not _id(value, prefix):
                raise ValueError("invalid_slack_installation")


@dataclass(frozen=True)
class BoundButton:
    expires: float
    ref: SentRef
    thread_ts: str | None
    audience_user: str | None
    button: Button


@dataclass(frozen=True)
class UnknownConfirmation:
    room: str
    thread_ts: str | None


@dataclass(frozen=True)
class WrongRecipient:
    room: str
    user: str
    click: str


REQUIRED_SCOPES = {
    "chat:write", "app_mentions:read", "im:history", "users:read",
    "channels:read", "groups:read", "channels:history", "groups:history",
}


@dataclass(frozen=True)
class IngressNotice:
    epoch: object
    scope: tuple
    room: str
    thread: str | None



def _temporary_identity_failure(error):
    """Only known transport failures preserve a previously verified scope."""
    import aiohttp
    import ssl
    from slack_sdk.errors import SlackApiError
    if (isinstance(error, (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch))
            or isinstance(getattr(error, "os_error", None), ssl.SSLError)):
        return False
    if type(error) in {
        TimeoutError, ConnectionError, BrokenPipeError, ConnectionAbortedError,
        ConnectionRefusedError, ConnectionResetError,
        aiohttp.ClientConnectionError, aiohttp.ClientConnectionResetError, aiohttp.ClientOSError,
        aiohttp.ClientConnectorError, aiohttp.ClientConnectorDNSError, aiohttp.ClientProxyConnectionError,
        aiohttp.ServerConnectionError, aiohttp.ServerDisconnectedError, aiohttp.ServerTimeoutError,
        aiohttp.ConnectionTimeoutError, aiohttp.SocketTimeoutError,
    }:
        return True
    if type(error) in {aiohttp.ClientResponseError, aiohttp.WSServerHandshakeError}:
        return type(error.status) is int and (error.status == 429 or 500 <= error.status <= 599)
    if isinstance(error, SlackApiError):
        try:
            response = error.response
            if response is not None and not callable(getattr(response, 'get', None)):
                return False
            code = response.get('error') if response is not None else None
            status = getattr(response, 'status_code', None)
        except Exception:
            return False  # Malformed SDK response metadata is not a transport proof.
        if code is not None and not isinstance(code, str):
            return False
        if code in {'not_authed','invalid_auth','token_revoked','account_inactive','missing_scope',
                    'not_allowed_token_type','team_access_not_granted','org_login_required',
                    'enterprise_is_restricted','invalid_app_id','app_uninstalled'}:
            return False
        return type(status) is int and (status == 429 or 500 <= status <= 599)
    return False


class SlackPeer:
    def __init__(
        self, installation, clients, clock, capabilities, on_verified, on_group=None, on_sync=None, configuration=""
    ):
        # A pinned installation is checked as configured; otherwise both tokens must
        # derive one app on every connection before any event is accepted.
        self.pinned = installation
        self.install = installation
        self.on_verified = on_verified
        self.on_group = on_group
        self.on_sync = on_sync
        self.locales = OrderedDict()
        self.group_posts = OrderedDict()
        self.clients = clients
        self.clock = clock
        self.capabilities = capabilities
        self.socket = self.web = None
        self.bound = False
        self.proactive = False
        self.buttons = OrderedDict()
        self.notified_clicks = OrderedDict()
        self.activation = None
        self.registration_time = None
        self._notice_configuration = configuration
        self._notice_record = None
        self._notice_bot_id = None
        self._notice_epoch = object()
        self._notice_candidate = None

    async def connect(self):
        self.bound = False
        identity_verified = False
        try:
            self.web, self.socket = self.clients()
            if self._notice_record is not None and self._notice_record[2] != self._notice_fingerprint():
                self.invalidate_ingress_notice()  # Known token/config changes precede any auth await.
            async with asyncio.timeout(15):
                auth = await self.web.auth_test()
                if (
                    auth.get("ok") is not True
                    or not _id(auth.get("team_id"), "T")
                    or not _id(auth.get("user_id"), "U")
                    or (self.pinned is not None and (
                        auth["team_id"] != self.pinned.team_id
                        or auth["user_id"] != self.pinned.bot_user_id
                    ))
                    or not _id(auth.get("bot_id"), "B")
                    or auth.get("is_enterprise_install") is True
                ):
                    self._reject_identity("slack_identity_mismatch")
                prior = self._notice_record
                if prior is not None and (auth['team_id'] != prior[1].team_id
                                          or auth['user_id'] != prior[1].bot_user_id
                                          or auth['bot_id'] != self._notice_bot_id):
                    self.invalidate_ingress_notice()
                self.bot_id = auth["bot_id"]
                scope_header = next(
                    (v for k, v in auth.headers.items() if k.lower() == "x-oauth-scopes"), ""
                )
                scopes = {v.strip() for v in scope_header.split(",")}
                if not REQUIRED_SCOPES <= scopes:
                    self._reject_identity("slack_required_scopes_unavailable")
                self.proactive = "im:write" in scopes
                if self.pinned is not None:
                    app_id = self.pinned.app_id
                else:
                    info = await self.web.bots_info(bot=self.bot_id)
                    bot = info.get("bot")
                    if (
                        info.get("ok") is not True
                        or not isinstance(bot, dict)
                        or bot.get("id") != self.bot_id
                        or bot.get("user_id") not in (None, auth["user_id"])
                        or not _id(bot.get("app_id"), "A")
                    ):
                        self._reject_identity("slack_identity_mismatch")
                    app_id = bot["app_id"]
                if self._notice_record is not None and app_id != self._notice_record[1].app_id:
                    self.invalidate_ingress_notice()
                await self.socket.connect()
                hello = await self.socket.receive()
                # The app-level token's socket names its app; only an equal app_id ties it
                # to the bot token's installation.
                if (
                    hello.get("type") != "hello"
                    or not isinstance(hello.get("connection_info"), dict)
                    or hello["connection_info"].get("app_id") != app_id
                ):
                    self._reject_identity("slack_identity_mismatch")
                self.install = SlackInstallation(auth["team_id"], app_id, auth["user_id"])
                self._observe_notice_identity()
                identity_verified = True
                # Both authenticated transports must identify the configured installation on
                # every connection. Core registers it before proactive sends are admitted.
                if self.on_verified is not None:
                    await self.on_verified(self.install, self.proactive)
                self.bound = True
                self.capabilities(self.proactive)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if not identity_verified and not _temporary_identity_failure(error):
                self.invalidate_ingress_notice()
            raise
        groups = await self._memberships()
        if groups is not None and self.on_sync is not None:
            await self.on_sync(groups)

    @staticmethod
    def _token_hash(value):
        return hashlib.sha256(str(value or "").encode()).hexdigest()

    def _reject_identity(self, reason):
        self.invalidate_ingress_notice()
        raise ConnectionError(reason)

    def _notice_fingerprint(self):
        return (self._notice_configuration, self._token_hash(getattr(self.web, "token", None)),
                self._token_hash(getattr(self.socket, "app_token", None)))

    def _observe_notice_identity(self):
        fingerprint = self._notice_fingerprint()
        if self._notice_record is not None and self._notice_record[1:3] != (self.install, fingerprint):
            self.invalidate_ingress_notice()
        self._notice_candidate = (self.install, fingerprint, self.web)

    def invalidate_ingress_notice(self):
        self._notice_record = None
        self._notice_bot_id = None
        self._notice_epoch = object()

    def authorize_ingress_notice(self, scope):
        if self._notice_candidate is None or self._notice_candidate[2] is not self.web:
            self.invalidate_ingress_notice()
            return
        if self._notice_record is not None and self._notice_record[0] != scope:
            self.invalidate_ingress_notice()
        self._notice_record = (scope, *self._notice_candidate)
        self._notice_bot_id = self.bot_id

    def capture_ingress(self, event):
        if (not self.bound or self._notice_record is None or event.group is not None
                or not _id(event.conversation, "D")):
            return None
        return IngressNotice(self._notice_epoch, self._notice_record[0], event.conversation, event.thread_ts)

    def ingress_notice_valid(self, context):
        record = self._notice_record
        return (isinstance(context, IngressNotice) and record is not None
                and context.epoch is self._notice_epoch and context.scope == record[0]
                and self.install == record[1] and self.bot_id == self._notice_bot_id
                and self._notice_configuration == record[2][0]
                and self._token_hash(getattr(record[3], "token", None)) == record[2][1]
                and _id(context.room, "D") and (context.thread is None or _ts(context.thread)))

    async def send_ingress_failure(self, context):
        if not self.ingress_notice_valid(context):
            raise ConnectionError("ingress_notice_scope_changed")
        web = self._notice_record[3]
        params = {"channel": context.room,
                  "text": "I couldn't reach AVA just now. Please send that again.",
                  "unfurl_links": False, "unfurl_media": False, "parse": "none"}
        if context.thread is not None:
            params["thread_ts"] = context.thread
        result = await web.chat_postMessage(**params)
        if result.get("ok") is not True or result.get("channel") != context.room or not _ts(result.get("ts")):
            raise ConnectionError("slack_invalid_notice_reference")

    async def _memberships(self):
        groups, cursor = [], None
        try:
            async with asyncio.timeout(10):
                for _ in range(10):
                    params = {"types": "public_channel,private_channel", "limit": 200}
                    if cursor:
                        params["cursor"] = cursor
                    page = await self.web.users_conversations(**params)
                    channels = page.get("channels")
                    if page.get("ok") is not True or not isinstance(channels, list):
                        return None
                    groups += [
                        c["id"] for c in channels if isinstance(c, dict) and _id(c.get("id"), "CG")
                    ]
                    meta = page.get("response_metadata")
                    cursor = meta.get("next_cursor") if isinstance(meta, dict) else None
                    if not cursor:
                        return groups
        except Exception:
            # Without a complete list Core keeps its rows; join and leave events still apply.
            return None
        return None

    async def close(self):
        self.bound = False
        self.capabilities(False)
        self.buttons.clear()
        self.notified_clicks.clear()
        socket, self.socket = self.socket, None
        self.web = None
        if socket is not None:
            await socket.close()

    def _envelope(self, p):
        native_event = p.get("event")
        ordinary = isinstance(native_event, dict) and native_event.get("type") in {"message", "app_mention"}
        cutoff = self.clock() - 86400
        if self.registration_time is None or not ordinary:
            cutoff = max(self.activation, cutoff)
        if (
            p.get("type") != "event_callback"
            or p.get("team_id") != self.install.team_id
            or p.get("api_app_id") != self.install.app_id
            or type(p.get("event_time")) is not int
            or p["event_time"] < int(cutoff)
            or p["event_time"] > self.clock() + 60
        ):
            return
        auth = p.get("authorizations")
        if not (
            isinstance(auth, list)
            and len(auth) == 1
            and isinstance(auth[0], dict)
            and auth[0].get("is_bot") is True
            and auth[0].get("is_enterprise_install") is False
            and auth[0].get("user_id") == self.install.bot_user_id
            and auth[0].get("team_id") == self.install.team_id
        ):
            return
        e = p.get("event")
        if (
            not isinstance(e, dict)
            or e.get("bot_id")
            or e.get("bot_profile")
            or e.get("subtype")
            or e.get("hidden")
        ):
            return
        if any(
            e.get(key) not in (None, self.install.team_id)
            for key in ("team", "user_team", "source_team")
        ):
            return
        return e

    def _membership(self, e):
        # Join and leave events about other users are not membership changes for AVA.
        kind, room = e.get("type"), e.get("channel")
        if not _id(room, "CG"):
            return
        if kind == "channel_left" and e.get("user") in (None, self.install.bot_user_id):
            return False, room, None
        if e.get("user") != self.install.bot_user_id:
            return
        if kind == "member_left_channel":
            return False, room, None
        if kind == "member_joined_channel":
            inviter = e.get("inviter")
            if not _id(inviter, "UW") or inviter == self.install.bot_user_id:
                inviter = None
            return True, room, inviter

    async def _title(self, room):
        try:
            async with asyncio.timeout(2):
                result = await self._connected().conversations_info(channel=room)
            channel = result.get("channel")
            ok = result.get("ok") is True and isinstance(channel, dict)
            name = channel.get("name") if ok else None
            return name if isinstance(name, str) and 0 < len(name) <= 255 else None
        except Exception:
            # The title is a label for the admin only; the group is reported without it.
            return None

    def _message(self, p, e):
        user, room, ts, text = (e.get(k) for k in ("user", "channel", "ts", "text"))
        if (
            not _id(user, "UW")
            or user == self.install.bot_user_id
            or not _ts(ts)
            or not isinstance(text, str)
        ):
            return
        if e.get("type") == "message" and e.get("channel_type") == "im" and _id(room, "D"):
            group = None
        elif (
            (
                (e.get("type") == "app_mention" and e.get("channel_type") in (None, "channel", "group"))
                or (e.get("type") == "message" and e.get("channel_type") in ("channel", "group"))
            )
            and (_id(room, "C") or (_id(room, "G") and e.get("channel_type") == "group"))
        ):
            group = room
            text = text.removeprefix(f"<@{self.install.bot_user_id}>").lstrip()
        else:
            return
        key, thread = p.get("event_id"), e.get("thread_ts", ts if group else None)
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"Ev[A-Za-z0-9]{1,96}", key)
            or not 0 < len(text) <= 4096
        ):
            return
        if thread is not None and not _ts(thread):
            return
        if group:
            # A mention arrives as both 'message' and 'app_mention' with the same ts.
            if (room, ts) in self.group_posts:
                return
            self.group_posts[(room, ts)] = None
            if len(self.group_posts) > 1024:
                self.group_posts.popitem(last=False)
        # A thread's parent is NOT a reference to one particular posted item.
        return key, float(ts), Message(user, room, group, text, thread_ts=thread)

    def _button(self, p):
        if (
            not self.bound
            or p.get("type") != "block_actions"
            or p.get("api_app_id") != self.install.app_id
        ):
            return
        fields = [p.get(k) for k in ("team", "user", "container", "message", "channel")]
        if not all(isinstance(v, dict) for v in fields):
            return
        team, actor, container, msg, channel = fields
        user, room, ts = actor.get("id"), channel.get("id"), msg.get("ts")
        if (
            team.get("id") != self.install.team_id
            or actor.get("team_id") != self.install.team_id
            or not _id(user, "UW")
            or user == self.install.bot_user_id
            or not _id(room, "DCG")
            or not _ts(ts)
            or msg.get("bot_id") != self.bot_id
            or container.get("type") != "message"
            or container.get("channel_id") != room
            or container.get("message_ts") != ts
        ):
            return
        actions = p.get("actions")
        if not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict):
            return
        action = actions[0]
        token, at = action.get("value"), action.get("action_ts")
        if (
            action.get("type") != "button"
            or not _ts(at)
            or not isinstance(token, str)
            or len(token) > 64
        ):
            return
        bound = self.buttons.get(token)
        if not bound:
            thread = msg.get('thread_ts')
            if (action.get('action_id') in {'apply', 'undo', 'confirm', 'cancel', 'call_edit', 'call_edit_number', 'call_edit_greeting', 'call_edit_message', 'call_edit_prompt', 'call_edit_keep', 'call_cancel', 'call_refresh', 'call_details'}
                    and _id(room, 'D') and (thread is None or _ts(thread))):
                return UnknownConfirmation(room, thread)
            return
        button = bound.button
        if button.action not in {"pick_contact", "apply", "undo", "confirm", "cancel", "call_edit", "call_edit_number", "call_edit_greeting", "call_edit_message", "call_edit_prompt", "call_edit_keep", "call_cancel", "call_refresh", "call_details", "call_page_next", "call_page_retry"} and (
            not _id(room, "D") or not feed.command_for(button)
        ):
            return
        if (
            action.get("action_id") != button.action
            or bound.expires <= self.clock()
            or bound.ref != SentRef(room, ts)
            or msg.get("thread_ts") != bound.thread_ts
        ):
            return
        key = hashlib.sha256("|".join((user, room, ts, at, token)).encode()).hexdigest()
        if bound.audience_user is not None and user != bound.audience_user:
            now = self.clock()
            if _id(room, "CG") and max(self.activation, now - 600) <= float(at) <= now + 60:
                return WrongRecipient(room, user, key)
            return
        event = ButtonPress(
            user,
            room,
            button.item_id,
            button.version,
            button.hash,
            room if _id(room, "CG") else None,
            button.action,
            reply_to=ts,
            thread_ts=bound.thread_ts,
        )
        return key, float(at), event

    async def receive(self):
        socket = self.socket
        while True:
            frame = await socket.receive()
            if not isinstance(frame, dict) or frame.get("type") in {"hello", "disconnect"}:
                raise ConnectionError("slack_disconnected")
            key = frame.get("envelope_id")
            if not isinstance(key, str) or not 0 < len(key) <= 128:
                continue
            data = None
            p = frame.get("payload")
            if (
                isinstance(p, dict)
                and not p.get("is_ext_shared_channel")
                and not p.get("is_enterprise_install")
                and not p.get("enterprise")
            ):
                if frame.get("type") == "events_api":
                    e = self._envelope(p)
                    change = self._membership(e) if e else None
                    if change:
                        await socket.ack(key)
                        joined, room, inviter = change
                        if self.on_group is not None:
                            title = await self._title(room) if joined else None
                            await self.on_group(joined, room, title, inviter)
                        continue
                    data = self._message(p, e) if e else None
                elif frame.get("type") == "interactive":
                    data = self._button(p)
            if isinstance(data, UnknownConfirmation):
                # The native installation was checked above. This fixed refusal carries
                # no authority and does not mint a new card or renew any Core TTL.
                params = {'channel': data.room, 'text': EXPIRED_CARD, 'unfurl_links': False,
                          'unfurl_media': False, 'parse': 'none'}
                if data.thread_ts is not None:
                    params['thread_ts'] = data.thread_ts
                await socket.ack(key)
                try:
                    async with asyncio.timeout(2):
                        await self._connected().chat_postMessage(**params)
                except Exception:
                    pass  # Best effort: a failed refusal never stops receiving.
                continue
            if data is None or isinstance(data, WrongRecipient):
                await socket.ack(key)
                if isinstance(data, WrongRecipient) and data.click not in self.notified_clicks:
                    self.notified_clicks[data.click] = None
                    if len(self.notified_clicks) > 512:
                        self.notified_clicks.popitem(last=False)
                    try:
                        async with asyncio.timeout(2):
                            await self._connected().chat_postEphemeral(
                                channel=data.room, user=data.user,
                                text="Only the person who requested this can use it. Send your own request in a direct message.",
                            )
                    except Exception:
                        # A private hint is best-effort; never fall back to posting in the room.
                        pass
                continue
            event_id, occurred, event = data

            async def acknowledge():
                await socket.ack(key)

            return EventDelivery(event_id, occurred, False, event, acknowledge)

    async def language(self, user):
        now = self.clock()
        cached = self.locales.get(user)
        if cached is not None and cached[0] > now:
            return cached[1]
        try:
            async with asyncio.timeout(2):
                result = await self._connected().users_info(user=user)
            profile = result.get("user")
            if result.get("ok") is not True or not isinstance(profile, dict):
                return None
        except Exception:
            # The reply language is a preference; Core falls back to the business default.
            return None
        self.locales[user] = (now + 86400, profile.get("locale"))
        self.locales.move_to_end(user)
        if len(self.locales) > 4096:
            self.locales.popitem(last=False)
        return profile.get("locale")

    def _connected(self):
        if not self.bound or self.web is None:
            raise ConnectionError("slack_installation_unverified")
        return self.web

    async def open_direct(self, user):
        web = self._connected()
        if not self.proactive or not _id(user, "UW"):
            raise ValueError("proactive_unsupported")
        result = await web.conversations_open(users=user)
        channel = result.get("channel")
        if (
            web is not self.web
            or result.get("ok") is not True
            or not isinstance(channel, dict)
            or not _id(channel.get("id"), "D")
        ):
            raise ConnectionError("slack_invalid_dm")
        return channel["id"]

    async def write(self, room, value, *, thread_ts=None, audience_user=None, previous=None):
        web = self._connected()
        if not _id(room, "DCG") or (thread_ts is not None and not _ts(thread_ts)):
            raise ValueError("invalid_slack_destination")
        text = value
        bindings = {}
        if isinstance(value, Card):
            if value.kind in {"action_review", "action_result", "call_review_page"} and not _id(room, "D"):
                raise ValueError("direct_action_required")
            text = "\n".join(f"{k}: {v}" for k, v in value.fields) or value.kind
            if len(value.buttons) > 24 or any(
                (b.action not in {"pick_contact", "apply", "undo", "confirm", "cancel", "call_edit", "call_edit_number", "call_edit_greeting", "call_edit_message", "call_edit_prompt", "call_edit_keep", "call_cancel", "call_refresh", "call_details", "call_page_next", "call_page_retry"} and
                 (value.kind not in feed.KINDS or not _id(room, "D") or not feed.command_for(b)))
                or not 0 < len(b.label) <= 75
                for b in value.buttons
            ):
                raise ValueError("unsupported_slack_button")
            if value.buttons and _id(room, "CG") and not _id(audience_user, "UW"):
                raise ValueError("slack_contact_audience_required")
            bindings = {secrets.token_urlsafe(18): b for b in value.buttons}
        if not isinstance(text, str) or not 0 < len(text) <= 4096:
            raise ValueError("invalid_slack_message")
        # Only the chat style's bold and bullets render: mentions, links and other markup arrive
        # escaped, and automatic previews stay off. Slack's section block has a 3000-character limit.
        safe = markup.render_for_channel(text, "slack")
        if not safe:
            raise ValueError("invalid_slack_message")
        params = {"channel": room, "text": safe, "mrkdwn": True}
        blocks = [
            {"type": "section", "text": {"type": "mrkdwn", "text": part}}
            for part in _sections(safe)
        ]
        if bindings:
            for token, b in bindings.items():
                blocks.append(
                    {
                        "type": "actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {"type": "plain_text", "text": b.label},
                                "action_id": b.action,
                                "value": token,
                            }
                        ],
                    }
                )
        if previous is None:
            params.update(unfurl_links=False, unfurl_media=False, parse="none")
            if thread_ts is not None:
                params["thread_ts"] = thread_ts
            result = await web.chat_postMessage(**params, blocks=blocks)
        else:
            result = await web.chat_update(**params, blocks=blocks, ts=previous.id)
        ref = SentRef(room, result.get("ts"))
        if (
            web is not self.web
            or result.get("ok") is not True
            or result.get("channel") != room
            or not _ts(ref.id)
            or (previous is not None and previous != ref)
        ):
            raise ConnectionError("slack_invalid_message_reference")
        self.buttons = OrderedDict(
            (k, v) for k, v in self.buttons.items() if v.expires > self.clock() and v.ref != ref
        )
        for token, button in bindings.items():
            self.buttons[token] = BoundButton(
                self.clock() + 600, ref, thread_ts, audience_user, button
            )
        while len(self.buttons) > 2048:
            self.buttons.popitem(last=False)
        return ref

    async def send(self, room, value):
        return await self.write(room, value)

    async def edit(self, ref, value):
        if not _ts(ref.id):
            raise ValueError("invalid_slack_message_reference")
        binding = next(
            (b for b in self.buttons.values() if b.ref == ref and b.expires > self.clock()), None
        )
        return await self.write(
            ref.conversation,
            value,
            previous=ref,
            audience_user=binding.audience_user if binding else None,
            thread_ts=binding.thread_ts if binding else None,
        )


@register_channel
class SlackChannel(ManagedChannel):
    name = "slack"
    capabilities = Capabilities(buttons=True, proactive=False, groups=True, edit_message=True)

    on_group = on_membership_sync = None

    def __init__(
        self,
        *,
        installation=None,
        app_token=None,
        bot_token=None,
        on_verified=None,
        clients=None,
        clock=time.time,
        **kwargs,
    ):
        if installation is not None and not isinstance(installation, SlackInstallation):
            raise ValueError("slack_installation_required")
        if clients is None:
            if not all(
                isinstance(t, str) and t.startswith(prefix)
                for t, prefix in ((app_token, "xapp-"), (bot_token, "xoxb-"))
            ):
                raise ValueError("invalid_slack_credentials")
            clients = lambda: sdk_clients(app_token, bot_token)
        peer = SlackPeer(
            installation, clients, clock, self._set_proactive, on_verified, self._group, self._sync,
            hashlib.sha256((str(app_token or "") + "\0" + str(bot_token or "")).encode()).hexdigest()
        )
        super().__init__(peer, clock=clock, **kwargs)

    async def _group(self, joined, group_id, title, added_by):
        # Set by the owner once Core has bound this connection; reported as group_joined/group_left.
        if self.on_group is not None:
            await self.on_group(joined, group_id, title, added_by)

    async def _sync(self, groups):
        if self.on_membership_sync is not None:
            await self.on_membership_sync(groups)

    def _set_proactive(self, enabled):
        self.capabilities = replace(self.capabilities, proactive=enabled)

    async def start(self, on_event):
        if self._task is None:
            self._peer.activation = self._clock() if self._prepared_activation is None else self._prepared_activation
        await super().start(on_event)

    def health(self):
        status = super().health()
        if status.state in {"ready", "degraded"} and not self._peer.bound:
            return ChannelHealth("connecting")
        return status

    def authorize_ingress_notice(self, scope):
        self._peer.authorize_ingress_notice(scope)

    def invalidate_ingress_notice(self):
        self._peer.invalidate_ingress_notice()

    def capture_ingress(self, event):
        return self._peer.capture_ingress(event)

    def ingress_notice_valid(self, context):
        return (any(value is context for value in self._admission_context.values())
                and self._peer.ingress_notice_valid(context))

    async def send_ingress_failure(self, context):
        if self._quiescing or not self.ingress_notice_valid(context):
            raise ConnectionError("ingress_notice_scope_changed")
        await self._peer.send_ingress_failure(context)

    async def quiesce(self):
        self.invalidate_ingress_notice()
        await super().quiesce()

    async def stop(self):
        self.invalidate_ingress_notice()
        await super().stop()

    async def reply(self, event, value):
        return await self._peer.write(
            event.conversation, value, thread_ts=event.thread_ts, audience_user=event.user
        )

    async def open_direct(self, user):
        return await self._peer.open_direct(user)

    async def language(self, user):
        return await self._peer.language(user)

    async def send_text(self, conversation, text, *, thread_ts=None):
        return await self._peer.write(conversation, text, thread_ts=thread_ts)

    async def send_card(self, conversation, card, *, thread_ts=None, audience_user=None):
        return await self._peer.write(
            conversation, card, thread_ts=thread_ts, audience_user=audience_user
        )
