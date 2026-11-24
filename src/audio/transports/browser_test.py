"""Engine-side 16 kHz PCM transport for an authenticated Admin audio test."""

import asyncio
import audioop
import time
from collections import deque
import ipaddress
import json
import secrets

from aiohttp import WSMsgType, web


class AudioTestError(Exception):
    """Operator-safe diagnostic supplied by an audio adapter."""


class BrowserOutput:
    FRAME_BYTES = 640  # 20 ms of mono 16 kHz PCM16
    MAX_BYTES = 60 * 32000

    def __init__(self):
        self.frames = deque()
        self.queued_bytes = 0
        self.overflow_reported = False
        self.controls = deque()
        self.changed = asyncio.Event()
        self.failure = None
        self.last_activity = time.monotonic()

    def audio(self, data):
        accepted = min(len(data), self.MAX_BYTES - self.queued_bytes)
        chunk = memoryview(data)[:accepted]
        if accepted and audioop.rms(chunk, 2) >= 96:
            self.last_activity = time.monotonic()
        self.queued_bytes += accepted
        if self.frames and len(self.frames[-1]) < self.FRAME_BYTES:
            take = min(accepted, self.FRAME_BYTES - len(self.frames[-1]))
            self.frames[-1] += bytes(chunk[:take])
            chunk = chunk[take:]
        for offset in range(0, len(chunk), self.FRAME_BYTES):
            self.frames.append(bytes(chunk[offset : offset + self.FRAME_BYTES]))
        if accepted < len(data) and not self.overflow_reported:
            self.overflow_reported = True
            # Reserve one slot for the single playback warning.
            self.controls.append({"type": "audio_overflow"})
        self.changed.set()

    def control(self, event):
        if len(self.controls) >= 16:
            raise AudioTestError("Too many pending test events.")
        self.controls.append(event)
        self.changed.set()

    def fail(self, reason):
        self.failure = reason
        self.changed.set()

    def interrupt(self):
        self.frames.clear()
        self.queued_bytes = 0
        self.control({"type": "interrupt"})

    async def write(self, sock):
        loop = asyncio.get_running_loop()
        next_frame = loop.time()
        while True:
            await self.changed.wait()
            if self.failure:
                raise AudioTestError(self.failure)
            if self.controls:
                control = self.controls.popleft()
                if control["type"] == "interrupt":
                    next_frame = loop.time()
                await sock.send_json(control)
            elif self.frames:
                remaining = next_frame - loop.time()
                if remaining > 0:
                    await asyncio.sleep(min(0.02, remaining))
                    continue
                frame = self.frames.popleft()
                self.queued_bytes -= len(frame)
                if audioop.rms(frame, 2) >= 96:
                    self.last_activity = time.monotonic()
                await sock.send_bytes(frame)
                next_frame = loop.time() + len(frame) / 32000
            else:
                self.changed.clear()


def _loopback(transport):
    peer = transport.get_extra_info("peername") if transport else None
    try:
        addr = ipaddress.ip_address(peer[0])
        return (getattr(addr, "ipv4_mapped", None) or addr).is_loopback
    except (IndexError, TypeError, ValueError):
        return False


class BrowserTestIngress:
    def __init__(self, sessions, factory, *, idle=30, duration=300):
        self.sessions = sessions
        self.factory = factory
        self.idle = idle
        self.duration = duration

    async def accept(self, request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not _loopback(request.transport) or "Origin" in request.headers or request.query_string:
            raise web.HTTPForbidden()
        sock = web.WebSocketResponse(max_msg_size=8192, compress=False, timeout=1, autoclose=False)
        if not sock.can_prepare(request).ok:
            raise web.HTTPBadRequest()
        if not token or request.headers.get("Authorization") != "Bearer " + token:
            raise web.HTTPForbidden()
        subject = self.sessions.take(token)
        key = "browser-" + secrets.token_hex(16)
        self.sessions.active[key] = asyncio.current_task()
        tasks = []
        backend = None
        try:
            await sock.prepare(request)
            async with asyncio.timeout(self.duration):
                audio = asyncio.Queue(maxsize=12)
                output = BrowserOutput()
                started = asyncio.Event()
                ready = asyncio.Event()

                async def read():
                    while True:
                        remaining = output.last_activity + self.idle - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError
                        try:
                            msg = await sock.receive(timeout=remaining)
                        except TimeoutError:
                            continue  # Provider audio may have extended the deadline.

                        if msg.type in {
                            WSMsgType.CLOSE,
                            WSMsgType.CLOSED,
                            WSMsgType.ERROR,
                            WSMsgType.CLOSING,
                        }:
                            return
                        if msg.type == WSMsgType.TEXT:
                            try:
                                event = json.loads(msg.data)
                            except ValueError:
                                event = None
                            if event == {"type": "stop"}:
                                return
                            if event == {"type": "start"} and not started.is_set():
                                started.set()
                                continue
                        elif (
                            msg.type == WSMsgType.BINARY
                            and started.is_set()
                            and 0 < len(msg.data) <= 6400
                            and len(msg.data) % 2 == 0
                        ):
                            if audioop.rms(msg.data, 2) >= 96:
                                output.last_activity = time.monotonic()
                            if audio.full():
                                audio.get_nowait()
                            audio.put_nowait(msg.data)
                            continue
                        raise AudioTestError("Invalid audio frame or control message.")

                async def drive():
                    nonlocal backend
                    await started.wait()
                    backend = self.factory(subject, key, output)
                    await backend.start()
                    await sock.send_json({"type": "start", "rate": 16000})
                    ready.set()
                    while True:
                        await backend.audio(await audio.get())

                async def write():
                    await ready.wait()
                    await output.write(sock)

                tasks.extend(asyncio.create_task(coro) for coro in (read(), drive(), write()))
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        except Exception as exc:
            reason = (
                str(exc)
                if isinstance(exc, AudioTestError)
                else (
                    "The audio test timed out."
                    if isinstance(exc, TimeoutError)
                    else "The audio test could not finish."
                )
            )
            try:
                async with asyncio.timeout(0.3):
                    await sock.send_json({"type": "error", "reason": reason})
            except (TimeoutError, ConnectionError, RuntimeError):
                pass
        finally:
            for task in tasks:
                task.cancel()
            try:
                await asyncio.gather(*tasks, return_exceptions=True)
                if backend is not None:
                    async with asyncio.timeout(1.5):
                        await backend.close()
            finally:
                self.sessions.active.pop(key, None)
                await sock.close()
        return sock

    async def shutdown(self, app):
        self.sessions.closed = True
        self.sessions.grants.clear()
        tasks = list(self.sessions.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def register_browser_audio(app, engine, factory):
    from src.core.browser_test_session import BrowserTestSessions

    sessions = BrowserTestSessions()

    async def grant(request):
        return await engine._guarded_admin_request(request, sessions)

    ingress = BrowserTestIngress(sessions, factory)
    app.router.add_post("/test/audio/grant", grant)
    app.router.add_get("/test/audio", ingress.accept)
    app.on_shutdown.append(ingress.shutdown)
