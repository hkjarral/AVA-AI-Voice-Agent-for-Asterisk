import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web

from src.core.browser_test_session import AudioSubject, BrowserTestSessions
from src.audio.transports.browser_test import BrowserTestIngress


@pytest.fixture
def subject():
    return AudioSubject(agent={"slug": "demo"})


def test_grants_are_single_use_expire_and_reserve_capacity(subject):
    now = [0]
    sessions = BrowserTestSessions(clock=lambda: now[0])
    first, second = sessions.issue(subject), sessions.issue(subject)
    with pytest.raises(web.HTTPTooManyRequests):
        sessions.issue(subject)
    with pytest.raises(web.HTTPForbidden):
        sessions.take("invalid")
    assert sessions.take(first) is subject
    with pytest.raises(web.HTTPForbidden):
        sessions.take(first)
    now[0] = 30
    with pytest.raises(web.HTTPForbidden):
        sessions.take(second)
    assert sessions.issue(subject)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exit_mode", ["stop", "abort", "idle", "shutdown", "provider_error", "invalid_pcm"]
)
async def test_channel_less_lifecycle_and_teardown(subject, exit_mode):
    sessions = BrowserTestSessions()
    closed = asyncio.Event()
    received = asyncio.Event()

    class Adapter:
        async def start(self):
            return None

        async def audio(self, data):
            assert data == b"\x12\x34" * 320
            if exit_mode == "provider_error":
                raise ValueError("private provider diagnostic")
            received.set()
            self.output.audio(data)
            self.output.interrupt()
            self.output.audio(b"\x01\x02" * 320)

        async def close(self):
            closed.set()

    def factory(selected, key, output):
        assert selected == subject and key.startswith("browser-")
        adapter = Adapter()
        adapter.output = output
        return adapter

    ingress = BrowserTestIngress(sessions, factory, idle=0.1 if exit_mode == "idle" else 10)
    app = web.Application()
    app.router.add_get("/test/audio", ingress.accept)
    app.on_shutdown.append(ingress.shutdown)
    async with TestClient(TestServer(app)) as client:
        grant = sessions.issue(subject)
        sock = await client.ws_connect("/test/audio", headers={"Authorization": "Bearer " + grant})
        await sock.send_json({"type": "start"})
        assert (await sock.receive_json())["type"] == "start"
        assert len(sessions.active) == 1
        if exit_mode == "invalid_pcm":
            await sock.send_bytes(b"x")
        else:
            await sock.send_bytes(b"\x12\x34" * 320)
        if exit_mode not in {"invalid_pcm", "provider_error"}:
            await asyncio.wait_for(received.wait(), 1)
            assert (await sock.receive_json())["type"] == "interrupt"
            assert (await sock.receive()).data == b"\x01\x02" * 320
        if exit_mode == "abort":
            await sock.close()
        elif exit_mode == "stop":
            await sock.send_json({"type": "stop"})
        elif exit_mode == "shutdown":
            await ingress.shutdown(app)
        if exit_mode in {"idle", "provider_error", "invalid_pcm"}:
            event = await sock.receive_json()
            assert event["type"] == "error" and "private" not in str(event)
        await asyncio.wait_for(closed.wait(), 1)
        await sock.close()
        await asyncio.sleep(0.01)
        assert not sessions.active


@pytest.mark.asyncio
async def test_signed_route_controls_issuance_and_websocket_rejects_browser_origins(subject):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from aiohttp import WSServerHandshakeError
    from src.audio.transports.browser_test import register_browser_audio

    async def guarded(request, service):
        if request.headers.get("X-Fixture-Authority") != "verified":
            return web.json_response({"error": "unauthorized"}, status=401)
        return await service.handle(engine, request, await request.read())

    engine = SimpleNamespace(_guarded_admin_request=AsyncMock(side_effect=guarded))
    app = web.Application()
    register_browser_audio(app, engine, lambda *_: pytest.fail("provider opened before start"))
    async with TestClient(TestServer(app)) as client:
        path = "/test/audio/grant"
        assert (await client.post(path, json=subject.model_dump())).status == 401
        response = await client.post(
            path, json=subject.model_dump(), headers={"X-Fixture-Authority": "verified"}
        )
        grant = (await response.json())["grant"]
        assert response.headers["Cache-Control"] == "no-store"
        for headers in ({}, {"Authorization": "Bearer " + grant, "Origin": "null"}):
            with pytest.raises(WSServerHandshakeError) as refusal:
                await client.ws_connect("/test/audio", headers=headers)
            assert refusal.value.status == 403
        sock = await client.ws_connect("/test/audio", headers={"Authorization": "Bearer " + grant})
        await sock.close()
        with pytest.raises(WSServerHandshakeError):
            await client.ws_connect("/test/audio", headers={"Authorization": "Bearer " + grant})
        assert engine._guarded_admin_request.await_count == 2


@pytest.mark.asyncio
async def test_large_provider_chunks_are_paced_and_interrupts_overtake_queued_audio():
    import time
    from unittest.mock import AsyncMock
    from src.audio.transports.browser_test import BrowserOutput

    output = BrowserOutput()
    stamps = []

    async def send(data):
        stamps.append(time.monotonic())

    socket = type("Socket", (), {"send_bytes": staticmethod(send), "send_json": AsyncMock()})()
    output.audio(b"\x01\x02" * 8000)
    task = asyncio.create_task(output.write(socket))
    try:
        await asyncio.sleep(0.091)
        assert 3 <= len(stamps) <= 7
        output.interrupt()
        await asyncio.sleep(0.03)
        socket.send_json.assert_awaited_once_with({"type": "interrupt"})
        assert not output.frames
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_continuous_silent_microphone_reaches_idle_timeout(subject):
    from unittest.mock import AsyncMock

    sessions = BrowserTestSessions()
    adapter = AsyncMock()
    ingress = BrowserTestIngress(sessions, lambda *_: adapter, idle=0.10, duration=1)
    app = web.Application()
    app.router.add_get("/audio", ingress.accept)
    async with TestClient(TestServer(app)) as client:
        ws = await client.ws_connect(
            "/audio", headers={"Authorization": "Bearer " + sessions.issue(subject)}
        )
        await ws.send_json({"type": "start"})
        await ws.receive_json()

        async def silent_microphone():
            while True:
                await ws.send_bytes(bytes(640))
                await asyncio.sleep(0.015)

        silent = asyncio.create_task(silent_microphone())
        try:
            async with asyncio.timeout(0.5):
                assert (await ws.receive_json())["type"] == "error"
        finally:
            silent.cancel()
            await asyncio.gather(silent, return_exceptions=True)
            await ws.close()


def test_fast_provider_preserves_first_six_seconds_and_drops_newest_at_sixty():
    from src.audio.transports.browser_test import BrowserOutput
    out = BrowserOutput()
    data = b"".join(i.to_bytes(2, "little") * 320 for i in range(3001))
    out.audio(data[:6 * 32000])
    assert b"".join(out.frames) == data[:6 * 32000]
    out.audio(data[6 * 32000:])
    assert b"".join(out.frames) == data[:60 * 32000]
    assert list(out.controls) == [{"type": "audio_overflow"}]
    out.audio(bytes(640))
    assert list(out.controls) == [{"type": "audio_overflow"}]
    out.interrupt()
    tail = bytes([35, 69]) * 330
    out.audio(tail)
    assert b"".join(out.frames) == tail


def test_partial_provider_chunks_share_the_same_pcm_duration_budget():
    from src.audio.transports.browser_test import BrowserOutput

    out = BrowserOutput()
    fragment = bytes([33, 67]) * 10
    for _ in range(3010):
        out.audio(fragment)
    assert b"".join(out.frames) == fragment * 3010
    assert len(out.frames) < 100


def test_overflow_notice_remains_available_when_control_queue_is_full():
    from src.audio.transports.browser_test import BrowserOutput

    out = BrowserOutput()
    for _ in range(16):
        out.control({"type": "progress"})
    out.audio(bytes(out.MAX_BYTES + 640))
    assert len(out.controls) == 17
    assert out.controls[-1] == {"type": "audio_overflow"}
