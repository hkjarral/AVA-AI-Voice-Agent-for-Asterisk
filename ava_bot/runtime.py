# SPDX-License-Identifier: Elastic-2.0
"""Run only the channels configured for this install and protocol version."""

import asyncio
import hashlib
import re
import time
from collections import OrderedDict

from .channels.base import Button, ButtonPress, Card
from .channels.telegram import TelegramChannel
from .license import InvalidLicense, license_status, verify_key

API_VERSION = 2
CONTROL = "/internal/chat/control"
REDEEM = "/internal/chat/redeem"
MESSAGE = "/internal/chat/message"
POLL_SECONDS = 15
LAPSED = "Your AVA Bot license has lapsed. Ask your administrator to extend it in AVA Bot settings."
NO_ACCESS = "This chat has no access. Link your account in AVA or ask your administrator."
LINK = re.compile(r"avl_[a-zA-Z0-9_-]{22}")
HANDLE = re.compile(r"cc_[a-z]{24}")


def _channel(token, on_connected):
    return TelegramChannel(token=token, on_connected=on_connected)


def _timestamp(value):
    return type(value) is int and 0 < value < 2**53


def _contact(action, item_id, version, digest):
    return (
        action == "pick_contact"
        and type(version) is int
        and version == 1
        and isinstance(item_id, str)
        and HANDLE.fullmatch(item_id)
        and digest == hashlib.sha256(item_id.encode("ascii")).hexdigest()
    )


def _card(obj):
    if obj["kind"] not in {"contact_candidates", "contact_selected"}:
        raise ValueError("unknown_card")
    fields, buttons = obj["fields"], obj["buttons"]
    if (
        not isinstance(fields, list)
        or len(fields) > 24
        or not isinstance(buttons, list)
        or len(buttons) > 24
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(x, str) for x in pair)
            for pair in fields
        )
    ):
        raise ValueError("invalid_card")
    mapped = tuple(Button(**button) for button in buttons)
    if any(
        not isinstance(b.label, str) or not _contact(b.action, b.item_id, b.version, b.hash)
        for b in mapped
    ):
        raise ValueError("invalid_card")
    return Card(obj["kind"], tuple(tuple(pair) for pair in fields), mapped)


class Runtime:
    def __init__(
        self, core, *, make_channel=_channel, clock=time.time, monotonic=time.monotonic,
        observe_time=None
    ):
        self.core = core
        self.make_channel = make_channel
        self.clock = clock
        self.observe_time = observe_time or getattr(core, "observe_time", None)
        self.clock_install = None
        self.clock_floor = 0
        self.clock_lock = asyncio.Lock()
        self.monotonic = monotonic
        self.denied = OrderedDict()
        self.channel = None
        self.binding = None
        self.authority = None
        self.first = None
        self.key = None
        self.invalid_key = False
        self.count = 0

    async def close(self):
        self.denied.clear()
        channel, self.channel = self.channel, None
        self.binding = self.authority = self.first = self.key = None
        self.invalid_key = False
        self.count = 0
        if channel:
            await channel.stop()

    async def refresh(self):
        try:
            data = await self.core.post(CONTROL, {"op": "handshake", "api_version": API_VERSION})
            if (
                data["compatible"] is not True
                or type(data["api_version"]) is not int
                or data["api_version"] != API_VERSION
                or not data["channels"]
            ):
                await self.close()
                return
            install, generation, first = (
                data["install_id"],
                data["generation"],
                data["first_connected_at"],
            )
            if (
                not isinstance(install, str)
                or not re.fullmatch(r"[a-f0-9]{32}", install)
                or type(generation) is not int
                or not 0 <= generation <= 2**31 - 1
                or (first is not None and not _timestamp(first))
                or set(data["channels"]) != {"telegram"}
            ):
                raise ValueError("invalid_handshake")
            core_time = data["core_time"]
            if not _timestamp(core_time):
                raise ValueError("invalid_core_time")
            await self._advance_clock(install, core_time)
            binding = {
                "install_id": install,
                "generation": generation,
                "channel": "telegram",
                "api_version": API_VERSION,
            }
            if binding != self.binding:
                await self.close()
                self.binding = binding
                self.first = first
                if "license_key" in data:
                    try:
                        self.key = verify_key(data["license_key"], install_id=install)
                    except InvalidLicense:
                        self.invalid_key = True

                async def connected(username, bot_id):
                    if self.channel is not channel:
                        raise ValueError("expired_channel")
                    # Invalidate in-flight business work even when the same Telegram bot reconnects.
                    self.denied.clear()
                    self.authority = None
                    cmd = {**binding, "op": "connected", "bot_id": str(bot_id)}
                    if username is not None:
                        cmd["bot_username"] = username
                    result = await self.core.post(CONTROL, cmd)
                    scope = result.get("installation_binding")
                    if (
                        self.channel is not channel
                        or not _timestamp(result["first_connected_at"])
                        or not isinstance(scope, str)
                        or not re.fullmatch(r"[0-9a-f]{32}", scope)
                    ):
                        raise ValueError("invalid_connection_ack")
                    self.first = result["first_connected_at"]
                    self.authority = {"generation": generation, "installation_binding": scope}

                channel = self.make_channel(data["channels"]["telegram"]["token"], connected)
                self.channel = channel
                await channel.start(lambda event: self._handle(channel, event))
            health = self.channel.health()
            status = self._license()
            await self.core.post(
                CONTROL,
                {
                    **binding,
                    "op": "health",
                    "state": health.state,
                    "last_error": "invalid_license" if self.invalid_key else health.last_error,
                    "count": self.count,
                    "license_state": status.state,
                    "days_remaining": min(status.days_remaining, 100000),
                    "warn": status.warn,
                },
            )
        except Exception:
            # A stale, offline or incompatible Core cannot authorize further channel traffic.
            await self.close()

    async def _advance_clock(self, install, core_time=0):
        async with self.clock_lock:
            await self._record_time(install, max(int(self.clock()), core_time))

    async def _record_time(self, install, observed):
        if self.clock_install == install and self.clock_floor >= observed:
            return
        if self.observe_time is not None:
            observed = await asyncio.to_thread(self.observe_time, install, observed)
        if not _timestamp(observed):
            raise ValueError("invalid_license_time")
        old = self.clock_floor if self.clock_install == install else 0
        self.clock_install, self.clock_floor = install, max(old, observed)

    def _license(self):
        return license_status(first_connected_at=self.first, key=self.key, now=self.clock_floor)

    async def _handle(self, channel, event):
        authority = self.authority
        if channel is not self.channel or authority is None:
            return
        await self._advance_clock(self.binding["install_id"])
        if self.authority is not authority:
            return
        if not self._license().allows_messages:
            await channel.send_text(event.conversation, LAPSED)
            return
        sender = {
            **authority,
            "channel": "telegram",
            "external_id": event.user,
            "conversation_id": event.conversation,
            "is_group": event.group is not None,
        }
        if event.group is not None:
            sender["group_id"] = event.group
        if isinstance(event, ButtonPress):
            if not _contact(event.action, event.item_id, event.version, event.hash):
                return
            text = "pick " + event.item_id
        else:
            text = event.text.strip()
        cache_key = (event.user, event.conversation)
        code = text.removeprefix("/start ")
        if text.startswith("/start avl_") or text.startswith("avl_"):
            linked = False
            if event.group is None and LINK.fullmatch(code):
                result = await self.core.post(REDEEM, {**sender, "code": code})
                linked = result.get("linked") is True
                if linked and self.authority is authority:
                    self.denied.pop(cache_key, None)
            if self.authority is authority:
                await channel.send_text(
                    event.conversation,
                    (
                        "Your AVA account is linked."
                        if linked
                        else "Send a current linking code in a direct chat."
                    ),
                )
            return
        if event.group is None and self.denied.get(cache_key, 0) > self.monotonic():
            return
        if event.group is None and text == "/start ava_test_calls":
            text = "How many calls today?"
        if not 0 < len(text) <= 4000:
            await channel.send_text(event.conversation, "Send a message of 1–4,000 characters.")
            return
        result = await self.core.post(MESSAGE, {**sender, "text": text, "want_receipt": True})
        if self.authority is not authority:
            return
        if not self._license().allows_messages:
            await channel.send_text(event.conversation, LAPSED)
            return
        # Only fixed, non-account-specific refusal text may be sent without a receipt.
        receipt = result.get("receipt")
        if not isinstance(receipt, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", receipt):
            reason = result.get("text")
            safe_refusals = (
                NO_ACCESS,
                "That card is not yours or has expired.",
                "Searching contacts by name requires the call content permission.",
                "Too many requests. Please try again later.",
            )
            if result.get("kind") != "text" or reason not in safe_refusals:
                reason = "This request is unavailable."
            if reason == NO_ACCESS and event.group is None:
                self.denied[cache_key] = self.monotonic() + 5
                self.denied.move_to_end(cache_key)
                if len(self.denied) > 4096:
                    self.denied.popitem(last=False)
            await channel.send_text(event.conversation, reason)
            return
        admission = await self.core.post(
            MESSAGE, {**sender, "kind": "check_delivery", "receipt": receipt}
        )
        if self.authority is not authority:
            return
        await self._advance_clock(self.binding["install_id"])
        if (
            self.authority is not authority
            or admission.get("accepted") is not True
            or not self._license().allows_messages
        ):
            return
        if result["kind"] == "card":
            sent = await channel.send_card(event.conversation, _card(result["card"]))
        elif result["kind"] == "text" and isinstance(result["text"], str) and result["text"]:
            text = result["text"]
            for offset in range(0, len(text), 4096):
                if self.authority is not authority or not self._license().allows_messages:
                    return
                sent = await channel.send_text(event.conversation, text[offset : offset + 4096])
                if sent.conversation != event.conversation:
                    return
        else:
            raise ValueError("unsupported_reply")
        if self.authority is authority and sent.conversation == event.conversation:
            ack = await self.core.post(MESSAGE, {**sender, "kind": "delivered", "receipt": receipt})
            if self.authority is authority and ack.get("accepted") is True:
                self.count = min(2**31 - 1, self.count + 1)

    async def run(self, stop):
        async def poll():
            while not stop.is_set():
                await self.refresh()
                await asyncio.sleep(POLL_SECONDS)

        polling = asyncio.create_task(poll())
        try:
            await stop.wait()
        finally:
            polling.cancel()
            await asyncio.gather(polling, return_exceptions=True)
            await self.close()
