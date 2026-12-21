import asyncio
import base64
import json

import pytest

from src.config import AppConfig, LocalProviderConfig
from src.pipelines.local import LocalLLMAdapter, LocalSTTAdapter, LocalTTSAdapter
from src.pipelines.orchestrator import PipelineOrchestrator


def _build_app_config() -> AppConfig:
    providers = {
        "local": {
            "enabled": True,
            "ws_url": "ws://127.0.0.1:8765",
            "connect_timeout_sec": 0.5,
            "response_timeout_sec": 0.5,
            "chunk_ms": 200,
        }
    }
    pipelines = {
        "local_only": {
            "stt": "local_stt",
            "llm": "local_llm",
            "tts": "local_tts",
            "options": {
                "stt": {"mode": "stt"},
                "llm": {"mode": "llm"},
                "tts": {"mode": "tts"},
            },
        }
    }
    return AppConfig(
        default_provider="local",
        providers=providers,
        asterisk={"host": "127.0.0.1", "username": "ari", "password": "secret"},
        llm={"initial_greeting": "hi", "prompt": "prompt", "model": "local-llm"},
        audio_transport="audiosocket",
        downstream_mode="file",
        pipelines=pipelines,
        active_pipeline="local_only",
    )


class _MockState:
    """Mock websockets State enum."""
    name = "OPEN"


class _MockWebSocket:
    def __init__(self):
        self.sent = []
        self._queue: asyncio.Queue = asyncio.Queue()
        self.closed = False
        self.state = _MockState()

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        item = await self._queue.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self):
        self.closed = True

    def push(self, message):
        self._queue.put_nowait(message)


async def _collect_async(iterator):
    return [item async for item in iterator]


@pytest.mark.asyncio
async def test_local_stt_adapter_transcribes(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalSTTAdapter("local_stt", app_config, provider_config, {"mode": "stt"})

    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start()
    await adapter.open_call("call-1", {"mode": "stt"})

    set_mode_message = json.loads(mock_ws.sent[0])
    assert set_mode_message == {"type": "set_mode", "mode": "stt", "call_id": "call-1"}

    audio_buffer = b"\x01\x02" * 80  # 160 bytes == 20 ms of 8 kHz PCM16
    task = asyncio.create_task(adapter.transcribe("call-1", audio_buffer, 8000, {}))
    await asyncio.sleep(0)

    partial_payload = {
        "type": "stt_result",
        "text": "hello",
        "is_partial": True,
        "is_final": False,
    }
    final_payload = {
        "type": "stt_result",
        "text": "hello world",
        "is_partial": False,
        "is_final": True,
    }

    mock_ws.push(json.dumps(partial_payload))
    await asyncio.sleep(0)
    mock_ws.push(json.dumps(final_payload))

    transcript = await task
    assert transcript == "hello world"

    audio_message = json.loads(mock_ws.sent[1])
    assert audio_message["type"] == "audio"
    assert audio_message["mode"] == "stt"
    decoded = base64.b64decode(audio_message["data"])
    assert decoded == audio_buffer


@pytest.mark.asyncio
async def test_local_stt_adapter_sends_pipeline_segmenter_overrides(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalSTTAdapter(
        "local_stt",
        app_config,
        provider_config,
        {
            "mode": "stt",
            "segment_energy_threshold": 800,
            "segment_silence_ms": 1200,
        },
    )
    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.open_call("call-segment-policy", {})

    assert json.loads(mock_ws.sent[0]) == {
        "type": "set_mode",
        "mode": "stt",
        "call_id": "call-segment-policy",
        "segment_energy_threshold": 800,
        "segment_silence_ms": 1200,
    }
    await adapter.close_call("call-segment-policy")


@pytest.mark.asyncio
async def test_local_stt_stream_accepts_linear16_alias(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalSTTAdapter("local_stt", app_config, provider_config, {"mode": "stt"})

    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start_stream(
        "call-linear16",
        {"mode": "stt"},
        sample_rate_hz=16000,
        fmt="linear16",
    )
    try:
        audio_buffer = b"\x01\x02" * 160
        await adapter.send_audio("call-linear16", audio_buffer, fmt="linear16")

        audio_message = json.loads(mock_ws.sent[-1])
        assert audio_message["type"] == "audio"
        assert audio_message["mode"] == "stt"
        assert audio_message["rate"] == 16000
        assert audio_message["format"] == "pcm16le"
        assert base64.b64decode(audio_message["data"]) == audio_buffer
    finally:
        await adapter.close_call("call-linear16")


@pytest.mark.asyncio
async def test_local_stt_stream_recovers_receiver_without_ending_results(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalSTTAdapter("local_stt", app_config, provider_config, {"mode": "stt"})
    mock_ws = _MockWebSocket()
    mock_ws.push(json.dumps({"type": "mode_ready", "mode": "stt", "call_id": "call-recover"}))

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start_stream(
        "call-recover",
        {"mode": "stt"},
        sample_rate_hz=16000,
        fmt="linear16",
    )
    session = adapter._sessions["call-recover"]
    first_receiver = session.receiver_task
    mock_ws.push(RuntimeError("transient receive failure"))
    await asyncio.wait_for(first_receiver, timeout=1)

    result_task = asyncio.create_task(anext(adapter.iter_results("call-recover")))
    await adapter.send_audio("call-recover", b"\x01\x02" * 160, fmt="linear16")
    assert session.receiver_restart_count == 1
    assert session.receiver_task is not first_receiver

    mock_ws.push(json.dumps({
        "type": "stt_result",
        "text": "second turn survives",
        "is_partial": False,
        "is_final": True,
    }))
    assert await asyncio.wait_for(result_task, timeout=1) == "second turn survives"
    await adapter.close_call("call-recover")


@pytest.mark.asyncio
async def test_local_stt_stream_preserves_result_queue_across_websocket_reconnect(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalSTTAdapter("local_stt", app_config, provider_config, {"mode": "stt"})
    first_ws = _MockWebSocket()
    second_ws = _MockWebSocket()
    first_ws.push(json.dumps({"type": "mode_ready", "mode": "stt", "call_id": "call-reconnect"}))
    second_ws.push(json.dumps({"type": "mode_ready", "mode": "stt", "call_id": "call-reconnect"}))
    sockets = iter((first_ws, second_ws))

    async def fake_connect(*_args, **_kwargs):
        return next(sockets)

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start_stream(
        "call-reconnect",
        {"mode": "stt"},
        sample_rate_hz=16000,
        fmt="linear16",
    )
    original = adapter._sessions["call-reconnect"]
    original_queue = original.result_queue
    result_task = asyncio.create_task(anext(adapter.iter_results("call-reconnect")))
    await asyncio.sleep(0)
    original.websocket.state.name = "CLOSED"

    await adapter.send_audio("call-reconnect", b"\x01\x02" * 160, fmt="linear16")

    reconnected = adapter._sessions["call-reconnect"]
    assert reconnected is not original
    assert reconnected.result_queue is original_queue
    second_ws.push(json.dumps({
        "type": "stt_result",
        "text": "result after reconnect",
        "is_partial": False,
        "is_final": True,
    }))
    assert await asyncio.wait_for(result_task, timeout=1) == "result after reconnect"
    await adapter.close_call("call-reconnect")


@pytest.mark.asyncio
async def test_local_llm_adapter_generate(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalLLMAdapter("local_llm", app_config, provider_config, {"mode": "llm"})

    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start()
    await adapter.open_call("call-2", {"mode": "llm"})

    request_task = asyncio.create_task(
        adapter.generate(
            "call-2",
            "user text",
            {"messages": [{"role": "user", "content": "user text"}]},
            {},
        )
    )
    await asyncio.sleep(0)

    mock_ws.push(json.dumps({"type": "llm_response", "text": "assistant reply"}))

    response = await request_task
    assert response.text == "assistant reply"

    llm_message = json.loads(mock_ws.sent[1])
    assert llm_message["type"] == "llm_request"
    assert llm_message["call_id"] == "call-2"
    assert llm_message["text"] == "user text"
    assert llm_message["context"] == [{"role": "user", "content": "user text"}]


@pytest.mark.asyncio
async def test_local_tts_adapter_synthesizes(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalTTSAdapter("local_tts", app_config, provider_config, {"mode": "tts"})

    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)

    await adapter.start()
    await adapter.open_call("call-3", {"mode": "tts"})

    audio_bytes = b"\xAA\xBB" * 40  # 80 bytes
    encoded = base64.b64encode(audio_bytes).decode("ascii")

    collected = []

    async def collect_audio():
        async for chunk in adapter.synthesize("call-3", "Hello world", {}):
            collected.append(chunk)

    task = asyncio.create_task(collect_audio())
    await asyncio.sleep(0)

    mock_ws.push(json.dumps({"type": "tts_response", "audio_data": encoded}))

    await task

    assert collected == [audio_bytes]

    tts_message = json.loads(mock_ws.sent[1])
    assert tts_message["type"] == "tts_request"
    assert tts_message["call_id"] == "call-3"
    assert tts_message["text"] == "Hello world"
    assert tts_message["output_encoding"] == "mulaw"
    assert tts_message["output_sample_rate_hz"] == 8000


@pytest.mark.asyncio
async def test_local_tts_adapter_requests_native_wideband(monkeypatch):
    app_config = _build_app_config()
    provider_config = LocalProviderConfig(**app_config.providers["local"])
    adapter = LocalTTSAdapter("local_tts", app_config, provider_config, {"mode": "tts"})
    mock_ws = _MockWebSocket()

    async def fake_connect(*_args, **_kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", fake_connect)
    options = {"format": {"encoding": "linear16", "sample_rate": 16000}}
    await adapter.start()
    await adapter.open_call("call-wideband", options)

    pcm16 = b"\x01\x00" * 160
    task = asyncio.create_task(
        _collect_async(adapter.synthesize("call-wideband", "Wideband hello", options))
    )
    await asyncio.sleep(0)
    mock_ws.push(json.dumps({
        "type": "tts_response",
        "audio_data": base64.b64encode(pcm16).decode("ascii"),
        "encoding": "linear16",
        "sample_rate_hz": 16000,
    }))

    assert await task == [pcm16]
    set_mode = json.loads(mock_ws.sent[0])
    request = json.loads(mock_ws.sent[1])
    assert set_mode["output_encoding"] == "linear16"
    assert set_mode["output_sample_rate_hz"] == 16000
    assert request["output_encoding"] == "linear16"
    assert request["output_sample_rate_hz"] == 16000


@pytest.mark.asyncio
async def test_pipeline_orchestrator_resolves_local_adapters():
    app_config = _build_app_config()
    orchestrator = PipelineOrchestrator(app_config)
    await orchestrator.start()

    resolution = orchestrator.get_pipeline("call-99")
    assert resolution is not None
    assert isinstance(resolution.stt_adapter, LocalSTTAdapter)
    assert isinstance(resolution.llm_adapter, LocalLLMAdapter)
    assert isinstance(resolution.tts_adapter, LocalTTSAdapter)
    assert resolution.pipeline_name == "local_only"

    await orchestrator.stop()

@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "cancel", "receive", "send"])
async def test_one_shot_stt_retires_failed_connection_before_next_turn(monkeypatch, failure):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    old, fresh = _MockWebSocket(), _MockWebSocket()
    old.push(json.dumps(dict(type="mode_ready", mode="stt")))
    fresh.push(json.dumps(dict(type="mode_ready", mode="stt")))
    sockets = iter([old, fresh])
    async def connect(*args, **kwargs):
        return next(sockets)
    monkeypatch.setattr("src.pipelines.local.websockets.connect", connect)
    await adapter.open_call("call", {})
    if failure == "send":
        async def failed_send(data):
            raise RuntimeError("send failed")
        monkeypatch.setattr(old, "send", failed_send)
    task = asyncio.create_task(adapter.transcribe("call", b"\x00\x01"*80, 16000, {"response_timeout_sec": .02}))
    for _ in range(20):
        if len(old.sent) > 1:
            break
        await asyncio.sleep(.001)
    if failure == "cancel":
        task.cancel()
        expected = asyncio.CancelledError
    elif failure == "send":
        expected = RuntimeError
    elif failure == "receive":
        old.push(RuntimeError("receive failed"))
        expected = RuntimeError
    else:
        expected = asyncio.TimeoutError
    with pytest.raises(expected):
        await task
    assert old.closed and "call" not in adapter._sessions
    old.push(json.dumps(dict(type="stt_result", text="late old final", is_final=True)))
    fresh.push(json.dumps(dict(type="stt_result", text="new final", is_final=True)))
    assert await adapter.transcribe("call", b"\x00\x01"*80, 16000, {}) == "new final"
    await adapter.stop()


@pytest.mark.asyncio
async def test_one_shot_stt_serializes_concurrent_turns(monkeypatch):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    ws = _MockWebSocket()
    async def connect(*args, **kwargs):
        return ws
    monkeypatch.setattr("src.pipelines.local.websockets.connect", connect)
    await adapter.open_call("call", {})
    first = asyncio.create_task(adapter.transcribe("call", b"\x00\x01", 16000, {}))
    second = asyncio.create_task(adapter.transcribe("call", b"\x00\x02", 16000, {}))
    await asyncio.sleep(.01)
    assert len(ws.sent) == 2  # set_mode plus first audio only
    ws.push(json.dumps(dict(type="stt_result", text="first", is_final=True)))
    assert await first == "first"
    await asyncio.sleep(.01)
    assert len(ws.sent) == 3
    ws.push(json.dumps(dict(type="stt_result", text="second", is_final=True)))
    assert await second == "second"
    await adapter.stop()

@pytest.mark.asyncio
async def test_failed_one_shot_stt_does_not_detach_replacement(monkeypatch):
    from types import SimpleNamespace
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    old = SimpleNamespace(websocket=_MockWebSocket())
    replacement = SimpleNamespace(websocket=_MockWebSocket())
    async def ensure(*args):
        adapter._sessions["call"] = old
        return old
    async def fail(*args):
        adapter._sessions["call"] = replacement
        raise RuntimeError("old request failed")
    monkeypatch.setattr(adapter, "_ensure_session", ensure)
    monkeypatch.setattr(adapter, "_transcribe_owned", fail)
    with pytest.raises(RuntimeError):
        await adapter.transcribe("call", b"audio", 16000, {})
    assert adapter._sessions["call"] is replacement
    assert old.websocket.closed
    assert not replacement.websocket.closed

@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["auth", "set_mode", "ack"])
async def test_stt_acquisition_cancellation_retires_unindexed_or_indexed_socket(monkeypatch, stage):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    ws = _MockWebSocket()
    reached = asyncio.Event()
    async def connect(*args, **kwargs):
        return ws
    async def send(data):
        ws.sent.append(data)
        if stage == "set_mode":
            reached.set()
            await asyncio.Event().wait()
    async def recv():
        reached.set()
        await asyncio.Event().wait()
    monkeypatch.setattr("src.pipelines.local.websockets.connect", connect)
    monkeypatch.setattr(ws, "send", send)
    monkeypatch.setattr(ws, "recv", recv)
    options = {"auth_token": "fixture"} if stage == "auth" else {}
    task = asyncio.create_task(adapter.transcribe("call", b"audio", 16000, options))
    await asyncio.wait_for(reached.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "call" not in adapter._sessions
    assert ws.closed


@pytest.mark.asyncio
async def test_stt_closed_call_rejects_queued_transcription(monkeypatch):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    lock = asyncio.Lock()
    adapter._transcribe_locks["call"] = lock
    await lock.acquire()
    queued = asyncio.create_task(adapter.transcribe("call", b"audio", 16000, {}))
    await asyncio.sleep(0)
    await adapter.close_call("call")
    lock.release()
    with pytest.raises(RuntimeError, match="closed"):
        await queued


@pytest.mark.asyncio
async def test_stt_cleanup_survives_second_cancellation(monkeypatch):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    ws = _MockWebSocket()
    closing, release = asyncio.Event(), asyncio.Event()
    async def close():
        closing.set()
        await release.wait()
        ws.closed = True
    monkeypatch.setattr(ws, "close", close)
    task = asyncio.create_task(adapter._retire_websocket(ws))
    await closing.wait()
    task.cancel()
    await task
    release.set()
    await asyncio.gather(*adapter._retiring_websockets)
    assert ws.closed

@pytest.mark.asyncio
async def test_stt_setup_failure_closes_socket_before_indexing(monkeypatch):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    ws = _MockWebSocket()
    ws.push(json.dumps(dict(type="auth_response", status="rejected")))
    async def connect(*args, **kwargs):
        return ws
    monkeypatch.setattr("src.pipelines.local.websockets.connect", connect)
    with pytest.raises(RuntimeError, match="authentication rejected"):
        await adapter.transcribe("call", b"audio", 16000, {"auth_token": "fixture"})
    assert ws.closed
    assert "call" not in adapter._sessions


@pytest.mark.asyncio
async def test_stt_hangup_during_connect_retires_socket_before_audio(monkeypatch):
    config = _build_app_config()
    adapter = LocalSTTAdapter("local_stt", config, LocalProviderConfig(**config.providers["local"]))
    ws = _MockWebSocket()
    ws.push(json.dumps({"type": "mode_ready", "mode": "stt"}))
    connecting, release = asyncio.Event(), asyncio.Event()

    async def connect(*args, **kwargs):
        connecting.set()
        await release.wait()
        return ws

    monkeypatch.setattr("src.pipelines.local.websockets.connect", connect)
    task = asyncio.create_task(adapter.transcribe("call", b"audio", 16000, {}))
    await asyncio.wait_for(connecting.wait(), 1)
    await adapter.close_call("call")
    release.set()
    with pytest.raises(RuntimeError, match="closed during connection setup"):
        await asyncio.wait_for(task, 2)
    assert ws.closed and "call" not in adapter._sessions
    assert all(json.loads(frame)["type"] != "audio" for frame in ws.sent)
