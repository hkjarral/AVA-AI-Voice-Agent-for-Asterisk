"""Tests for the xAI Grok Voice Agent realtime provider.

Focus areas (highest-value first):
1. session.update payload shape — Grok's nested ``audio.{input,output}.format`` is
   the most likely deviation point from OpenAI Realtime and is not covered in the
   OpenAI test suite, so we assert verbatim here.
2. Audio passthrough — verify μ-law direct path does NOT resample.
3. Event alias handling — ``response.text.delta`` is xAI's text-delta name.
4. provider_key propagation — multi-instance support.
5. Long sessions — warning emission at the configured threshold.
"""

import asyncio
import base64
import json
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import GrokProviderConfig
from src.providers.grok import GrokProvider


# --------------------------------------------------------------------------- #
# Fixtures & helpers                                                           #
# --------------------------------------------------------------------------- #


@pytest.fixture
def grok_config():
    return GrokProviderConfig(
        api_key="test-xai-key",
        model="grok-voice-latest",
        voice="eve",
        base_url="wss://api.x.ai/v1/realtime",
        input_encoding="ulaw",
        input_sample_rate_hz=8000,
        provider_input_encoding="ulaw",
        provider_input_sample_rate_hz=8000,
        output_encoding="ulaw",
        output_sample_rate_hz=8000,
        target_encoding="ulaw",
        target_sample_rate_hz=8000,
        instructions="Be helpful.",
        greeting="Hello there.",
        session_warn_after_seconds=1,  # short for tests
    )


class _RecordingWebSocket:
    """Captures send() payloads and pretends to be in OPEN state."""

    def __init__(self):
        self.state = SimpleNamespace(name="OPEN")
        self.sent_payloads: list[str] = []

    async def send(self, payload):
        self.sent_payloads.append(payload)

    async def ping(self):
        return None

    async def close(self):
        self.state = SimpleNamespace(name="CLOSED")

    def parsed_events(self):
        return [json.loads(p) for p in self.sent_payloads]


@pytest.fixture
def provider(grok_config):
    p = GrokProvider(grok_config, on_event=None, provider_key="acme_grok")
    p._call_id = "test-call"
    p._allowed_tools = []
    return p


# --------------------------------------------------------------------------- #
# 1. session.update payload shape                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_session_update_payload_shape_ulaw_default(provider):
    ws = _RecordingWebSocket()
    provider.websocket = ws

    await provider._send_session_update()

    events = ws.parsed_events()
    assert len(events) == 1
    evt = events[0]

    assert evt["type"] == "session.update"
    session = evt["session"]

    # voice at session level (xAI shape, NOT under audio.output)
    assert session["voice"] == "eve"

    # turn_detection at session level (xAI shape, NOT nested under audio.input)
    assert session["turn_detection"]["type"] == "server_vad"
    assert "threshold" in session["turn_detection"]
    assert "silence_duration_ms" in session["turn_detection"]
    assert "prefix_padding_ms" in session["turn_detection"]

    # Nested audio.{input,output}.format shape with xAI MIME types
    assert session["audio"]["input"]["format"]["type"] == "audio/pcmu"
    assert session["audio"]["input"]["format"]["rate"] == 8000
    assert session["audio"]["output"]["format"]["type"] == "audio/pcmu"
    assert session["audio"]["output"]["format"]["rate"] == 8000

    # OpenAI-specific keys must be ABSENT
    assert "input_audio_format" not in session
    assert "output_audio_format" not in session
    assert "input_audio_transcription" not in session
    assert "modalities" not in session
    assert "output_modalities" not in session

    assert "speed" not in session["audio"]["output"]
    assert "transcription" not in session["audio"]["input"]
    assert {"speed", "reasoning", "replace", "resumption"}.isdisjoint(session)
    assert "idle_timeout_ms" not in session["turn_detection"]

    await provider._switch_to_pcm24k_output()
    assert ws.parsed_events()[-1]["session"]["audio"] == {
        "output": {"format": {"type": "audio/pcm", "rate": 24000}}
    }

    # Instructions present
    assert "instructions" in session
    assert "Be helpful." in session["instructions"]


@pytest.mark.asyncio
async def test_session_update_payload_shape_pcm_fallback(grok_config):
    """When provider_input_encoding=linear16, MIME type flips to audio/pcm."""
    grok_config.provider_input_encoding = "linear16"
    grok_config.provider_input_sample_rate_hz = 24000
    grok_config.output_encoding = "linear16"
    grok_config.output_sample_rate_hz = 24000
    p = GrokProvider(grok_config, on_event=None, provider_key="acme_grok")
    p._call_id = "test-call"
    p._allowed_tools = []
    ws = _RecordingWebSocket()
    p.websocket = ws

    await p._send_session_update()

    session = ws.parsed_events()[0]["session"]
    assert session["audio"]["input"]["format"]["type"] == "audio/pcm"
    assert session["audio"]["input"]["format"]["rate"] == 24000
    assert session["audio"]["output"]["format"]["type"] == "audio/pcm"
    assert session["audio"]["output"]["format"]["rate"] == 24000


@pytest.mark.asyncio
@pytest.mark.parametrize("speed,effort", [(0.7, "high"), (1.5, "none")])
async def test_grok_speech_settings_on_session_fallback_and_reconnect(grok_config, monkeypatch, speed, effort):
    settings = {
        "speed": speed, "reasoning_effort": effort, "keyterms": ["Acme"],
        "language_hint": "es-MX", "pronunciation_replacements": {"Acme": "Ack-mee"},
    }
    cfg = GrokProviderConfig(**{**grok_config.model_dump(), **settings})
    provider = GrokProvider(cfg, on_event=None)
    provider._call_id = "test-call"
    provider.websocket = ws = _RecordingWebSocket()

    await provider._send_session_update()
    session = ws.parsed_events()[0]["session"]
    assert session["audio"] == {
        "output": {"format": {"type": "audio/pcmu", "rate": 8000}, "speed": speed},
        "input": {"format": {"type": "audio/pcmu", "rate": 8000},
                  "transcription": {"keyterms": ["Acme"], "language_hint": "es-MX"}},
    }
    assert session["reasoning"] == {"effort": effort}
    assert session["replace"] == {"Acme": "Ack-mee"}
    assert settings.keys().isdisjoint(session)

    await provider._switch_to_pcm24k_output()
    assert ws.parsed_events()[-1]["session"]["audio"] == {
        "output": {"format": {"type": "audio/pcm", "rate": 24000}, "speed": speed}
    }

    assert provider._active_output_sample_rate_hz == 24000
    await provider._handle_event({"type": "session.updated", "session": {"voice": "eve"}})
    assert provider._active_output_sample_rate_hz == 24000

    new_ws = _RecordingWebSocket()
    monkeypatch.setattr("src.providers.grok.websockets.connect", AsyncMock(return_value=new_ws))
    monkeypatch.setattr(provider, "_receive_loop", AsyncMock())
    monkeypatch.setattr(provider, "_keepalive_loop", AsyncMock())
    await provider._reconnect_with_backoff()
    await asyncio.gather(provider._receive_task, provider._keepalive_task)
    assert new_ws.parsed_events()[0]["session"] == session
    assert provider._active_output_sample_rate_hz == 8000


@pytest.mark.asyncio
async def test_grok_nested_pcm_ack_preserves_greeting_duration(grok_config):
    # The transport normally requests 16 kHz. A differing configured rate also
    # proves the explicit ACK wins over the local assumption.
    grok_config.output_encoding = "linear16"
    grok_config.output_sample_rate_hz = 24000
    grok_config.target_encoding = "slin16"
    grok_config.target_sample_rate_hz = 16000
    on_event = AsyncMock()
    provider = GrokProvider(grok_config, on_event)
    provider._call_id = "grok-16k"
    ack = {"type": "session.updated", "session": {"audio": {
        "output": {"format": {"type": "audio/pcm", "rate": 16000}},
    }}}
    await provider._handle_event(ack)
    # Voice/VAD-only updates during the greeting must retain the negotiated rate.
    await provider._handle_event({"type": "session.updated", "session": {"voice": "eve"}})
    frame = b"\x34\x12" * 320  # 20 ms of 16-bit mono PCM at 16 kHz
    await provider._handle_event({
        "type": "response.output_audio.delta", "delta": base64.b64encode(frame).decode(),
    })
    assert on_event.await_args.args[0]["data"] == frame
    assert provider.parse_ack(ack).output_sample_rates_hz == [16000]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt,codec,rate", [
    ({"audio": {"output": {"format": {"type": "audio/pcm", "rate": 24000}}}}, "pcm16", 24000),
    ({"output_audio_format": "pcm16"}, "pcm16", 16000),
    ({"output_audio_format": "g711_ulaw"}, "g711_ulaw", 8000),
    ({"audio": {"output": {"format": {"type": "audio/pcma"}}}}, "g711_alaw", 8000),
])
async def test_grok_ack_format_compatibility(grok_config, fmt, codec, rate):
    grok_config.output_encoding = "linear16"
    grok_config.output_sample_rate_hz = 16000
    provider = GrokProvider(grok_config, None)
    ack = {"type": "session.updated", "session": fmt}
    await provider._handle_event(ack)
    assert provider._provider_output_format == codec
    assert provider._active_output_sample_rate_hz == rate
    assert provider.parse_ack(ack).output_sample_rates_hz == [rate]


@pytest.mark.asyncio
async def test_session_update_includes_xai_native_extra_tools(grok_config):
    """extra_tools (YAML escape hatch) flow through as-is into session.tools."""
    grok_config.extra_tools = [
        {"type": "web_search"},
        {"type": "x_search", "allowed_x_handles": ["xai"]},
    ]
    p = GrokProvider(grok_config, on_event=None, provider_key="acme_grok")
    p._call_id = "test-call"
    p._allowed_tools = []
    ws = _RecordingWebSocket()
    p.websocket = ws

    await p._send_session_update()

    session = ws.parsed_events()[0]["session"]
    assert "tools" in session
    tool_types = [t.get("type") for t in session["tools"]]
    assert "web_search" in tool_types
    assert "x_search" in tool_types


# --------------------------------------------------------------------------- #
# 2. Event alias handling (response.text.delta is xAI's name)                  #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_response_text_delta_event_emits_transcript(provider):
    captured: list[tuple[str, bool]] = []

    async def fake_emit(text, *, is_final, response_id=None):
        captured.append((text, is_final))

    provider._emit_transcript = fake_emit
    await provider._handle_event({"type": "response.text.delta", "text": "Hello"})

    assert captured == [("Hello", False)]


@pytest.mark.asyncio
async def test_response_output_text_delta_still_handled(provider):
    """Defensive — if xAI later adds the OpenAI-style event, we still route it."""
    captured: list[tuple[str, bool]] = []

    async def fake_emit(text, *, is_final, response_id=None):
        captured.append((text, is_final))

    provider._emit_transcript = fake_emit
    await provider._handle_event({
        "type": "response.output_text.delta",
        "delta": {"text": "World"},
    })

    assert captured == [("World", False)]


@pytest.mark.asyncio
async def test_buffered_tail_notifies_engine_before_audio_done_cleanup(provider):
    """Caller speech must flush platform playback before drain-oriented cleanup."""
    ordering: list[str] = []

    async def on_event(event):
        assert event["type"] == "ProviderBargeIn"
        ordering.append("provider_barge_in")

    async def emit_audio_done():
        ordering.append("audio_done")

    provider.on_event = on_event
    provider._emit_audio_done = emit_audio_done
    provider._current_response_id = None
    provider._greeting_response_id = None
    provider._greeting_completed = True
    provider._outbuf.extend(b"buffered-tail")

    await provider._handle_event({"type": "input_audio_buffer.speech_started"})

    assert ordering == ["provider_barge_in", "audio_done"]
    assert provider._outbuf == bytearray()


@pytest.mark.asyncio
async def test_server_vad_barge_in_does_not_send_manual_response_cancel(provider):
    """xAI owns cancellation in server_vad mode; AVA only flushes local egress."""
    ws = _RecordingWebSocket()
    provider.websocket = ws
    provider._current_response_id = "resp-active"
    provider._greeting_response_id = "resp-greeting"
    provider._greeting_completed = True
    provider._outbuf.extend(b"old-audio")
    observed = []

    async def on_event(event):
        observed.append(event["type"])

    async def emit_audio_done():
        observed.append("AgentAudioDone")

    provider.on_event = on_event
    provider._emit_audio_done = emit_audio_done

    await provider._handle_event({"type": "input_audio_buffer.speech_started"})

    assert observed == ["ProviderBargeIn", "AgentAudioDone"]
    assert provider._outbuf == bytearray()
    assert all(event["type"] != "response.cancel" for event in ws.parsed_events())


@pytest.mark.asyncio
async def test_tracks_audio_item_and_sends_playback_truncation(provider):
    ws = _RecordingWebSocket()
    provider.websocket = ws
    provider._current_response_id = "resp-1"

    await provider._handle_event(
        {
            "type": "response.output_item.added",
            "response_id": "resp-1",
            "item": {"id": "item-1", "type": "message", "role": "assistant"},
        }
    )
    await provider._handle_event(
        {
            "type": "response.content_part.added",
            "item_id": "item-1",
            "content_index": 2,
            "part": {"type": "audio"},
        }
    )

    assert await provider.truncate_assistant_audio(7840) is True
    event = ws.parsed_events()[-1]
    assert event["type"] == "conversation.item.truncate"
    assert event["item_id"] == "item-1"
    assert event["content_index"] == 2
    assert event["audio_end_ms"] == 7840


@pytest.mark.asyncio
async def test_local_barge_flushes_provider_pacer_and_quarantines_old_audio(provider):
    provider._current_response_id = None
    provider._assistant_audio_response_id = "resp-old"
    provider._outbuf.extend(b"old-response-audio")
    provider._pacer_running = True
    provider._pacer_task = asyncio.create_task(asyncio.sleep(30))

    dropped = await provider.handle_local_barge_in()

    assert dropped == len(b"old-response-audio")
    assert provider._outbuf == bytearray()
    assert provider._pacer_running is False
    assert provider._pacer_task.cancelled() or provider._pacer_task.cancelling()
    assert provider._drop_output_until_next_response is True


@pytest.mark.asyncio
async def test_local_barge_drops_old_deltas_until_replacement_response(provider):
    provider._drop_output_until_next_response = True
    provider._current_response_id = None
    provider._assistant_audio_response_id = "resp-old"

    await provider._handle_output_audio("b2xkLWF1ZGlv")
    assert provider._outbuf == bytearray()

    provider._greeting_completed = True
    await provider._handle_event({"type": "response.created", "response": {"id": "resp-new"}})
    assert provider._drop_output_until_next_response is False
    assert provider._current_response_id == "resp-new"


@pytest.mark.asyncio
async def test_server_vad_pacer_start_preserves_input_buffer(provider):
    ws = _RecordingWebSocket()
    provider.websocket = ws
    provider.on_event = lambda event: None
    provider._pacer_loop = lambda: asyncio.sleep(30)

    await provider._ensure_pacer_started()
    try:
        assert all(event["type"] != "input_audio_buffer.clear" for event in ws.parsed_events())
    finally:
        provider._pacer_running = False
        provider._pacer_task.cancel()


# --------------------------------------------------------------------------- #
# 3. provider_key propagation                                                  #
# --------------------------------------------------------------------------- #


def test_provider_key_stored_on_instance(grok_config):
    p = GrokProvider(grok_config, on_event=None, provider_key="globex_grok")
    assert p.provider_key == "globex_grok"
    # also set via set_provider_identity → readable via attribute
    assert getattr(p, "provider_kind", None) == "grok"


def test_default_provider_key_is_grok(grok_config):
    """Backward-compat: legacy single-instance config sets provider_key='grok'."""
    p = GrokProvider(grok_config, on_event=None)
    assert p.provider_key == "grok"


# --------------------------------------------------------------------------- #
# 4. API key / is_ready                                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_start_session_raises_without_api_key(grok_config):
    grok_config.api_key = None
    p = GrokProvider(grok_config, on_event=None, provider_key="test_grok")
    with pytest.raises(ValueError, match="XAI_API_KEY"):
        await p.start_session("call-1")


# --------------------------------------------------------------------------- #
# 5. Long-session warning                                                      #
# --------------------------------------------------------------------------- #


def test_maybe_warn_long_session_emits_once(provider, caplog):
    import logging

    provider._session_started_ts = time.monotonic() - 5  # 5 sec elapsed
    provider._session_warned_long_session = False
    # threshold from fixture = 1 sec

    with caplog.at_level(logging.WARNING):
        provider._maybe_warn_long_session()
        provider._maybe_warn_long_session()  # second call should be no-op

    # Either via stdlib logger or structlog — check the warned flag is set.
    assert provider._session_warned_long_session is True


def test_maybe_warn_long_session_silent_before_threshold(provider):
    provider._session_started_ts = time.monotonic()
    provider._session_warned_long_session = False
    provider._maybe_warn_long_session()
    assert provider._session_warned_long_session is False


def test_maybe_warn_long_session_disabled_when_zero(grok_config):
    grok_config.session_warn_after_seconds = 0
    p = GrokProvider(grok_config, on_event=None, provider_key="test_grok")
    p._session_started_ts = time.monotonic() - 9999
    p._session_warned_long_session = False
    p._maybe_warn_long_session()
    assert p._session_warned_long_session is False


# --------------------------------------------------------------------------- #
# 6. Capabilities                                                              #
# --------------------------------------------------------------------------- #


def test_capabilities_advertise_native_vad_and_barge_in(provider):
    caps = provider.get_capabilities()
    assert caps.is_full_agent is True
    assert caps.has_native_vad is True
    assert caps.has_native_barge_in is True
    assert "ulaw" in caps.input_encodings


# --------------------------------------------------------------------------- #
# 7. Tool adapter — event shape compatibility                                 #
# --------------------------------------------------------------------------- #
# Regression: the GrokProvider dispatches tool calls from response.output_item.done
# (the xAI Voice Agent emits function-call fields nested under `item`). The adapter
# must extract from `item` when present, and still accept the flat
# response.function_call_arguments.done shape described in the docs.


@pytest.mark.asyncio
async def test_tool_adapter_extracts_fields_from_item_wrapper():
    """response.output_item.done shape: name/call_id/arguments nested under `item`."""
    from src.tools.adapters.grok import GrokToolAdapter

    class _Registry:
        def to_openai_realtime_schema_filtered(self, names):
            return []

        def is_tool_allowed(self, name, allowed):
            return True

        def get(self, name):
            return None  # forces the unknown-tool branch — exercises field extraction

    event = {
        "type": "response.output_item.done",
        "item": {
            "type": "function_call",
            "name": "lookup_customer",
            "call_id": "call_abc123",
            "arguments": '{"id": 42}',
        },
    }
    context = {"call_id": "test-call", "config": {"tools": {"enabled": True}}}
    adapter = GrokToolAdapter(_Registry())
    result = await adapter.handle_tool_call_event(event, context)
    # Even on the unknown-tool error path, the adapter must have populated
    # call_id and function_name from the nested item — proving extraction worked.
    assert result["call_id"] == "call_abc123"
    assert result["function_name"] == "lookup_customer"
    assert result["ai_should_speak"] is False  # error path must suppress speech


@pytest.mark.asyncio
async def test_tool_adapter_accepts_flat_event_shape():
    """response.function_call_arguments.done shape: fields at top level (docs shape)."""
    from src.tools.adapters.grok import GrokToolAdapter

    class _Registry:
        def to_openai_realtime_schema_filtered(self, names):
            return []

        def is_tool_allowed(self, name, allowed):
            return True

        def get(self, name):
            return None

    event = {
        "type": "response.function_call_arguments.done",
        "name": "lookup_customer",
        "call_id": "call_xyz789",
        "arguments": '{"id": 7}',
    }
    context = {"call_id": "test-call", "config": {"tools": {"enabled": True}}}
    adapter = GrokToolAdapter(_Registry())
    result = await adapter.handle_tool_call_event(event, context)
    assert result["call_id"] == "call_xyz789"
    assert result["function_name"] == "lookup_customer"
    assert result["ai_should_speak"] is False


@pytest.mark.asyncio
async def test_tool_adapter_disallowed_tool_suppresses_speech():
    """Disallowed-tool error must include ai_should_speak=False to suppress speech."""
    from src.tools.adapters.grok import GrokToolAdapter

    class _Registry:
        def to_openai_realtime_schema_filtered(self, names):
            return []

        def is_tool_allowed(self, name, allowed):
            return False  # disallow everything

        def get(self, name):
            return object()  # any truthy

    event = {
        "type": "response.output_item.done",
        "item": {
            "type": "function_call",
            "name": "forbidden_tool",
            "call_id": "call_blocked",
            "arguments": "{}",
        },
    }
    context = {
        "call_id": "test-call",
        "config": {"tools": {"enabled": True}},
        "allowed_tools": ["other_tool"],
    }
    adapter = GrokToolAdapter(_Registry())
    result = await adapter.handle_tool_call_event(event, context)
    assert result["status"] == "error"
    assert result["ai_should_speak"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("user_text, pending, expected", [
    ("byelaws", False, False),
    ("goodbyes", False, False),
    ("Bye!", False, True),
    ("Bye!", True, False),
])
async def test_grok_farewell_boundaries_and_transfer_priority(provider, user_text, pending, expected):
    from src.core.models import CallSession
    from src.core.session_store import SessionStore
    provider._session_store = SessionStore()
    session = CallSession(call_id=provider._call_id, caller_channel_id="caller")
    if pending:
        session.pending_deferred_transfer = {"id": "transfer-1"}
    await provider._session_store.upsert_call(session)
    provider._last_final_user_text = user_text
    await provider._track_conversation("assistant", "Goodbye!")
    updated = await provider._session_store.get_by_call_id(provider._call_id)
    assert updated.cleanup_after_tts is expected


async def _start_greeting_at_pickup(provider):
    provider.websocket = _RecordingWebSocket()
    await provider._send_explicit_greeting()
    await provider._handle_event({"type": "response.created", "response": {"id": "greeting"}})
    await provider._handle_event({"type": "input_audio_buffer.speech_started"})
    return provider.websocket


def _greeting_requests(ws):
    return [event["response"] for event in ws.parsed_events() if event["type"] == "response.create"]


@pytest.mark.asyncio
async def test_pickup_noise_retries_silent_greeting_once_after_quiet(provider, monkeypatch):
    monkeypatch.setattr(provider, "_GREETING_QUIET_SECONDS", 0.015)
    ws = await _start_greeting_at_pickup(provider)
    try:
        await provider._handle_event({"type": "response.done", "response": {"id": "greeting", "status": "cancelled"}})
        await asyncio.sleep(0.04)
        assert len(_greeting_requests(ws)) == 1  # The caller still owns the turn.
        await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})
        await asyncio.wait_for(provider._greeting_retry_task, timeout=1)
        first, retry = _greeting_requests(ws)
        assert first == retry
        await provider._handle_event({"type": "response.created", "response": {"id": "retry"}})
        await provider._handle_event({"type": "response.done", "response": {"id": "retry", "status": "cancelled"}})
        await asyncio.sleep(0.04)
        assert len(_greeting_requests(ws)) == 2
    finally:
        await provider.stop_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["answer_started", "caller_transcript", "caller_still_speaking", "hangup", "reconnect"])
async def test_silent_greeting_yields_to_immediate_caller_or_teardown(provider, monkeypatch, signal):
    monkeypatch.setattr(provider, "_GREETING_QUIET_SECONDS", 0.01)
    monkeypatch.setattr(provider, "_GREETING_RECOVERY_SECONDS", 0.05)
    ws = await _start_greeting_at_pickup(provider)
    try:
        await provider._handle_event({"type": "response.done", "response": {"id": "greeting", "status": "cancelled"}})
        if signal != "caller_still_speaking":
            await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})
        if signal == "answer_started":
            await provider._handle_event({"type": "response.created", "response": {"id": "answer"}})
            await provider._handle_event({"type": "response.done", "response": {"id": "answer", "status": "completed"}})
        elif signal == "caller_transcript":
            await provider._handle_event({
                "type": "conversation.item.input_audio_transcription.completed", "transcript": "Are you open today?",
            })
        elif signal == "hangup":
            await provider.stop_session()
        elif signal == "reconnect":
            new_ws = _RecordingWebSocket()
            monkeypatch.setattr("src.providers.grok.websockets.connect", AsyncMock(return_value=new_ws))
            monkeypatch.setattr(provider, "_receive_loop", AsyncMock())
            monkeypatch.setattr(provider, "_keepalive_loop", AsyncMock())
            await provider._reconnect_with_backoff()
        await asyncio.sleep(0.08)
        assert len(_greeting_requests(ws)) == 1
        if signal == "reconnect":
            assert not _greeting_requests(new_ws)
    finally:
        await provider.stop_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,with_audio", [("cancelled", True), ("failed", False), ("completed", False)])
async def test_greeting_recovery_only_for_silent_cancellation(provider, status, with_audio):
    ws = await _start_greeting_at_pickup(provider)
    try:
        if with_audio:
            await provider._handle_event({
                "type": "response.output_audio.delta", "delta": base64.b64encode(b"\xff" * 160).decode("ascii"),
            })
        await provider._handle_event({"type": "response.done", "response": {"id": "greeting", "status": status}})
        assert provider._greeting_retry_task is None
        assert len(_greeting_requests(ws)) == 1
    finally:
        await provider.stop_session()


@pytest.mark.asyncio
async def test_caller_already_answered_during_session_ack_gets_no_late_greeting(provider):
    provider.websocket = ws = _RecordingWebSocket()
    await provider._handle_event({"type": "response.created", "response": {"id": "first-answer"}})
    await provider._handle_event({"type": "response.done", "response": {"id": "first-answer", "status": "completed"}})
    await provider._send_explicit_greeting()
    assert not _greeting_requests(ws)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["quiet", "caller_speaking", "noise_burst", "new_response", "deadline"])
async def test_greeting_retry_rechecks_call_after_waiting_for_send_lock(provider, monkeypatch, change):
    ws = await _start_greeting_at_pickup(provider)
    monkeypatch.setattr(provider, "_GREETING_QUIET_SECONDS", 0.02)
    budget = 0.10 if change in {"deadline", "caller_speaking"} else 5.0
    monkeypatch.setattr(provider, "_GREETING_RECOVERY_SECONDS", budget)

    # Signal exactly when the recovery is queued, before any competing event.
    waiting = asyncio.Event()

    class ObservedLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                waiting.set()
            return await super().acquire()

    provider._send_lock = ObservedLock()
    try:
        async with provider._send_lock:
            await provider._handle_event({"type": "response.done", "response": {"id": "greeting", "status": "cancelled"}})
            await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})
            await asyncio.wait_for(waiting.wait(), timeout=1)
            if change in {"caller_speaking", "noise_burst"}:
                await provider._handle_event({"type": "input_audio_buffer.speech_started"})
                if change == "noise_burst":
                    await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})
            elif change == "new_response":
                await provider._handle_event({"type": "response.created", "response": {"id": "answer"}})
            elif change == "deadline":
                await asyncio.sleep(budget)
        result, = await asyncio.gather(provider._greeting_retry_task, return_exceptions=True)
        assert result is None or isinstance(result, asyncio.CancelledError)
        assert len(_greeting_requests(ws)) == (2 if change in {"quiet", "noise_burst"} else 1)
        if change == "new_response":
            assert provider._greeting_response_id != "answer"
    finally:
        await provider.stop_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
async def test_explicit_pickup_greeting_preserves_call_stage_audio_evidence(
    provider, monkeypatch, retry
):
    """The locked pickup sender must retain the normal response's stage evidence."""
    provider.websocket = _RecordingWebSocket()
    provider._egress_pacer_enabled = False
    provider.on_event = AsyncMock()
    monkeypatch.setattr(provider, "_GREETING_QUIET_SECONDS", 0.001)
    monkeypatch.setattr(provider, "_GREETING_RECOVERY_SECONDS", 0.1)
    try:
        await provider._send_explicit_greeting()
        await provider._handle_event(
            {"type": "response.created", "response": {"id": "first"}}
        )
        response_id = "first"
        if retry:
            await provider._handle_event(
                {
                    "type": "response.done",
                    "response": {"id": "first", "status": "cancelled"},
                }
            )
            await asyncio.wait_for(provider._greeting_retry_task, timeout=1)
            assert len(_greeting_requests(provider.websocket)) == 2
            await provider._handle_event(
                {"type": "response.created", "response": {"id": "retry"}}
            )
            response_id = "retry"
        await provider._handle_output_audio(
            base64.b64encode(b"\xff" * 320).decode(), response_id=response_id
        )
        audio = [
            call.args[0]
            for call in provider.on_event.await_args_list
            if call.args[0].get("type") == "AgentAudio"
        ]
        assert audio and all(
            event.get("stage_purpose") == "greeting" for event in audio
        )
    finally:
        await provider.stop_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_grok_hangup_instructions_follow_declared_tools(provider, enabled):
    provider.websocket = _RecordingWebSocket()
    provider.tool_adapter.get_tools_config = lambda _: (
        [{"type": "function", "name": "hangup_call"}] if enabled else []
    )
    await provider._send_session_update()
    instructions = provider.websocket.parsed_events()[0]["session"]["instructions"]
    assert ("before speaking any goodbye" in instructions) is enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("armed,started,expected", [(True, True, 0), (True, False, 1), (False, False, 1)])
async def test_grok_only_suppresses_committed_farewell_duplicate(provider, armed, started, expected):
    from src.core.models import CallSession
    provider._tool_owner_session = CallSession(call_id=provider._call_id, caller_channel_id="caller")
    provider._hangup_fallback_armed = armed
    engine = SimpleNamespace(_terminal_hangup_started={provider._call_id} if started else set())
    provider._ari_client = SimpleNamespace(engine=engine)
    provider._handle_function_call = AsyncMock()
    await provider._handle_event({
        "type": "response.output_item.done", "response_id": "farewell",
        "item": {"type": "function_call", "name": "hangup_call", "call_id": "tool-id"},
    })
    await asyncio.sleep(0)
    assert provider._handle_function_call.await_count == expected
    assert ("farewell" in provider._response_done_events) is bool(expected)
