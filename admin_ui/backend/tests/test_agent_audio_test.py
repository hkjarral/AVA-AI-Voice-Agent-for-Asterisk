from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api import agent_audio_test as audio
from services.principal import Principal


@pytest.fixture
def fixture(monkeypatch):
    app = Starlette()
    audio.register(app)
    subjects = []
    upstream_frames = []

    class Upstream:
        async def send(self, value):
            upstream_frames.append(value)

        async def recv(self):
            import asyncio

            await asyncio.Event().wait()

    @asynccontextmanager
    async def upstream(subject):
        subjects.append(subject)
        yield Upstream()

    async def resolve(token):
        if token == "admin":
            return Principal("user", "demo", "Demo", frozenset({"config.approve"}), True)
        return None

    monkeypatch.setattr(audio, "_upstream", upstream)
    monkeypatch.setattr(audio, "_resolve", resolve)
    return TestClient(app), subjects, upstream_frames


@pytest.mark.parametrize(
    "origin,token",
    [
        ("http://unrelated.invalid", "admin"),
        ("http://testserver", "viewer"),
        ("http://testserver", "avs_synthetic"),
    ],
)
def test_audio_requires_same_origin_and_current_admin(fixture, origin, token):
    client, subjects, _ = fixture
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/agents/demo/test/audio", headers={"Origin": origin}) as ws:
            ws.send_json({"type": "start", "token": token})
            ws.receive_text()
            ws.receive_text()
    assert subjects == []


def test_audio_binds_subject_and_forwards_only_media(fixture):
    client, subjects, frames = fixture
    with client.websocket_connect(
        "/api/agents/demo/test/audio", headers={"Origin": "http://testserver"}
    ) as ws:
        ws.send_json({"type": "start", "token": "admin"})
        ws.send_bytes(b"\x01\x02" * 320)
        ws.send_json({"type": "stop"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert subjects == [{"agent": {"slug": "demo"}}]
    assert any(isinstance(f, bytes) for f in frames)
    assert "admin" not in str(frames)


@pytest.mark.asyncio
async def test_packaged_protocol_bounds_messages_before_asgi():
    import asyncio
    import re
    import socket
    from pathlib import Path

    import uvicorn
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed

    admin = Path(__file__).resolve().parents[2]
    bound = 96 * 1024
    for path in [admin / "Dockerfile", admin / "backend" / "Dockerfile"]:
        cmd = next(line for line in path.read_text().splitlines() if line.startswith("CMD"))
        configured = re.search(r"--ws-max-size (\d+)", cmd)
        assert configured and int(configured[1]) == bound
    assert "ws_max_size=agent_audio_test.START_BYTES" in (admin / "backend/main.py").read_text()

    delivered = []

    async def app(scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})
        message = await receive()
        delivered.append(message["type"])
        if message["type"] == "websocket.receive":
            await send({"type": "websocket.send", "text": "accepted"})
            await receive()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, ws_max_size=bound, lifespan="off", log_level="error"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    await asyncio.sleep(.01)
                uri = f"ws://127.0.0.1:{sock.getsockname()[1]}/api/agents/test/audio"
                async with connect(uri, proxy=None) as client:
                    await client.send("a" * bound)
                    assert await client.recv() == "accepted"
                async with connect(uri, proxy=None) as client:
                    await client.send("a" * (bound + 1))
                    with pytest.raises(ConnectionClosed) as reason:
                        await client.recv()
                    assert reason.value.rcvd.code == 1009
        finally:
            server.should_exit = True
            await task
    assert delivered == ["websocket.receive", "websocket.disconnect"]
