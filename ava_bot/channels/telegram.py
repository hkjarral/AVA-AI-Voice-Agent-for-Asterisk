# SPDX-License-Identifier: Elastic-2.0
"""Telegram's long-polling Bot API, with opaque message-bound callback buttons."""
import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass
import json
import re
import secrets
import time

from . import markup
from .base import EXPIRED_CARD, ButtonPress, Capabilities, Card, Message, SentRef, register_channel
from .managed import EventDelivery, ManagedChannel


class CallbackExpired(Exception):
    """Telegram no longer accepts the callback interaction."""


@dataclass(frozen=True)
class UnknownCallback:
    room: str


class BotAPI:
    def __init__(self, token):
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]{5,16}:[A-Za-z0-9_-]{20,128}", token):
            raise ValueError("invalid_telegram_token")
        self._base = "https://api.telegram.org/bot" + token + "/"
        self._session = None

    async def call(self, method, **params):
        import aiohttp
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40), trust_env=False)
        try:
            if method == "sendDocument":
                form = aiohttp.FormData()
                form.add_field("chat_id", params["chat_id"])
                form.add_field("document", params["document"], filename="call.wav", content_type="audio/wav")
                body = {"data": form}
            else:
                body = {"json": params}
            async with self._session.post(self._base + method, **body, allow_redirects=False) as response:
                if method == "answerCallbackQuery" and response.status == 400:
                    raise CallbackExpired()
                if response.status != 200:
                    raise ConnectionError("telegram_request_failed")
                raw = bytearray()
                async for part in response.content.iter_chunked(16384):
                    raw.extend(part)
                    if len(raw) > 512 * 1024:
                        raise ConnectionError("telegram_reply_too_large")
                decoded = json.loads(raw)
                if isinstance(decoded, dict) and decoded.get("ok") is True and "result" in decoded:
                    return decoded["result"]
        except (aiohttp.ClientError, ValueError, TimeoutError):
            pass
        raise ConnectionError("telegram_request_failed")

    async def close(self):
        if self._session:
            await self._session.close()
            self._session = None


def _present(member):
    status = member.get("status")
    return status in {"creator", "administrator", "member"} or (
        status == "restricted" and member.get("is_member") is True)


class TelegramPeer:
    def __init__(self, api, clock, on_connected=None, on_group=None):
        self.on_connected = on_connected
        self.on_group = on_group
        self.bot_id = None
        self.api = api
        self.clock = clock
        self.offset = None
        self.pending = deque()
        self._updates = OrderedDict()
        self._poll_lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self.buttons = OrderedDict()

    async def connect(self):
        identity = await self.api.call("getMe")
        if (not isinstance(identity, dict) or identity.get("is_bot") is not True
                or type(identity.get("id")) is not int or not 0 < identity["id"] < 2**52):
            raise ConnectionError("telegram_identity_unavailable")
        self.bot_id = identity["id"]
        if self.on_connected is not None:
            username = identity.get("username")
            if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,28}[bB][oO][tT]", username):
                username = None
            await self.on_connected(username, identity["id"])
        # A callback acknowledgement or membership report can fail after the
        # receiver popped its raw update. Rebuild only unhandled native work;
        # ManagedChannel deduplicates entries already owned by active workers.
        self.pending = deque(state[0] for state in self._updates.values() if not state[1])
        await self._poll(0, self.offset)

    async def close(self):
        await self.api.close()

    def _frontier(self):
        target = self.offset
        for uid, state in self._updates.items():
            target = max(target or uid, uid)
            if not state[1]:
                break
            target = uid + 1
        return target

    async def _poll(self, timeout, offset=None):
        # One native request at a time. Every offset comes from the same observed
        # prefix; membership/invalid/callback ACKs cannot jump an active message.
        async with self._poll_lock:
            target = self._frontier()
            args = {"limit": 100, "timeout": timeout,
                    "allowed_updates": ["message", "callback_query", "my_chat_member"]}
            if target is not None:
                args["offset"] = target
            batch = await self.api.call("getUpdates", **args)
            if (not isinstance(batch, list) or len(batch) > 100
                    or any(not isinstance(item, dict) or type(item.get("update_id")) is not int
                           or item["update_id"] < 0 for item in batch)):
                raise ConnectionError("invalid_telegram_batch")
            if target is not None:
                self.offset = target
                for uid in list(self._updates):
                    if uid < target:
                        del self._updates[uid]
                self._changed.set()
            added = 0
            for item in sorted(batch, key=lambda value: value["update_id"]):
                uid = item["update_id"]
                if uid in self._updates or (self.offset is not None and uid < self.offset):
                    continue
                if len(self._updates) >= 100:
                    break  # Leave excess updates at Telegram; never evict an active tombstone.
                self._updates[uid] = [item, False]
                self.pending.append(item)
                added += 1
            self._updates = OrderedDict(sorted(self._updates.items()))
            return added

    async def _ack(self, update_id):
        state = self._updates.get(update_id)
        if state is None:
            if self.offset is not None and update_id < self.offset:
                return
            raise ConnectionError("unknown_telegram_update")
        state[1] = True
        self._changed.set()
        target = self._frontier()
        if target is not None and (self.offset is None or target > self.offset):
            await self._poll(0)

    def _membership(self, update):
        # Only the bot's own membership: who added it, or that it left or was removed.
        # Only my_chat_member: the new_chat_members copy of the same add would repeat it.
        change = update.get("my_chat_member")
        if not isinstance(change, dict):
            return None
        old, new = change.get("old_chat_member"), change.get("new_chat_member")
        if (not isinstance(old, dict) or not isinstance(new, dict) or not isinstance(new.get("user"), dict)
                or type(new["user"].get("id")) is not int or new["user"]["id"] != self.bot_id
                or _present(old) == _present(new)):
            return None
        chat, actor, joined = change.get("chat"), change.get("from"), _present(new)
        if (self.bot_id is None or not isinstance(chat, dict) or chat.get("type") not in {"group", "supergroup"}
                or type(chat.get("id")) is not int):
            return None
        title = chat.get("title")
        if not isinstance(title, str) or not 0 < len(title) <= 255:
            title = None
        adder = None
        if joined and isinstance(actor, dict) and type(actor.get("id")) is int and actor.get("is_bot") is False:
            adder = str(actor["id"])
        return joined, str(chat["id"]), title, adder

    def _event(self, update):
        query = update.get("callback_query")
        if query is not None and not isinstance(query, dict):
            return None
        message = query.get("message") if query else update.get("message")
        if not isinstance(message, dict):
            return None
        chat = message.get("chat")
        sender = (query or message).get("from")
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return None
        if (chat.get("type") not in {"private","group","supergroup"} or type(chat.get("id")) is not int
                or type(sender.get("id")) is not int or type(sender.get("is_bot")) is not bool):
            return None
        user, room = str(sender["id"]), str(chat["id"])
        group = None if chat["type"] == "private" else room
        if query:
            key = query.get("data")
            bound = self.buttons.get(key) if isinstance(key,str) else None
            if not bound:
                if (isinstance(key, str) and 0 < len(key) <= 64 and not sender['is_bot']
                        and type(message.get('message_id')) is int and message['message_id'] > 0):
                    return UnknownCallback(room)
                return None
            expiry, ref, button = bound
            if expiry <= self.clock() or ref != SentRef(room, str(message.get("message_id"))):
                return None
            event = ButtonPress(
                user,
                room,
                button.item_id,
                button.version,
                button.hash,
                group,
                button.action,
                reply_to=ref.id if button.action in {"apply", "undo", "confirm", "cancel", "call_edit", "call_edit_number", "call_edit_greeting", "call_edit_message", "call_edit_prompt", "call_edit_keep", "call_cancel", "call_refresh", "call_details", "call_page_next", "call_page_retry"} else None,
                language=sender.get("language_code"),
            )
            # Telegram dates the original card. The authenticated callback has no
            # timestamp of its own; a valid binding was created in this activation.
            occurred = self.clock()
        else:
            text, occurred = message.get("text"), message.get("date")
            if not isinstance(text,str) or not 0 < len(text) <= 4096 or type(occurred) is not int:
                return None
            reply = message.get("reply_to_message")
            reply_id = reply.get("message_id") if isinstance(reply, dict) else None
            event = Message(user, room, group, text, str(reply_id) if type(reply_id) is int else None,
                            language=sender.get("language_code"))
        return occurred, sender["is_bot"], event

    async def receive(self):
        duplicate_delay = .25
        while True:
            if not self.pending:
                if len(self._updates) >= 100 and self._frontier() <= (self.offset or 0):
                    self._changed.clear()
                    await self._changed.wait()
                    continue
                previous = self.offset
                added = await self._poll(1 if self._updates else 25)
                if added or self.offset != previous:
                    duplicate_delay = .25
                if not added and not self.pending:
                    # Telegram immediately returns an old unacknowledged batch.
                    # Coalesce duplicate-only polling instead of a network hot loop.
                    self._changed.clear()
                    try:
                        async with asyncio.timeout(duplicate_delay):
                            await self._changed.wait()
                    except TimeoutError:
                        duplicate_delay = min(duplicate_delay * 2, 2)
                continue
            update = self.pending.popleft()
            if not isinstance(update,dict) or type(update.get("update_id")) is not int:
                raise ConnectionError("invalid_telegram_update")
            uid = update["update_id"]
            cq = update.get("callback_query")
            cb = cq.get("id") if isinstance(cq,dict) else None
            if cb:
                try:
                    await self.api.call("answerCallbackQuery", callback_query_id=cb)
                except CallbackExpired:
                    await self._ack(uid)
                    continue
            change = self._membership(update)
            if change:
                if self.on_group is not None:
                    await self.on_group(*change)
                await self._ack(uid)
                continue
            data = self._event(update)
            if isinstance(data, UnknownCallback):
                # Only a fixed refusal; no callback proof reaches Core or the model.
                await self._ack(uid)
                try:
                    async with asyncio.timeout(2):
                        await self.api.call('sendMessage', chat_id=data.room, text=EXPIRED_CARD, parse_mode='HTML')
                except Exception:
                    pass  # Best effort: a failed refusal never stops receiving.
                continue
            if data:
                async def acknowledge():
                    await self._ack(uid)
                return EventDelivery(str(uid), *data, acknowledge)
            await self._ack(uid)

    def _render(self, value):
        if isinstance(value, Card):
            text = "\n".join(f"{label}: {item}" for label, item in value.fields) or value.kind
            if len(value.buttons) > 24:
                raise ValueError("too_many_buttons")
            bindings = {secrets.token_urlsafe(18): b for b in value.buttons}
        else:
            text, bindings = value, {}
        if not isinstance(text,str) or not markup.clean(text) or markup.telegram_length(text) > markup.TELEGRAM_LIMIT:
            raise ValueError("invalid_message_length")
        keyboard = [[{"text": b.label, "callback_data": k}] for k,b in bindings.items()]
        return markup.render_for_channel(text, "telegram"), keyboard, bindings

    async def _write(self, room, value, previous=None):
        text, keyboard, bindings = self._render(value)
        params = {"chat_id": room, "text": text, "parse_mode": "HTML"}
        if previous or keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        if previous:
            params["message_id"] = int(previous.id)
        result = await self.api.call("editMessageText" if previous else "sendMessage", **params)
        if (not isinstance(result,dict) or type(result.get("message_id")) is not int or
                str((result.get("chat") or {}).get("id")) != room):
            raise ConnectionError("invalid_telegram_message_ref")
        ref = SentRef(room, str(result["message_id"]))
        if previous is not None and previous != ref:
            raise ConnectionError("invalid_telegram_edit_ref")
        now = self.clock()
        self.buttons = OrderedDict((k,v) for k,v in self.buttons.items() if v[0] > now and v[1] != ref)
        for k,b in bindings.items():
            self.buttons[k] = (now + 600, ref, b)
        while len(self.buttons) > 2048:
            self.buttons.popitem(last=False)
        return ref

    async def send(self, conversation, value):
        ref = None
        for part in self._parts(value):
            ref = await self._write(conversation, part)
        return ref

    async def edit(self, ref, value):
        first, *rest = self._parts(value)
        edited = await self._write(ref.conversation, first, ref)
        for part in rest:
            await self._write(ref.conversation, part)
        return edited

    @staticmethod
    def _parts(value):
        """A long text goes out as several messages in order, cut at line boundaries; a card stays one message."""
        if isinstance(value, str) and markup.telegram_length(value) > markup.TELEGRAM_LIMIT:
            return markup.split_for_telegram(value)
        return [value]


@register_channel
class TelegramChannel(ManagedChannel):
    name = "telegram"
    capabilities = Capabilities(buttons=True, proactive=True, groups=True, edit_message=True)
    on_group = None

    def __init__(self, *, api=None, token=None, clock=time.time, on_connected=None, **kwargs):
        super().__init__(TelegramPeer(api if api is not None else BotAPI(token), clock, on_connected, self._group), clock=clock, **kwargs)

    async def _group(self, joined, group_id, title, added_by):
        # Set by the owner once Core has bound this connection; reported as group_joined/group_left.
        if self.on_group is not None:
            await self.on_group(joined, group_id, title, added_by)

    async def typing(self, room):
        """Telegram shows the bot typing for about five seconds."""
        if not isinstance(room, str) or not re.fullmatch(r"-?[1-9][0-9]{0,18}", room):
            raise ValueError("invalid_telegram_chat")
        await self._peer.api.call("sendChatAction", chat_id=room, action="typing")

    async def send_call_recording(self, room, data: bytes):
        if (not isinstance(room, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", room)
                or not isinstance(data, bytes) or not 44 < len(data) <= 65536
                or data[:4] != b"RIFF" or data[8:12] != b"WAVE"):
            raise ValueError("invalid_call_recording")
        result = await self._peer.api.call("sendDocument", chat_id=room, document=data)
        if (not isinstance(result, dict) or type(result.get("message_id")) is not int
                or result["message_id"] <= 0 or not isinstance(result.get("chat"), dict)
                or str(result["chat"].get("id")) != room):
            raise ConnectionError("invalid_telegram_message_ref")
        return SentRef(room, str(result["message_id"]))

    async def start(self, on_event):
        if self._task is None:
            self._peer.buttons.clear()
            self._peer.pending = deque(state[0] for state in self._peer._updates.values() if not state[1])
        await super().start(on_event)
