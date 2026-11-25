"""Bounded, read-only ARI observer adapter, isolated from call event tasks."""

import asyncio
from collections import deque
import json
import time

import aiohttp
from aiohttp import web

from .pbx_observer import PBXObserver
from .transfer_wait import TransferWaitMonitor


class PBXObservation:
    def __init__(self, ari, *, fetch=None, clock=time.monotonic, wall=time.time):
        self.ari = ari
        self.clock, self.wall = clock, wall
        self.reducer = PBXObserver(now=clock())
        self.wait_monitor = TransferWaitMonitor()
        self.capacity = 512
        self.queue = deque()
        self.wake = asyncio.Event()
        self.task = None
        self._closed = False
        self._connection = None
        self._generation = 0
        self._reconciling = False
        self._channel_replay = None
        self._fetch = fetch or self._inventory

    def connected(self, generation):
        self.wait_monitor.invalidate(now=self.clock())
        self.queue.clear()
        self._connection = generation
        self._generation = self.reducer.connected(now=self.clock())
        self._channel_replay = None
        self.wake.set()

    def disconnected(self):
        self.wait_monitor.invalidate(now=self.clock())
        self._connection = None
        self.queue.clear()
        self._channel_replay = None
        self.reducer.disconnected(now=self.clock())
        self.wake.set()

    def gap(self):
        self.wait_monitor.invalidate(now=self.clock())
        self.queue.clear()
        self._channel_replay = None
        self.reducer.disconnected(now=self.clock())
        if self._connection is not None:
            self._generation = self.reducer.connected(now=self.clock())
        self.wake.set()

    def receive(self, event, generation):
        if generation != self._connection or self._connection is None:
            return False
        if event.get("type") not in {
            "ChannelCreated",
            "ChannelStateChange",
            "ChannelDialplan",
            "ChannelDestroyed",
        }:
            return False
        # Copy only reducer operands, with a strict byte bound. Raw caller,
        # variables, application data outside these fields never enter the queue.
        try:

            def fields(raw, limits):
                if not isinstance(raw, dict):
                    raise ValueError
                result = {}
                for key, limit in limits.items():
                    if key in raw:
                        value = raw[key]
                        if not isinstance(value, str) or len(value) > limit:
                            raise ValueError
                        result[key] = value
                return result

            minimal = fields(
                event,
                {
                    "type": 64,
                    "timestamp": 64,
                    "dialplan_app": 64,
                    "dialplan_app_data": 1024,
                },
            )
            raw = event.get("channel")
            minimal["channel"] = fields(raw, {"id": 256, "state": 32})
            if "dialplan" in raw:
                minimal["channel"]["dialplan"] = fields(
                    raw["dialplan"], {"app_name": 64, "app_data": 1024}
                )
            if len(self.queue) >= self.capacity or (
                self._channel_replay is not None and len(self._channel_replay) >= self.capacity
            ):
                raise ValueError
        except (ValueError, TypeError):
            self.gap()
            return False
        entry = (self._generation, minimal)
        self.queue.append(entry)
        if self._channel_replay is not None:
            self._channel_replay.append(entry)
        self.wake.set()
        return True

    def drain(self):
        while self.queue:
            generation, event = self.queue.popleft()
            if generation != self._generation:
                continue
            now = self.clock()
            if not self.reducer.observe(event, generation=generation, now=now):
                self.gap()
                return
            self.wait_monitor.observe(event, now=now)

    async def _inventory(self, path):
        session = self.ari.http_session
        if session is None or session.closed:
            raise ValueError("ARI unavailable")
        async with session.get(
            f"{self.ari.http_url}/{path}",
            timeout=aiohttp.ClientTimeout(total=3),
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ValueError("Inventory unavailable")
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                data.extend(chunk)
                if len(data) > 256 * 1024:
                    raise ValueError("Inventory too large")
            value = json.loads(data)
            if not isinstance(value, list) or len(value) > 500:
                raise ValueError("Inventory incomplete")
            return value

    async def reconcile(self):
        if self._connection is None or self._reconciling:
            return False
        self.drain()
        generation = self._generation
        self._reconciling = True
        try:
            async with asyncio.timeout(7):
                endpoints = await self._fetch("endpoints")
                if generation != self._generation or self._connection is None:
                    return False
                # Events already received precede the channel inventory request.
                # Apply them for wait timing, then let the complete list supersede
                # them. Only events overlapping the channel read require replay.
                self.drain()
                if generation != self._generation:
                    return False
                replay = self._channel_replay = []
                channels = await self._fetch("channels")
            if generation != self._generation or self._connection is None:
                return False
            now = self.clock()
            if not self.reducer.reconcile(self.reducer.snapshot_token(), endpoints, channels, now=now):
                self.wait_monitor.invalidate(now=now)
                return False
            self.wait_monitor.reconcile(channels, now=now, endpoints=endpoints)
            # A signed state reader may have consumed some of this queue while
            # REST was pending. Reconcile and replay without yielding between.
            self.queue.clear()
            self.queue.extend(replay)
            self.drain()
            return generation == self._generation
        except asyncio.CancelledError:
            raise
        except Exception:
            if generation == self._generation and self._connection is not None:
                self.gap()
            return False
        finally:
            self._channel_replay = None
            self._reconciling = False

    async def run(self):
        due = 0
        try:
            while not self._closed:
                self.wake.clear()
                self.drain()
                if self._connection is not None and self.clock() >= due:
                    await self.reconcile()
                    due = self.clock() + 15
                try:
                    async with asyncio.timeout(1):
                        await self.wake.wait()
                except TimeoutError:
                    pass
        finally:
            self.disconnected()

    def start(self):
        if self.task is None or self.task.done():
            self._closed = False
            self.task = asyncio.create_task(self.run(), name="pbx-observation")

    async def close(self):
        self._closed = True
        self.disconnected()
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def view(self, *, sessions=(), leg_owners=None):
        self.drain()
        now = self.clock()
        view = self.reducer.view(now=now)
        since = view["coverage"]["since"]
        return {
            "schema_version": 1,
            "observed_at": self.wall(),
            "coverage": {
                "state": view["coverage"]["state"],
                "age_seconds": max(0, now - since) if since is not None else None,
            },
            "live_channels": view["live_channels"],
            "queued_callers": view["queued_callers"],
            "endpoints": [
                {
                    "technology": e["technology"],
                    "resource": e["resource"],
                    "state": e["state"],
                    "since_seconds": (
                        max(0, now - e["since"]) if e["since"] is not None else None
                    ),
                }
                for e in view["endpoints"]
            ],
            "queues": view["queues"],
            "trunk_registration": "unknown",
            "waiters": self.wait_monitor.project(sessions, leg_owners=leg_owners or {},
                now=now, known=view["coverage"]["state"] == "known"),
        }

    async def handle(self, engine, request, body):
        if request.method != "GET" or request.raw_path != "/pbx/state" or body:
            return web.json_response({"error": "invalid_request"}, status=400)
        sessions = ()
        store = getattr(engine, "session_store", None)
        if store is not None:
            try:
                async with asyncio.timeout(1):
                    sessions = await store.pbx_alert_sessions()
            except (TimeoutError, AttributeError):
                sessions = None
        attended = getattr(engine, "_attended_transfer_agent_channel_to_call_id", {})
        predial = getattr(engine, "_predial_transfer_channel_to_call_id", {})
        owners = {}
        if isinstance(attended, dict) and isinstance(predial, dict) and len(attended)<=500 and len(predial)<=500:
            owners = {**attended, **predial}
            for leg in attended.keys() & predial.keys():
                if attended[leg] != predial[leg]:owners.pop(leg, None)
        view = self.view(sessions=sessions, leg_owners=owners)
        return web.json_response(view, headers={"Cache-Control": "no-store"})
