# SPDX-License-Identifier: Elastic-2.0
"""Common lifecycle for a channel peer that acknowledges and receives native deliveries."""

import asyncio
import math
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol
from .base import Capabilities, Card, ChannelHealth, Event, OnEvent, SentRef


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

    def health(self) -> ChannelHealth:
        return self._health

    async def start(self, on_event: OnEvent) -> None:
        if self._task is not None:
            raise RuntimeError("already_started")
        self._health = ChannelHealth("connecting")
        self._task = asyncio.create_task(self._run(self._clock(), on_event))

    async def stop(self) -> None:
        task = self._task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self._task is task:
                self._task = None
                self._health = ChannelHealth("stopped", self._health.last_error)

    async def send_text(self, conversation: str, text: str) -> SentRef:
        return await self._peer.send(conversation, text)

    async def send_card(self, conversation: str, card: Card) -> SentRef:
        return await self._peer.send(conversation, card)

    async def edit(self, ref: SentRef, value: str | Card) -> SentRef:
        return await self._peer.edit(ref, value)

    async def _deliver(self, delivery, activated, seen, queue, slots):
        now = self._clock()
        while seen and next(iter(seen.values())) < now - self._max_age - 60:
            seen.popitem(last=False)
        if (
            not delivery.id
            or len(delivery.id) > 256
            or not math.isfinite(delivery.occurred_at)
            or delivery.occurred_at < max(activated, now - self._max_age)
            or delivery.occurred_at > now + 60
            or delivery.from_bot
            or delivery.id in seen
            or (delivery.event.group is not None and not self.capabilities.groups)
        ):
            await delivery.acknowledge()
            return
        if len(seen) >= self._max_seen:
            # Never acknowledge unseen work when the dedupe window is full.
            raise ConnectionError
        await slots.acquire()
        try:
            await delivery.acknowledge()
        except BaseException:
            slots.release()
            raise
        seen[delivery.id] = now
        queue.put_nowait(delivery.event)

    async def _process(self, on_event, queue, slots):
        while True:
            event = await queue.get()
            try:
                await on_event(event)
                if self._health.state == "degraded":
                    self._health = ChannelHealth("ready", self._health.last_error)
            except Exception:
                if self._health.state in {"ready", "degraded"}:
                    self._health = ChannelHealth("degraded", "handler_failed")
            finally:
                slots.release()

    async def _run(self, activated, on_event):
        queue = asyncio.Queue(maxsize=64)
        slots = asyncio.Semaphore(queue.maxsize)
        async with asyncio.TaskGroup() as group:
            group.create_task(self._process(on_event, queue, slots))
            await self._receive(activated, queue, slots)

    async def _receive(self, activated, queue, slots):
        seen = OrderedDict()
        delay = 1
        while True:
            try:
                await self._peer.connect()
                self._health = ChannelHealth("ready", self._health.last_error)
                while True:
                    delivery = await self._peer.receive()
                    await self._deliver(delivery, activated, seen, queue, slots)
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
