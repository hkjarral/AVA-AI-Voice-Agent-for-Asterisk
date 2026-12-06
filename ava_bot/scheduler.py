# SPDX-License-Identifier: Elastic-2.0
"""Poll Core's durable, occurrence-scoped leases. Only Core chooses when and whom to notify."""

import asyncio
import re
import time

from .channels.base import SentRef
from .channels.action_result import decode as decode_action_result
from .channels.feed import decode as decode_feed_card
from .channels.delivery import DeliveryHeld, valid_template
from .core_client import CoreRejected

PATH = "/internal/chat/deliveries"
LIVE_PATH = "/internal/chat/live-calls"
LIVE_ITEM = re.compile(r"[0-9a-f]{32}")
LIVE_RETRY_SECONDS = 300  # An older Core without live call cards is asked again later.
HANDLE = re.compile(r"[0-9a-f]{32}")
RECEIPT = re.compile(r"[A-Za-z0-9_-]{43}")
BATCH = 32
TYPING_EVERY = 4  # Telegram shows a chat action for about five seconds.
TYPING_LIMIT = 220  # A turn never runs longer.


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


def _replacement(channel, item, target):
    """A prior message this delivery may edit in place: same conversation, editable channel."""
    ref = item.get("replace")
    if (
        not isinstance(ref, dict)
        or set(ref) != {"conversation", "id"}
        or ref["conversation"] != target
        or not isinstance(ref["id"], str)
        or not 0 < len(ref["id"]) <= 256
        or not channel.capabilities.edit_message
        or not callable(getattr(channel, "edit", None))
    ):
        return None
    return SentRef(target, ref["id"])


async def _write(channel, target, value, previous):
    """Edit the live call card when Core names one; a failed edit falls back to a new message."""
    if previous is not None:
        try:
            return await channel.edit(previous, value)
        except (asyncio.CancelledError, TimeoutError):
            raise
        except Exception:
            pass
    if isinstance(value, str):
        return await channel.send_text(target, value)
    return await channel.send_card(target, value)


class Working:
    """Chats Core lists as having an assistant turn in progress; typing is shown there."""

    def __init__(self, clock):
        self.clock = clock
        self.chats = {}  # (channel, chat) -> first seen

    def update(self, name, entries):
        listed = {
            entry["chat_id"]
            for entry in (entries if isinstance(entries, list) else ())
            if isinstance(entry, dict) and entry.get("channel") == name
            and isinstance(entry.get("chat_id"), str) and 0 < len(entry["chat_id"]) <= 128
        }
        self.chats = {key: at for key, at in self.chats.items() if key[0] != name or key[1] in listed}
        for chat in listed:
            self.chats.setdefault((name, chat), self.clock())

    def stop(self, name, chat):
        self.chats.pop((name, chat), None)

    def active(self, name):
        now = self.clock()
        return [chat for (owner, chat), at in self.chats.items() if owner == name and now - at < TYPING_LIMIT]


class DeliveryScheduler:
    def __init__(self, core, *, clock=time.monotonic):
        self.core = core
        self.clock = clock
        self._active = set()
        self._live_paused_until = {}
        self.working = Working(clock)
        self._typing_at = {}
        self._typing_inflight = set()
        self._progress = {}  # (channel, conversation) -> (SentRef, shown at)
        self.return_prefix = None  # Package-local decoration, after normal current authorization.

    def busy(self, name):
        """True while a chat on this channel waits for an assistant answer."""
        return bool(self.working.active(name))

    def remember_progress(self, name, conversation, ref):
        self._progress[(name, conversation)] = (ref, self.clock())

    def take_progress(self, name, conversation):
        """The progress message the next answer in this chat replaces, if one is still showing."""
        ref, at = self._progress.pop((name, conversation), (None, 0))
        return ref if ref is not None and self.clock() - at < TYPING_LIMIT else None

    def reset_working(self, name):
        self.working.update(name, [])

    async def typing(self, channel, *, current=lambda: True, only=None):
        """One typing signal for each working chat; best effort."""
        send = getattr(channel, "typing", None)
        if send is None:
            return
        now = self.clock()
        self._typing_at = {key: at for key, at in self._typing_at.items() if now - at < TYPING_LIMIT}
        for chat in self.working.active(channel.name):
            if not current():
                return
            now = self.clock()
            key = (channel.name, chat)
            if key in self._typing_inflight:
                continue
            if (only is not None and chat not in only) or now - self._typing_at.get(key, -float('inf')) < TYPING_EVERY:
                continue
            self._typing_at[key] = now  # Reserve before awaiting the native request.
            self._typing_inflight.add(key)
            try:
                kind = "group" if chat.startswith("-") or chat.endswith("@g.us") else "direct"
                async with asyncio.timeout(5):
                    await send(_route(channel, {"destination": chat, "destination_kind": kind}))
            except Exception:
                pass
            finally:
                self._typing_inflight.discard(key)

    async def keep_typing(self, channel, current, *, owned=None, sleep=asyncio.sleep):
        while (owned or current)():
            if current():
                await self.typing(channel, current=current)
            await sleep(TYPING_EVERY)

    async def poll_live(self, channel, authority, *, current, licensed):
        """Live call cards: one short, frequent tick. Core decides who gets which one-liner."""
        if channel.name not in {"slack", "telegram", "whatsapp"} or not current() or not licensed():
            return
        binding, generation = authority.get("installation_binding"), authority.get("generation")
        if (
            authority.get("channel") != channel.name
            or type(generation) is not int
            or not 0 <= generation <= 2**31 - 1
            or not _valid(HANDLE, binding)
        ):
            return
        key = (channel.name, generation, binding)
        if self.clock() < self._live_paused_until.get(key, 0) or ("live",) + key in self._active:
            return
        scope = {"channel": channel.name, "generation": generation, "installation_binding": binding}
        self._active.add(("live",) + key)
        try:
            try:
                listing = await self.core.post(LIVE_PATH, {**scope, "op": "list"})
            except CoreRejected:
                self._live_paused_until[key] = self.clock() + LIVE_RETRY_SECONDS
                return
            items = listing.get("items")
            for item in items[:BATCH] if isinstance(items, list) else ():
                if not current() or not licensed():
                    return
                if not isinstance(item, dict) or not _valid(LIVE_ITEM, item.get("item")):
                    continue
                text = item.get("text")
                if (
                    not isinstance(text, str)
                    or not 0 < len(text) <= 512
                    or item.get("destination_kind") != "direct"
                    or not _eligible(channel, item)
                ):
                    continue
                try:
                    async with asyncio.timeout(20):
                        target = _route(channel, item)
                        if channel.name == "slack":
                            target = await channel.open_direct(target)
                            if not isinstance(target, str) or not re.fullmatch(r"D[A-Z0-9]{1,31}", target):
                                continue
                        sent = await _write(channel, target, text, _replacement(channel, item, target))
                except Exception:
                    continue  # Best effort: the end-of-call card still follows the normal feed.
                if isinstance(sent, SentRef) and sent.conversation == target and isinstance(sent.id, str):
                    await self.core.post(LIVE_PATH, {
                        **scope, "op": "sent", "item": item["item"], "conversation": target, "id": sent.id})
        except (ConnectionError, TimeoutError):
            return
        finally:
            self._active.discard(("live",) + key)

    async def poll(self, channel, authority, *, current, licensed, operator_buttons=()):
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
        first_typing = set()
        try:
            listing = await self.core.post(PATH, {**scope, "op": "list"})
            if not current():
                return
            before = set(self.working.active(channel.name))
            self.working.update(channel.name, listing.get("working"))
            first_typing = set(self.working.active(channel.name)) - before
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
                    await self._deliver(channel, scope, handle, current, licensed, operator_buttons)
                except (ConnectionError, TimeoutError):
                    # Core settles an expired lease according to whether it recorded an attempt.
                    continue
        except (ConnectionError, TimeoutError):
            return
        finally:
            self._active.discard(key)
            if first_typing and not asyncio.current_task().cancelling() and current() and licensed():
                await self.typing(channel, current=lambda: current() and licensed(), only=first_typing)

    async def _deliver(self, channel, scope, handle, current, licensed, operator_buttons=()):
        deadline = self.clock() + 60
        claim = await self.core.post(PATH, {**scope, "op": "claim", "handle": handle})
        receipt = claim.get("receipt")
        if not _valid(RECEIPT, receipt) or not current():
            return
        scoped = {**scope, "receipt": receipt}
        eligible = _eligible(channel, claim)
        del claim  # The first projection is never used as send content.
        confirmation = {}
        outcome = "held"
        if licensed() and eligible:
            presentation = {"operator_buttons": list(operator_buttons)} if operator_buttons else {}
            fresh = await self.core.post(
                PATH, {**scoped, "op": "attempt", **presentation}
            )
            if fresh.get("receipt") != receipt or not current():
                return

            def still_current():
                return current() and self.clock() < deadline

            if licensed() and still_current() and _eligible(channel, fresh):
                try:
                    async with asyncio.timeout(min(40, deadline - self.clock())):
                        prefix=(lambda:self.return_prefix(channel,fresh,scope)) if self.return_prefix is not None and fresh.get('progress')=='replace' else None
                        sent = await self._send(channel, fresh, still_current, licensed,return_prefix=prefix)
                    if channel.name == "slack" and fresh.get("confirm_room") is True:
                        confirmation["delivery_room"] = sent.conversation
                    outcome = "sent"
                except DeliveryHeld:
                    pass
                except Exception:
                    # A timeout or malformed acknowledgement might follow a successful post.
                    outcome = "uncertain"
        await self.core.post(PATH, {**scoped, "op": "finish", "outcome": outcome, **confirmation})

    async def _send(self, channel, item, current, licensed,*,return_prefix=None):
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
                try:
                    body = item["card"]
                    if isinstance(body, dict) and body.get("kind") == "action_result":
                        card = decode_action_result(body)
                    else:
                        card = decode_feed_card(body)
                except ValueError:
                    raise DeliveryHeld() from None
                if card.kind not in {"call_feed", "feed_overflow", "action_result", "operator_alert"}:
                    raise DeliveryHeld()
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
            thread = {}
            if card is not None and card.kind == "action_result" and channel.name == "slack":
                if item.get("approved_room") != target:
                    raise DeliveryHeld()
                if "thread_ts" in item:
                    if not _valid(re.compile(r"[0-9]{1,12}\.[0-9]{6}"), item["thread_ts"]):
                        raise DeliveryHeld()
                    thread["thread_ts"] = item["thread_ts"]
            previous = _replacement(channel, item, target) if card is not None and card.kind == "call_feed" else None
            prefix=return_prefix() if return_prefix is not None else None
            if prefix:
                if card is None and len(prefix+'\n\n'+text)<=4096:
                    text=prefix+'\n\n'+text
                else:
                    # A notice-only failure must never change the real result's
                    # lease outcome or prevent its normal native attempt.
                    try:await channel.send_text(target,prefix)
                    except Exception:pass
            progress = item.get("progress") if card is None and not thread else None
            if progress == "show" and not channel.capabilities.edit_message:
                raise DeliveryHeld()  # One status line edited in place, or none at all.
            if progress in ("show", "replace"):
                # The answer (or a newer status line) takes over the chat's progress message.
                result = await _write(channel, target, text, self.take_progress(channel.name, target))
                if progress == "replace":
                    self.working.stop(channel.name, target)
            elif previous is not None and not thread:
                # The end-of-call card takes over this person's live call card.
                value = card if channel.capabilities.buttons or card.buttons else "\n".join(
                    f"{label}: {content}" for label, content in card.fields)
                result = await _write(channel, target, value, previous)
            elif card is not None and (channel.capabilities.buttons or card.buttons):
                result = await channel.send_card(target, card, **thread)
            else:
                if card is not None:
                    text = "\n".join(f"{label}: {content}" for label, content in card.fields)
                result = await channel.send_text(target, text, **thread)
        else:
            raise DeliveryHeld()
        if (
            not isinstance(result, SentRef)
            or result.conversation != target
            or not isinstance(result.id, str)
            or not 0 < len(result.id) <= 256
        ):
            raise ConnectionError("delivery_acknowledgement_unverified")
        if mode == "text" and item.get("progress") == "show":
            self.remember_progress(channel.name, target, result)
        return result
