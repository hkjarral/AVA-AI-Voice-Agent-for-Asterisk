# SPDX-License-Identifier: Elastic-2.0
"""Poll Core's durable, occurrence-scoped leases. Only Core chooses when and whom to notify."""

import asyncio
import re
import time

from .channels.base import Card, SentRef
from .channels.delivery import DeliveryHeld, valid_template

PATH = "/internal/chat/deliveries"
HANDLE = re.compile(r"[0-9a-f]{32}")
RECEIPT = re.compile(r"[A-Za-z0-9_-]{43}")
BATCH = 32


def _valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _eligible(channel, item):
    kind = item.get("destination_kind")
    return channel.capabilities.proactive and (
        kind == "direct" or (kind == "group" and channel.capabilities.groups)
    )


def _route(channel, item):
    target = item.get("destination")
    group = item.get("destination_kind") == "group"
    if not isinstance(target, str):
        raise DeliveryHeld()
    if channel.name == "telegram":
        pattern = r"-[1-9][0-9]{0,18}" if group else r"[1-9][0-9]{0,18}"
    elif channel.name == "slack":
        pattern = r"[CG][A-Z0-9]{1,31}" if group else r"[UW][A-Z0-9]{1,31}"
    else:
        pattern = r"[1-9][0-9]{1,19}(?:@s\.whatsapp\.net|@lid)?"
        if group or not re.fullmatch(pattern, target):
            raise DeliveryHeld()
        if "@" not in target:
            target += "@s.whatsapp.net"
        if channel.mode == "WHATSAPP-BUSINESS" and target.endswith("@lid"):
            raise DeliveryHeld()
    if not re.fullmatch(pattern, target):
        raise DeliveryHeld()
    return target


def _call_card(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"kind", "fields", "buttons"}
        or value["kind"] != "call_feed"
        or value["buttons"] != []
        or not isinstance(value["fields"], list)
        or not 1 <= len(value["fields"]) <= 12
    ):
        raise DeliveryHeld()
    fields = []
    for pair in value["fields"]:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(part, str) for part in pair)
            or not 0 < len(pair[0]) <= 80
            or not 0 < len(pair[1]) <= 1024
        ):
            raise DeliveryHeld()
        fields.append((pair[0], pair[1]))
    if sum(len(label) + len(content) + 3 for label, content in fields) > 3800:
        raise DeliveryHeld()
    return Card("call_feed", tuple(fields))


class DeliveryScheduler:
    def __init__(self, core, *, clock=time.monotonic):
        self.core = core
        self.clock = clock
        self._active = set()

    async def poll(self, channel, authority, *, current, licensed):
        """Run one bounded tick. The runtime supplies live binding and license predicates."""
        if channel.name not in {"slack", "telegram", "whatsapp"} or not current():
            return
        binding = authority.get("installation_binding")
        generation = authority.get("generation")
        if (
            authority.get("channel") != channel.name
            or type(generation) is not int
            or not 0 <= generation <= 2**31 - 1
            or not _valid(HANDLE, binding)
        ):
            return
        scope = {"channel": channel.name, "generation": generation, "installation_binding": binding}
        key = (channel.name, generation, binding)
        if key in self._active:
            return
        self._active.add(key)
        try:
            listing = await self.core.post(PATH, {**scope, "op": "list"})
            items = listing.get("items")
            if not isinstance(items, list):
                return
            seen = set()
            for item in items[:BATCH]:
                if not current():
                    return
                if not isinstance(item, dict) or item.get("state") not in ("due", "held"):
                    continue
                handle = item.get("handle")
                if not _valid(HANDLE, handle) or handle in seen:
                    continue
                seen.add(handle)
                try:
                    await self._deliver(channel, scope, handle, current, licensed)
                except (ConnectionError, TimeoutError):
                    # Core settles an expired lease according to whether it recorded an attempt.
                    continue
        except (ConnectionError, TimeoutError):
            return
        finally:
            self._active.discard(key)

    async def _deliver(self, channel, scope, handle, current, licensed):
        deadline = self.clock() + 60
        claim = await self.core.post(PATH, {**scope, "op": "claim", "handle": handle})
        receipt = claim.get("receipt")
        if not _valid(RECEIPT, receipt) or not current():
            return
        scoped = {**scope, "receipt": receipt}
        eligible = _eligible(channel, claim)
        del claim  # The first projection is never used as send content.
        outcome = "held"
        if licensed() and eligible:
            fresh = await self.core.post(PATH, {**scoped, "op": "attempt"})
            if fresh.get("receipt") != receipt or not current():
                return

            def still_current():
                return current() and self.clock() < deadline

            if licensed() and still_current() and _eligible(channel, fresh):
                try:
                    async with asyncio.timeout(min(40, deadline - self.clock())):
                        await self._send(channel, fresh, still_current, licensed)
                    outcome = "sent"
                except DeliveryHeld:
                    pass
                except Exception:
                    # A timeout or malformed acknowledgement might follow a successful post.
                    outcome = "uncertain"
        await self.core.post(PATH, {**scoped, "op": "finish", "outcome": outcome})

    async def _send(self, channel, item, current, licensed):
        target = _route(channel, item)
        mode = item.get("mode")
        if mode == "template":
            template = item.get("template")
            if (
                channel.name != "whatsapp"
                or channel.mode != "WHATSAPP-BUSINESS"
                or item.get("text") is not None
                or "card" in item
                or not isinstance(template, dict)
                or set(template) != {"name", "language"}
                or not valid_template(template["name"], template["language"])
            ):
                raise DeliveryHeld()
            result = await channel.send_template(target, **template)
        elif mode == "text":
            text = item.get("text")
            card = None
            if item.get("template") is not None:
                raise DeliveryHeld()
            if "card" in item:
                if text is not None or item["destination_kind"] != "direct":
                    raise DeliveryHeld()
                card = _call_card(item["card"])
            elif not isinstance(text, str) or not 0 < len(text) <= 4096:
                raise DeliveryHeld()
            if channel.name == "slack" and item["destination_kind"] == "direct":
                # Opening a DM cannot itself send the report. A lookup failure is a hold.
                try:
                    async with asyncio.timeout(8):
                        target = await channel.open_direct(target)
                except Exception:
                    raise DeliveryHeld() from None
                if not isinstance(target, str) or not re.fullmatch(r"D[A-Z0-9]{1,31}", target):
                    raise DeliveryHeld()
                if not current() or not licensed() or not _eligible(channel, item):
                    raise DeliveryHeld()
            if card is not None and channel.capabilities.buttons:
                result = await channel.send_card(target, card)
            else:
                if card is not None:
                    text = "\n".join(f"{label}: {content}" for label, content in card.fields)
                result = await channel.send_text(target, text)
        else:
            raise DeliveryHeld()
        if (
            not isinstance(result, SentRef)
            or result.conversation != target
            or not isinstance(result.id, str)
            or not 0 < len(result.id) <= 256
        ):
            raise ConnectionError("delivery_acknowledgement_unverified")
