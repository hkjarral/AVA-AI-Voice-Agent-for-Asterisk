import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import AppConfig
from src.engine import Engine, _PipelinePlaybackInterrupted
from src.pipelines.base import STTComponent, LLMComponent, LLMResponse, TTSComponent
from src.tools.base import Tool, ToolCategory, ToolDefinition
from src.tools.registry import ToolRegistry
from src.tools.telephony.hangup_policy import normalize_hangup_policy


class _StubSTT(STTComponent):
    async def transcribe(self, call_id, audio_pcm16, sample_rate_hz, options):
        return "hi"


class _StreamingStubSTT(STTComponent):
    supports_streaming = True

    def __init__(self):
        self.open_options = None
        self.start_options = None
        self.start_format = None
        self.sent = []
        self.started = asyncio.Event()
        self.audio_sent = asyncio.Event()
        self._keep_receiving = asyncio.Event()

    async def open_call(self, call_id, options):
        self.open_options = dict(options)

    async def transcribe(self, call_id, audio_pcm16, sample_rate_hz, options):
        raise AssertionError("streaming adapter should not use buffered transcription")

    async def start_stream(self, call_id, options, *, sample_rate_hz, fmt):
        self.start_options = dict(options)
        self.start_format = (sample_rate_hz, fmt)
        self.started.set()

    async def send_audio(self, call_id, audio, *, fmt="pcm16_16k"):
        self.sent.append((bytes(audio), fmt))
        self.audio_sent.set()

    async def iter_results(self, call_id):
        await self._keep_receiving.wait()
        if False:
            yield ""

    async def stop_stream(self, call_id):
        self._keep_receiving.set()


class _ResultStreamingStubSTT(_StreamingStubSTT):
    def __init__(self):
        super().__init__()
        self.results = asyncio.Queue()

    async def iter_results(self, call_id):
        while True:
            value = await self.results.get()
            if value is None:
                return
            yield value

    async def stop_stream(self, call_id):
        self.results.put_nowait(None)


class _StubLLM(LLMComponent):
    async def generate(self, call_id, transcript, context, options):
        return "hello"


class _RecordingLLM(LLMComponent):
    def __init__(self):
        self.transcripts = []
        self.called = asyncio.Event()

    async def generate(self, call_id, transcript, context, options):
        self.transcripts.append(transcript)
        self.called.set()
        return ""


class _HistoryRecordingLLM(LLMComponent):
    def __init__(self):
        self.contexts = []
        self.calls = asyncio.Queue()

    async def generate(self, call_id, transcript, context, options):
        self.contexts.append(list(context.get("prior_messages") or []))
        self.calls.put_nowait(len(self.contexts))
        return "Transferring you now." if len(self.contexts) == 1 else "Okay."


class _BlockingLLM(LLMComponent):
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate(self, call_id, transcript, context, options):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return "late response after caller hangup"


class _ToolOnlyThenTextLLM(LLMComponent):
    def __init__(self, name="transcript_tool", parameters=None, answer="Done"):
        self.answer = answer
        self.name = name
        self.parameters = parameters or {}
        self.calls = 0
        self.completed = asyncio.Event()

    async def generate(self, call_id, transcript, context, options):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                text="",
                tool_calls=[
                    {
                        "id": "pipeline-tool-1",
                        "name": self.name,
                        "parameters": self.parameters,
                    }
                ],
            )
        self.completed.set()
        return LLMResponse(text=self.answer, tool_calls=[])


class _AllowedThenDisallowedToolLLM(LLMComponent):
    def __init__(self):
        self.calls = 0

    async def generate(self, call_id, transcript, context, options):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                text="",
                tool_calls=[
                    {
                        "id": "pipeline-allowed-1",
                        "name": "transcript_tool",
                        "parameters": {},
                    }
                ],
            )
        return LLMResponse(
            text="",
            tool_calls=[
                {
                    "id": "pipeline-disallowed-1",
                    "name": "disallowed_tool",
                    "parameters": {},
                }
            ],
        )


class _TranscriptTool(Tool):
    @property
    def definition(self):
        return ToolDefinition(
            name="transcript_tool",
            description="Test tool",
            category=ToolCategory.BUSINESS,
        )

    async def execute(self, parameters, context):
        return {"status": "success", "message": "Tool completed"}


class _ExecutionProbeTool(Tool):
    def __init__(self):
        self.executed = asyncio.Event()

    @property
    def definition(self):
        return ToolDefinition(
            name="disallowed_tool",
            description="Must remain blocked",
            category=ToolCategory.BUSINESS,
        )

    async def execute(self, parameters, context):
        self.executed.set()
        return {"status": "success", "message": "Should not execute"}


class _CancellationResistantLLM(LLMComponent):
    """Model a provider request that completes after task cancellation."""

    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def generate(self, call_id, transcript, context, options):
        self.started.set()
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                continue
        return "late response after caller hangup"


class _StubTTS(TTSComponent):
    async def synthesize(self, call_id, text, options):
        yield b"ulaw-bytes"


class _SilentTTS(TTSComponent):
    async def synthesize(self, call_id, text, options):
        if False:
            yield b""


class _RecordingTTS(TTSComponent):
    def __init__(self):
        self.started = asyncio.Event()

    async def synthesize(self, call_id, text, options):
        self.started.set()
        yield b"ulaw-bytes"


class _HangingTTS(TTSComponent):
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def synthesize(self, call_id, text, options):
        """Hold synthesis open without yielding caller-facing audio."""
        self.started.set()
        await self.release.wait()
        if False:
            yield b""


class _FailingGreetingTTS(TTSComponent):
    async def synthesize(self, call_id, text, options):
        raise ValueError("provider model unavailable")
        yield b""


class _PartiallyFailingGreetingTTS(TTSComponent):
    async def synthesize(self, call_id, text, options):
        yield b"first-audio"
        raise ValueError("provider stopped mid-greeting")


def _failure_test_engine(monkeypatch, tts):
    engine = Engine(AppConfig(
        default_provider="local", providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "username": "u", "password": "p"},
        llm={"initial_greeting": "Hello", "prompt": "Help"},
        pipelines={"test": {}}, active_pipeline="test", audio_transport="audiosocket",
    ))
    resolution = _StubResolution(tts_adapter=tts)
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args: resolution)
    engine._handle_provider_start_failure = AsyncMock()
    engine._no_input_mark_ready = AsyncMock()
    manager = SimpleNamespace(active=False, queue=None)

    async def start(call_id, queue, **kwargs):
        manager.active = True
        manager.queue = queue
        return "greeting-stream"

    async def stop(call_id):
        manager.active = False

    manager.start_streaming_playback = start
    manager.stop_streaming_playback = AsyncMock(side_effect=stop)
    manager.is_stream_active = lambda *args: manager.active
    engine.streaming_playback_manager = manager
    return engine


@pytest.mark.asyncio
@pytest.mark.parametrize("tts", [_FailingGreetingTTS, _HangingTTS, _SilentTTS])
async def test_failed_greeting_closes_stream_before_failure_policy(monkeypatch, tts):
    from src.core.models import CallSession
    engine = _failure_test_engine(monkeypatch, tts())
    engine._connection_audio_handoff_timeout_seconds = 0.02
    session = CallSession(call_id="failed-greeting", caller_channel_id="failed-greeting")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    await asyncio.wait_for(engine._pipeline_runner(session.call_id), timeout=1)
    manager = engine.streaming_playback_manager
    assert manager.active is False
    assert manager.queue is None  # Rejected synthesis never creates playback.
    engine._handle_provider_start_failure.assert_awaited_once_with(session)
    engine._no_input_mark_ready.assert_not_awaited()
    assert session.call_id not in engine._pipeline_transcript_queues


@pytest.mark.asyncio
async def test_partial_greeting_failure_aborts_playback_before_failure_policy(monkeypatch):
    from src.core.models import CallSession
    engine = _failure_test_engine(monkeypatch, _PartiallyFailingGreetingTTS())
    session = CallSession(call_id="partial-greeting", caller_channel_id="partial-greeting")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    await asyncio.wait_for(engine._pipeline_runner(session.call_id), timeout=1)
    manager = engine.streaming_playback_manager
    assert manager.active is False
    assert list(manager.queue._queue) == [b"first-audio", None]
    engine._handle_provider_start_failure.assert_awaited_once_with(session)
    engine._no_input_mark_ready.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_greeting_leave_open_still_dispatches_caller_audio(monkeypatch):
    from src.core.models import CallSession

    engine = _failure_test_engine(monkeypatch, _FailingGreetingTTS())
    engine.config.on_provider_failure = "leave_open"
    llm = _RecordingLLM()
    resolution = _StubResolution(tts_adapter=_FailingGreetingTTS(), llm_adapter=llm)
    resolution.llm_options["aggregation_min_words"] = 1
    engine.ari_client.set_channel_var = AsyncMock()
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args: resolution)
    engine.pipeline_orchestrator._started = True
    session = CallSession(call_id="greeting-leave-open", caller_channel_id="greeting-leave-open")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    queue = engine._pipeline_queues[session.call_id]
    task = engine._pipeline_tasks[session.call_id]
    try:
        await queue.put(b"\x10\x10" * 2560)
        await asyncio.wait_for(llm.called.wait(), timeout=1)
        assert llm.transcripts == ["hi"]
        engine._no_input_mark_ready.assert_awaited_once_with(session.call_id)
        engine._handle_provider_start_failure.assert_not_awaited()
    finally:
        await queue.put(None)
        await asyncio.wait_for(task, timeout=1)


@pytest.mark.asyncio
async def test_failed_greeting_leave_open_preserves_vicidial_ownership(monkeypatch):
    from src.core.models import CallSession

    engine = _failure_test_engine(monkeypatch, _FailingGreetingTTS())
    engine.config.on_provider_failure = "leave_open"
    session = CallSession(call_id="greeting-vicidial", caller_channel_id="greeting-vicidial")
    session.pipeline_name = "test"
    session.external_platform = "vicidial"
    await engine.session_store.upsert_call(session)
    await asyncio.wait_for(engine._pipeline_runner(session.call_id), timeout=1)
    engine._handle_provider_start_failure.assert_awaited_once_with(session)
    engine._no_input_mark_ready.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_greeting_during_stream_start_aborts_ownership(monkeypatch):
    from src.core.models import CallSession
    engine = _failure_test_engine(monkeypatch, _StubTTS())
    manager = engine.streaming_playback_manager
    entered = asyncio.Event()

    async def start(call_id, queue, **kwargs):
        assert queue.qsize() == 1  # Real synthesized bytes precede media setup.
        manager.queue, manager.active = queue, True
        entered.set()
        await asyncio.Event().wait()

    manager.start_streaming_playback = start
    session = CallSession(call_id="starting-greeting", caller_channel_id="starting-greeting")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    task = asyncio.create_task(engine._pipeline_runner(session.call_id))
    await asyncio.wait_for(entered.wait(), timeout=1)
    task.cancel()
    await asyncio.wait_for(task, timeout=1)
    assert manager.active is False
    manager.stop_streaming_playback.assert_awaited_once_with(session.call_id)
    engine._handle_provider_start_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_greeting_closes_stream_without_failure_policy(monkeypatch):
    from src.core.models import CallSession
    tts = _HangingTTS()
    engine = _failure_test_engine(monkeypatch, tts)
    session = CallSession(call_id="cancelled-greeting", caller_channel_id="cancelled-greeting")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    task = asyncio.create_task(engine._pipeline_runner(session.call_id))
    await asyncio.wait_for(tts.started.wait(), timeout=1)
    task.cancel()
    await asyncio.wait_for(task, timeout=1)
    assert engine.streaming_playback_manager.active is False
    assert engine.streaming_playback_manager.queue is None
    engine._handle_provider_start_failure.assert_not_awaited()
    engine._no_input_mark_ready.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_backpressured_greeting_closes_generator_and_queue(monkeypatch):
    from src.core.models import CallSession

    class FastTTS(TTSComponent):
        closed = False

        async def synthesize(self, *args):
            try:
                for _ in range(400):
                    yield b"audio"
            finally:
                self.closed = True

    tts = FastTTS()
    engine = _failure_test_engine(monkeypatch, tts)
    session = CallSession(call_id="full-greeting", caller_channel_id="full-greeting")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    task = asyncio.create_task(engine._pipeline_runner(session.call_id))
    for _ in range(100):
        queue = engine.streaming_playback_manager.queue
        if queue is not None and queue.full():
            break
        await asyncio.sleep(0.01)
    assert queue.full()
    task.cancel()
    await asyncio.wait_for(task, timeout=1)
    assert tts.closed
    assert not engine.streaming_playback_manager.active
    assert None in list(queue._queue)
    engine._handle_provider_start_failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("options,segmented", [
    ({}, True), ({"chunk_ms": 160}, False),
    ({"chunk_ms": 160, "utterance_buffering": True}, True),
    ({"utterance_buffering": False}, False),
])
async def test_rest_stt_utterance_buffering_preserves_explicit_chunk_contract(monkeypatch, options, segmented):
    import struct
    from src.core.models import CallSession

    class RESTSTT(_StubSTT):
        requires_utterance_buffer = True

        def __init__(self):
            self.uploads = asyncio.Queue()

        async def transcribe(self, call_id, audio, sample_rate, options):
            await self.uploads.put(audio)
            return ""

    engine = _failure_test_engine(monkeypatch, _SilentTTS())
    engine.config.llm.initial_greeting = ""
    stt = RESTSTT()
    resolution = _StubResolution(stt_adapter=stt, stt_options=options)
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args: resolution)
    engine.pipeline_orchestrator._started = True
    session = CallSession(call_id="rest-turn", caller_channel_id="rest-turn")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    queue = engine._pipeline_queues[session.call_id]
    speech = struct.pack("<h", 2000) * 16000
    silence = b"\0\0" * 9600
    for offset in range(0, len(speech + silence), 640):
        await queue.put((speech + silence)[offset:offset + 640])
    upload = await asyncio.wait_for(stt.uploads.get(), timeout=1)
    assert len(upload) == (len(speech + silence) if segmented else 5120)
    assert engine._no_input_mark_ready.await_count == 1
    await queue.put(None)
    await asyncio.wait_for(engine._pipeline_tasks[session.call_id], timeout=1)


class _StreamingSentenceLLM(LLMComponent):
    supports_streaming = True

    async def generate(self, call_id, transcript, context, options):
        return "This response is streamed."

    async def generate_stream(self, call_id, transcript, context, options):
        yield "This response is streamed. "


class _ClosableStreamingTTS(TTSComponent):
    supports_text_stream = True

    def __init__(self):
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def synthesize(self, call_id, text, options):
        if False:
            yield b""

    async def synthesize_stream(self, call_id, text_chunks, options):
        try:
            async for fragment in text_chunks:
                if fragment:
                    self.started.set()
                    await asyncio.Event().wait()
            if False:
                yield b""
        finally:
            self.closed.set()


class _StreamOwnershipStub:
    def __init__(self, stream_id="stream-1"):
        self.stream_id = stream_id
        self.active = True

    def is_stream_active(self, call_id, stream_id=None):
        return self.active and stream_id == self.stream_id


class _DrainingStreamingStub(_StreamOwnershipStub):
    def __init__(self):
        super().__init__("tool-stream")
        self.start_args = None
        self.queue = None
        self.drained = []

    async def start_streaming_playback(self, call_id, queue, **kwargs):
        self.start_args = (call_id, kwargs)
        self.queue = queue
        return self.stream_id

    async def stop_streaming_playback(self, call_id, *, drain=False):
        assert call_id == "call-tool"
        if drain:
            while True:
                chunk = await self.queue.get()
                if chunk is None:
                    break
                self.drained.append(chunk)
        self.active = False
        return True


class _PCM16TTS:
    downstream_mode_override = "auto"

    async def synthesize(self, call_id, text, options):
        assert (call_id, text) == ("call-tool", "Available slots")
        yield b"pcm16-a"
        yield b"pcm16-b"


@pytest.mark.asyncio
async def test_pipeline_stream_put_exits_when_barge_in_stops_full_queue():
    engine = Engine.__new__(Engine)
    manager = _StreamOwnershipStub()
    engine.streaming_playback_manager = manager
    queue = asyncio.Queue(maxsize=1)
    queue.put_nowait(b"already-full")

    async def stop_stream():
        await asyncio.sleep(0.05)
        manager.active = False

    stopper = asyncio.create_task(stop_stream())
    with pytest.raises(_PipelinePlaybackInterrupted):
        await asyncio.wait_for(
            engine._put_pipeline_stream_chunk(
                "call-deadlock", "stream-1", queue, b"blocked", wait_slice_sec=0.02
            ),
            timeout=0.5,
        )
    await stopper


@pytest.mark.asyncio
async def test_pipeline_stream_put_rejects_replaced_stream_owner():
    engine = Engine.__new__(Engine)
    engine.streaming_playback_manager = _StreamOwnershipStub(stream_id="new-stream")
    queue = asyncio.Queue(maxsize=1)

    with pytest.raises(_PipelinePlaybackInterrupted):
        await engine._put_pipeline_stream_chunk(
            "call-replaced", "old-stream", queue, b"stale"
        )
    assert queue.empty()


@pytest.mark.asyncio
async def test_pipeline_stream_put_allows_healthy_consumer():
    engine = Engine.__new__(Engine)
    engine.streaming_playback_manager = _StreamOwnershipStub()
    queue = asyncio.Queue(maxsize=1)

    await engine._put_pipeline_stream_chunk(
        "call-healthy", "stream-1", queue, b"audio"
    )
    assert await queue.get() == b"audio"


@pytest.mark.asyncio
async def test_pipeline_tool_continuation_uses_negotiated_stream_and_drains():
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(downstream_mode="stream")
    manager = _DrainingStreamingStub()
    engine.streaming_playback_manager = manager
    pipeline = SimpleNamespace(
        tts_adapter=_PCM16TTS(),
        tts_options={"format": {"encoding": "linear16", "sample_rate_hz": 16000}},
    )

    stream_id = await engine._stream_pipeline_tts_text(
        "call-tool",
        SimpleNamespace(),
        pipeline,
        "Available slots",
    )

    assert stream_id == "tool-stream"
    assert manager.start_args == (
        "call-tool",
        {
            "playback_type": "pipeline-tts",
            "source_encoding": "linear16",
            "source_sample_rate": 16000,
            "reuse_existing": False,
            "source_owner_check": None,
        },
    )
    assert manager.drained == [b"pcm16-a", b"pcm16-b"]
    assert engine._pipeline_tts_uses_streaming(pipeline) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk", [b"stale-audio", None])
async def test_pipeline_stream_put_rechecks_turn_before_a_full_queue_accepts_audio(chunk):
    engine = Engine.__new__(Engine)
    engine.streaming_playback_manager = _StreamOwnershipStub()
    blocked = asyncio.Event()

    class FullQueue(asyncio.Queue):
        def put_nowait(self, value):
            try:
                return super().put_nowait(value)
            except asyncio.QueueFull:
                blocked.set()
                raise

    queue = FullQueue(maxsize=1)
    queue.put_nowait(b"previous-audio")
    current = True
    put = asyncio.create_task(engine._put_pipeline_stream_chunk(
        "call-tool", "stream-1", queue, chunk, owner_check=lambda: current,
    ))
    await asyncio.wait_for(blocked.wait(), timeout=0.5)
    current = False
    assert queue.get_nowait() == b"previous-audio"
    with pytest.raises(_PipelinePlaybackInterrupted):
        await asyncio.wait_for(put, timeout=0.5)
    assert queue.empty()


@pytest.mark.asyncio
async def test_pipeline_continuation_drains_previous_source_before_recording_new_audio(monkeypatch):
    from src.core.models import CallSession
    from src.core.session_store import SessionStore
    from src.core.streaming_playback_manager import StreamingPlaybackManager

    store = SessionStore()
    session = CallSession(call_id="call-tool", caller_channel_id="call-tool")
    await store.upsert_call(session)
    manager = StreamingPlaybackManager(store, SimpleNamespace(), streaming_config={})

    class PendingTask:
        def done(self):
            return False

    def fake_create_task(coroutine):
        coroutine.close()
        return PendingTask()

    monkeypatch.setattr(asyncio, "create_task", fake_create_task)
    previous_queue = asyncio.Queue()
    previous_queue.put_nowait(b"caller-turn-audio")
    manager.active_streams[session.call_id] = {
        "stream_id": "previous-stream", "streaming_task": PendingTask(),
        "audio_source_queue": previous_queue,
    }
    drained = []

    def finish_previous():
        manager._cleanup_in_progress.add(session.call_id)
        manager.active_streams.pop(session.call_id)
        drained.append(("previous-stream", [previous_queue.get_nowait()]))
        asyncio.get_running_loop().call_later(0.02, manager._cleanup_in_progress.discard, session.call_id)

    asyncio.get_running_loop().call_soon(finish_previous)

    async def stop(call_id, *, drain=False):
        assert drain
        info = manager.active_streams.pop(call_id)
        source = info["audio_source_queue"]
        drained.append((info["stream_id"], list(source._queue)))
        while not source.empty():
            source.get_nowait()
        return True

    monkeypatch.setattr(manager, "stop_streaming_playback", stop)
    engine = Engine.__new__(Engine)
    engine.streaming_playback_manager = manager
    recorded = []

    async def record():
        info = manager.active_streams[session.call_id]
        assert session.call_id not in manager._cleanup_in_progress
        assert info["audio_source_queue"] is not previous_queue
        assert info["audio_source_queue"].qsize() == 1
        assert drained == [("previous-stream", [b"caller-turn-audio"])]
        recorded.append(True)

    stream_id = await engine._stream_pipeline_tts_text(
        session.call_id, session,
        SimpleNamespace(tts_adapter=_PCM16TTS(), tts_options={}),
        "Available slots", owner_check=lambda: True, on_first_chunk=record,
    )
    assert stream_id != "previous-stream"
    assert recorded == [True]
    assert drained[-1] == (stream_id, [b"pcm16-a", b"pcm16-b", None])


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["turn", "replacement"])
async def test_fresh_pipeline_source_does_not_touch_stream_after_owner_changes(monkeypatch, changed):
    from src.core.streaming_playback_manager import StreamingPlaybackManager

    manager = StreamingPlaybackManager(SimpleNamespace(), SimpleNamespace(), streaming_config={})
    previous = {"stream_id": "previous", "streaming_task": SimpleNamespace(done=lambda: False),
                "audio_source_queue": asyncio.Queue()}
    replacement = dict(previous, stream_id="replacement")
    manager.active_streams["call-tool"] = previous
    stop = AsyncMock()
    monkeypatch.setattr(manager, "stop_streaming_playback", stop)
    current = True

    def change_owner():
        nonlocal current
        if changed == "turn":
            current = False
        else:
            manager.active_streams["call-tool"] = replacement

    is_active = manager.is_stream_active

    def observe_previous(call_id, stream_id=None):
        active = is_active(call_id, stream_id)
        if manager.active_streams.get(call_id) is previous:
            asyncio.get_running_loop().call_soon(change_owner)
        return active

    monkeypatch.setattr(manager, "is_stream_active", observe_previous)
    result = await asyncio.wait_for(manager.start_streaming_playback(
        "call-tool", asyncio.Queue(), reuse_existing=False, source_owner_check=lambda: current,
    ), timeout=0.5)
    assert result is None
    assert manager.active_streams["call-tool"] is (previous if changed == "turn" else replacement)
    stop.assert_not_awaited()


@pytest.mark.asyncio
async def test_fresh_pipeline_source_refuses_unsettled_cleanup_without_retrying_forever(monkeypatch):
    from src.core.streaming_playback_manager import StreamingPlaybackManager

    manager = StreamingPlaybackManager(SimpleNamespace(), SimpleNamespace(), streaming_config={})
    previous = {"stream_id": "previous", "streaming_task": SimpleNamespace(done=lambda: True),
                "audio_source_queue": asyncio.Queue()}
    manager.active_streams["call-tool"] = previous
    cleanup = AsyncMock()
    monkeypatch.setattr(manager, "_cleanup_stream", cleanup)
    result = await asyncio.wait_for(manager.start_streaming_playback(
        "call-tool", asyncio.Queue(), reuse_existing=False,
    ), timeout=0.5)
    assert result is None
    cleanup.assert_awaited_once_with("call-tool", "previous")
    assert manager.active_streams["call-tool"] is previous


def test_pipeline_terminal_fallback_matches_first_live_farewell():
    assert Engine._is_pipeline_farewell_without_tool(
        "Okay, never mind. That's all. Thank you.",
        "Thanks for calling! If you're in the US or Canada, you'll get a text with helpful links in just a moment. Have a great day!",
        normalize_hangup_policy({}),
    )


def test_pipeline_terminal_fallback_rejects_casual_mid_call_thanks():
    assert not Engine._is_pipeline_farewell_without_tool(
        "Thanks, now explain Local Hybrid pricing.",
        "You're welcome. Local Hybrid costs about two tenths of a cent per minute.",
        normalize_hangup_policy({}),
    )


def test_pipeline_terminal_fallback_requires_assistant_farewell():
    assert not Engine._is_pipeline_farewell_without_tool(
        "That's all.",
        "Is there anything else you'd like to know?",
        normalize_hangup_policy({}),
    )


@pytest.mark.parametrize(
    "user_text, expected_hangup",
    [
        ("Can you hand off to a real person?", False),
        ("I was on hold and the call dropped", False),
        ("Please leave a message and call me back", False),
        ("Please end the call now.", True),
        ("Please and the call now.", True),
        ("Okay, hand up the call.", True),
    ],
)
def test_pipeline_terminal_fallback_requires_caller_command(user_text, expected_hangup):
    assert Engine._is_pipeline_farewell_without_tool(
        user_text, "Thanks for calling!", normalize_hangup_policy({})
    ) is expected_hangup


class _StubResolution:
    def __init__(self, stt_adapter=None, stt_options=None, llm_adapter=None, tts_adapter=None):
        self.pipeline_name = "stub"
        self.stt_key = "stub_stt"
        self.stt_adapter = stt_adapter or _StubSTT()
        self.llm_adapter = llm_adapter or _StubLLM()
        self.tts_adapter = tts_adapter or _StubTTS()
        self.stt_options = stt_options or {}
        self.llm_options = {}
        self.tts_options = {}
        self.prepared = True

    def component_summary(self):
        return {"stt": "stub", "llm": "stub", "tts": "stub"}


@pytest.mark.asyncio
async def test_pipeline_hanging_greeting_stops_connection_audio_after_timeout(monkeypatch):
    """A pipeline TTS generator that never yields cannot ring indefinitely."""
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "hi", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"hanging": {}},
        "active_pipeline": "hanging",
        "audio_transport": "externalmedia",
        "downstream_mode": "file",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    engine._connection_audio_handoff_timeout_seconds = 0.05
    engine.ari_client.stop_playback = AsyncMock(return_value=True)
    hanging_tts = _HangingTTS()
    resolution = _StubResolution(tts_adapter=hanging_tts)
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    from src.core.models import CallSession

    call_id = "call-hanging-greeting"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "hanging"
    session.connection_audio_playback_id = "connection-audio-hanging"
    session.connection_audio_media_uri = "tone:ring"
    await engine.session_store.upsert_call(session)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(hanging_tts.started.wait(), timeout=2)
    for _ in range(20):
        if session.connection_audio_playback_id is None:
            break
        await asyncio.sleep(0.01)

    engine.ari_client.stop_playback.assert_awaited_once_with(
        "connection-audio-hanging"
    )
    assert session.connection_audio_playback_id is None
    await engine._cleanup_call(call_id)


@pytest.mark.asyncio
async def test_pipeline_greeting_is_not_synthesized_after_cleanup_gate(monkeypatch):
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {
            "initial_greeting": "hello",
            "prompt": "You are helpful",
            "model": "gpt-4o",
        },
        "pipelines": {"gated": {}},
        "active_pipeline": "gated",
        "audio_transport": "audiosocket",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    tts = _RecordingTTS()
    resolution = _StubResolution(tts_adapter=tts)
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    original_gate = engine._pipeline_output_allowed

    def gate(call_id, session, *, stage):
        if stage == "greeting-start":
            session.cleanup_in_progress = True
        return original_gate(call_id, session, stage=stage)

    monkeypatch.setattr(engine, "_pipeline_output_allowed", gate)

    from src.core.models import CallSession

    call_id = "call-greeting-cleanup-gate"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "gated"
    await engine.session_store.upsert_call(session)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.sleep(0.05)

    assert not tts.started.is_set()
    await engine._cleanup_call(call_id)


@pytest.mark.asyncio
async def test_pipeline_runner_lifecycle(monkeypatch):
    # Minimal AppConfig, orchestrator presence is enough; we will stub its output
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "ai-voice-agent"},
        "llm": {"initial_greeting": "hi", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"local_only": {}},
        "active_pipeline": "local_only",
        "audio_transport": "externalmedia",
    }
    app_config = AppConfig(**config_data)

    engine = Engine(app_config)
    engine.pipeline_orchestrator._started = True

    # Stub orchestrator to return a fake resolution with in-memory adapters
    resolution = _StubResolution()

    def fake_get_pipeline(call_id, pipeline_name=None):
        return resolution

    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", fake_get_pipeline)

    # Register a fake session
    from src.core.models import CallSession
    call_id = "call-abc"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "local_only"
    captured_registry = object()
    session.tool_runtime_registry = captured_registry
    await engine.session_store.upsert_call(session)

    # Start pipeline runner explicitly
    await engine._ensure_pipeline_runner(session, forced=True)

    assert call_id in engine._pipeline_tasks
    assert call_id in engine._pipeline_queues
    for _ in range(20):
        if getattr(resolution.llm_adapter, "_call_tool_registry", None) is not None:
            break
        await asyncio.sleep(0.01)
    assert resolution.llm_adapter.tool_registry_or(None) is captured_registry

    # Feed some audio and then cleanup
    q = engine._pipeline_queues[call_id]
    await q.put(b"\x00\x00" * 512)  # short chunk; runner will batch and continue

    await engine._cleanup_call(call_id)

    # Runner should be cancelled and queues/flags cleared
    assert call_id not in engine._pipeline_tasks
    assert call_id not in engine._pipeline_queues
    assert call_id not in engine._pipeline_forced


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["transcript_tool", "search_knowledge"])
async def test_pipeline_tool_only_turn_keeps_persisted_history_transcript_only(monkeypatch, tmp_path, tool_name):
    from unittest.mock import Mock
    from src.engine import logger

    log_info = Mock(wraps=logger.info)
    monkeypatch.setattr(logger, "info", log_info)
    private = "The private chartreuse pickup receipt is inside the desk."
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"tool_only": {}},
        "active_pipeline": "tool_only",
        "audio_transport": "audiosocket",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    answer = private if tool_name == "search_knowledge" else "Done"
    llm = _ToolOnlyThenTextLLM(tool_name, {"query": "chartreuse pickup"} if tool_name == "search_knowledge" else {}, answer)
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=_SilentTTS(),
    )
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *args, **kwargs: SimpleNamespace(
            prompt=None,
            greeting=None,
            tools=[tool_name],
            in_call_http_tools={},
            disable_global_in_call_tools=[],
        ),
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)

    from src.core.models import CallSession

    call_id = "call-tool-only-history"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "tool_only"
    session.context_name = "tool-context"
    session.allowed_tools = [tool_name]
    registry = ToolRegistry.isolated()
    if tool_name == "search_knowledge":
        from src.knowledge.fts import FTSBackend
        from src.knowledge.passages import split
        from src.knowledge.vault import layout, read_note
        from src.tools.business.search_knowledge import SearchKnowledgeTool

        paths = layout(data_dir=tmp_path)
        (paths.vault / "Desk").mkdir(parents=True)
        (paths.vault / "Desk" / "Hours.md").write_text("# Hours\n" + private)
        note = read_note("Desk/Hours.md", data_dir=tmp_path)
        FTSBackend(paths.index).index_note(note, split(note))
        registry.register_instance(SearchKnowledgeTool(["Desk"], data_dir=tmp_path))
    else:
        registry.register_instance(_TranscriptTool())
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("please run the tool")
    await asyncio.wait_for(llm.completed.wait(), timeout=2)

    assert [entry["role"] for entry in session.conversation_history] == ["user", "assistant"]
    assert session.conversation_history[0]["content"] == "please run the tool"
    assert session.conversation_history[1]["content"] == answer
    assert all(entry.get("content") != "(tool execution)" for entry in session.conversation_history)
    assert all("tool_calls" not in entry and "tool_call_id" not in entry for entry in session.conversation_history)
    assert session.tool_calls[0]["tool_call_id"] == "pipeline-tool-1"

    await engine._cleanup_call(call_id)
    assert private not in str(log_info.call_args_list)
    logged = next(c.kwargs for c in log_info.call_args_list if c.args == ("Tool execution result",))
    assert logged["tool"] == tool_name and logged["status"] == "success"
    assert logged["result_fields"] > 0
    if tool_name == "search_knowledge":
        assert logged["passages"] == 1


@pytest.mark.asyncio
async def test_pipeline_turn_rehydrates_history_after_external_timeout_apology(monkeypatch):
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"history_sync": {}},
        "active_pipeline": "history_sync",
        "audio_transport": "audiosocket",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _HistoryRecordingLLM()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=_SilentTTS(),
    )
    resolution.llm_options = {"aggregation_timeout_sec": 0.01}
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)

    from src.core.models import CallSession

    call_id = "call-pipeline-history-sync"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "history_sync"
    await engine.session_store.upsert_call(session)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("please transfer me")
    assert await asyncio.wait_for(llm.calls.get(), timeout=2) == 1
    for _ in range(100):
        current = await engine.session_store.get_by_call_id(call_id)
        if any(
            item.get("content") == "Transferring you now."
            for item in current.conversation_history
        ):
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("first pipeline turn was not persisted")

    current.conversation_history.append(
        {
            "role": "assistant",
            "content": "I'm sorry, I couldn't complete that transfer.",
            "event": "no_input_deferred_transfer_timeout",
        }
    )
    await engine.session_store.upsert_call(current)

    await stt.results.put("what happened")
    assert await asyncio.wait_for(llm.calls.get(), timeout=2) == 2

    assert llm.contexts[1][-1]["content"] == (
        "I'm sorry, I couldn't complete that transfer."
    )
    await engine._cleanup_call(call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_mode", ["record", "canonicalize"])
async def test_disallowed_follow_up_tool_stays_blocked_when_guardrail_bookkeeping_fails(
    monkeypatch,
    failure_mode,
):
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"guarded": {}},
        "active_pipeline": "guarded",
        "audio_transport": "audiosocket",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _AllowedThenDisallowedToolLLM()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=_SilentTTS(),
    )
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *args, **kwargs: SimpleNamespace(
            prompt=None,
            greeting=None,
            tools=["transcript_tool"],
            in_call_http_tools={},
            disable_global_in_call_tools=[],
        ),
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)

    from src.core.models import CallSession

    call_id = f"call-follow-up-guard-{failure_mode}"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "guarded"
    session.context_name = "tool-context"
    session.allowed_tools = ["transcript_tool"]
    registry = ToolRegistry.isolated()
    registry.register_instance(_TranscriptTool())
    rejected_tool = _ExecutionProbeTool()
    registry.register_instance(rejected_tool)
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)

    failure_seen = asyncio.Event()

    async def record_tool_result(**kwargs):
        if kwargs.get("result", {}).get("status") == "blocked":
            failure_seen.set()
            if failure_mode == "record":
                raise RuntimeError("audit recording unavailable")
        return None

    monkeypatch.setattr("src.engine.record_in_call_tool_result", record_tool_result)

    if failure_mode == "canonicalize":
        canonicalize = registry.canonicalize_tool_name

        def fail_for_rejected_tool(name):
            if name == "disallowed_tool":
                failure_seen.set()
                raise RuntimeError("canonicalization unavailable")
            return canonicalize(name)

        monkeypatch.setattr(registry, "canonicalize_tool_name", fail_for_rejected_tool)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("run the allowed tool")
    await asyncio.wait_for(failure_seen.wait(), timeout=2)
    await asyncio.sleep(0.05)

    executed = rejected_tool.executed.is_set()
    await engine._cleanup_call(call_id)
    assert not executed


@pytest.mark.asyncio
async def test_cleanup_cancels_inflight_pipeline_turn_before_bridge_teardown(monkeypatch):
    """A late LLM result must not create playback after call cleanup starts."""
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"streaming": {}},
        "active_pipeline": "streaming",
        "audio_transport": "audiosocket",
        "downstream_mode": "stream",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _BlockingLLM()
    tts = _RecordingTTS()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=tts,
    )
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )

    from src.core.models import CallSession

    call_id = "call-cleanup-inflight-llm"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "streaming"
    session.bridge_id = "bridge-cleanup-race"
    await engine.session_store.upsert_call(session)
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("goodbye this is final")
    await asyncio.wait_for(llm.started.wait(), timeout=2)

    async def release_llm_during_bridge_teardown(_bridge_id):
        llm.release.set()
        await asyncio.sleep(0.05)
        return True

    engine.ari_client.destroy_bridge = AsyncMock(side_effect=release_llm_during_bridge_teardown)
    engine.streaming_playback_manager.start_streaming_playback = AsyncMock(
        return_value="late-stream"
    )

    await engine._cleanup_call(call_id)

    assert llm.cancelled.is_set()
    assert not tts.started.is_set()
    engine.streaming_playback_manager.start_streaming_playback.assert_not_awaited()
    assert call_id not in engine._pipeline_tasks


@pytest.mark.asyncio
async def test_cleanup_closes_turn_scoped_tts_text_stream(monkeypatch):
    """Barge-in/call cleanup must not leave a realtime TTS session running."""
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"streaming": {}},
        "active_pipeline": "streaming",
        "audio_transport": "audiosocket",
        "downstream_mode": "stream",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    tts = _ClosableStreamingTTS()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=_StreamingSentenceLLM(),
        tts_adapter=tts,
    )
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.streaming_playback_manager.start_streaming_playback = AsyncMock(
        return_value="tts-stream"
    )
    engine.streaming_playback_manager.stop_streaming_playback = AsyncMock(
        return_value=True
    )

    from src.core.models import CallSession

    call_id = "call-cleanup-realtime-tts"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "streaming"
    await engine.session_store.upsert_call(session)

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("please explain")
    await asyncio.wait_for(tts.started.wait(), timeout=2)

    await engine._cleanup_call(call_id)

    assert tts.closed.is_set()
    assert call_id not in engine._pipeline_tasks


@pytest.mark.asyncio
async def test_cleanup_suppresses_output_from_cancellation_resistant_llm(monkeypatch):
    """A provider result that survives cancellation must still fail closed."""
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {
            "host": "127.0.0.1",
            "port": 8088,
            "username": "u",
            "password": "p",
            "app_name": "ai-voice-agent",
        },
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"streaming": {}},
        "active_pipeline": "streaming",
        "audio_transport": "audiosocket",
        "downstream_mode": "stream",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _CancellationResistantLLM()
    tts = _RecordingTTS()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=tts,
    )
    monkeypatch.setattr(
        engine.pipeline_orchestrator,
        "get_pipeline",
        lambda *args, **kwargs: resolution,
    )

    from src.core.models import CallSession

    call_id = "call-cleanup-resistant-llm"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "streaming"
    await engine.session_store.upsert_call(session)
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    engine.streaming_playback_manager.start_streaming_playback = AsyncMock(
        return_value="late-stream"
    )

    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    await stt.results.put("explain the project in detail")
    await asyncio.wait_for(llm.started.wait(), timeout=2)

    cleanup_task = asyncio.create_task(engine._cleanup_call(call_id))
    for _ in range(100):
        if session.cleanup_in_progress:
            break
        await asyncio.sleep(0.01)
    assert session.cleanup_in_progress is True
    # Return the provider result only after cleanup has acquired ownership.
    # Whether cancellation has propagated yet is intentionally irrelevant.
    llm.release.set()
    await asyncio.wait_for(cleanup_task, timeout=3)

    assert not tts.started.is_set()
    engine.streaming_playback_manager.start_streaming_playback.assert_not_awaited()
    assert call_id not in engine._pipeline_tasks


@pytest.mark.asyncio
async def test_pipeline_runner_uses_canonical_streaming_stt_audio_contract(monkeypatch):
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "ai-voice-agent"},
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"streaming": {}},
        "active_pipeline": "streaming",
        "audio_transport": "externalmedia",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _StreamingStubSTT()
    configured_options = {
        "streaming": True,
        "chunk_ms": 80,
        "stream_format": "pcm16_8k",
        "sample_rate": 8000,
        "encoding": "mulaw",
    }
    resolution = _StubResolution(stt_adapter=stt, stt_options=configured_options)
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args, **kwargs: resolution)

    from src.core.models import CallSession
    call_id = "call-streaming-format"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "streaming"
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)

    await asyncio.wait_for(stt.started.wait(), timeout=2)
    assert stt.open_options["stream_format"] == "pcm16_16k"
    assert stt.open_options["sample_rate"] == 16000
    assert stt.open_options["encoding"] == "linear16"
    assert stt.start_options == stt.open_options
    assert stt.start_format == (16000, "pcm16_16k")
    assert configured_options["stream_format"] == "pcm16_8k"  # Stored config was not mutated.

    await engine._pipeline_queues[call_id].put(b"\x00\x00" * 1280)  # 80 ms at 16 kHz PCM16.
    await asyncio.wait_for(stt.audio_sent.wait(), timeout=2)
    assert stt.sent[0][1] == "pcm16_16k"
    assert len(stt.sent[0][0]) == 2560

    await engine._cleanup_call(call_id)


@pytest.mark.asyncio
async def test_pipeline_dialog_consumer_restarts_after_unexpected_exit(monkeypatch):
    config_data = {
        "default_provider": "local",
        "providers": {"local": {"enabled": True}},
        "asterisk": {"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "ai-voice-agent"},
        "llm": {"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        "pipelines": {"streaming": {}},
        "active_pipeline": "streaming",
        "audio_transport": "externalmedia",
    }
    engine = Engine(AppConfig(**config_data))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _RecordingLLM()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
    )
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args, **kwargs: resolution)

    activity_calls = 0

    async def fail_first_activity(*_args, **_kwargs):
        nonlocal activity_calls
        activity_calls += 1
        if activity_calls == 1:
            raise RuntimeError("transient dialog failure")

    monkeypatch.setattr(engine, "_no_input_note_activity", fail_first_activity)

    from src.core.models import CallSession
    call_id = "call-dialog-restart"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "streaming"
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)

    await stt.results.put("first turn crashes consumer")
    await stt.results.put("second turn survives")
    await asyncio.wait_for(llm.called.wait(), timeout=2)

    assert llm.transcripts == ["second turn survives"]
    await engine._cleanup_call(call_id)


@pytest.mark.asyncio
async def test_pipeline_farewell_without_tool_waits_for_audio_drain(monkeypatch):
    from src.core.models import CallSession

    class FarewellLLM(LLMComponent):
        async def generate(self, call_id, transcript, context, options):
            return "Thank you for calling. Goodbye!"

    engine = Engine(AppConfig(
        default_provider="local",
        providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "username": "u", "password": "p"},
        llm={"initial_greeting": "", "prompt": "You are helpful"},
        pipelines={"farewell": {}},
        active_pipeline="farewell",
        audio_transport="audiosocket",
        downstream_mode="file",
        farewell_hangup_delay_sec=300,
    ))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=FarewellLLM(),
    )
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args, **kwargs: resolution)
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    engine.playback_manager.play_audio = AsyncMock(return_value="farewell-playback")
    drain_started = asyncio.Event()
    drain_release = asyncio.Event()
    hung_up = asyncio.Event()

    async def drain(call_id, **kwargs):
        assert kwargs["reason"] == "pipeline_farewell_without_tool"
        drain_started.set()
        await drain_release.wait()
        return True

    async def hangup(channel_id):
        assert channel_id == "pipeline-no-tool-farewell"
        hung_up.set()
        return True

    monkeypatch.setattr(engine, "_wait_for_call_audio_drain", drain)
    engine.ari_client.hangup_channel.side_effect = hangup
    session = CallSession(call_id="pipeline-no-tool-farewell", caller_channel_id="pipeline-no-tool-farewell")
    session.pipeline_name = "farewell"
    await engine.session_store.upsert_call(session)
    try:
        await engine._ensure_pipeline_runner(session, forced=True)
        await asyncio.wait_for(stt.started.wait(), timeout=2)
        await stt.results.put("That's all. Goodbye.")
        await asyncio.wait_for(drain_started.wait(), timeout=2)
        engine.playback_manager.play_audio.assert_awaited_once()
        engine.ari_client.hangup_channel.assert_not_awaited()
        drain_release.set()
        await asyncio.wait_for(hung_up.wait(), timeout=2)
        engine.ari_client.hangup_channel.assert_awaited_once()
        assert session.call_outcome == "agent_hangup"
    finally:
        drain_release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_pipeline_open_receives_calendar_policy_from_call_snapshot_without_rewriting_saved_prompt(
    monkeypatch, allowed
):
    from src.tools.business.microsoft_calendar import MicrosoftCalendarTool
    from src.core.models import CallSession

    saved_prompt = (
        "Existing agent instructions: keep our qualification and transfer procedure."
    )
    cfg = AppConfig(
        **{
            "default_provider": "local",
            "providers": {"local": {"enabled": True}},
            "asterisk": {
                "host": "127.0.0.1",
                "port": 8088,
                "username": "synthetic",
                "password": "synthetic",
                "app_name": "test",
            },
            "llm": {"prompt": saved_prompt, "initial_greeting": ""},
            "pipelines": {"synthetic": {}},
            "active_pipeline": "synthetic",
            "audio_transport": "externalmedia",
        }
    )
    engine = Engine(cfg)
    registry = ToolRegistry.isolated()
    registry.register_instance(MicrosoftCalendarTool())
    registry.get_tools_for_context = lambda *args, **kwargs: (
        [registry.get("microsoft_calendar")] if allowed else []
    )
    scoped = {
        "tools": {
            "microsoft_calendar": {
                "invitations_enabled": False,
                "enforce_booking_limits": False,
                "selected_accounts": ["allowed"],
                "accounts": {
                    "allowed": {"timezone": "America/Phoenix"},
                    "unselected": {"timezone": "Europe/London"},
                },
            }
        }
    }
    # A different live generation must not affect the prompt of this call.
    engine.config.tools = {"microsoft_calendar": {"invitations_enabled": True}}
    monkeypatch.setattr(engine, "_tool_config_for_session", lambda session: scoped)
    monkeypatch.setattr(engine, "_tool_registry_for_session", lambda session: registry)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *args: SimpleNamespace(
            prompt=saved_prompt,
            tools=["microsoft_calendar"],
            disable_global_in_call_tools=[],
            greeting="",
        ),
    )

    class CapturingLLM(_StubLLM):
        def __init__(self):
            self.options = None

        async def open_call(self, call_id, options):
            self.options = dict(options)
            raise asyncio.CancelledError()  # Stop after capture, before audio/network/tool execution.

    llm = CapturingLLM()
    resolution = _StubResolution(llm_adapter=llm)
    monkeypatch.setattr(
        engine.pipeline_orchestrator, "get_pipeline", lambda *args: resolution
    )
    session = CallSession(
        call_id="synthetic-upgrade-pipeline", caller_channel_id="synthetic-channel"
    )
    session.context_name = "existing-agent"
    session.pipeline_name = "synthetic"
    await engine.session_store.upsert_call(session)
    try:
        await engine._pipeline_runner(session.call_id)
    except asyncio.CancelledError:
        pass
    assert llm.options is not None
    prompt = llm.options["system_prompt"]
    assert prompt.startswith(saved_prompt)
    assert cfg.llm.prompt == saved_prompt
    if allowed:
        assert "Microsoft Calendar booking rules:" in prompt
        assert "invitations are disabled" in prompt
        assert "enforcement is disabled" in prompt
        assert "America/Phoenix" in prompt and "Europe/London" not in prompt
        assert "reschedule_event" in prompt and "cancellation_confirmed=true" in prompt
        assert prompt.count("Microsoft Calendar booking rules:") == 1
    else:
        assert "Microsoft Calendar booking rules:" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation,cleanup", [(False, False), (True, False), (False, True)])
async def test_google_truncation_uses_guarded_call_tts(monkeypatch, continuation, cleanup):
    from src.core.models import CallSession
    from src.pipelines.google import GoogleGenerationIncompleteError

    engine = Engine(AppConfig(
        default_provider="local", providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "username": "u", "password": "p"},
        llm={"initial_greeting": "", "prompt": "Be helpful"},
        pipelines={"truncation": {}}, active_pipeline="truncation",
        audio_transport="audiosocket", downstream_mode="file",
    ))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    raised = asyncio.Event()
    spoken = asyncio.Queue()
    calls = []
    call_id = f"truncated-call-{continuation}-{cleanup}"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "truncation"
    session.context_name = "tool-context"
    registry = ToolRegistry.isolated()
    registry.register_instance(_TranscriptTool())
    session.tool_runtime_registry = registry
    session.allowed_tools = ["transcript_tool"]

    class TruncatingLLM(_ToolOnlyThenTextLLM):
        async def generate(self, call_id, transcript, context, options):
            calls.append(transcript)
            if continuation and len(calls) == 1:
                return await super().generate(call_id, transcript, context, options)
            if cleanup:
                session.cleanup_in_progress = True
            raised.set()
            raise GoogleGenerationIncompleteError("Google generation stopped at MAX_TOKENS")

    class CaptureTTS(TTSComponent):
        async def synthesize(self, call_id, text, options):
            spoken.put_nowait(text)
            yield b"ulaw-bytes"

    resolution = _StubResolution(stt_adapter=stt, stt_options={"streaming": True}, llm_adapter=TruncatingLLM(), tts_adapter=CaptureTTS())
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *a, **k: resolution)
    monkeypatch.setattr(engine.transport_orchestrator, "get_context_config", lambda *a, **k: SimpleNamespace(
        prompt=None, greeting=None, tools=["transcript_tool"], in_call_http_tools={}, disable_global_in_call_tools=[],
    ))
    engine.playback_manager.play_audio = AsyncMock(return_value=None)
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    await engine.session_store.upsert_call(session)
    try:
        await engine._ensure_pipeline_runner(session, forced=True)
        await asyncio.wait_for(stt.started.wait(), 2)
        await stt.results.put("Tell me the office hours")
        await asyncio.wait_for(raised.wait(), 2)
        if cleanup:
            # The response handler performs its ownership gate before yielding.
            assert spoken.empty()
            engine.playback_manager.play_audio.assert_not_awaited()
        else:
            text = await asyncio.wait_for(spoken.get(), 2)
            assert text == "I'm sorry, I couldn't complete that response. Could you ask again?"
            assert session.conversation_history[-1]["content"] == text
            engine.playback_manager.play_audio.assert_awaited_once()
        assert len(calls) == (2 if continuation else 1)
    finally:
        session.cleanup_in_progress = False
        await engine._cleanup_call(session.call_id)
    assert session.call_id not in engine._pipeline_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [asyncio.CancelledError, asyncio.TimeoutError, RuntimeError])
async def test_call_truncation_fallback_does_not_swallow_other_failures(error):
    adapter = SimpleNamespace(generate=AsyncMock(side_effect=error()))
    with pytest.raises(error):
        await Engine._generate_pipeline_response(adapter, "call", "hello", {}, {})
    adapter.generate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('followup', [False, True])
@pytest.mark.parametrize('drained', [False, True])
async def test_pipeline_terminal_tool_routes_captured_survey_after_farewell(monkeypatch, tmp_path, followup, drained):
    from tests.test_conversation_completion import config as completion_config
    from src.core.models import CallSession
    from src.tools.telephony.hangup import HangupCallTool
    monkeypatch.setenv('HANDOFF_JOURNAL_PATH', str(tmp_path / 'actions.db'))
    class SurveyLLM(LLMComponent):
        def __init__(self):
            self.calls = 0
        async def generate(self, call_id, transcript, context, options):
            self.calls += 1
            name = 'transcript_tool' if followup and self.calls == 1 else 'hangup_call'
            return LLMResponse(text='', tool_calls=[{'id': f'tool-{self.calls}', 'name': name,
                'parameters': {} if name == 'transcript_tool' else {'next_step': 'survey', 'farewell_message': 'Please stay for the survey.'}}])
    cfg = completion_config()
    engine = Engine(AppConfig(default_provider='local', providers={'local': {'enabled': True}},
        asterisk={'host': '127.0.0.1', 'username': 'u', 'password': 'p'},
        llm={'initial_greeting': '', 'prompt': 'Help'}, tools=cfg['tools'],
        pipelines={'survey': {}}, active_pipeline='survey', audio_transport='audiosocket', downstream_mode='file'))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    resolution = _StubResolution(stt_adapter=stt, stt_options={'streaming': True, 'chunk_ms': 80}, llm_adapter=SurveyLLM())
    monkeypatch.setattr(engine.pipeline_orchestrator, 'get_pipeline', lambda *args, **kw: resolution)
    monkeypatch.setattr(engine.transport_orchestrator, 'get_context_config', lambda *args, **kw: SimpleNamespace(
        prompt=None, greeting=None, tools=['hangup_call', 'transcript_tool'], in_call_http_tools={}, disable_global_in_call_tools=[]))
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.ari_client.hangup_channel = AsyncMock(return_value=True)
    engine.ari_client.dialplan_target_exists = AsyncMock(return_value=True)
    async def play_audio(*args, playback_id=None, **kwargs):
        if drained:
            await engine._on_playback_finished({'playback': {'id': playback_id, 'state': 'done'}})
        return playback_id
    engine.playback_manager.play_audio = AsyncMock(side_effect=play_audio)
    engine.playback_manager.on_playback_finished = AsyncMock()
    engine.playback_manager.wait_for_playback_end = AsyncMock(return_value=True)
    dispatched = asyncio.Event()
    async def redirect(*args, **kwargs):
        assert engine.playback_manager.play_audio.await_count == 1
        dispatched.set()
        return True
    engine.ari_client.continue_in_dialplan = AsyncMock(side_effect=redirect)
    session = CallSession(call_id=f'pipeline-survey-{followup}-{drained}', caller_channel_id='caller')
    session.pipeline_name = 'survey'
    session.context_name = 'survey'
    session.allowed_tools = ['hangup_call', 'transcript_tool']
    session.tool_runtime_config = cfg
    registry = ToolRegistry.isolated()
    registry.register_instance(_TranscriptTool())
    registry.register_instance(HangupCallTool())
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)
    try:
        await engine._ensure_pipeline_runner(session, forced=True)
        await asyncio.wait_for(stt.started.wait(), timeout=2)
        await stt.results.put('Yes, please connect me to the survey.')
        await asyncio.wait_for(dispatched.wait(), timeout=5)
        engine.ari_client.hangup_channel.assert_not_awaited()
        assert session.completion_action['next_step'] == 'survey'
        assert session.completion_action['audio_drained'] is drained
    finally:
        await engine._cleanup_call(session.call_id)


class _SpeakingTool(_TranscriptTool):
    def __init__(self, speak):
        self.speak = speak

    async def execute(self, parameters, context):
        result = {"status": "success", "message": '{"ok": true}'}
        if self.speak is not None:
            result["speak"] = self.speak
        return result


class _TextRecordingTTS(TTSComponent):
    def __init__(self):
        self.texts = []

    async def synthesize(self, call_id, text, options):
        self.texts.append(text)
        if False:
            yield b""


@pytest.mark.asyncio
@pytest.mark.parametrize("speak", ["Your booking is confirmed for 3 pm.", None, "   "])
async def test_pipeline_tool_speak_text_is_said_verbatim_without_continuation(monkeypatch, speak):
    """A tool result carrying "speak" is said as is; the LLM is not asked for a follow-up turn."""
    engine = Engine(AppConfig(
        default_provider="local",
        providers={"local": {"enabled": True}},
        asterisk={"host": "127.0.0.1", "username": "u", "password": "p"},
        llm={"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
        pipelines={"speak": {}},
        active_pipeline="speak",
        audio_transport="audiosocket",
    ))
    engine.pipeline_orchestrator._started = True
    stt = _ResultStreamingStubSTT()
    llm = _ToolOnlyThenTextLLM()
    tts = _TextRecordingTTS()
    resolution = _StubResolution(
        stt_adapter=stt,
        stt_options={"streaming": True, "chunk_ms": 80},
        llm_adapter=llm,
        tts_adapter=tts,
    )
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *args, **kwargs: resolution)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *args, **kwargs: SimpleNamespace(
            prompt=None, greeting=None, tools=["transcript_tool"],
            in_call_http_tools={}, disable_global_in_call_tools=[],
        ),
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)

    from src.core.models import CallSession

    call_id = "call-tool-speak"
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "speak"
    session.context_name = "tool-context"
    session.allowed_tools = ["transcript_tool"]
    registry = ToolRegistry.isolated()
    registry.register_instance(_SpeakingTool(speak))
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)
    try:
        await engine._ensure_pipeline_runner(session, forced=True)
        await asyncio.wait_for(stt.started.wait(), timeout=2)
        await stt.results.put("book me in for three")
        expected = speak.strip() if speak and speak.strip() else "Done"
        for _ in range(200):
            if len(session.conversation_history) >= 2:
                break
            await asyncio.sleep(0.01)
        assert [entry["content"] for entry in session.conversation_history] == ["book me in for three", expected]
        assert llm.calls == (1 if expected != "Done" else 2)
        assert tts.texts == [expected]
    finally:
        await engine._cleanup_call(call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [True, False])
async def test_ringback_handoff_precedes_channel_write(monkeypatch, disconnect):
    from src.core.models import CallSession

    engine = _failure_test_engine(monkeypatch, _StubTTS())
    engine.pipeline_orchestrator._started = True
    engine.config.barge_in.pipeline_talk_detect_enabled = True
    engine.ari_client.stop_playback = AsyncMock(return_value=True)
    session = CallSession(call_id="tone", caller_channel_id="tone")
    session.pipeline_name = "test"
    session.connection_audio_playback_id = "ring"
    await engine.session_store.upsert_call(session)
    release = asyncio.Event()
    started = asyncio.Event()

    async def slow_write(*args):
        started.set()
        await release.wait()
        return True

    engine.ari_client.set_channel_var = AsyncMock(side_effect=slow_write)
    engine._pipeline_runner = AsyncMock()
    await asyncio.wait_for(engine._ensure_pipeline_runner(session), 0.5)
    await engine._pipeline_tasks["tone"]
    engine.ari_client.set_channel_var.assert_not_called()
    await engine._enable_pipeline_talk_detect(session)
    await engine._stop_connection_audio(session, reason="first-pipeline-greeting-audio")
    await asyncio.wait_for(started.wait(), 0.5)
    await engine._enable_pipeline_talk_detect(session)
    engine.ari_client.set_channel_var.assert_awaited_once()
    tasks = list(engine._call_bg_tasks["tone"])
    if disconnect:
        session.cleanup_in_progress = True
    release.set()
    await asyncio.gather(*tasks)
    assert bool(session.vad_state["pipeline_talk_detect"].get("enabled")) is not disconnect
    assert "enabling" not in session.vad_state["pipeline_talk_detect"]


@pytest.mark.asyncio
async def test_pipeline_file_greeting_converts_wideband(monkeypatch):
    from src.core.models import CallSession

    class Wideband(_StubTTS):
        async def synthesize(self, call_id, text, options):
            yield b"\x10\x01" * 1600

    engine = _failure_test_engine(monkeypatch, Wideband())
    engine.config.downstream_mode = "file"
    engine.streaming_playback_manager.cleanup_call = AsyncMock()
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    engine.pipeline_orchestrator._started = True
    resolution = engine.pipeline_orchestrator.get_pipeline("test")
    resolution.tts_options["format"] = {"encoding": "linear16", "sample_rate": 16000}
    played = asyncio.Queue()

    async def play(call_id, audio, kind):
        await played.put((kind, len(audio)))
        return "id"

    engine.playback_manager.play_audio = play
    session = CallSession(call_id="wide", caller_channel_id="wide")
    session.pipeline_name = "test"
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    try:
        assert await asyncio.wait_for(played.get(), 2) == ("pipeline-tts-greeting", 800)
    finally:
        await engine._cleanup_call("wide")
