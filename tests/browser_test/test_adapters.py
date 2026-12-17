import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core.browser_audio_adapters import RealtimeAudio, simulated_realtime_tool
from src.audio.transports.browser_test import AudioTestError, BrowserOutput


@pytest.mark.asyncio
async def test_setup_ack_deadline_names_the_selected_model():
    provider = SimpleNamespace(
        config=SimpleNamespace(model="fixture-model"),
        _session_ack_event=asyncio.Event(),
        start_session=AsyncMock(),
        stop_session=AsyncMock(),
    )
    driver = RealtimeAudio(
        provider, "demo", "openai_realtime", "browser-session", {}, BrowserOutput(), timeout=0.02
    )
    with pytest.raises(AudioTestError, match="demo.*fixture-model.*acknowledge"):
        await driver.start()
    await driver.close()
    provider.stop_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_realtime_16k_pcm_and_provider_barge_in():
    ack = asyncio.Event()
    ack.set()
    provider = SimpleNamespace(
        config=SimpleNamespace(model="fixture-model", provider_input_sample_rate_hz=24000),
        _session_ack_event=ack,
        start_session=AsyncMock(),
        stop_session=AsyncMock(),
        send_audio=AsyncMock(),
    )
    output = BrowserOutput()
    driver = RealtimeAudio(provider, "demo", "openai_realtime", "browser-session", {}, output)
    await driver.start()
    await driver.audio(b"\x01\x02" * 320)
    sent = provider.send_audio.await_args
    assert sent.kwargs["sample_rate"] == 24000 and 950 <= len(sent.args[0]) <= 960
    await driver.event(
        {"type": "AgentAudio", "data": b"\x01\x02" * 480, "encoding": "linear16", "sample_rate": 24000}
    )
    assert 636 <= sum(map(len, output.frames)) <= 642
    await driver.event({"type": "ProviderBargeIn"})
    assert not output.frames and output.controls[-1]["type"] == "interrupt"
    await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,event",
    [
        ("openai_realtime", {"item": {"name": "hangup_call", "call_id": "demo"}}),
        ("grok", {"item": {"name": "hangup_call", "call_id": "demo"}}),
        ("deepgram", {"functions": [{"name": "hangup_call", "id": "demo"}]}),
        ("google_live", {"toolCall": {"functionCalls": [{"name": "hangup_call", "id": "demo"}]}}),
    ],
)
async def test_provider_tool_call_returns_fixed_result_without_execution(kind, event):
    output = BrowserOutput()
    send = AsyncMock()
    await simulated_realtime_tool(kind, event, send, output, {"hangup_call"})
    assert any("not run in a test" in str(call) for call in send.await_args_list)
    assert list(output.controls) == [{"type": "would_call", "tool": "hangup_call"}]


@pytest.mark.asyncio
async def test_pipeline_uses_isolated_components_and_simulates_tool():
    from src.core.browser_pipeline_audio import BrowserPipelineAudio
    from src.pipelines.base import LLMResponse
    from unittest.mock import Mock
    from src.core.vad_manager import VADResult

    stt, llm, tts = (AsyncMock() for _ in range(3))
    stt.transcribe.return_value = "hello"
    llm.generate.side_effect = [
        LLMResponse(tool_calls=[{"id": "demo", "name": "hangup_call", "arguments": {}}]),
        LLMResponse(text="Hello"),
    ]

    async def samples(*args):
        yield b"\x01\x02" * 320

    tts.synthesize = samples
    resolution = SimpleNamespace(
        stt_adapter=stt, llm_adapter=llm, tts_adapter=tts, stt_options={}, llm_options={}, tts_options={}
    )
    orchestrator = SimpleNamespace(_build_resolution=Mock(return_value=resolution))
    engine = SimpleNamespace(
        pipeline_orchestrator=orchestrator, config=SimpleNamespace(pipelines={"demo": object()})
    )
    output = BrowserOutput()
    driver = BrowserPipelineAudio(
        engine,
        "demo",
        "browser-session",
        {"tools": ["hangup_call"], "prompt": "hello", "voice": None},
        output,
    )
    await driver.start()
    driver.vad.process_frame = AsyncMock(
        side_effect=[SimpleNamespace(is_speech=True), SimpleNamespace(is_speech=False)]
    )
    await driver.audio(b"\x01\x02" * 320)
    await driver.audio(b"\x00\x00" * 320)
    await asyncio.wait_for(driver.turn, 1)
    assert b"".join(output.frames) == b"\x01\x02" * 320
    assert {"type": "would_call", "tool": "hangup_call"} in output.controls
    assert "not run in a test" in str(llm.generate.await_args)
    await driver.close()
    for component in (stt, llm, tts):
        component.close_call.assert_awaited_once_with("browser-session")
        component.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_local_full_agent_uses_scoped_vad_to_interrupt_its_response():
    provider = SimpleNamespace(on_event=None, send_audio=AsyncMock(), notify_barge_in=AsyncMock())
    output = BrowserOutput()
    driver = RealtimeAudio(provider, "local", "local", "browser-fixture", {"tools": []}, output)
    driver.vad.process_frame = AsyncMock(return_value=SimpleNamespace(is_speech=True))
    await driver.event(
        {"type": "AgentAudio", "data": b"\x01\x02" * 320, "encoding": "pcm16", "sample_rate": 16000}
    )
    await driver.audio(b"\x03\x04" * 320)
    provider.notify_barge_in.assert_awaited_once_with("browser-fixture", rollback_assistant=True)
    assert not output.frames
    assert list(output.controls) == [{"type": "interrupt"}]


def test_private_cloud_instances_use_selected_persona_and_keep_live_templates_intact():
    from src.core.browser_audio_adapters import _private_provider
    from src.config import DeepgramProviderConfig, GoogleProviderConfig, LLMConfig

    for kind, cls in [("deepgram", DeepgramProviderConfig), ("google_live", GoogleProviderConfig)]:
        template = SimpleNamespace(
            config=cls(api_key="fixture", greeting="Live greeting", instructions="Live role"),
            llm_config=LLMConfig(),
        )
        native = _private_provider(
            SimpleNamespace(providers={"demo": template}),
            "demo",
            kind,
            {"tools": [], "prompt": "Browser role", "greeting": "Browser greeting"},
            BrowserOutput(),
        )
        assert native.config.instructions == "Browser role" and native.config.greeting == "Browser greeting"
        assert template.config.instructions == "Live role" and template.config.greeting == "Live greeting"


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck_close", [False, True])
async def test_close_slow_provider_releases_original_socket(monkeypatch, stuck_close):
    from unittest.mock import Mock
    from src.core import browser_audio_adapters as adapters

    entered = asyncio.Event()
    original = SimpleNamespace(close=AsyncMock(), transport=Mock())
    provider = SimpleNamespace(websocket=original, config={})

    async def stop():
        provider.websocket = None
        entered.set()
        await asyncio.Event().wait()

    async def close():
        if stuck_close:
            await asyncio.Event().wait()

    original.close.side_effect = close
    provider.stop_session = stop
    driver = RealtimeAudio(provider, "studio", "openai_realtime", "test", {}, BrowserOutput())
    monkeypatch.setattr(adapters, "PROVIDER_STOP_TIMEOUT", .02, raising=False)
    monkeypatch.setattr(adapters, "SOCKET_CLOSE_TIMEOUT", .02, raising=False)
    await asyncio.wait_for(driver.close(), .15)
    assert entered.is_set()
    original.close.assert_awaited_once()
    assert original.transport.abort.call_count == int(stuck_close)


@pytest.mark.asyncio
async def test_deepgram_exhausted_settings_retries_report_setup_failure_before_ack():
    from src.config import DeepgramProviderConfig, LLMConfig
    from src.core.browser_audio_adapters import _private_provider

    output = BrowserOutput()
    template = SimpleNamespace(config=DeepgramProviderConfig(api_key="fixture"), llm_config=LLMConfig())
    native = _private_provider(SimpleNamespace(providers={"desk": template}), "desk", "deepgram", {"tools": []}, output)
    native._ack_event = asyncio.Event()
    native.stop_session = AsyncMock()

    async def reject(*args, **kwargs):
        native._schedule_settings_failure_stop()

    native.start_session = reject
    driver = RealtimeAudio(native, "desk", "deepgram", "test", {}, output, timeout=.05)
    with pytest.raises(AudioTestError, match="provider rejected the session settings"):
        await driver.start()
    await driver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("during_setup", [True, False])
async def test_provider_catching_callback_errors_still_ends_audio_test(during_setup):
    output = BrowserOutput()
    native = SimpleNamespace(config={"model": "fixture"}, _session_ack_event=asyncio.Event())

    async def deliver_bad_audio():
        # Native receive loops may catch exceptions emitted by their callback.
        try:
            await native.on_event({"type": "AgentAudio", "encoding": "bad", "sample_rate": 16000})
        except Exception:
            pass

    async def start(*args, **kwargs):
        if during_setup:
            await deliver_bad_audio()
        else:
            native._session_ack_event.set()

    native.start_session = start
    driver = RealtimeAudio(native, "desk", "openai_realtime", "test", {}, output, timeout=.05)
    if during_setup:
        with pytest.raises(AudioTestError, match="unsupported audio format"):
            await driver.start()
    else:
        await driver.start()
        await deliver_bad_audio()
        with pytest.raises(AudioTestError, match="unsupported audio format"):
            await asyncio.wait_for(output.write(AsyncMock()), .05)


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-live-1", "gemini-4-live", "gemini-3.8-live", "gemini-3.1-flash-live-preview"])
async def test_google_browser_hangup_returns_simulated_result_through_dispatch(model):
    from src.config import GoogleProviderConfig
    from src.core.browser_audio_adapters import _private_provider

    output = BrowserOutput()
    template = SimpleNamespace(config=GoogleProviderConfig(llm_model=model))
    provider = _private_provider(
        SimpleNamespace(providers={"demo": template}), "demo", "google_live",
        {"tools": ["hangup_call"]}, output,
    )
    provider._call_id = "browser-fixture"
    provider._send_message = AsyncMock()
    provider._tool_adapter.execute_tool = AsyncMock()
    await provider._handle_server_message({
        "toolCall": {"functionCalls": [{"id": "demo", "name": "hangup_call", "args": {}}]},
    })
    if model in provider.DUPLEX_LIVE_MODELS:
        await asyncio.wait_for(provider._tool_call_tasks["demo"], timeout=1)
    provider._tool_adapter.execute_tool.assert_not_awaited()
    provider._send_message.assert_awaited_once_with({
        "toolResponse": {"functionResponses": [
            {"id": "demo", "name": "hangup_call", "response": {"result": "not run in a test"}}
        ]}
    })
    assert list(output.controls) == [{"type": "would_call", "tool": "hangup_call"}]
