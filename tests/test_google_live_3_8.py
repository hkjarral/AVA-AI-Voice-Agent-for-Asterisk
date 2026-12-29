"""Gemini 3.8 and 4 Live protocol and lifecycle regressions."""

import asyncio
import base64
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import GoogleProviderConfig
from src.providers.google_live import GoogleLiveProvider
from src.tools.context import ToolExecutionContext
from src.tools.base import (
    ToolCategory, ToolDefinition, ToolExecutionBehavior, ToolResponseScheduling,
)
from src.tools.telephony.check_extension_status import CheckExtensionStatusTool


@pytest.mark.parametrize("model,enabled,expected", [
    ("gemini-3.8-live", True, True),
    ("models/gemini-3.8-live", True, True),
    ("gemini-4-live", True, True),
    ("gemini-live-1", True, True),
    ("models/gemini-live-1", False, False),
    ("gemini-live-duplex-1", True, False),
    ("models/gemini-4-live", False, False),
    ("gemini-4-live-translate", True, False),
    ("gemini-3.8-live", False, False),
    ("gemini-live-2.5-flash-native-audio", True, False),
])
def test_full_duplex_barge_in_is_model_specific_and_can_be_rolled_back(model, enabled, expected):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model, full_duplex_barge_in_3_8=enabled),
        on_event=lambda event: None,
    )
    assert provider.uses_full_duplex_barge_in() is expected


def test_tool_policy_defaults_blocking_and_status_check_is_explicitly_non_blocking():
    assert ToolDefinition(name="write_record", description="", category=ToolCategory.BUSINESS).execution_behavior == ToolExecutionBehavior.BLOCKING
    assert CheckExtensionStatusTool().definition.execution_behavior == ToolExecutionBehavior.NON_BLOCKING


@pytest.mark.asyncio
@pytest.mark.parametrize("model,use_vertex,audio_active,expect_prompt", [
    ("gemini-3.8-live", True, True, False),
    ("gemini-3.8-live", False, True, False),
    ("gemini-4-live", False, True, False),
    ("gemini-4-live", False, False, True),
    ("gemini-live-1", False, True, False),
    ("gemini-live-1", False, False, True),
    ("gemini-3.8-live", True, False, True),
    ("gemini-live-2.5-flash-native-audio", True, True, True),
])
async def test_hangup_tool_preserves_active_farewell_without_changing_legacy_prompt(
    monkeypatch, model, use_vertex, audio_active, expect_prompt,
):
    events = AsyncMock()
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model, use_vertex_ai=use_vertex),
        on_event=events,
    )
    provider._call_id = "call-farewell"
    provider._allowed_tools = ["hangup_call"]
    provider._in_audio_burst = audio_active
    provider._turn_has_assistant_output = audio_active
    provider._output_transcription_buffer = "Thanks for calling! Have a great day!" if audio_active else ""
    sent = []

    async def capture(payload):
        sent.append(payload)
        if model in {"gemini-4-live", "gemini-live-1"} and audio_active and "toolResponse" in payload:
            # PCM can arrive while the response is being sent.
            await provider._handle_audio_output(base64.b64encode(b"\x11\x22" * 2400).decode())
        if model == "gemini-3.8-live" and audio_active and "toolResponse" in payload:
            # The provider can begin its post-tool continuation before the
            # send await returns; it must already be caller-muted.
            await provider._handle_audio_output("AA==")
        return True

    monkeypatch.setattr(provider, "_send_message", capture)
    monkeypatch.setattr(provider, "_ensure_hangup_fallback_watchdog", AsyncMock())
    monkeypatch.setattr(provider._tool_adapter, "execute_tool", AsyncMock(return_value={
        "status": "success", "will_hangup": True, "message": "Have a great day!",
    }))
    monkeypatch.setattr(provider, "_track_conversation_message", AsyncMock())
    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", AsyncMock(return_value=None))
    monkeypatch.setattr("src.providers.google_live.record_in_call_tool_result", AsyncMock())

    await provider._handle_tool_call({"toolCall": {"functionCalls": [
        {"id": "fc-hangup", "name": "hangup_call", "args": {"farewell_message": "Have a great day!"}}
    ]}})

    assert len(sent) == (2 if expect_prompt else 1)
    assert "toolResponse" in sent[0]
    if expect_prompt:
        assert "clientContent" in sent[1]
    elif model in {"gemini-4-live", "gemini-live-1"}:
        assert not provider._terminal_audio_cutoff_after_tool
        assert provider._hangup_after_response and provider._hangup_fallback_audio_started
        assert not provider._force_farewell_sent
        assert all(c.args[0]["type"] == "AgentAudio" for c in events.await_args_list)
        part = {"inlineData": {
            "mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(b"\x11\x22" * 2400).decode(),
        }}
        await provider._handle_server_content({"serverContent": {
            "modelTurn": {"parts": [part]}, "turnComplete": True,
        }})
        assert provider._terminal_audio_cutoff_after_tool
        await provider._handle_server_content({"serverContent": {
            "modelTurn": {"parts": [part]}, "turnComplete": True,
        }})
        assert [c.args[0]["type"] for c in events.await_args_list] == [
            "AgentAudio", "AgentAudio", "AgentAudioDone", "HangupReady",
        ]
    else:
        assert provider._terminal_audio_cutoff_after_tool is True
        assert provider._force_farewell_sent is False
        response = sent[0]["toolResponse"]["functionResponses"][0]["response"]
        assert "do not speak again" in response["message"]
        assert "instruction" not in response
        assert [call.args[0]["type"] for call in events.await_args_list] == [
            "AgentAudioDone", "HangupReady",
        ]
        assert provider._hangup_after_response is False
        assert provider._last_final_assistant_text == "Thanks for calling! Have a great day!"
        await provider._handle_server_content({"serverContent": {
            "outputTranscription": {"text": "The call has been disconnected."},
            "modelTurn": {"parts": [{"inlineData": {
                "mimeType": "audio/pcm;rate=24000", "data": "AA==",
            }}]},
        }})
        assert provider._output_transcription_buffer == ""
        assert len(events.await_args_list) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_uses_shared_tool_policy_for_declaration_and_result(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-policy"
    definition = ToolDefinition(
        name="readonly_lookup", description="", category=ToolCategory.BUSINESS,
        execution_behavior=ToolExecutionBehavior.NON_BLOCKING,
        response_scheduling=ToolResponseScheduling.SILENT,
    )
    monkeypatch.setattr(provider._tool_adapter.registry, "get", lambda name: SimpleNamespace(definition=definition) if name == "readonly_lookup" else None)
    monkeypatch.setattr(provider._tool_adapter, "format_tools", lambda names: [{"functionDeclarations": [{"name": "readonly_lookup"}]}])
    sent = []

    async def capture(payload):
        sent.append(payload)
        return True

    monkeypatch.setattr(provider, "_send_message", capture)
    await provider._send_setup({"tools": ["readonly_lookup"]})
    assert sent[0]["setup"]["tools"][0]["functionDeclarations"][0]["behavior"] == "NON_BLOCKING"

    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", AsyncMock(return_value={"status": "success"}))
    for call_id in ("first-fixture-call", "second-fixture-call"):
        await provider._handle_tool_call({"toolCall": {"functionCalls": [
            {"id": call_id, "name": "readonly_lookup", "args": {}}
        ]}})
        response, = sent[-1]["toolResponse"]["functionResponses"]
        assert response["id"] == call_id
        assert response["name"] == "readonly_lookup"
        assert response["response"]["scheduling"] == "SILENT"


@pytest.mark.asyncio
@pytest.mark.parametrize("model,use_vertex", [
    ("gemini-3.8-live", False), ("gemini-3.8-live", True), ("models/gemini-4-live", False), ("models/gemini-live-1", False),
])
async def test_fast_live_setup_is_audio_only_and_tools_are_blocking(monkeypatch, model, use_vertex):
    config = GoogleProviderConfig(
        llm_model=model, use_vertex_ai=use_vertex,
        vertex_project="test-project", response_modalities="audio_text",
    )
    provider = GoogleLiveProvider(config=config, on_event=lambda event: None)
    provider._call_id = "call-1"
    sent = []

    async def capture(payload):
        sent.append(payload)
        return True

    monkeypatch.setattr(provider, "_send_message", capture)
    monkeypatch.setattr(provider._tool_adapter, "format_tools", lambda names: [
        {"functionDeclarations": [{"name": "hangup_call"}, {"name": "check_extension_status"}]}
    ])
    await provider._send_setup({"tools": ["hangup_call", "check_extension_status"]})

    setup = sent[0]["setup"]
    prefix = "projects/test-project/locations/us-central1/publishers/google/models/" if use_vertex else "models/"
    assert setup["model"] == prefix + model.removeprefix("models/")
    assert "thinkingConfig" not in setup["generationConfig"]
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert setup["tools"][0]["functionDeclarations"][0]["behavior"] == "BLOCKING"
    assert setup["tools"][0]["functionDeclarations"][1]["behavior"] == "NON_BLOCKING"


@pytest.mark.asyncio
@pytest.mark.parametrize("model,use_vertex,expects_id", [
    ("gemini-3.8-live", False, True),
    ("gemini-4-live", False, True),
    ("gemini-live-1", False, True),
    ("gemini-3.8-live", True, True),
    ("gemini-live-2.5-flash-native-audio", True, False),
])
async def test_tool_response_id_matches_model_protocol(monkeypatch, model, use_vertex, expects_id):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model, use_vertex_ai=use_vertex),
        on_event=lambda event: None,
    )
    provider._call_id = "call-1"
    sent = []

    async def capture(payload):
        sent.append(payload)
        return True

    async def blocked(self, tool_name):
        return {"status": "error", "message": "Not allowed in this test"}

    monkeypatch.setattr(provider, "_send_message", capture)
    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", blocked)
    await provider._handle_tool_call({"toolCall": {"functionCalls": [
        {"id": "fc-1", "name": "check_extension_status", "args": {"extension": "100"}}
    ]}})

    response = sent[0]["toolResponse"]["functionResponses"][0]
    assert response.get("id") == ("fc-1" if expects_id else None)
    assert response["name"] == "check_extension_status"
    if model in {"gemini-3.8-live", "gemini-4-live", "gemini-live-1"}:
        assert response["response"]["scheduling"] == "WHEN_IDLE"
        assert response["response"]["retryable"] is False
    else:
        assert "scheduling" not in response["response"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_cancellation_reaches_in_flight_tool_without_blocking_receive(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-1"
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def running_tool(data):
        started.set()
        try:
            await asyncio.wait_for(asyncio.Future(), 3)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(provider, "_handle_tool_call", running_tool)
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-1", "name": "check_extension_status", "args": {}}
    ]}})
    await asyncio.wait_for(started.wait(), 1)
    await provider._handle_server_message({"toolCallCancellation": {"ids": ["fc-1"]}})
    await asyncio.wait_for(cancelled.wait(), 1)
    await asyncio.sleep(0)
    assert provider._tool_call_tasks == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_does_not_cancel_active_call_state_tool_mid_action(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-1"
    started = asyncio.Event()
    release = asyncio.Event()
    completed = asyncio.Event()

    async def running_tool(data):
        provider._active_tool_call_ids.add("fc-1")
        started.set()
        await asyncio.wait_for(release.wait(), 3)
        completed.set()

    monkeypatch.setattr(provider, "_handle_tool_call", running_tool)
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-1", "name": "attended_transfer", "args": {}}
    ]}})
    await asyncio.wait_for(started.wait(), 1)
    await provider._handle_server_message({"toolCallCancellation": {"ids": ["fc-1"]}})
    assert not completed.is_set()
    assert not provider._tool_call_tasks["fc-1"].cancelled()
    release.set()
    await asyncio.wait_for(completed.wait(), 1)
    await asyncio.sleep(0)
    assert provider._tool_call_tasks == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_cancellation_skips_queued_blocking_tool_and_duplicate_id(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-queued"
    started = asyncio.Event()
    release = asyncio.Event()
    executed = []

    async def run_tool(data):
        call_id = data["toolCall"]["functionCalls"][0]["id"]
        executed.append(call_id)
        if call_id == "fc-first":
            started.set()
            await asyncio.wait_for(release.wait(), 3)

    monkeypatch.setattr(provider, "_handle_tool_call", run_tool)
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-first", "name": "attended_transfer", "args": {}},
        {"id": "fc-second", "name": "hangup_call", "args": {}},
    ]}})
    await asyncio.wait_for(started.wait(), 1)
    await provider._handle_server_message({"toolCallCancellation": {"ids": ["fc-second"]}})
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert executed == ["fc-first"]
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-first", "name": "attended_transfer", "args": {}}
    ]}})
    await asyncio.sleep(0)
    assert executed == ["fc-first"]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_teardown_preserves_active_mutation_and_suppresses_late_reply(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-state"
    provider._allowed_tools = ["attended_transfer"]
    provider.TOOL_DRAIN_GRACE_SEC = 0.01
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    sent = AsyncMock(return_value=True)
    recorded = AsyncMock()

    async def execute(_name, _args, _context):
        started.set()
        try:
            await asyncio.wait_for(release.wait(), 3)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {"status": "success"}

    monkeypatch.setattr(provider._tool_adapter, "execute_tool", execute)
    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", AsyncMock(return_value=None))
    monkeypatch.setattr(provider, "_send_message", sent)
    monkeypatch.setattr("src.providers.google_live.record_in_call_tool_result", recorded)
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-transfer", "name": "attended_transfer", "args": {}}
    ]}})
    await asyncio.wait_for(started.wait(), 1)
    await provider.stop_session()
    assert not cancelled.is_set()
    assert provider._call_id is None
    assert len(provider._detached_tool_tasks) == 1
    release.set()
    await asyncio.wait_for(next(iter(provider._detached_tool_tasks)), 1)
    await asyncio.sleep(0)
    assert recorded.await_args.kwargs["call_id"] == "call-state"
    sent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-3.8-live", "gemini-4-live", "gemini-live-1"])
async def test_fast_live_teardown_cancels_tool_before_mutation_starts(monkeypatch, model):
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(llm_model=model),
        on_event=lambda event: None,
    )
    provider._call_id = "call-before-execution"
    provider._allowed_tools = ["attended_transfer"]
    checking = asyncio.Event()
    cancelled = asyncio.Event()
    execute = AsyncMock(return_value={"status": "success"})

    async def slow_guard(_self, _name):
        checking.set()
        try:
            await asyncio.wait_for(asyncio.Future(), 3)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", slow_guard)
    monkeypatch.setattr(provider._tool_adapter, "execute_tool", execute)
    await provider._handle_server_message({"toolCall": {"functionCalls": [
        {"id": "fc-transfer", "name": "attended_transfer", "args": {}}
    ]}})
    await asyncio.wait_for(checking.wait(), 1)
    await provider.stop_session()
    assert cancelled.is_set()
    execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("settings,reason", [
    ({"use_vertex_ai": True}, "Developer API"),
    ({"thinking_level": "high"}, "fast mode"),
])
@pytest.mark.parametrize("model", ["gemini-4-live", "gemini-live-1"])
async def test_fast_live_rejects_unqualified_modes_before_sending(model, settings, reason):
    with pytest.raises(ValueError, match=reason):
        GoogleProviderConfig(llm_model="models/" + model, **settings)
    config = GoogleProviderConfig(llm_model="models/" + model)
    provider = GoogleLiveProvider(config=config, on_event=lambda event: None)
    for key, value in settings.items():
        setattr(config, key, value)
    provider._send_message = AsyncMock()
    with pytest.raises(ValueError, match=reason):
        await provider._send_setup({})
    provider._send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-4-live", "gemini-live-1"])
async def test_fast_live_missing_turn_boundary_closes_once_after_audio_idle(model):
    events = AsyncMock()
    p = GoogleLiveProvider(config=GoogleProviderConfig(llm_model=model), on_event=events)
    p._call_id = "idle-farewell"
    p._hangup_after_response = p._hangup_fallback_armed = p._hangup_fallback_audio_started = True
    p._in_audio_burst = p._turn_has_assistant_output = True
    p._hangup_fallback_armed_at = p._last_audio_out_monotonic = time.monotonic() - 30
    await asyncio.wait_for(p._hangup_fallback_watchdog_loop(), timeout=1)
    await p._handle_audio_output(base64.b64encode(b"\x11\x22" * 2400).decode())
    await p._handle_turn_complete()
    assert [c.args[0]["type"] for c in events.await_args_list] == ["AgentAudioDone", "HangupReady"]


@pytest.mark.asyncio
@pytest.mark.parametrize("watchdog_first", [False, True])
@pytest.mark.parametrize("model", ["gemini-4-live", "gemini-live-1"])
async def test_fast_live_turn_and_idle_timeout_racing_playback_drain(model, watchdog_first):
    events = []

    tasks = []
    release = asyncio.Event()

    async def drain(event):
        events.append(event["type"])
        if event["type"] == "AgentAudioDone":
            # The transport drain yields to the other completion path. That
            # path may itself still be awaiting hangup when the drain ends.
            competing = p._handle_turn_complete if watchdog_first else p._hangup_fallback_watchdog_loop
            tasks.append(asyncio.create_task(competing()))
            await asyncio.sleep(0)
        elif event["type"] == "HangupReady" and asyncio.current_task() in tasks:
            await release.wait()

    p = GoogleLiveProvider(config=GoogleProviderConfig(llm_model=model), on_event=drain)
    p._call_id = "concurrent-farewell"
    p._hangup_after_response = p._hangup_fallback_armed = p._hangup_fallback_audio_started = True
    p._in_audio_burst = p._turn_has_assistant_output = True
    p._hangup_fallback_armed_at = p._last_audio_out_monotonic = time.monotonic() - 30
    finish = p._hangup_fallback_watchdog_loop if watchdog_first else p._handle_turn_complete
    try:
        await asyncio.wait_for(finish(), timeout=1)
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    assert events == ["AgentAudioDone", "HangupReady"]


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["generation", "turn", "interrupted", "interrupted_turn", "replacement"])
@pytest.mark.parametrize("model", ["gemini-4-live", "gemini-live-1"])
async def test_fast_live_hangup_retains_farewell_during_tool_execution(model, monkeypatch, boundary):
    events = AsyncMock()
    p = GoogleLiveProvider(config=GoogleProviderConfig(
        llm_model=model, long_audio_playback_enabled=True,
    ), on_event=events)
    p._call_id = "hangup-during-generation"
    p._allowed_tools = ["hangup_call"]
    p._session_store = None
    p._track_conversation_message = AsyncMock()
    p._send_message = AsyncMock(return_value=True)
    p._ensure_hangup_fallback_watchdog = AsyncMock()
    monkeypatch.setattr(ToolExecutionContext, "get_tool_block_response", AsyncMock(return_value=None))
    monkeypatch.setattr("src.providers.google_live.record_in_call_tool_result", AsyncMock())
    await p._handle_server_content({"serverContent": {"modelTurn": {"parts": [{"inlineData": {
        "mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(bytes(4800)).decode(),
    }}]}}})

    async def execute(*args, **kwargs):
        await p._handle_server_content({"serverContent": {"generationComplete": True}})
        if boundary == "turn":
            await p._handle_server_content({"serverContent": {"turnComplete": True}})
        elif boundary in ("interrupted", "interrupted_turn", "replacement"):
            await p._handle_server_content({"serverContent": {"interrupted": True}})
            if boundary != "interrupted":
                await p._handle_server_content({"serverContent": {"turnComplete": True}})
            if boundary == "replacement":
                await p._handle_audio_output(base64.b64encode(bytes(4800)).decode())
                assert p._audio_response_id == 2
        return {"status": "success", "will_hangup": True, "message": "Goodbye."}

    monkeypatch.setattr(p._tool_adapter, "execute_tool", execute)
    await p._handle_tool_call({"toolCall": {"functionCalls": [
        {"id": "fc-end", "name": "hangup_call", "args": {}},
    ]}})
    sent = [c.args[0] for c in p._send_message.await_args_list]
    assert "toolResponse" in sent[0]
    assert any("clientContent" in msg for msg in sent) == (boundary not in ("generation", "turn"))
    if boundary == "generation":
        await p._handle_server_content({"serverContent": {"turnComplete": True}})
        assert [c.args[0]["type"] for c in events.await_args_list].count("HangupReady") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gemini-4-live", "gemini-live-1"])
async def test_fast_live_greeting_is_requested_once_and_complete_audio_is_delivered(model):
    events = AsyncMock()
    p = GoogleLiveProvider(config=GoogleProviderConfig(
        llm_model=model, greeting="Welcome to AVA.", playback_prefill_ms=200,
        target_encoding="slin16", target_sample_rate_hz=24000,
        output_sample_rate_hz=24000,
    ), on_event=events)
    p._call_id = "greeting-parity"
    p._send_message = AsyncMock(return_value=True)
    p._track_conversation_message = AsyncMock()
    await p._handle_setup_complete({"setupComplete": {}})
    await p._handle_setup_complete({"setupComplete": {}})
    p._send_message.assert_awaited_once()
    payload = p._send_message.await_args.args[0]
    assert payload["clientContent"]["turnComplete"] is True
    assert "Welcome to AVA." in payload["clientContent"]["turns"][0]["parts"][0]["text"]
    assert p._send_message.await_args.kwargs["stage_purpose"] == "greeting"
    pcm = b"\x11\x22" * 1200
    await p._handle_server_content({"serverContent": {"modelTurn": {"parts": [{
        "inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(pcm).decode()},
    }]}, "generationComplete": True}})
    await p._handle_server_content({"serverContent": {"turnComplete": True}})
    received = [call.args[0] for call in events.await_args_list]
    assert b"".join(event["data"] for event in received if event["type"] == "AgentAudio") == pcm
    assert [event["type"] for event in received].count("AgentAudioDone") == 1
    assert not any(event["type"] == "HangupReady" for event in received)


@pytest.mark.asyncio
@pytest.mark.parametrize("vertex,enabled,hints,expected", [
    (False, True, ["uk-UA"], {"languageCodes": ["uk-UA"]}),
    (False, True, [" uk-UA ", "UK-ua", "ru-RU"], {"languageCodes": ["uk-UA", "ru-RU"]}),
    (False, True, ["zh-Hant-TW", "es-419", "en"], {"languageCodes": ["zh-Hant-TW", "es-419", "en"]}),
    (False, True, [], {}),
    (False, True, "uk-UA", {}),
    (False, True, ["uk-UA", None], {}),
    (False, True, ["uk_UA"], {}),
    (True, True, ["uk-UA"], {}),
    ("fallback", True, ["uk-UA"], {}),
    (False, False, ["uk-UA"], None),
])
async def test_caller_language_hints_only_affect_developer_input(monkeypatch, vertex, enabled, hints, expected):
    provider = GoogleLiveProvider(config=GoogleProviderConfig(
        llm_model="gemini-3.8-live", use_vertex_ai=bool(vertex), vertex_project="test-project",
        enable_input_transcription=enabled, enable_output_transcription=True,
    ), on_event=lambda event: None)
    if vertex == "fallback":
        provider._vertex_active = False
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(provider, "_send_message", send)
    for context, transcription in [
        ({"input_language_codes": hints}, expected),
        ({}, {} if enabled else None),
    ]:
        await provider._send_setup(context)
        setup = send.await_args.args[0]["setup"]
        if transcription is None:
            assert "inputAudioTranscription" not in setup
        else:
            assert setup["inputAudioTranscription"] == transcription
        assert setup["outputAudioTranscription"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("google", [True, False])
async def test_engine_forwards_agent_hints_only_to_google(google):
    from src.core.transport_orchestrator import ContextConfig
    from tests.test_engine_provider_failure_v701 import _make_engine, _register_session, _NoGreetingProvider

    engine = _make_engine("leave_open")
    session = await _register_session(engine)
    session.context_name = "desk"
    session.provider_name = "named"
    provider = (GoogleLiveProvider(config=GoogleProviderConfig(llm_model="gemini-3.8-live"),
                                   on_event=lambda event: None)
                if google else _NoGreetingProvider())
    provider.start_session = AsyncMock()
    provider.play_initial_greeting = AsyncMock()
    engine.provider_factories["named"] = lambda: provider
    engine.providers["named"] = provider
    engine._get_provider_kind = lambda _: "google_live" if google else "local"
    engine.transport_orchestrator.get_context_config.return_value = ContextConfig(
        provider="named", prompt="Welcome", tools=[], input_language_codes=["uk-UA"],
    )
    await engine._start_provider_session(session.call_id)
    context = provider.start_session.await_args.kwargs["context"]
    if google:
        assert context["input_language_codes"] == ["uk-UA"]
        provider._send_message = AsyncMock(return_value=True)
        await provider._send_setup(context)
        assert provider._send_message.await_args.args[0]["setup"]["inputAudioTranscription"] == {
            "languageCodes": ["uk-UA"],
        }
    else:
        assert "input_language_codes" not in context
