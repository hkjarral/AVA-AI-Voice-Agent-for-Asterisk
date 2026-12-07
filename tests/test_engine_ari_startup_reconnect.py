import asyncio
import types

import pytest

from src.engine import Engine


class _StubARIClient:
    """Stub ARI client that simulates startup-time connection failure."""

    def __init__(self):
        self.connect_calls = 0
        self.handlers = []

    async def connect(self):
        self.connect_calls += 1
        raise ConnectionError("ARI not ready yet")

    def add_event_handler(self, event_type, handler):
        self.handlers.append((event_type, handler))

    async def start_listening(self):
        """Mimic reconnect supervisor behavior without looping forever."""
        # Mimic reconnect supervisor behavior without sleeping/looping forever.
        try:
            await self.connect()
        except ConnectionError:
            return


class _StubPipelineOrchestrator:
    """Stub pipeline orchestrator to avoid dependencies in Engine.start()."""

    async def start(self):
        return None


@pytest.mark.unit
@pytest.mark.parametrize("pairing_error", [False, True])
async def test_engine_start_does_not_fail_when_ari_unavailable_at_startup(
    monkeypatch, pairing_error
):
    """Engine.start() should schedule ARI reconnect even if ARI is down."""

    def pair():
        if pairing_error:
            raise RuntimeError("private pairing error")
        return "paired"

    monkeypatch.setattr("src.core.phone_pairing.ensure_phone_pairing", pair)
    engine = Engine.__new__(Engine)
    engine.providers = {}
    engine._call_providers = {}
    engine.call_audio_preferences = {}
    engine.ari_client = _StubARIClient()
    engine._ari_listener_task = None
    engine._outbound_scheduler_task = object()
    engine.pipeline_orchestrator = _StubPipelineOrchestrator()
    engine.mcp_manager = None
    from src.core.pbx_observation import PBXObservation
    from src.core.session_store import SessionStore
    from unittest.mock import AsyncMock

    engine.session_store = SessionStore()
    engine.pbx_observation = PBXObservation(engine.ari_client)
    engine.ari_client.disconnect = AsyncMock()
    engine.pipeline_orchestrator.stop = AsyncMock()

    async def _noop(self):
        return None

    engine._load_providers = types.MethodType(_noop, engine)
    engine._start_health_server = types.MethodType(_noop, engine)
    engine._on_playback_finished = types.MethodType(_noop, engine)

    engine.config = types.SimpleNamespace(
        audio_transport="none",
        downstream_mode="streaming",
        default_provider="local",
        mcp=None,
    )

    await engine.start()

    assert engine._ari_listener_task is not None
    await asyncio.wait_for(engine._ari_listener_task, timeout=0.1)
    assert engine.ari_client.connect_calls >= 1
    assert engine.pbx_observation.task is not None
    await asyncio.wait_for(engine.stop(graceful_timeout=0), timeout=2)
    assert engine.pbx_observation.task.done()
    assert engine.pbx_observation.view()["coverage"]["state"] == "unknown"
    engine.ari_client.disconnect.assert_awaited_once()
