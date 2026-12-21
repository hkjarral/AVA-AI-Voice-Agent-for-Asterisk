import asyncio
import base64
import json
import wave
from io import BytesIO
from unittest.mock import MagicMock

import aiohttp
import pytest

from src.audio.resampler import convert_pcm16le_to_target_format
from src.config import AppConfig, OpenAIProviderConfig
from src.core.assistant_model import AssistantTurn
from src.pipelines.base import LLMResponse
from src.pipelines.openai import OpenAISTTAdapter, OpenAILLMAdapter, OpenAITTSAdapter
from src.pipelines.orchestrator import PipelineOrchestrator
from src.tools.base import ToolPhase


def _build_app_config() -> AppConfig:
    providers = {
        "openai": {
            "api_key": "test-key",
            "organization": "test-org",
            "project": "test-project",
            "realtime_base_url": "wss://api.openai.com/v1/realtime",
            "chat_base_url": "https://api.openai.com/v1",
            "tts_base_url": "https://api.openai.com/v1/audio/speech",
            "realtime_model": "gpt-realtime",
            "chat_model": "gpt-4o-mini",
            "tts_model": "gpt-4o-mini-tts",
            "voice": "alloy",
            "default_modalities": ["text"],
            "input_encoding": "linear16",
            "input_sample_rate_hz": 8000,
            "target_encoding": "mulaw",
            "target_sample_rate_hz": 8000,
            "chunk_size_ms": 20,
            "response_timeout_sec": 2.0,
        }
    }
    pipelines = {
        "openai_stack": {
            "stt": "openai_stt",
            "llm": "openai_llm",
            "tts": "openai_tts",
            "options": {
                "stt": {},
                "llm": {"use_realtime": False, "temperature": 0.5},
                "tts": {"format": {"encoding": "mulaw", "sample_rate": 8000}},
            },
        }
    }
    return AppConfig(
        default_provider="openai",
        providers=providers,
        asterisk={"host": "127.0.0.1", "username": "ari", "password": "secret"},
        llm={"initial_greeting": "hi", "prompt": "prompt", "model": "gpt-4o"},
        audio_transport="audiosocket",
        downstream_mode="stream",
        pipelines=pipelines,
        active_pipeline="openai_stack",
    )


class _MockWebSocket:
    def __init__(self):
        self.sent = []
        self._queue: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        return await self._queue.get()

    async def close(self):
        self.closed = True

    def push(self, message):
        self._queue.put_nowait(message)


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def read(self):
        return self._body

    async def text(self):
        return self._body.decode("utf-8", errors="ignore")


class _FakeSession:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self._status = status
        self.requests = []
        self.closed = False

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.requests.append({"url": url, "json": json, "data": data, "headers": headers, "timeout": timeout})
        return _FakeResponse(self._body, status=self._status)

    async def close(self):
        self.closed = True


class _TimeoutStream:
    def __aiter__(self):
        return self

    async def __anext__(self):
        raise asyncio.TimeoutError("simulated first-token timeout")


class _FakeStreamingResponse(_FakeResponse):
    def __init__(self, content, status: int = 200):
        super().__init__(b"", status=status)
        self.content = content


class _FakeStreamingSession(_FakeSession):
    def __init__(self, content, status: int = 200):
        super().__init__(b"", status=status)
        self._content = content

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.requests.append({"url": url, "json": json, "data": data, "headers": headers, "timeout": timeout})
        return _FakeStreamingResponse(self._content, status=self._status)


@pytest.mark.asyncio
async def test_openai_stt_adapter_transcribes(monkeypatch):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    body = json.dumps({"text": "hello"}).encode("utf-8")
    fake_session = _FakeSession(body)
    adapter = OpenAISTTAdapter(
        "openai_stt",
        app_config,
        provider_config,
        {},
        session_factory=lambda: fake_session,
    )

    await adapter.start()
    await adapter.open_call("call-1", {})

    audio_buffer = b"\x00\x10" * 160  # 10 ms @ 16 kHz
    transcript = await adapter.transcribe("call-1", audio_buffer, 16000, {})
    assert transcript == "hello"
    request = fake_session.requests[0]
    assert request["url"].endswith("/audio/transcriptions")
    assert request["headers"]["Authorization"] == "Bearer test-key"
    assert request["data"] is not None


@pytest.mark.asyncio
async def test_openai_llm_adapter_chat_completion(monkeypatch):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    body = json.dumps({"choices": [{"message": {"content": "hi there"}}]}).encode("utf-8")
    fake_session = _FakeSession(body)

    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False},
        session_factory=lambda: fake_session,
    )

    await adapter.start()
    summary_prompt = "Summarize the call. Do not use the agent persona."
    response = await adapter.generate(
        "call-1",
        "hello",
        {"system_prompt": summary_prompt},
        {"system_prompt": summary_prompt, "instructions": summary_prompt},
    )
    assert response.text == "hi there"

    request = fake_session.requests[0]
    assert request["json"]["model"] == "gpt-4o-mini"
    assert request["json"]["messages"][0] == {"role": "system", "content": summary_prompt}
    assert request["json"]["messages"][-1] == {"role": "user", "content": "hello"}


async def _generate_tool_calls(arguments):
    app_config = _build_app_config()
    tool_call = {"id": "call_1", "type": "function", "function": {"name": "hangup_call", "arguments": arguments}}
    message = {"role": "assistant", "content": None, "tool_calls": [tool_call]}
    body = json.dumps({"choices": [{"finish_reason": "tool_calls", "message": message}]}).encode("utf-8")
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        OpenAIProviderConfig(**app_config.providers["openai"]),
        {"use_realtime": False},
        session_factory=lambda: _FakeSession(body),
    )
    await adapter.start()
    result = await adapter.generate("call-1", "hello", {}, {})
    assert result.metadata["had_tool_calls"] is True
    assert bool(result.metadata.get("rejected_tool_calls")) == (not result.tool_calls)
    return result.tool_calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "parameters"),
    [
        ("", {}),
        (None, {}),
        ("null", {}),
        ({}, {}),
        ({"reason": "done"}, {"reason": "done"}),
        ('{"reason": "done"}', {"reason": "done"}),
    ],
)
async def test_openai_llm_generate_keeps_tool_calls_with_lenient_arguments(arguments, parameters):
    assert await _generate_tool_calls(arguments) == [
        {"id": "call_1", "name": "hangup_call", "parameters": parameters, "type": "function"}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ["[]", "{not json"])
async def test_openai_llm_generate_drops_tool_calls_without_an_arguments_object(arguments):
    assert await _generate_tool_calls(arguments) == []


@pytest.mark.asyncio
async def test_openai_llm_uses_captured_registry_for_tool_schemas(monkeypatch):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    body = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")
    fake_session = _FakeSession(body)
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False},
        session_factory=lambda: fake_session,
    )
    definition = MagicMock()
    definition.phase = ToolPhase.IN_CALL
    definition.to_openai_schema.return_value = {
        "type": "function",
        "function": {
            "name": "captured_tool",
            "description": "Captured generation tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    captured_tool = MagicMock(definition=definition)
    captured_registry = MagicMock()
    captured_registry.get.return_value = captured_tool
    live_registry = MagicMock()
    live_registry.get.return_value = None
    adapter.bind_tool_registry(captured_registry)
    monkeypatch.setattr("src.pipelines.openai.tool_registry", live_registry)

    await adapter.start()
    await adapter.generate(
        "call-1", "hello", {}, {"tools": ["captured_tool"]}
    )

    assert fake_session.requests[0]["json"]["tools"] == [
        definition.to_openai_schema.return_value
    ]
    captured_registry.get.assert_called_once_with("captured_tool")
    live_registry.get.assert_not_called()


def _tool_with_phase(name, phase):
    definition = MagicMock()
    definition.phase = phase
    definition.to_openai_schema.return_value = {
        "type": "function",
        "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}},
    }
    return MagicMock(definition=definition)


@pytest.mark.asyncio
async def test_openai_llm_stream_leaves_non_in_call_tools_out_of_the_request():
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    fake_session = _FakeStreamingSession(_SSEStream([{"choices": [{"delta": {"content": "ok"}}]}]))
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False},
        session_factory=lambda: fake_session,
    )
    in_call = _tool_with_phase("in_call_tool", ToolPhase.IN_CALL)
    post_call = _tool_with_phase("post_call_tool", ToolPhase.POST_CALL)
    registry = MagicMock()
    registry.get.side_effect = {"in_call_tool": in_call, "post_call_tool": post_call}.get
    adapter.bind_tool_registry(registry)

    await adapter.start()
    _ = [
        chunk
        async for chunk in adapter.generate_stream(
            "call-1", "hello", {"system_prompt": "You are helpful."}, {"tools": ["in_call_tool", "post_call_tool"]}
        )
    ]

    assert fake_session.requests[0]["json"]["tools"] == [in_call.definition.to_openai_schema.return_value]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("model", "phase", "effort"),
    [
        ("gpt-6.2-mini", ToolPhase.POST_CALL, "low"),
        ("gpt-6.2-mini", ToolPhase.PRE_CALL, "low"),
        ("gpt-6-luna", ToolPhase.POST_CALL, "low"),
        ("gpt-6-luna", ToolPhase.IN_CALL, "none"),
    ],
)
async def test_openai_llm_model_tool_limits_only_count_the_tools_it_sends(model, phase, effort, stream):
    app_config = _build_app_config()
    if stream:
        fake_session = _FakeStreamingSession(_SSEStream([{"choices": [{"delta": {"content": "ok"}}]}]))
    else:
        fake_session = _FakeSession(json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8"))
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        OpenAIProviderConfig(**app_config.providers["openai"]),
        {"use_realtime": False},
        session_factory=lambda: fake_session,
    )
    registry = MagicMock()
    registry.get.side_effect = {"notify": _tool_with_phase("notify", phase)}.get
    adapter.bind_tool_registry(registry)
    options = {"chat_model": model, "tools": ["notify"], "reasoning_effort": "low"}

    await adapter.start()
    if stream:
        _ = [chunk async for chunk in adapter.generate_stream("call-1", "hello", {}, options)]
    else:
        await adapter.generate("call-1", "hello", {}, options)

    request = fake_session.requests[0]["json"]
    assert request["reasoning_effort"] == effort
    assert ("tools" in request) is (phase is ToolPhase.IN_CALL)


@pytest.mark.asyncio
async def test_openai_llm_model_tool_limits_count_the_tools_of_an_assistant_turn(monkeypatch):
    app_config = _build_app_config()
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        OpenAIProviderConfig(**app_config.providers["openai"]),
        {"use_realtime": False},
        session_factory=lambda: _FakeSession(b"{}"),
    )
    registry = MagicMock()
    registry.get.return_value = None
    adapter.bind_tool_registry(registry)
    sent = []

    async def _send(_turn, _session, _url, payload, **_kwargs):
        sent.append(payload)

    monkeypatch.setattr(AssistantTurn, "send", _send)
    turn = AssistantTurn([{"role": "user", "content": "hello"}], {"inline": {"type": "function"}}, 512)

    await adapter.start()
    await adapter.generate(
        "call-1", "", turn, {"chat_model": "gpt-6-luna", "tools": ["inline"], "reasoning_effort": "low"}
    )

    assert sent[0]["reasoning_effort"] == "none"


@pytest.mark.asyncio
async def test_openai_llm_stream_timeout_returns_empty_for_serial_fallback():
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    fake_session = _FakeStreamingSession(_TimeoutStream())
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False, "timeout_sec": 1.5},
        session_factory=lambda: fake_session,
    )

    await adapter.start()
    result = LLMResponse()
    chunks = [chunk async for chunk in adapter.generate_stream("call-1", "hello", {"system_prompt": "You are helpful."}, {}, stream_result=result)]

    assert chunks == []
    assert fake_session.requests[0]["json"]["stream"] is True
    assert fake_session.requests[0]["timeout"] == 1.5
    assert result.tool_calls == []


class _SSEStream:
    def __init__(self, events):
        self._lines = [("data: " + json.dumps(e) + "\n").encode("utf-8") for e in events] + [b"data: [DONE]\n"]

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._lines:
            raise StopAsyncIteration
        return self._lines.pop(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_first", [False, True])
@pytest.mark.parametrize("arguments", ["{", '{"query":"hours"}'])
async def test_overlapping_streams_keep_same_call_results_separate(newer_first, arguments):
    config = _build_app_config()
    session = _FakeStreamingSession(_SSEStream([
        {"choices": [{"delta": {"content": "<think>hidden</think>"}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "old", "function": {"name": "lookup", "arguments": arguments}},
        ]}}]},
    ]))
    adapter = OpenAILLMAdapter(
        "openai_llm", config, OpenAIProviderConfig(**config.providers["openai"]),
        {"use_realtime": False}, session_factory=lambda: session,
    )
    await adapter.start()
    old, new = LLMResponse(), LLMResponse()
    older = adapter.generate_stream("same", "hours", {}, {}, stream_result=old)
    assert await anext(older) == "<think>hidden</think>"
    session._content = _SSEStream([{"choices": [{
        "delta": {"content": "I'll transfer you to sales."}, "finish_reason": "stop",
    }]}])
    newer = adapter.generate_stream("same", "sales", {}, {}, stream_result=new)
    assert await anext(newer) == "I'll transfer you to sales."
    for stream in ((newer, older) if newer_first else (older, newer)):
        assert [chunk async for chunk in stream] == []
    assert new.metadata["finish_reason"] == "stop"
    assert new.tool_calls == []
    if arguments == "{":
        assert old.metadata["finish_reason"] == "tool_calls"
        assert old.tool_calls == []
    else:
        assert [call["id"] for call in old.tool_calls] == ["old"]


async def _stream_tool_calls(tool_call_deltas, *, rejected=False):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    events = [{"choices": [{"delta": {"tool_calls": deltas}}]} for deltas in tool_call_deltas]
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False},
        session_factory=lambda: _FakeStreamingSession(_SSEStream(events)),
    )
    await adapter.start()
    result = LLMResponse()
    _ = [chunk async for chunk in adapter.generate_stream("call-1", "hello", {"system_prompt": "You are helpful."}, {}, stream_result=result)]
    if rejected:
        assert result.metadata["finish_reason"] == "tool_calls"
    return result.tool_calls


@pytest.mark.asyncio
async def test_malformed_stream_retains_attempt_without_executable_call():
    assert await _stream_tool_calls(
        [[{"index": 0, "function": {"name": "hangup_call", "arguments": "{"}}]], rejected=True,
    ) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", ["", "  ", None, "null", {}])
async def test_openai_llm_stream_tool_call_parameters_are_always_a_dict(arguments):
    calls = await _stream_tool_calls(
        [[{"index": 0, "id": "call_1", "function": {"name": "hangup_call", "arguments": arguments}}]]
    )

    assert [call["parameters"] for call in calls] == [{}]


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["[]", "{not json", "false", "123", [], [1], False, 0, 1])
async def test_openai_stream_invalid_arguments_do_not_run_or_break_another_tool(invalid):
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "bad", "function": {"name": "hangup_call", "arguments": invalid}},
         {"index": 1, "id": "good", "function": {"name": "lookup", "arguments": '{"ext":'}}],
        [{"index": 1, "function": {"arguments": '"100"}'}}],
    ])
    assert [(c["id"], c["parameters"]) for c in calls] == [("good", {"ext": "100"})]


@pytest.mark.asyncio
async def test_openai_llm_stream_accepts_object_tool_call_arguments():
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "call_1", "function": {"name": "hangup_call", "arguments": {"reason": "done"}}},
         {"index": 1, "id": "call_2", "function": {"name": "transfer", "arguments": {}}}],
        [{"index": 1, "function": {"arguments": "{\"to\":\"100\"}"}}],
    ])

    assert [call["parameters"] for call in calls] == [{"reason": "done"}, {"to": "100"}]


@pytest.mark.asyncio
async def test_openai_llm_stream_keeps_two_tool_calls_without_index_apart():
    calls = await _stream_tool_calls([
        [{"id": "call_a", "type": "function", "function": {"name": "hangup_call", "arguments": ""}}],
        [{"function": {"arguments": "{\"reason\":"}}],
        [{"function": {"arguments": "\"done\"}"}}],
        [{"id": "call_b", "type": "function", "function": {"name": "transfer", "arguments": "{\"to\":\"100\"}"}}],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [
        ("call_a", "hangup_call", {"reason": "done"}),
        ("call_b", "transfer", {"to": "100"}),
    ]


@pytest.mark.asyncio
async def test_openai_llm_stream_joins_fragments_that_repeat_id_without_index():
    calls = await _stream_tool_calls([
        [{"id": "call_a", "function": {"name": "hangup_call", "arguments": "{\"reason\":"}}],
        [{"id": "call_a", "function": {"name": "hangup_call", "arguments": "\"done\"}"}}],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [("call_a", "hangup_call", {"reason": "done"})]


@pytest.mark.asyncio
async def test_openai_llm_stream_still_merges_indexed_tool_calls():
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "call_a", "function": {"name": "hangup_call", "arguments": ""}},
         {"index": 1, "id": "call_b", "function": {"name": "transfer", "arguments": ""}}],
        [{"index": 1, "function": {"arguments": "{\"to\":\"100\"}"}}],
        [{"index": 0, "function": {"arguments": "{}"}}],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [
        ("call_a", "hangup_call", {}),
        ("call_b", "transfer", {"to": "100"}),
    ]


@pytest.mark.asyncio
async def test_openai_llm_adapter_realtime(monkeypatch):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    adapter = OpenAILLMAdapter("openai_llm", app_config, provider_config, {"use_realtime": True})

    mock_ws = _MockWebSocket()

    async def fake_connect(*args, **kwargs):
        return mock_ws

    monkeypatch.setattr("src.pipelines.openai.websockets.connect", fake_connect)

    await adapter.start()
    task = asyncio.create_task(
        adapter.generate(
            "call-1",
            "hello listener",
            {"system_prompt": "You are concise."},
            {"use_realtime": True},
        )
    )

    await asyncio.sleep(0)
    mock_ws.push(json.dumps({"type": "response.output_text.delta", "delta": "response"}))
    mock_ws.push(json.dumps({"type": "response.output_text.done"}))

    result = await task
    assert result == "response"

    session_event = json.loads(mock_ws.sent[0])
    assert session_event["type"] == "session.create"
    response_event = json.loads(mock_ws.sent[1])
    assert response_event["type"] == "response.create"


@pytest.mark.asyncio
async def test_openai_tts_adapter_synthesizes_chunks():
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])

    pcm_audio = b"\x00\x10" * 160  # 20 ms @ 8 kHz
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(pcm_audio)
    wav_bytes = buf.getvalue()
    fake_session = _FakeSession(wav_bytes)

    adapter = OpenAITTSAdapter(
        "openai_tts",
        app_config,
        provider_config,
        {"response_format": "wav", "format": {"encoding": "mulaw", "sample_rate": 8000}},
        session_factory=lambda: fake_session,
    )

    await adapter.start()
    await adapter.open_call("call-1", {})

    chunks = [chunk async for chunk in adapter.synthesize("call-1", "Hello caller", {})]
    synthesized = b"".join(chunks)
    expected = convert_pcm16le_to_target_format(pcm_audio, "mulaw")

    assert synthesized == expected
    request = fake_session.requests[0]
    assert request["json"]["model"] == "gpt-4o-mini-tts"
    assert request["json"]["voice"] == "alloy"
    assert request["json"]["response_format"] == "wav"


@pytest.mark.asyncio
async def test_pipeline_orchestrator_registers_openai_adapters():
    app_config = _build_app_config()
    orchestrator = PipelineOrchestrator(app_config)
    await orchestrator.start()

    resolution = orchestrator.get_pipeline("call-1")
    assert isinstance(resolution.stt_adapter, OpenAISTTAdapter)
    assert isinstance(resolution.llm_adapter, OpenAILLMAdapter)
    assert isinstance(resolution.tts_adapter, OpenAITTSAdapter)
    assert resolution.tts_options["format"]["encoding"] == "mulaw"


@pytest.mark.asyncio
async def test_openai_llm_stream_keeps_distinct_ids_apart_when_they_share_index_zero():
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "call_a", "type": "function", "function": {"name": "hangup_call", "arguments": "{\"reason\":\"done\"}"}}],
        [{"index": 0, "id": "call_b", "type": "function", "function": {"name": "transfer", "arguments": "{\"to\":\"100\"}"}}],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [
        ("call_a", "hangup_call", {"reason": "done"}),
        ("call_b", "transfer", {"to": "100"}),
    ]


@pytest.mark.asyncio
async def test_openai_llm_stream_continues_the_latest_call_that_shares_an_index():
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "call_a", "function": {"name": "hangup_call", "arguments": "{}"}}],
        [{"index": 0, "id": "call_b", "function": {"name": "transfer", "arguments": "{\"to\":"}}],
        [{"index": 0, "function": {"arguments": "\"100\"}"}}],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [
        ("call_a", "hangup_call", {}),
        ("call_b", "transfer", {"to": "100"}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("final_index", [0, None])
@pytest.mark.parametrize("repeat_final_id", [False, True])
async def test_openai_llm_stream_rejoins_interleaved_calls_sharing_an_index(final_index, repeat_final_id):
    """Repeated IDs and anonymous fragments must continue the same call once."""
    final_delta = {"function": {"arguments": '00"}'}}
    if final_index is not None:
        final_delta["index"] = final_index
    if repeat_final_id:
        final_delta["id"] = "call_a"
    calls = await _stream_tool_calls([
        [{"index": 0, "id": "call_a", "function": {"name": "transfer", "arguments": '{"target":'}}],
        [{"index": 0, "id": "call_b", "function": {"name": "check_extension_status", "arguments": '{"extension":"200"}'}}],
        [{"index": 0, "id": "call_a", "function": {"name": "transfer", "arguments": '"1'}}],
        [final_delta],
    ])

    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == [
        ("call_a", "transfer", {"target": "100"}),
        ("call_b", "check_extension_status", {"extension": "200"}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("interleave_other_call", [False, True])
async def test_openai_llm_stream_remembers_an_index_first_seen_on_a_known_id(interleave_other_call):
    """A late index must route anonymous fragments back to the original call."""
    deltas = [[{"id": "call_a", "function": {"name": "transfer", "arguments": '{"target":'}}]]
    if interleave_other_call:
        deltas.append([{"index": 0, "id": "call_b", "function": {"name": "hangup_call", "arguments": '{}'}}])
    deltas.extend([
        [{"index": 0, "id": "call_a", "function": {"arguments": '"1'}}],
        [{"index": 0, "function": {"arguments": '00"}'}}],
    ])
    calls = await _stream_tool_calls(deltas)

    expected = [("call_a", "transfer", {"target": "100"})]
    if interleave_other_call:
        expected.append(("call_b", "hangup_call", {}))
    assert [(c["id"], c["name"], c["parameters"]) for c in calls] == expected


class _GatedSession(_FakeSession):
    """Records requests in order; the 1-token prefill request waits until released."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.release = asyncio.Event()

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.requests.append({"url": url, "json": json})
        session = self

        class _Resp(_FakeResponse):
            async def __aenter__(self_inner):
                if json and json.get("max_tokens") == 1:
                    await session.release.wait()
                return self_inner

        return _Resp(self._body)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_openai_llm_prefill_prompt_is_opt_in_and_precedes_first_turn(enabled):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    body = json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode("utf-8")
    session = _GatedSession(body)
    adapter = OpenAILLMAdapter(
        "openai_llm",
        app_config,
        provider_config,
        {"use_realtime": False, "prefill_prompt": enabled, "chat_base_url": "http://127.0.0.1:8081/v1"},
        session_factory=lambda: session,
    )
    await adapter.start()
    options = {"system_prompt": "You are a receptionist."}
    await adapter.open_call("call-1", options)
    await asyncio.sleep(0)

    first_turn = asyncio.ensure_future(adapter.generate("call-1", "hello", {}, options))
    await asyncio.sleep(0.05)
    if enabled:
        # The first real request waits for the prefill so it lands on the warmed cache.
        assert not first_turn.done()
        prefill = session.requests[0]["json"]
        assert prefill["max_tokens"] == 1
        assert prefill["messages"][0] == {"role": "system", "content": "You are a receptionist."}
        session.release.set()
    assert (await first_turn).text == "hi"
    assert [r["json"].get("max_tokens") == 1 for r in session.requests] == ([True, False] if enabled else [False])
    await adapter.close_call("call-1")


@pytest.mark.asyncio
async def test_openai_llm_prefill_is_cancelled_when_the_call_closes():
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    session = _GatedSession(b"{}")
    adapter = OpenAILLMAdapter(
        "openai_llm", app_config, provider_config,
        {"use_realtime": False, "prefill_prompt": True}, session_factory=lambda: session,
    )
    await adapter.open_call("call-2", {"system_prompt": "You are a receptionist."})
    task = adapter._prefill_by_call["call-2"]
    await adapter.close_call("call-2")
    await asyncio.sleep(0)
    assert task.cancelled() and "call-2" not in adapter._prefill_by_call


def _prefill_adapter(session, prefill, base_url="http://127.0.0.1:8081/v1"):
    app_config = _build_app_config()
    provider_config = OpenAIProviderConfig(**app_config.providers["openai"])
    return OpenAILLMAdapter(
        "openai_llm", app_config, provider_config,
        {"use_realtime": False, "prefill_prompt": prefill, "chat_base_url": base_url},
        session_factory=lambda: session,
    )


class _Warnings:
    def __init__(self):
        self.messages = []

    def warning(self, message, **_kwargs):
        self.messages.append(message)

    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.mark.asyncio
@pytest.mark.parametrize("value, prefills, warns", [
    ("false", False, False), ("Off", False, False), (False, False, False), (None, False, False),
    ("yes", True, False), (True, True, False), (1, True, False),
    ("maybe", False, True), (2, False, True),
])
async def test_openai_llm_prefill_prompt_is_parsed_strictly(monkeypatch, value, prefills, warns):
    import src.pipelines.openai as openai_module
    log = _Warnings()
    monkeypatch.setattr(openai_module, "logger", log)
    adapter = _prefill_adapter(_FakeSession(b"{}"), value)
    for call_id in ("a", "b"):
        await adapter.open_call(call_id, {"system_prompt": "You are a receptionist."})
    assert ("a" in adapter._prefill_by_call) is prefills
    # An invalid value is reported once, not on every call.
    assert len([m for m in log.messages if "prefill_prompt" in m]) == (1 if warns else 0)
    for call_id in ("a", "b"):
        await adapter.close_call(call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url, warns", [
    ("https://api.openai.com/v1", True), ("https://api.groq.com/openai/v1", True),
    ("http://127.0.0.1:8081/v1", False), ("http://llm.example.internal:8080/v1", False),
])
async def test_openai_llm_prefill_warns_once_for_a_hosted_api(monkeypatch, base_url, warns):
    import src.pipelines.openai as openai_module
    log = _Warnings()
    monkeypatch.setattr(openai_module, "logger", log)
    adapter = _prefill_adapter(_GatedSession(b"{}"), True, base_url)
    for call_id in ("a", "b"):
        await adapter.open_call(call_id, {"system_prompt": "You are a receptionist."})
        await adapter.close_call(call_id)
    assert len([m for m in log.messages if "prefill_prompt" in m]) == (1 if warns else 0)


class _FailingPrefillSession(_FakeSession):
    def post(self, url, json=None, data=None, headers=None, timeout=None):
        if json and json.get("max_tokens") == 1:
            raise aiohttp.ClientConnectionError("simulated prefill failure")
        return super().post(url, json=json, data=data, headers=headers, timeout=timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["raises", "times_out"])
async def test_openai_llm_first_turn_answers_when_the_prefill_fails(monkeypatch, failure):
    import src.pipelines.openai as openai_module
    body = json.dumps({"choices": [{"message": {"content": "hi"}}]}).encode("utf-8")
    if failure == "raises":
        session = _FailingPrefillSession(body)
    else:
        session = _GatedSession(body)  # the prefill is never released
        monkeypatch.setattr(openai_module, "PREFILL_WAIT_SEC", 0.05)
    adapter = _prefill_adapter(session, True)
    options = {"system_prompt": "You are a receptionist."}
    await adapter.open_call("call-1", options)
    await asyncio.sleep(0)
    response = await asyncio.wait_for(adapter.generate("call-1", "hello", {}, options), timeout=2)
    assert response.text == "hi"
    await adapter.close_call("call-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("host,day,models", [
    ("api.openai.com", 5, ["gpt-4o-mini-tts", "tts-1"]),
    ("api.openai.com", 6, ["gpt-4o-mini-tts"]),
    ("speech.example.invalid", 6, ["gpt-4o-mini-tts", "tts-1"]),
])
async def test_speech_retry_respects_native_retirement(monkeypatch, host, day, models):
    from datetime import datetime, timezone
    from src.pipelines import openai as pipeline

    clock = MagicMock()
    clock.now.return_value = datetime(2027, 1, day, tzinfo=timezone.utc)
    monkeypatch.setattr(pipeline, "datetime", clock)
    url = f"https://{host}/v1/audio/speech"
    session = _FakeSession(b"invalid model", 400)
    config = _build_app_config()
    provider = OpenAIProviderConfig(**{**config.providers["openai"], "tts_base_url": url})
    adapter = OpenAITTSAdapter("openai_tts", config, provider, {}, session_factory=lambda: session)
    await adapter.start()
    await adapter.open_call("test", {})
    with pytest.raises(RuntimeError, match="OpenAI TTS request failed"):
        _ = [chunk async for chunk in adapter.synthesize("test", "Hello", {})]
    assert [(r["url"], r["json"]["model"]) for r in session.requests] == [(url, m) for m in models]


@pytest.mark.asyncio
async def test_prefill_ignores_disabled_unknown_and_out_of_call_tools():
    session = _FakeSession(b"{}")
    adapter = _prefill_adapter(session, True, base_url="https://api.openai.com/v1")
    disabled = _tool_with_phase("off", ToolPhase.IN_CALL)
    disabled.is_enabled = False
    registry = MagicMock()
    registry.get.side_effect = {"off": disabled, "after": _tool_with_phase("after", ToolPhase.POST_CALL)}.get
    adapter.bind_tool_registry(registry)
    await adapter.start()
    options = {"tools": ["missing", "after", "off"], "chat_model": "gpt-6.2-mini", "reasoning_effort": "low"}
    await adapter._prefill_prompt("prefill", adapter._compose_options(options))
    payload = session.requests[0]["json"]
    assert "tools" not in payload and "tool_choice" not in payload
    assert payload["reasoning_effort"] == "low"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["generate", "stream", "assistant"])
async def test_openai_62_rejects_real_tool_schemas_before_sending(path):
    session = _FakeSession(b"{}")
    adapter = _prefill_adapter(session, False, base_url="https://api.openai.com/v1")
    registry = MagicMock()
    registry.get.return_value = _tool_with_phase("lookup", ToolPhase.IN_CALL)
    adapter.bind_tool_registry(registry)
    await adapter.start()
    opts = {"chat_model": "gpt-6.2-mini", "reasoning_effort": "low", "tools": ["lookup"]}
    with pytest.raises(ValueError, match="Responses API"):
        if path == "stream":
            _ = [chunk async for chunk in adapter.generate_stream("call", "hello", {}, opts)]
        elif path == "assistant":
            turn = AssistantTurn([{"role": "user", "content": "hello"}], {"lookup": {"type": "function"}}, 512)
            await adapter.generate("call", "", turn, {**opts, "tools": []})
        else:
            await adapter.generate("call", "hello", {}, opts)
    assert not session.requests


@pytest.mark.asyncio
async def test_openai_luna_retry_without_tools_restores_reasoning():
    class RetrySession(_FakeSession):
        def post(self, url, **kwargs):
            self.requests.append(kwargs["json"])
            if len(self.requests) == 1:
                return _FakeResponse(b"failed_generation", 400)
            return _FakeResponse(b'{"choices":[{"message":{"content":"ok"}}]}')

    session = RetrySession(b"")
    adapter = _prefill_adapter(session, False, base_url="https://api.openai.com/v1")
    registry = MagicMock()
    registry.get.return_value = _tool_with_phase("lookup", ToolPhase.IN_CALL)
    adapter.bind_tool_registry(registry)
    await adapter.start()
    await adapter.generate("call", "hello", {}, {
        "chat_model": "gpt-6-luna", "tools": ["lookup"], "reasoning_effort": "low",
    })
    initial, retry = session.requests
    assert initial["tools"] and initial["reasoning_effort"] == "none"
    assert "tools" not in retry and "tool_choice" not in retry
    assert retry["reasoning_effort"] == "low"
