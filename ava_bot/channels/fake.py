# SPDX-License-Identifier: Elastic-2.0
"""In-memory transport. No sockets or external accounts are needed."""

import asyncio
from .base import Capabilities, SentRef, register_channel
from .managed import EventDelivery, ManagedChannel


class FakePeer:
    def __init__(self):
        self._incoming = asyncio.Queue()
        self._retry = asyncio.Queue()
        self.connected = False
        self._failures = 0
        self._reason = ""
        self.delays = []
        self.acks = []
        self.sent = []
        self.edits = []

    def fail_connections(self, count, reason):
        self._failures = count
        self._reason = reason

    async def connect(self):
        if self._failures:
            self._failures -= 1
            raise ConnectionError(self._reason)
        self.connected = True

    async def close(self):
        self.connected = False

    def offer(self, id, occurred_at, from_bot, event):
        async def ack():
            self.acks.append(id)

        self._incoming.put_nowait(EventDelivery(id, occurred_at, from_bot, event, ack))

    async def receive(self):
        delivery = await self._incoming.get()
        if delivery is None:
            raise ConnectionError
        return delivery

    def disconnect(self):
        self._incoming.put_nowait(None)

    async def sleep(self, delay):
        self.delays.append(delay)
        await self._retry.get()

    def retry(self):
        self._retry.put_nowait(None)

    async def send(self, conversation, value):
        if not self.connected:
            raise ConnectionError
        self.sent.append((conversation, value))
        return SentRef(conversation, str(len(self.sent)))

    async def edit(self, ref, value):
        if not self.connected:
            raise ConnectionError
        self.edits.append((ref, value))
        return ref


@register_channel
class FakeChannel(ManagedChannel):
    name = "fake"
    capabilities = Capabilities(buttons=True, proactive=True, groups=True, edit_message=True)

    def __init__(self, peer=None, **kwargs):
        super().__init__(peer if peer is not None else FakePeer(), **kwargs)
