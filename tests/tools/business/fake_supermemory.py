"""Synthetic Supermemory v5 server that reproduces responses observed on the real API on 2026-12-18."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import random

from aiohttp import web


class FakeSupermemory:
    def __init__(self):
        self.documents: dict[tuple[str, str], dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.writes: Counter = Counter()
        self.limited: list[str] = []
        self.finished = 0
        self.index_hold = False
        self.processing = False
        self.gates: dict[str, asyncio.Event] = {}
        self.arrived: dict[str, asyncio.Event] = {}
        self.lose_response: set[str] = set()
        self.late_writes: list[tuple[str, dict]] = []
        self.jitter: random.Random | None = None
        self.url = ""

    def hold(self, operation: str) -> asyncio.Event:
        self.gates[operation], self.arrived[operation] = asyncio.Event(), asyncio.Event()
        return self.arrived[operation]

    def release(self, operation: str) -> None:
        self.gates.pop(operation).set()

    def store(self, namespace: str, body: dict) -> None:
        self.writes[body["id"]] += 1
        self.documents[(namespace, body["id"])] = {"chunk": body["content"], "metadata": body["metadata"]}

    def land_late_writes(self) -> None:
        for namespace, body in self.late_writes:
            self.store(namespace, body)
        self.late_writes.clear()

    def texts(self) -> list[str]:
        return sorted(document["chunk"] for document in self.documents.values())

    async def _enter(self, operation: str, request: web.Request) -> None:
        self.requests.append((request.method, request.path))
        if self.jitter:
            await asyncio.sleep(self.jitter.random() * 0.004)
        if operation in self.arrived:
            self.arrived[operation].set()
        if operation in self.gates:
            await self.gates[operation].wait()
            self.finished += 1
        if operation in self.limited:
            self.limited.remove(operation)
            raise web.HTTPTooManyRequests(headers={"Retry-After": "7"})

    async def save(self, request: web.Request) -> web.Response:
        body, namespace = await request.json(), request.match_info["namespace"]
        if "late" in self.lose_response:
            self.requests.append((request.method, request.path))
            self.late_writes.append((namespace, body))
            return web.Response(status=504)
        await self._enter("save", request)
        self.store(namespace, body)
        if "save" in self.lose_response:
            return web.Response(status=504)
        return web.json_response({"id": body["id"], "status": "queued"})

    async def delete(self, request: web.Request) -> web.Response:
        await self._enter("delete", request)
        namespace, count, errors = request.match_info["namespace"], 0, []
        for note_id in (await request.json())["ids"]:
            if (namespace, note_id) not in self.documents:
                errors.append({"id": note_id, "error": "Document not found"})
            elif self.processing:
                errors.append({"id": note_id, "error": "Document is still processing"})
            else:
                del self.documents[(namespace, note_id)]
                count += 1
        return web.json_response({"count": count, "errors": errors})

    async def search(self, request: web.Request) -> web.Response:
        found = [dict(document) for (namespace, _), document in self.documents.items() if namespace == request.match_info["namespace"]]
        await self._enter("search", request)
        return web.json_response({"results": [] if self.index_hold else found})

    @asynccontextmanager
    async def running(self):
        app = web.Application()
        app.router.add_post("/ns/{namespace}/document", self.save)
        app.router.add_delete("/ns/{namespace}/document", self.delete)
        app.router.add_post("/ns/{namespace}/search", self.search)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
        try:
            yield self
        finally:
            for gate in self.gates.values():
                gate.set()
            await runner.cleanup()
