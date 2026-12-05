# SPDX-License-Identifier: Elastic-2.0
"""Run only the channels configured for this install and protocol version."""

import asyncio
import base64
import hashlib
import logging
import os
import re
import secrets
import time
from collections import OrderedDict

from .channels.base import Button, ButtonPress, Card
from .channels import action_result, feed
from .channels.telegram import TelegramChannel
from .channels.slack import SlackChannel, SlackInstallation
from .channels.evolution import BAILEYS, EvolutionChannel
from .core_client import CoreNotSent, CoreRejected, CoreUnavailable, StaleConfiguration
from .pairing import ClockMovedBack, HealthTimeError
from .scheduler import DeliveryScheduler
from .license import InvalidLicense, license_status, verify_key

log = logging.getLogger(__name__)

API_VERSION = 2
CONTROL = "/internal/chat/control"
REDEEM = "/internal/chat/redeem"
MESSAGE = "/internal/chat/message"
DECIDE = "/internal/chat/proposal-decision"
UNAVAILABLE_CHANGE = "This change is unavailable. Open AVA to review it."
RESTART_UNHANDLED = "I was restarting when you sent this and didn't act on it. Please send it again if you still need it."
INGRESS_RETRY_SECONDS = 30
INGRESS_UNREACHABLE = "I couldn't reach AVA just now. Please send that again."
INGRESS_UNCERTAIN = "I'm not sure your last message reached AVA. If you don't get an answer shortly, please send it again."
POLL_SECONDS = 15
LIVE_POLL_SECONDS = 3  # Live call cards: ringing and answered one-liners arrive within seconds.
LAPSED = "Your AVA Bot license has lapsed. Ask your administrator to extend it in AVA Bot settings."
NO_ACCESS = "This chat has no access. Link your account in AVA or ask your administrator."
LINK = re.compile(r"avl_[a-zA-Z0-9_-]{22}")
CALL_CONTROLS={"call_edit", "call_edit_number", "call_edit_greeting", "call_edit_message", "call_edit_prompt", "call_edit_keep","call_cancel","call_refresh", "call_details","call_page_next","call_page_retry"}
TYPED_REPLIES = {"apply": "apply", "approve": "apply", "undo": "undo", "confirm": "confirm",
                 "approve and call": "confirm", "edit wording": "call_edit", "edit": "call_edit", "number": "call_edit_number", "greeting": "call_edit_greeting", "message": "call_edit_message", "prompt": "call_edit_prompt", "extra instruction": "call_edit_prompt", "keep current wording": "call_edit_keep", "details": "call_details", "cancel": "call_cancel",
                 "refresh": "call_refresh", "next page": "call_page_next", "send again": "call_page_retry"}
HANDLE = re.compile(r"cc_[a-z]{24}")
LANGUAGE = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")


def _language(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    head, dash, rest = value.partition("-")
    value = head.lower() + dash + rest
    return value if LANGUAGE.fullmatch(value) else None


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


def _decision_ref(action, item, version, digest):
    if (
        action in {"apply", "undo", "confirm", "cancel"}
        and isinstance(item, str)
        and re.fullmatch(r"[a-f0-9]{32}", item)
        and type(version) is int
        and 0 < version < 2**63
        and isinstance(digest, str)
        and re.fullmatch(r"[a-f0-9]{64}", digest)
    ):
        return {"action": action, "id": item, "version": version, "hash": digest}
    return None


def _card(obj):
    if isinstance(obj, dict) and isinstance(obj.get("kind"), str) and obj["kind"] in feed.KINDS:
        return feed.decode(obj)
    if isinstance(obj, dict) and obj.get("kind") == "action_result":
        return action_result.decode(obj)
    if obj["kind"] not in {
        "contact_candidates",
        "contact_selected",
        "proposal_review",
        "change_applied",
        "action_review",
        "call_review_page",
        "call_edit_fields",
    }:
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
    expected = {"proposal_review": "apply", "change_applied": "undo", "action_review": "confirm"}.get(obj["kind"])
    call_card=(obj["kind"] == "action_review" and {b.action for b in mapped} in ({"confirm","call_edit","call_cancel"},{"confirm","call_edit","cancel"},{"confirm","call_edit","call_cancel","call_details"},{"confirm","call_edit","cancel","call_details"}))
    if obj["kind"] == "call_edit_fields":
        if (({b.action for b in mapped} not in ({"call_edit_number","call_edit_greeting","call_edit_message","call_edit_prompt","call_edit_keep"},{"call_edit_keep"}) or len(mapped) not in (1,5))
                or len({(b.item_id,b.version,b.hash) for b in mapped})!=1
                or any(not _decision_ref("confirm",b.item_id,b.version,b.hash) for b in mapped)):
            raise ValueError("invalid_call_edit_fields")
    elif obj["kind"] == "call_review_page":
        if (len(mapped)!=2 or {b.action for b in mapped}!={"call_page_next","call_page_retry"}
                or len({(b.item_id,b.version,b.hash) for b in mapped})!=1
                or any(not _decision_ref("confirm",b.item_id,b.version,b.hash) for b in mapped)):
            raise ValueError("invalid_call_review_page")
    elif call_card:
        if len(mapped) not in (3,4) or len({(b.item_id,b.version,b.hash) for b in mapped})!=1 or any(
                not _decision_ref("confirm",b.item_id,b.version,b.hash) for b in mapped):
            raise ValueError("invalid_call_card")
    elif expected:
        if (
            len(mapped) not in (1,2)
            or mapped[0].action != expected
            or not _decision_ref(expected, mapped[0].item_id, mapped[0].version, mapped[0].hash)
            or (len(mapped)==2 and (mapped[1].action!="cancel"
                or (mapped[1].item_id,mapped[1].version,mapped[1].hash)!=(mapped[0].item_id,mapped[0].version,mapped[0].hash)
                or not _decision_ref("cancel",mapped[1].item_id,mapped[1].version,mapped[1].hash)))
        ):
            raise ValueError("invalid_card")
    elif any(not _contact(b.action, b.item_id, b.version, b.hash) for b in mapped):
        raise ValueError("invalid_card")
    if any(not isinstance(b.label, str) or not 0 < len(b.label) <= 100 for b in mapped):
        raise ValueError("invalid_card")
    return Card(obj["kind"], tuple(tuple(pair) for pair in fields), mapped)


def _generation(value):
    return type(value) is int and 0 <= value <= 2**31 - 1


class ChannelSession:
    """An adapter, its short-lived evidence, and its own Core generation."""

    def __init__(self, runtime, name, install, generation):
        self.runtime = runtime
        self.name = name
        self.binding = {
            "install_id": install,
            "generation": generation,
            "channel": name,
            "api_version": API_VERSION,
        }
        self.channel = None
        self.boot_id = secrets.token_hex(16)
        self.connection_registered = False
        self.registration_rejected = False
        self.health_lock = asyncio.Lock()
        self.authority = None
        self.slack_pins = {}
        self.slack_configuration = None
        self.denied = OrderedDict()
        self.next_cards = OrderedDict()
        self.held_cards = OrderedDict()
        self.count = 0
        self.attempt = 0
        self.worker = None
        self.delivery_failed = False
        self.waiting = 0  # messages sent to Core and not yet answered
        self.ingress_lanes = {}

    async def start(self, config):
        self.boot_id = secrets.token_hex(16)
        self.connection_registered = False
        if self.name == "telegram":
            self.channel = self.runtime.make_channel(config["token"], self.telegram_connected)
        elif self.name == "slack":
            self.slack_configuration = hashlib.sha256(repr(sorted(config.items())).encode()).hexdigest()
            # Typed IDs are pins; without all three the adapter derives them from the tokens.
            self.slack_pins = {
                key: config[key]
                for key in ("team_id", "app_id", "bot_user_id")
                if config.get(key) is not None
            }
            self.channel = self.runtime.make_slack(
                installation=(
                    SlackInstallation(**self.slack_pins) if len(self.slack_pins) == 3 else None
                ),
                app_token=config["app_token"],
                bot_token=config["bot_token"],
                on_verified=self.slack_connected,
            )
        else:
            self.channel = self.runtime.make_evolution(
                **{
                    key: config[key]
                    for key in ("url", "mode", "instance", "sending_number", "api_key")
                },
                self_mode=config.get("self_mode", False),
                bot_name=config.get("bot_name"),
                groups=config.get("groups", ()),
                on_verified=self.evolution_connected,
                on_qr=self.qr,
            )
        channel = self.channel
        channel.on_group = lambda *change: self.group_changed(channel, *change)
        if self.name in {"slack", "whatsapp"}:
            channel.on_membership_sync = lambda groups: self.membership_sync(channel, groups)
        prepare = getattr(channel, "prepare_start", None)
        if prepare is not None:
            scope = (self.binding["install_id"], self.name, self.binding["generation"])
            # Adapter recreation must not advance past updates left unacknowledged
            # during a failed registration in this same configured package boot.
            self.runtime.admission_cutoffs[scope] = prepare(self.runtime.admission_cutoffs.get(scope))
        # Register this package boot before a native transport can consume or
        # acknowledge work. Core resolves the saved installation from the binding.
        if self.runtime.boot_supported:
            await self.health()
            registered = getattr(channel, "registration_accepted", None)
            if registered is not None:
                registered()
            if self.channel is not channel or self.runtime.stopping:
                raise ConnectionError("expired_channel")
        await channel.start(lambda event: self._handle(channel, event))

    async def telegram_connected(self, username, bot_id):
        facts = {"bot_id": str(bot_id)}
        if username is not None:
            facts["bot_username"] = username
        await self.connected(facts)

    async def slack_connected(self, installation, proactive):
        if any(getattr(installation, key) != value for key, value in self.slack_pins.items()):
            raise ConnectionError("slack_identity_mismatch")
        await self.connected(
            {
                "team_id": installation.team_id,
                "app_id": installation.app_id,
                "bot_user_id": installation.bot_user_id,
                "proactive": proactive,
            }
        )

    async def evolution_connected(self, installation):
        await self.connected(
            {
                "origin": installation.origin,
                "instance": installation.instance,
                "instance_id": installation.instance_id,
                "mode": installation.mode,
                "sending_number": installation.sending_number,
                "evidence": (
                    "linked_device_open" if installation.mode == BAILEYS else "inbound_customer"
                ),
            }
        )

    async def connected(self, facts):
        # Keep periodic reports ordered with cache rotation and its registration.
        async with self.health_lock:
            try:
                await self._connected(facts)
            except (CoreRejected, StaleConfiguration):
                self.registration_rejected = True
                self._invalidate_ingress_notice()
                raise

    async def _connected(self, facts):
        if self.channel is None:
            raise ValueError("expired_channel")
        # Slack/Evolution clear native button bindings on disconnect or identity
        # loss. Telegram retains its cache across peer reconnects.
        if self.connection_registered and self.name in {"slack", "whatsapp"}:
            self.boot_id = secrets.token_hex(16)
            self.connection_registered = False
        self.attempt += 1
        attempt = self.attempt
        self.authority = None
        self.denied.clear()
        self.next_cards.clear()
        await self.stop_worker()
        reply = await self.runtime.core.post(CONTROL, {**self.binding, "op": "connected", **facts})
        first, scope = reply.get("first_connected_at"), reply.get("installation_binding")
        if (
            self.channel is None
            or attempt != self.attempt
            or not _timestamp(first)
            or not isinstance(scope, str)
            or not re.fullmatch("[0-9a-f]{32}", scope)
        ):
            raise ValueError("invalid_connection_ack")
        # A first connection may establish an installation that did not exist
        # during the pre-start report. Keep admission gated in the native connect
        # callback until Core has recorded its boot too.
        if self.runtime.boot_supported:
            await self._health()
            if self.channel is None or attempt != self.attempt or self.runtime.stopping:
                raise ConnectionError("expired_channel")
        registered = getattr(self.channel, "registration_accepted", None)
        if registered is not None:
            registered()
        self.connection_registered = True
        self.runtime.first = first
        self.authority = {
            "channel": self.name,
            "generation": self.binding["generation"],
            "installation_binding": scope,
        }

        self.registration_rejected = False
        authorize_notice = getattr(self.channel, "authorize_ingress_notice", None)
        if authorize_notice is not None:
            authorize_notice((id(self), tuple(sorted(self.binding.items())), tuple(sorted(self.authority.items())),
                              self.slack_configuration))
        self.ensure_worker()

    async def group_changed(self, channel, joined, group_id, title, added_by):
        fields = {"op": "group_joined" if joined else "group_left", "group_id": group_id}
        if joined:
            fields.update(title=title, added_by_external_id=added_by)
        await self.queue_membership(channel, group_id, fields)

    async def membership_sync(self, channel, groups):
        await self.queue_membership(channel, None, {"op": "membership_sync", "groups": list(groups)})

    async def queue_membership(self, channel, key, fields):
        authority = self.authority
        if channel is not self.channel or authority is None:
            return
        # The native event is already acknowledged. Keep the latest op per group until
        # Core answers, across Core outages and session restarts of this process.
        queue = self.runtime.membership.setdefault(self.name, OrderedDict())
        queue.pop(key, None)
        queue[key] = (authority["installation_binding"], fields)
        while len(queue) > 200:
            queue.popitem(last=False)
        if not self.runtime.membership_lock.locked():
            await self.flush_membership()

    async def flush_membership(self):
        async with self.runtime.membership_lock:
            queue = self.runtime.membership.get(self.name, {})
            while queue and self.authority is not None and self.current(self.authority):
                key, item = next(iter(queue.items()))
                scope, fields = item
                result = None
                # Ops observed under another installation describe another bot.
                if scope == self.authority["installation_binding"]:
                    try:
                        result = await self.runtime.core.post(
                            CONTROL, {**self.binding, "installation_binding": scope, **fields}
                        )
                    except (CoreRejected, StaleConfiguration):
                        pass
                    except Exception:
                        return
                if queue.get(key) is item:
                    del queue[key]
                joined = fields["op"] == "group_joined" and isinstance(result, dict)
                reply = result.get("reply") if joined else None
                # Core words the one greeting or "ask an admin" line; leaving has none.
                if isinstance(reply, str) and 0 < len(reply) <= 4096 and self.channel is not None:
                    try:
                        await self.channel.send_text(fields["group_id"], reply)
                    except Exception:
                        pass

    def current(self, authority):
        return (
            self.runtime.sessions.get(self.name) is self
            and self.channel is not None
            and self.authority is authority
        )

    def ensure_worker(self):
        if self.runtime.running and self.authority is not None and self.worker is None:
            reset = getattr(self.runtime.scheduler, "reset_working", None)
            if reset is not None:
                reset(self.name)  # Cached rooms from a retired authority cannot drive typing.
            self.worker = asyncio.create_task(self.delivery_loop(self.channel, self.authority))

    async def stop_worker(self):
        task, self.worker = self.worker, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def delivery_loop(self, channel, authority):
        def current():
            # A failed inbound handler marks the channel degraded; outbound delivery still works.
            return (self.runtime.running and not self.runtime.removing and not self.runtime.stopping
                    and not getattr(channel, "_quiescing", False) and self.current(authority)
                    and channel.health().state in {"ready", "degraded"})

        def licensed():
            # Refuse new deliveries past expiry even while a native request spans a clock tick.
            return license_status(
                first_connected_at=self.runtime.first,
                key=self.runtime.key,
                now=max(self.runtime.clock_floor, int(self.runtime.clock())),
            ).allows_messages

        async def deliveries():
            presentation = {}
            if self.runtime.operator_buttons_supported:
                from .channels.feed import operator_buttons
                presentation["operator_buttons"] = operator_buttons(getattr(self.runtime,"operator_buttons_version",1))
            task = asyncio.current_task()
            self.runtime.delivery_inflight.add(task)
            try:
                await self.runtime.scheduler.poll(
                    channel, authority, current=current, licensed=licensed, **presentation
                )
            finally:
                self.runtime.delivery_inflight.discard(task)

        keep_typing = getattr(self.runtime.scheduler, "keep_typing", None)
        def owned():
            return (self.runtime.running and not self.runtime.stopping and not self.runtime.removing
                    and self.channel is channel and self.current(authority))

        def typing_current():
            return (owned() and current() and not getattr(channel, "_quiescing", False) and licensed())

        typing = asyncio.create_task(keep_typing(channel, typing_current, owned=owned)) if keep_typing else None
        try:
            while self.runtime.running and self.current(authority):
                try:
                    await self.runtime._advance_clock(self.binding["install_id"])
                    if current():
                        # Live one-liners first, so a call's final card can edit its live card.
                        await self._poll_live(channel, authority, current, licensed)
                        await deliveries()
                    self.delivery_failed = False
                except Exception:
                    self.delivery_failed = True
                ticks = max(1, int(POLL_SECONDS // LIVE_POLL_SECONDS))
                for _ in range(ticks):
                    await asyncio.sleep(POLL_SECONDS / ticks)
                    if not self.runtime.running or not self.current(authority):
                        return
                    await self._poll_live(channel, authority, current, licensed)
                    busy = getattr(self.runtime.scheduler, "busy", None)
                    if current() and (self.waiting or (busy is not None and busy(channel.name))):
                        # While an answer is on its way, typing, progress and the answer are polled sooner.
                        try:
                            await deliveries()
                        except Exception:
                            pass
        finally:
            if typing is not None:
                typing.cancel()
                await asyncio.gather(typing, return_exceptions=True)

    async def _poll_live(self, channel, authority, current, licensed):
        poll_live = getattr(self.runtime.scheduler, "poll_live", None)
        if poll_live is None or not current():
            return
        task = asyncio.current_task()
        self.runtime.delivery_inflight.add(task)
        try:
            await poll_live(channel, authority, current=current, licensed=licensed)
        except Exception:
            pass  # Best effort; the normal feed still delivers the end-of-call card.
        finally:
            self.runtime.delivery_inflight.discard(task)

    async def health(self, **extra):
        async with self.health_lock:
            try:
                await self._health(**extra)
            except (CoreRejected, StaleConfiguration):
                self.registration_rejected = True
                self._invalidate_ingress_notice()
                raise

    async def _health(self, **extra):
        if self.channel is None:
            return
        health = self.channel.health()
        status = self.runtime._license()
        posting = asyncio.create_task(self.runtime.core.post(
            CONTROL,
            {
                **self.binding,
                "op": "health",
                **({"boot_id":self.boot_id} if self.runtime.boot_supported else {}),
                "state": health.state,
                "last_error": (
                    "invalid_license"
                    if self.runtime.invalid_key
                    # Core accepts the bare code; the exception class stays in local health.
                    else ("delivery_failed" if self.delivery_failed
                          else health.last_error and health.last_error.partition(":")[0])
                ),
                "count": self.count,
                "license_state": status.state,
                "days_remaining": min(status.days_remaining, 100000),
                "warn": status.warn,
                **extra,
            },
        ))
        try:
            reply = await asyncio.shield(posting)
        except asyncio.CancelledError:
            # A queued request may not have signed yet. Do not release the lock
            # and let a successor register before that signing work finishes.
            while not posting.done():
                try:
                    await asyncio.shield(posting)
                except asyncio.CancelledError:
                    continue
            # Retrieve a failed request too; cancellation still owns this call.
            if not posting.cancelled():
                posting.exception()
            raise

        if self.runtime.boot_supported and reply.get("ok") is not True:
            self.registration_rejected = True
            self._invalidate_ingress_notice()
            raise ConnectionError("boot_registration_failed")

    async def qr(self, png):
        if self.channel is None:
            return
        encoded = None
        if isinstance(png, bytes) and 0 < len(png) <= 90 * 1024:
            encoded = base64.b64encode(png).decode("ascii")
        await self.health(qr_png=encoded)

    async def close(self):
        channel, self.channel = self.channel, None
        self.authority = None
        quiesce = getattr(channel, "quiesce", None)
        if quiesce is not None:
            await quiesce()
        self.denied.clear()
        self.next_cards.clear()
        await self.stop_worker()
        if channel:
            await channel.stop()
        # None blocks new callbacks; draining prevents old queued Health from
        # obtaining a fresh signature after a replacement has registered.
        async with self.health_lock:
            pass

    async def reply(self, channel, event, value):
        if self.name == "slack":
            ref = await channel.reply(event, value)
        elif isinstance(value, Card):
            ref = await channel.send_card(event.conversation, value)
        else:
            ref = await channel.send_text(event.conversation, value)
        if isinstance(value,Card) and value.buttons and event.group is None:
            self.held_cards[ref]=self.runtime.monotonic()+600
            while len(self.held_cards)>4096:self.held_cards.popitem(last=False)
        return ref

    async def _handle(self, channel, event):
        if self.runtime.removing:return
        if event.reply_to:
            from .channels.base import SentRef
            self.held_cards.pop(SentRef(event.conversation,event.reply_to),None)
        task = asyncio.current_task()
        self.runtime.inflight.add(task)
        lane = self.ingress_lanes.setdefault(event.conversation, [asyncio.Lock(), 0])
        lane[1] += 1
        try:
            async with lane[0]:
                return await self._handle_admitted(channel, event)
        finally:
            lane[1] -= 1
            if not lane[1]:
                self.ingress_lanes.pop(event.conversation, None)
            self.runtime.inflight.discard(task)

    def _invalidate_ingress_notice(self):
        invalidate = getattr(self.channel, "invalidate_ingress_notice", None)
        if invalidate is not None:
            invalidate()

    @staticmethod
    def _abandon_ingress(reason):
        log.info("Ingress abandoned: %s.", reason)

    def _slack_admission(self, channel, event):
        context = getattr(channel, "admission_context", lambda _: None)(event)
        if (context is None or context.scope[0] != id(self)
                or context.scope[1] != tuple(sorted(self.binding.items()))
                or context.scope[3] != self.slack_configuration
                or not channel.ingress_notice_valid(context)):
            return None
        return context

    def _native_ingress_live(self, channel):
        return (self.channel is channel and self.runtime.sessions.get(self.name) is self
                and not self.runtime.stopping and not getattr(channel, "_quiescing", False))

    async def _ingress_notice(self, channel, event, authority, text, *, unsent_native=False, unsent_binding=None):
        terminal = getattr(channel, "mark_ingress_terminal", None)
        if terminal is not None:
            terminal(event)
        deadline = self.runtime.monotonic() + 10
        error_kind = "TimeoutError"
        for attempt in range(3):
            if self.name != "telegram" and self.registration_rejected:
                self._abandon_ingress("RegistrationRejected")
                raise asyncio.CancelledError
            fallback = self.name == "slack" and text == INGRESS_UNREACHABLE and not channel._peer.bound
            context = self._slack_admission(channel, event) if fallback else None
            if fallback and context is None:
                self._abandon_ingress("NoticeScopeChanged")
                return
            native_scope = (self._native_ingress_live(channel) and self.binding == unsent_binding
                            and (self.name == "telegram" or self.authority is None or self.authority == authority))
            if (not native_scope if unsent_native
                    else not self.current(authority) or self.runtime.stopping):
                self._abandon_ingress("SessionRetired")
                raise asyncio.CancelledError
            remaining = deadline - self.runtime.monotonic()
            if remaining <= 0:
                break
            try:
                async with asyncio.timeout(remaining):
                    if fallback:
                        await channel.send_ingress_failure(context)
                    else:
                        await self.reply(channel, event, text)
                return
            except Exception as error:
                # SDK-native errors are not uniformly OSError. Cancellation is
                # BaseException and must continue through the shutdown path.
                error_kind = type(error).__name__
                remaining = deadline - self.runtime.monotonic()
                if attempt < 2 and remaining > 0:
                    await self.runtime.ingress_sleep(min(2**attempt, remaining))
        # Native delivery can also be uncertain. Correlate without logging message
        # text, raw room/user IDs, or secrets; never retry the Core business post.
        correlation = hashlib.sha256((self.name + "\0" + event.conversation).encode()).hexdigest()[:12]
        log.warning("Ingress notice could not be delivered (conversation %s; %s).", correlation, error_kind)
        if self.name == "slack":
            self._abandon_ingress("NoticeDeliveryFailed")

    async def _post_ingress(self, path, payload, channel, event, authority):
        deadline = self.runtime.monotonic() + INGRESS_RETRY_SECONDS
        captured_binding = self.binding.copy()
        delay, first = 1, True
        while True:
            if (self.name == "slack" and event.group is None and hasattr(channel, "ingress_notice_valid")
                    and self._slack_admission(channel, event) is None):
                self._abandon_ingress("NoticeScopeChanged")
                return None, authority
            if self.name != "telegram" and self.registration_rejected:
                self._abandon_ingress("RegistrationRejected")
                return None, authority  # A definitive rejection is not a transport-only diagnostic.
            if self.runtime.stopping:
                raise asyncio.CancelledError  # Telegram must leave unaccepted input unacknowledged.
            if not self.current(authority):
                live_adapter = self._native_ingress_live(channel)
                same_adapter = live_adapter and self.binding == captured_binding
                if same_adapter and self.authority is None:
                    remaining = deadline - self.runtime.monotonic()
                    if remaining <= 0:
                        break
                    await self.runtime.ingress_sleep(min(.1, remaining))
                    continue
                if self.name != "telegram" and same_adapter and self.authority == authority:
                    break  # Fixed diagnostic only; do not reinterpret/repost captured work.
                if self.name == "telegram" and same_adapter and self.authority == authority:
                    # Only at a proven-before-post boundary: retain the original
                    # payload/proof/deadline while refreshing transport ownership.
                    authority = self.authority
                elif self.name == "telegram":
                    if live_adapter:
                        break  # Proven unsent: fixed diagnostic only, never reinterpret the payload.
                    raise asyncio.CancelledError  # Retirement leaves native input unacknowledged.
                else:
                    self._abandon_ingress("NoticeScopeChanged")
                    return None, authority  # Already early-ACKed; a rebound destination cannot receive a notice.
            if not first and self.runtime.monotonic() >= deadline:
                break
            first = False
            try:
                # Keep the established HTTP allowance for healthy/accepted work.
                # Only connector failures consume the bounded retry admission window.
                return await self.runtime.core.post(path, payload), authority
            except CoreNotSent:
                remaining = deadline - self.runtime.monotonic()
                if remaining <= 0:
                    break
                await self.runtime.ingress_sleep(min(delay, remaining))
                delay = min(delay * 2, 5)
            except (CoreRejected, StaleConfiguration):
                raise
            except CoreUnavailable:
                if self.current(authority):
                    await self._ingress_notice(channel, event, authority, INGRESS_UNCERTAIN)
                elif self.name == "slack":
                    self._abandon_ingress("AmbiguousOutcomeWithheld")
                return None, authority
        if not self.current(authority):
            if (not self._native_ingress_live(channel) or self.binding != captured_binding
                    or (self.name != "telegram" and self.authority is not None and self.authority != authority)):
                raise asyncio.CancelledError
            await self._ingress_notice(channel, event, authority, INGRESS_UNREACHABLE, unsent_native=True, unsent_binding=captured_binding)
        elif self.current(authority):
            await self._ingress_notice(channel, event, authority, INGRESS_UNREACHABLE)
        return None, authority

    async def _handle_admitted(self, channel, event):
        authority = self.authority
        if (self.name == "slack" and event.group is None and hasattr(channel, "ingress_notice_valid")
                and self._slack_admission(channel, event) is None):
            self._abandon_ingress("NoticeScopeChanged")
            return
        if channel is not self.channel or authority is None:
            if self.name == "slack" and self._native_ingress_live(channel) and not self.registration_rejected:
                context = self._slack_admission(channel, event)
                if context is not None:
                    await self._ingress_notice(channel, event, dict(context.scope[2]), INGRESS_UNREACHABLE,
                                               unsent_native=True, unsent_binding=dict(context.scope[1]))
                    return
            self._abandon_ingress("RegistrationRejected" if self.registration_rejected else "NoticeScopeUnavailable")
            return
        await self.runtime._advance_clock(self.binding["install_id"])
        if not self.current(authority):
            if self.name == "slack":
                self._abandon_ingress("AuthorityChanged")
            return
        if not self.runtime._license().allows_messages:
            await self.reply(channel, event, LAPSED)
            return
        if getattr(channel, "restart_notice", lambda _: False)(event):
            await self._ingress_notice(channel, event, authority, RESTART_UNHANDLED)
            return
        sender = {
            **authority,
            "channel": self.name,
            "external_id": event.user,
            "conversation_id": event.conversation,
            "is_group": event.group is not None,
        }
        if event.group is not None:
            sender["group_id"] = event.group
        if self.runtime.language_supported:
            # Telegram carries the language on the event; Slack looks up the user locale.
            language = event.language
            if language is None and hasattr(channel, "language"):
                language = await channel.language(event.user)
            sender["language"] = _language(language)
        preboot = getattr(channel, "preboot_message", lambda _: False)(event)
        old_text = getattr(event, "text", "").strip().casefold()
        if (preboot and not event.reply_to
                and (old_text in TYPED_REPLIES
                     or (self.name == "whatsapp" and old_text.isdigit()))):
            from .channels.base import EXPIRED_CARD
            await self.reply(channel, event, EXPIRED_CARD)
            return
        cache_key = (event.user, event.conversation)
        card_key = (*cache_key, event.thread_ts)
        recent = None if preboot else self.next_cards.pop(card_key, None)
        decision = None
        if isinstance(event, ButtonPress):
            proof = _decision_ref("confirm" if event.action in CALL_CONTROLS else event.action, event.item_id, event.version, event.hash)
            if proof:
                if event.group is not None or not event.reply_to:
                    return
                decision = {"action": event.action, "proof": proof, "native": event.reply_to}
                text = ""
            elif _contact(event.action, event.item_id, event.version, event.hash):
                text = "pick " + event.item_id
            else:
                text = feed.command_for(event)
                if text is None or event.group is not None:
                    return
        else:
            text = event.text.strip()
            action = TYPED_REPLIES.get(text.casefold())
            if (action in {"call_edit_number","call_edit_greeting","call_edit_message","call_edit_prompt", "call_edit_keep","call_details"}
                    or text.casefold() in {"edit","cancel"}) and not event.reply_to:
                action = None
            if (action in CALL_CONTROLS or text.casefold()=="approve and call") and not event.reply_to:
                await self.reply(channel,event,UNAVAILABLE_CHANGE)
                return
            if action:
                if event.group is not None:
                    await self.reply(channel, event, UNAVAILABLE_CHANGE)
                    return
                if event.reply_to:
                    decision = {"action": action, "native": event.reply_to}
                elif (
                    recent
                    and recent[0] > self.runtime.monotonic()
                    and recent[2]["action"] == action
                ):
                    decision = {
                        "action": action,
                        "native": recent[1],
                        "proof": recent[2],
                        "implicit": True,
                    }
                else:
                    await self.reply(channel, event, UNAVAILABLE_CHANGE)
                    return
        code = text.removeprefix("/start ") if self.name == "telegram" else text
        if text.startswith("/start avl_") or text.startswith("avl_"):
            result = {}
            if event.group is None and LINK.fullmatch(code):
                result, authority = await self._post_ingress(REDEEM, {**sender, "code": code}, channel, event, authority)
                if result is None:
                    return
            linked = result.get("linked") is True
            if not self.current(authority):
                if self.name == "slack":
                    self._abandon_ingress("ReplyAuthorityChanged")
                return
            if linked:
                self.denied.pop(cache_key, None)
            if linked and (result.get("feed_welcome") is True or result.get("memory_welcome") is True):
                text = "/feed welcome"
            else:
                await self.reply(channel, event, "Your AVA account is linked." if linked else
                                 "Send a current linking code in a direct chat.")
                return
        if event.group is None and self.denied.get(cache_key, 0) > self.runtime.monotonic():
            return
        if self.name == "telegram" and event.group is None and text == "/start ava_test_calls":
            text = "How many calls today?"
        if decision is None and not 0 < len(text) <= 4000:
            await self.reply(channel, event, "Send a message of 1–4,000 characters.")
            return
        if self.name == "slack" and event.thread_ts is not None:
            sender["thread_ts"] = event.thread_ts
        if event.reply_to is not None:
            sender["reply_to"] = event.reply_to
        request = {**sender, "text": text, "want_receipt": True}
        if self.runtime.operator_buttons_supported:
            from .channels.feed import operator_buttons
            request["operator_buttons"] = operator_buttons(getattr(self.runtime,"operator_buttons_version",1))
        if (
            self.name == "whatsapp"
            and event.group is None
            and not isinstance(event, ButtonPress)
            and _timestamp(event.occurred_at)
        ):
            request["customer_message_at"] = event.occurred_at
        if decision is not None:
            result, authority = await self._post_ingress(DECIDE, {**sender, **decision}, channel, event, authority)
        else:
            self.waiting += 1
            try:
                result, authority = await self._post_ingress(MESSAGE, request, channel, event, authority)
            finally:
                self.waiting -= 1
        if result is None:
            return
        if not self.current(authority):
            if self.name == "slack":
                self._abandon_ingress("ReplyAuthorityChanged")
            return
        if not self.runtime._license().allows_messages:
            await self.reply(channel, event, LAPSED)
            return
        # Only fixed, non-account-specific refusal text may be sent without a receipt.
        eligible_return=decision is None and event.group is None and not isinstance(event,ButtonPress)
        receipt = result.get("receipt")
        if not isinstance(receipt, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", receipt):
            if result.get("kind") == "none":
                # Core chose not to answer, e.g. a group message that is not for AVA.
                if eligible_return:
                    try:self.runtime.lifecycle.defer_return(self.name,event.user,
                        authority['installation_binding'],authority['generation'])
                    except (OSError,ValueError):pass
                return
            reason = result.get("text")
            safe_refusals = (
                NO_ACCESS,
                UNAVAILABLE_CHANGE,
                "This action is unavailable. Open AVA to review it.",
                "That card is for another chat or has expired. Repeat your request to get a new one.",
                "Searching contacts by name requires the call content permission.",
                "AVA cannot read its call history right now. Open AVA, go to System and check the connection list.",
                "AVA cannot check live calls right now. Open AVA, go to System and check the engine connection.",
                "AVA cannot read system status right now. Open AVA and check System.",
                "This question needs a permission your chat does not have. Ask your AVA administrator to check your access.",
                "Ask AVA is off. Try Calls today, Live calls or System status. Send /reports for scheduled summaries. For other questions, ask an administrator to enable Ask AVA on the Providers page.",
                "The assistant model did not finish. Try your question again. Check the chosen model on the Providers page.",
                "Too many requests. Please try again later.",
            )
            if result.get("kind") != "text" or reason not in safe_refusals:
                reason = "AVA could not confirm this request. Try again, or open AVA and check System."
            if reason == NO_ACCESS and event.group is None:
                if self.name == "telegram" and text == "/start":
                    reason = (
                        "1. Open AVA in your browser and go to My Chat.\n"
                        "2. Choose Telegram and select Create linking code.\n"
                        "3. Select Link in Telegram to open this bot.\n"
                        "4. Tap Start. Look for the reply that your AVA account is linked. "
                        "Keep the link and code private."
                    )
                self.denied[cache_key] = self.runtime.monotonic() + 5
                self.denied.move_to_end(cache_key)
                if len(self.denied) > 4096:
                    self.denied.popitem(last=False)
            await self.reply(channel, event, reason)
            return
        await self._deliver_native(channel,event,authority,sender,result,card_key,return_eligible=eligible_return)

    async def _deliver_native(self,channel,event,authority,sender,result,card_key,depth=0,*,return_eligible=False):
        receipt=result.get("receipt")
        if not isinstance(receipt,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32}",receipt):
            return
        admission = await self.runtime.core.post(
            MESSAGE, {**sender, "kind": "check_delivery", "receipt": receipt}
        )
        if not self.current(authority):
            return
        await self.runtime._advance_clock(self.binding["install_id"])
        if (
            not self.current(authority)
            or admission.get("accepted") is not True
            or not self.runtime._license().allows_messages
        ):
            return
        def return_line():
            if not return_eligible:return None
            try:
                return self.runtime.lifecycle.return_prefix(self.name,event.user,
                    authority['installation_binding'],authority['generation'])
            except (OSError,ValueError):return None  # Notice failure never drops the real reply.
        async def leading_line():
            line=return_line()
            if line:
                try:await self.reply(channel,event,line)
                except Exception:pass  # Preserve the original result's delivery semantics.
        next_card = None
        scheduler = self.runtime.scheduler
        working = getattr(scheduler, "working", None)
        if working is not None:
            working.stop(self.name, event.conversation)
        if result["kind"] == "card":
            card = _card(result["card"])
            if card.kind in feed.KINDS and event.group is not None:
                return
            if card.kind in {"action_result","call_review_page","call_edit_fields"} and event.group is not None:
                return
            if card.kind in {"proposal_review", "change_applied", "action_review"}:
                if event.group is not None:
                    return
                button = card.buttons[0]
                next_card = _decision_ref(
                    button.action, button.item_id, button.version, button.hash
                )
            await leading_line()
            sent = await self.reply(channel, event, card)
        elif result["kind"] == "text" and isinstance(result["text"], str) and result["text"]:
            text = result["text"]
            line=return_line()
            if line:text=line+'\n\n'+text
            take = getattr(scheduler, "take_progress", None)
            progress = take(self.name, event.conversation) if take is not None else None
            for offset in range(0, len(text), 4096):
                if not self.current(authority) or not self.runtime._license().allows_messages:
                    return
                sent = None
                if progress is not None and callable(getattr(channel, "edit", None)):
                    # The answer takes over the progress message shown while it was prepared.
                    try:
                        sent = await channel.edit(progress, text[offset : offset + 4096])
                    except Exception:
                        sent = None
                    progress = None
                if sent is None:
                    sent = await self.reply(channel, event, text[offset : offset + 4096])
                if sent.conversation != event.conversation:
                    return
        elif result["kind"] == "audio" and event.group is None and self.name == "telegram":
            data = result.get("data")
            if (
                result.get("filename") != "call.wav"
                or result.get("mime_type") != "audio/wav"
                or not isinstance(data, str)
                or len(data) > 87400
            ):
                raise ValueError("recording_format")
            try:
                wav = base64.b64decode(data, validate=True)
            except ValueError:
                raise ValueError("recording_encoding") from None
            if not 44 <= len(wav) <= 65536 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
                raise ValueError("recording_format")
            await leading_line()
            try:
                sent = await channel.send_call_recording(event.conversation, wav)
            except (OSError, ValueError):
                if self.current(authority) and self.runtime._license().allows_messages:
                    await self.reply(
                        channel, event,
                        "Telegram could not confirm audio delivery. Open the call in AVA Call History and select Listen.",
                    )
                return
        else:
            raise ValueError("unsupported_reply")
        if self.current(authority) and sent.conversation == event.conversation:
            confirmation = {**sender, "kind": "delivered", "receipt": receipt}
            if next_card or (result["kind"] == "card" and card.kind in {"call_review_page","call_edit_fields"}):
                confirmation["native_ref"] = sent.id
            ack = await self.runtime.core.post(MESSAGE, confirmation)
            if self.current(authority) and ack.get("accepted") is True:
                self.count = min(2**31 - 1, self.count + 1)
                if next_card:
                    self.next_cards[card_key] = (self.runtime.monotonic() + 600, sent.id, next_card)
                    if len(self.next_cards) > 4096:
                        self.next_cards.popitem(last=False)
                if isinstance(ack.get("next"),dict) and depth < 12:
                    await self._deliver_native(channel,event,authority,sender,ack["next"],card_key,depth+1)


class Runtime:
    """Reconcile only Core-enabled adapters; no transport starts on process boot."""

    def __init__(
        self,
        core,
        *,
        make_channel=_channel,
        make_slack=SlackChannel,
        make_evolution=EvolutionChannel,
        clock=time.time,
        monotonic=time.monotonic,
        observe_time=None,
        scheduler=None,
        lifecycle=None,
    ):
        self.core = core
        self.boot_id=secrets.token_hex(16)
        self.clock_status = None
        self.signing_status = None
        self._signing_warned = False
        self._clock_warned = False
        self.boot_supported=False
        self.language_supported = False
        self.operator_buttons_supported=False
        self.operator_buttons_version=1
        self.make_channel, self.make_slack, self.make_evolution = (
            make_channel,
            make_slack,
            make_evolution,
        )
        self.sessions = {}
        self.membership = {}
        self.admission_cutoffs = {}
        self.membership_lock = asyncio.Lock()
        self.scheduler = scheduler or DeliveryScheduler(core)
        from .lifecycle import Lifecycle
        self.lifecycle=lifecycle or Lifecycle()
        if isinstance(self.scheduler,DeliveryScheduler):self.scheduler.return_prefix=self._deferred_return_prefix
        self.running = False
        self.stopping = False
        self.removing = False
        self.inflight = set()
        self.delivery_inflight = set()
        self.ingress_sleep = asyncio.sleep
        self.last_poll = 0
        self.core_unavailable = False
        self.clock, self.monotonic = clock, monotonic
        self.observe_time = observe_time or getattr(core, "observe_time", None)
        self.clock_install = None
        self.clock_floor = 0
        self.clock_lock = asyncio.Lock()
        self.first = self.key = None
        self.invalid_key = False

    def _deferred_return_prefix(self,channel,item,scope):
        if item.get('destination_kind')!='direct' or item.get('progress')!='replace':return None
        try:
            return self.lifecycle.return_prefix(channel.name,item['destination'],
                scope['installation_binding'],scope['generation'],deferred=True)
        except (OSError,ValueError,KeyError):return None

    @property
    def healthy(self):
        return self.running and not self.core_unavailable and self.clock_status is None and self.signing_status is None and self.monotonic() - self.last_poll < 30

    @property
    def channel(self):
        """The Telegram adapter for callers using the original single-channel interface."""
        current = self.sessions.get("telegram")
        return current.channel if current else None

    async def close(self):
        sessions, self.sessions = self.sessions, {}
        await asyncio.gather(*(s.close() for s in sessions.values()))
        self.first = self.key = None
        self.invalid_key = False

    def _note_clock(self, diagnostic):
        self.clock_status = diagnostic
        if not self._clock_warned:
            log.warning("The server clock moved back; chat resumes at %s.", diagnostic["resume_at"])
            self._clock_warned = True

    async def _quiesce_adapters(self):
        # Native quiesce sets the admission flag before yielding: leave new
        # Telegram updates/Slack envelopes unacknowledged for the next session.
        for session in list(self.sessions.values()):
            quiesce = getattr(session.channel, "quiesce", None)
            if quiesce is not None:
                await quiesce()

    async def _quiesce_for_clock(self, diagnostic):
        await self._quiesce_adapters()
        if self.signing_status is None:
            self._note_clock(diagnostic)

    async def _quiesce_for_signing(self, diagnostic):
        await self._quiesce_adapters()
        # Without a valid signing bound, metadata repair takes priority over any
        # earlier clock estimate. Never publish conflicting local reason records.
        self.clock_status = None
        self.signing_status = diagnostic
        if not self._signing_warned:
            log.warning("Health signing metadata unavailable: %s.", diagnostic["reason"])
            self._signing_warned = True

    def _signing_failure(self, error):
        return {"reason": error.reason, "repair": error.repair, "install_id": error.install_id,
                "observed_at": int(self.clock())}

    async def refresh(self):
        try:
            signing_probe = getattr(self.core, "signing_diagnostic", None)
            if signing_probe is not None:
                diagnostic = await asyncio.to_thread(signing_probe)
                if diagnostic is not None:
                    await self._quiesce_for_signing(diagnostic)
                    await self.close()
                    return
                self.signing_status = None
                self._signing_warned = False
            probe = getattr(self.core, "clock_diagnostic", None)
            if probe is not None:
                diagnostic = await asyncio.to_thread(probe)
                if diagnostic is not None:
                    await self._quiesce_for_clock(diagnostic)
                    await self.close()
                    return
                if self.clock_status is not None:
                    self.clock_status = {**self.clock_status, "observed_at": int(self.clock())}
            data = await self.core.post(
                CONTROL,
                {
                    "op": "handshake",
                    "api_version": API_VERSION,
                    "supported_channels": ["telegram", "slack", "whatsapp"],
                },
            )
            if (
                data.get("compatible") is not True
                or type(data.get("api_version")) is not int
                or data["api_version"] != API_VERSION
                or not data.get("channels")
            ):
                await self.close()
                return
            self.boot_supported=(isinstance(data.get("features"),list) and "call_boot_id" in data["features"])
            self.language_supported = isinstance(data.get("features"), list) and "chat_language" in data["features"]
            features=data.get("features") if isinstance(data.get("features"),list) else []
            self.operator_buttons_version=2 if "operator_alert_buttons_v2" in features else 1
            self.operator_buttons_supported = any(f in features for f in ("operator_alert_buttons_v1","operator_alert_buttons_v2"))
            channels = data["channels"]
            install, first, core_time = (
                data["install_id"],
                data["first_connected_at"],
                data["core_time"],
            )
            if (
                not isinstance(install, str)
                or not re.fullmatch("[0-9a-f]{32}", install)
                or not _timestamp(core_time)
                or (first is not None and not _timestamp(first))
                or not isinstance(channels, dict)
                or not set(channels) <= {"telegram", "slack", "whatsapp"}
            ):
                raise ValueError("invalid_handshake")
            await self._advance_clock(install, core_time)
            generations = {
                name: (data["generation"] if name == "telegram" else config.get("generation"))
                for name, config in channels.items()
            }
            if not all(_generation(generation) for generation in generations.values()):
                raise ValueError("invalid_generation")
            self.admission_cutoffs = {
                scope: cutoff for scope, cutoff in self.admission_cutoffs.items()
                if scope[0] == install and generations.get(scope[1]) == scope[2]
            }
            observe_install = getattr(self.core, "observe_install", None)
            if observe_install is not None:
                await asyncio.to_thread(observe_install, install)
            # An authenticated handshake proves recovery past Core's verifier
            # startup fence; unrelated adapter errors must not retain this reason.
            self.clock_status = None
            self._clock_warned = False
            self.signing_status = None
            self._signing_warned = False
            stale = [
                self.sessions.pop(name)
                for name, session in list(self.sessions.items())
                if name not in generations
                or session.binding["generation"] != generations[name]
                or session.binding["install_id"] != install
                or (name == "slack" and session.slack_configuration != hashlib.sha256(repr(sorted(channels[name].items())).encode()).hexdigest())
            ]
            await asyncio.gather(*(s.close() for s in stale))
            self.first, self.key, self.invalid_key = first, None, False
            if data.get("license_key"):
                try:
                    self.key = verify_key(data["license_key"], install_id=install)
                except InvalidLicense:
                    self.invalid_key = True
            self.core_unavailable = False
            await asyncio.gather(
                *(
                    self._refresh_channel(name, config, install, generations[name])
                    for name, config in channels.items()
                )
            )
            if self.clock_status is not None or self.signing_status is not None:
                await self.close()
        except HealthTimeError as error:
            await self._quiesce_for_signing(self._signing_failure(error))
            await self.close()
        except (CoreRejected, StaleConfiguration):
            await self.close()
        except CoreUnavailable:
            # No authoritative configuration change: keep native ownership and
            # existing in-flight deadlines until a proven result or fixed notice.
            self.core_unavailable = True
        except Exception:
            await self.close()

    async def _refresh_channel(self, name, config, install, generation):
        if self.clock_status is not None or self.signing_status is not None:
            return False
        session = self.sessions.get(name)
        try:
            if session is None:
                session = self.sessions[name] = ChannelSession(self, name, install, generation)
                await session.start(config)
            elif name == "whatsapp" and session.channel is not None:
                # Picking a group or renaming the assistant does not start a new generation.
                session.channel.update(groups=config.get("groups", ()), bot_name=config.get("bot_name"))
            await session.health()
            await session.flush_membership()
            session.ensure_worker()
            return True
        except Exception as error:
            if (isinstance(error, CoreUnavailable)
                    and not isinstance(error, (CoreRejected, StaleConfiguration))
                    and session is not None and session.channel is not None and session.authority is not None):
                self.core_unavailable = True
                return False
            if isinstance(error, HealthTimeError):
                await self._quiesce_for_signing(self._signing_failure(error))
            elif isinstance(error, ClockMovedBack):
                await self._quiesce_for_clock({"reason": "clock_moved_back", "install_id": install,
                                               "resume_at": error.resume_at, "observed_at": int(self.clock())})
            if self.sessions.get(name) is session:
                self.sessions.pop(name, None)
            if session:
                await session.close()
            return False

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

    async def run(self, stop):
        self.running = True

        async def poll():
            while not stop.is_set():
                await self.refresh()
                self.last_poll = self.monotonic()
                await asyncio.sleep(POLL_SECONDS)

        polling = asyncio.create_task(poll())
        async def lifecycle():
            while not stop.is_set():
                try:await self.lifecycle.poll(self)
                except (OSError,ValueError,TypeError):pass
                await asyncio.sleep(3)
        lifecycle_task=asyncio.create_task(lifecycle())
        try:
            await stop.wait()
        finally:
            self.running = False
            polling.cancel()
            lifecycle_task.cancel()
            await asyncio.gather(polling,lifecycle_task, return_exceptions=True)
            await self.shutdown()

    async def shutdown(self):
        self.stopping = True
        sessions = list(self.sessions.values())
        for session in sessions:
            quiesce = getattr(session.channel, "quiesce", None)
            if quiesce is not None:
                await quiesce()
        # Delivery workers are allowed to finish their current poll, but admit no
        # new work after the runtime stops. Native attempts keep lease semantics.
        async def drain():
            waits = []
            for session in sessions:
                method = getattr(session.channel, "drain", None)
                if method is not None:
                    waits.append(method())
            await asyncio.gather(*waits)
            while self.inflight or self.delivery_inflight:
                await asyncio.sleep(.01)

        draining = asyncio.create_task(drain())
        await asyncio.wait({draining}, timeout=10)
        draining.cancel()
        await asyncio.gather(draining, return_exceptions=True)
        closing = asyncio.create_task(self.close())
        done, _ = await asyncio.wait({closing}, timeout=5)
        if not done:
            os._exit(1)
        closing.result()
