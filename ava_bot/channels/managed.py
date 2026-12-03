# SPDX-License-Identifier: Elastic-2.0
"""Common lifecycle for a channel peer that acknowledges and receives native deliveries."""

import asyncio
import logging
import math
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol
from .base import Capabilities, Card, ChannelHealth, Event, Message, OnEvent, SentRef

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EventDelivery:
    id: str
    occurred_at: float
    from_bot: bool
    event: Event
    acknowledge: Callable[[], Awaitable[None]]


class Peer(Protocol):
    async def connect(self) -> None: ...
    async def receive(self) -> EventDelivery: ...
    async def close(self) -> None: ...
    async def send(self, conversation: str, value: str | Card) -> SentRef: ...
    async def edit(self, ref: SentRef, value: str | Card) -> SentRef: ...


class SenderWork:
    """Round-robin conversations, with one active handler and bounded sender bursts."""

    def __init__(self):
        self.lanes = {}
        self.sender_counts = {}
        self.ready = asyncio.Queue(maxsize=64)
        self.size = 0
        self.space = asyncio.Event()
        self.space.set()
        self.empty = asyncio.Event()
        self.empty.set()

    async def admit(self, event):
        if self.sender_counts.get(event.user, 0) >= 4:
            return False
        await self.space.wait()
        return True

    def submit(self, event):
        lane = self.lanes.get(event.conversation)
        if lane is None:
            lane = self.lanes[event.conversation] = deque()
            self.ready.put_nowait(event.conversation)
        lane.append(event)
        self.sender_counts[event.user] = self.sender_counts.get(event.user, 0) + 1
        self.size += 1
        self.empty.clear()
        if self.size == 64:
            self.space.clear()

    async def next(self):
        conversation = await self.ready.get()
        return self.lanes[conversation][0]

    def finish(self, event):
        lane = self.lanes[event.conversation]
        lane.popleft()
        self.sender_counts[event.user] -= 1
        if not self.sender_counts[event.user]:
            del self.sender_counts[event.user]
        self.size -= 1
        if not self.size:
            self.empty.set()
        self.space.set()
        if lane:
            self.ready.put_nowait(event.conversation)
        else:
            del self.lanes[event.conversation]


class ManagedChannel:
    name: str
    capabilities: Capabilities
    _max_age = 24 * 3600
    _max_seen = 65536

    def __init__(self, peer: Peer, *, clock=time.time, sleep=asyncio.sleep):
        self._peer = peer
        self._clock = clock
        self._sleep = sleep
        self._health = ChannelHealth("stopped")
        self._task: asyncio.Task | None = None
        self._prepared_activation = None
        self._registered_at = None
        self._preboot = {}
        self._on_event = None
        self._deferred = {}
        self._admission_context = {}
        self._waiting = OrderedDict()
        self._inflight_ids = set()
        self._quiescing = False
        self._work = None
        self._admissions = 0
        self._admission_idle = asyncio.Event()
        self._admission_idle.set()

    def health(self) -> ChannelHealth:
        return self._health

    def registration_accepted(self):
        """Capture this adapter boot's first accepted Core registration, never a later poll."""
        if self._registered_at is None:
            self._registered_at = self._clock()
            self._peer.registration_time = self._registered_at

    def preboot_message(self, event):
        return id(event) in self._preboot

    def restart_notice(self, event):
        return self._preboot.get(id(event)) == "notice"

    def prepare_start(self, activated=None):
        """Capture the native cutoff before the owner's registration barrier."""
        if self._task is not None:
            raise RuntimeError("already_started")
        self._prepared_activation = self._clock() if activated is None else activated
        return self._prepared_activation

    async def start(self, on_event: OnEvent) -> None:
        if self._task is not None:
            raise RuntimeError("already_started")
        self._quiescing = False
        self._deferred.clear()
        self._admission_context.clear()
        self._preboot.clear()
        self._waiting.clear()
        self._inflight_ids.clear()
        self._health = ChannelHealth("connecting")
        self._on_event = on_event
        activated = self._clock() if self._prepared_activation is None else self._prepared_activation
        self._task = asyncio.create_task(self._run(activated, on_event))

    def admission_context(self, event):
        return self._admission_context.get(id(event))

    async def quiesce(self):
        """Stop native admission while already admitted handlers finish."""
        self._quiescing = True

    async def drain(self):
        # An acknowledgment may have succeeded remotely before its await returns.
        # Keep ownership across that await until work.submit owns the event.
        while True:
            await self._admission_idle.wait()
            if self._work is not None:
                await self._work.empty.wait()
            if not self._admissions and (self._work is None or not self._work.size):
                return

    async def stop(self) -> None:
        self._quiescing = True
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._task is task:
                self._task = None
                self._prepared_activation = None
                self._admission_context.clear()
                self._registered_at = None
                self._peer.registration_time = None
                self._health = ChannelHealth("stopped", self._health.last_error)

    async def send_text(self, conversation: str, text: str) -> SentRef:
        return await self._peer.send(conversation, text)

    async def send_card(self, conversation: str, card: Card) -> SentRef:
        return await self._peer.send(conversation, card)

    async def edit(self, ref: SentRef, value: str | Card) -> SentRef:
        return await self._peer.edit(ref, value)

    def mark_ingress_terminal(self, event):
        """Fence only this event's business work, without making its ACK ready."""
        deferred = self._deferred.get(id(event))
        if deferred is not None and deferred[0].event is event:
            delivery, seen, observed = deferred
            seen[delivery.id] = observed

    async def _deliver(self, delivery, activated, seen, work):
        if self._quiescing:
            # Keep the peer available for in-flight sends; leave new work unacked.
            await asyncio.Event().wait()
        self._admissions += 1
        self._admission_idle.clear()
        try:
            await self._admit_delivery(delivery, activated, seen, work)
        finally:
            self._admissions -= 1
            if not self._admissions:
                self._admission_idle.set()

    def _queue_deferred(self, delivery, seen, observed, work):
        self._deferred[id(delivery.event)] = (delivery, seen, observed)
        work.submit(delivery.event)

    def _promote_waiting(self, work):
        if self._quiescing:
            return
        progress = True
        while progress and work.size < 64:
            progress = False
            for conversation, pending in list(self._waiting.items()):
                delivery, seen, observed = pending[0]
                if work.size >= 64 or work.sender_counts.get(delivery.event.user, 0) >= 4:
                    continue
                pending.popleft()
                if not pending:
                    del self._waiting[conversation]
                self._queue_deferred(delivery, seen, observed, work)
                progress = True

    async def _admit_delivery(self, delivery, activated, seen, work):
        now = self._clock()
        while seen and next(iter(seen.values())) < now - self._max_age - 60:
            seen.popitem(last=False)
        if self.name == "telegram" and delivery.id in self._inflight_ids:
            return  # In-flight/notice-pending duplicates are not ACK-ready.
        preboot = (isinstance(delivery.event, Message) and self._registered_at is not None
                   and delivery.occurred_at < self._registered_at)
        if (
            not delivery.id
            or len(delivery.id) > 256
            or not math.isfinite(delivery.occurred_at)
            or delivery.occurred_at < now - self._max_age
            or (delivery.occurred_at < activated and not preboot)
            or delivery.occurred_at > now + 60
            or delivery.from_bot
            or delivery.id in seen
            or (delivery.event.group is not None and not self.capabilities.groups)
        ):
            await delivery.acknowledge()
            return
        if preboot:
            self._preboot[id(delivery.event)] = ("recover" if self._registered_at - delivery.occurred_at <= 630
                                                else "notice")
        if len(seen) >= self._max_seen:
            # Never acknowledge unseen work when the dedupe window is full.
            raise ConnectionError
        if self.name == "telegram":
            # The native window bounds all staged and in-flight input. Preserve
            # sender/global admission caps without ACK-dropping a fetched burst.
            self._inflight_ids.add(delivery.id)
            conversation = delivery.event.conversation
            if (conversation in self._waiting or work.size >= 64
                    or work.sender_counts.get(delivery.event.user, 0) >= 4):
                self._waiting.setdefault(conversation, deque()).append((delivery, seen, now))
            else:
                self._queue_deferred(delivery, seen, now, work)
            return
        admitted = await work.admit(delivery.event)
        if self._quiescing:
            return  # No acknowledgment was attempted; native delivery remains recoverable.
        if not admitted:
            self._preboot.pop(id(delivery.event), None)
        capture = getattr(self, "capture_ingress", None)
        if admitted and capture is not None:
            self._admission_context[id(delivery.event)] = capture(delivery.event)
        try:
            await delivery.acknowledge()
        except BaseException:
            self._admission_context.pop(id(delivery.event), None)
            self._preboot.pop(id(delivery.event), None)
            raise
        seen[delivery.id] = now
        # An overloaded sender's repeats must not refill a lane or starve another sender.
        if admitted:
            work.submit(delivery.event)

    async def _invoke(self, on_event, event):
        try:
            await on_event(event)
            if self._health.state == "degraded":
                self._health = ChannelHealth("ready", self._health.last_error)
        except Exception as error:
            # Only the class and handler: messages and identifiers stay private.
            kind = type(error).__name__
            _log.warning("%s event handler %s failed: %s", self.name,
                         getattr(on_event, "__qualname__", "handler"), kind)
            if self._health.state in {"ready", "degraded"}:
                self._health = ChannelHealth("degraded", f"handler_failed:{kind}")

    async def _process(self, on_event, work):
        while True:
            event = await work.next()
            deferred = self._deferred.get(id(event))
            try:
                try:
                    await self._invoke(on_event, event)
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        if self.name == "slack" and id(event) in self._admission_context:
                            _log.info("Ingress abandoned: TaskCancelled.")
                        raise
                    # The handler abandoned this event, not its worker. Leave
                    # deferred native input unacknowledged and release its lane.
                    continue
                if deferred is not None:
                    delivery, seen, observed = deferred
                    seen[delivery.id] = observed
                    try:
                        await delivery.acknowledge()
                    except Exception as error:
                        _log.warning("%s native acknowledgement failed: %s", self.name, type(error).__name__)
                        self._health = ChannelHealth("degraded", "connection_failed")
            finally:
                if deferred is not None:
                    self._deferred.pop(id(event), None)
                    self._inflight_ids.discard(deferred[0].id)
                self._preboot.pop(id(event), None)
                self._admission_context.pop(id(event), None)
                work.finish(event)
                self._promote_waiting(work)

    async def _run(self, activated, on_event):
        work = self._work = SenderWork()
        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(4):
                    group.create_task(self._process(on_event, work))
                await self._receive(activated, work)
        finally:
            # Workers already disposed their active events. Early-ACKed items
            # still queued cannot enter a handler after this adapter stops.
            if self.name == "slack":
                for _ in self._admission_context:
                    _log.info("Ingress abandoned: TaskCancelled.")
            self._admission_context.clear()

    async def _receive(self, activated, work):
        seen = OrderedDict()
        delay = 1
        while True:
            try:
                await self._peer.connect()
                self._health = ChannelHealth("ready", self._health.last_error)
                while True:
                    delivery = await self._peer.receive()
                    await self._deliver(delivery, activated, seen, work)
                    delay = 1
            except Exception:
                self._health = ChannelHealth("reconnecting", "connection_failed")
            finally:
                try:
                    await self._peer.close()
                except Exception:
                    self._health = ChannelHealth("reconnecting", "disconnect_failed")
            await self._sleep(delay)
            delay = min(delay * 2, 60)
