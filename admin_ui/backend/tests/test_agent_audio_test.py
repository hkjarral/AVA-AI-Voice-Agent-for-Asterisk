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
