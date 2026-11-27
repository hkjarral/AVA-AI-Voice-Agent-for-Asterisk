"""Drive call-stage evidence through registered engines and media/tool handlers."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.audio.audiosocket_protocol import AudioSocketAudioFrame
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.engine import Engine
from src.tools.context import ToolExecutionContext
from src.tools.telephony.unified_transfer import UnifiedTransferTool
from tests.test_greeting_media_ready import make_stream


async def call():
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine.conversation_coordinator = None
    session = CallSession("call", "call", audiosocket_conn_id="conn")
    await engine._save_session(session, new=True)
    return engine, session


@pytest.mark.asyncio
async def test_registration_and_pre_session_record(monkeypatch):
    engine, session = await call()
    assert session.stage_events.to_dict()["events"]["session_registered"]["source"] == "engine"
    store = SimpleNamespace(_enabled=True, save=AsyncMock(return_value=True))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=store))
    await engine._persist_abandoned_call_history("before")
    from src.core.call_stages import explain
    assert explain(vars(store.save.await_args.args[0]))["legacy"] is False


@pytest.mark.asyncio
async def test_default_hangup_evidence_and_serialization_failure(monkeypatch):
    engine, session = await call()
    store = SimpleNamespace(_enabled=True, save=AsyncMock(return_value=True))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=store))
    await engine._persist_call_history(session, "call")
    stages = store.save.await_args.args[0].diagnostics_snapshot["stage_events"]
    assert stages["hangup"]["side"] == "unknown"
    session.stage_events.to_dict = Mock(side_effect=RuntimeError())
    await engine._persist_call_history(session, "call")
    assert store.save.await_count == 2


@pytest.mark.asyncio
async def test_channel_destroyed_reports_cause_without_guessing_caller():
    engine, session = await call()
    engine._pre_stasis_channels = set()
    engine.pending_audiosocket_channels = {}
    engine._handle_outbound_channel_destroyed = AsyncMock()
    engine._cleanup_call = AsyncMock()
    for channel in ("unrelated", "call"):
        await engine._handle_channel_destroyed({"channel": {"id": channel}, "cause": 16})
    hangup = session.stage_events.to_dict()["hangup"]
    assert (hangup["side"], hangup["source"], hangup["cause"]) == ("remote", "asterisk", "16")


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["audiosocket", "externalmedia"])
async def test_first_valid_frame_with_media_guard_disabled(monkeypatch, transport):
    rig = await make_stream(monkeypatch, transport=transport, delay=0)
    engine = Engine.__new__(Engine)
    engine.streaming_playback_manager = rig.manager
    engine.session_store = rig.manager.session_store
    engine.config = SimpleNamespace(audio_transport=transport, barge_in=SimpleNamespace(enabled=False))
    engine._save_session = AsyncMock()
    engine._update_transport_profile = AsyncMock()
    engine._observe_no_input_audio = AsyncMock()
    engine._consume_attended_transfer_screening_audio = lambda *_: True
    engine._pipeline_forced = {}
    engine.audio_capture = Mock()
    engine.conn_to_channel = {"conn": "call", "old": "call"}
    engine.rtp_server = SimpleNamespace(owns_media_source=lambda _, ssrc: ssrc == 123)
    rig.session.media_rx_confirmed = True  # TALK_DETECT already fired.
    for valid in (False, True):
        if transport == "audiosocket":
            await engine._audiosocket_handle_audio("conn" if valid else "old", AudioSocketAudioFrame(bytes(320), 0x10, "slin", 8000))
        else:
            await engine._on_rtp_audio("call", 123 if valid else 999, bytes(640))
        assert rig.session.stage_events.seen_caller_frame is valid


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "event"), [
    ("pipeline-tts-greeting", "greeting_audio_first_sent"),
    ("pipeline-tts", "reply_audio_first_sent"),
    ("pipeline-tts-filler", None),
])
async def test_only_successful_non_silent_correlated_writes(monkeypatch, kind, event):
    rig = await make_stream(monkeypatch, kind=kind, delay=0)
    emit = rig.manager._emit_frame
    rig.manager._send_audio_chunk.return_value = False
    await emit("call", rig.sid, rig.frame, "ulaw", 8000, filler=False)
    rig.manager._send_audio_chunk.return_value = True
    await emit("call", rig.sid, bytes([255]) * len(rig.frame), "ulaw", 8000, filler=False)
    await emit("call", rig.sid, rig.frame, "ulaw", 8000, filler=True)
    assert not rig.session.stage_events.to_dict()["events"]
    await emit("call", rig.sid, rig.frame, "ulaw", 8000, filler=False)
    assert set(rig.session.stage_events.to_dict()["events"]) == ({event} if event else set())


@pytest.mark.asyncio
async def test_final_transcript_and_model_output_have_positive_provenance():
    engine, session = await call()
    for kind, final in [("Transcript", False), ("Transcript", True)]:
        await engine.on_provider_event({"type": kind, "role": "user", "call_id": "call", "is_final": final, "text": "hello"})
        assert ("user_transcript_first_final" in session.stage_events.to_dict()["events"]) is final
    for purpose in ("greeting", "model_reply"):
        await engine.on_provider_event({"type": "agent_transcript", "call_id": "call",
                                        "stage_purpose": purpose, "text": "synthetic"})
        assert ("model_output_first" in session.stage_events.to_dict()["events"]) is (purpose == "model_reply")


@pytest.mark.asyncio
@pytest.mark.parametrize(("accepted", "state"), [(True, "pbx_accepted"), (False, "failed"), (None, "requested")])
async def test_dialplan_transfer_requires_pbx_ack(accepted, state):
    engine, session = await call()
    async def handoff(*args, **kwargs):
        assert session.stage_events.to_dict()["transfer"]["state"] == "requested"
        return accepted
    ctx = ToolExecutionContext(call_id="call", caller_channel_id="call", session_store=engine.session_store,
                               ari_client=SimpleNamespace(continue_in_dialplan=handoff), tool_call_id="transfer-1")
    await UnifiedTransferTool()._continue_to_dialplan(context=ctx, target="5550101", description="test",
            transfer_type="extension", dialplan_context="test", transfer_state="dialplan")
    assert session.stage_events.to_dict()["transfer"]["state"] == state


@pytest.mark.asyncio
async def test_terminal_tool_status_is_attached_to_upstream_id():
    engine, session = await call()
    session.stage_events.tool_started("tool-1", "lookup")
    await engine.session_store.append_tool_call_if_active("call", {
        "name": "lookup", "tool_call_id": "tool-1", "status": "failed",
    })
    assert session.stage_events.to_dict()["tools"][0]["status"] == "failed"


def test_transfer_attempts_do_not_regress_on_delayed_or_duplicate_callbacks():
    from src.core.stage_events import StageRecorder
    rec = StageRecorder()
    rec.transfer("extension", "requested", evidence="handoff requested", attempt_id="a")
    rec.transfer("extension", "failed", evidence="PBX rejected", attempt_id="a")
    rec.transfer("extension", "requested", evidence="handoff requested", attempt_id="b")
    rec.transfer("extension", "pbx_accepted", evidence="PBX accepted", attempt_id="b")
    rec.transfer("extension", "requested", evidence="duplicate", attempt_id="b")
    rec.transfer("extension", "pbx_accepted", evidence="late callback", attempt_id="a")
    assert rec.to_dict()["transfer"]["state"] == "pbx_accepted"
    assert [row["state"] for row in rec.to_dict()["transfer"]["observations"]] == [
        "requested", "failed", "requested", "pbx_accepted",
    ]


@pytest.mark.asyncio
async def test_real_tool_execution_observes_start_before_running_and_safe_terminal():
    from src.tools.execution_history import execute_in_call_tool
    engine, session = await call()
    ctx = ToolExecutionContext(call_id="call", session_store=engine.session_store, tool_call_id="invocation")
    async def execute(params, context):
        row, = session.stage_events.to_dict()["tools"]
        assert row["start_ms"] is not None and row["end_ms"] is None
        return {"status": "error", "message": "synthetic-private-text"}
    result = await execute_in_call_tool(SimpleNamespace(execute=execute), {}, ctx, "lookup")
    assert result["status"] == "error"
    assert session.stage_events.to_dict()["tools"][0]["status"] == "failed"
    assert "synthetic-private-text" not in str(session.stage_events.to_dict())


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["user-final", "blind-accepted", "blind-rejected"])
async def test_persisted_handler_capture(monkeypatch, scenario):
    """Compare an actual teardown projection with the committed synthetic fixture."""
    import json
    from pathlib import Path
    from src.core.stage_events import StageRecorder
    from src.providers.openai_realtime import OpenAIRealtimeProvider

    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine.conversation_coordinator = None
    session = CallSession("synthetic-call", "synthetic-call", stage_events=StageRecorder(clock=lambda: 10.0))
    await engine._save_session(session, new=True)
    if scenario == "user-final":
        provider = OpenAIRealtimeProvider.__new__(OpenAIRealtimeProvider)
        provider.on_event = engine.on_provider_event
        provider._call_id = session.call_id
        await provider._emit_transcript("invented", is_final=True, role="user")
    else:
        ari = SimpleNamespace(continue_in_dialplan=AsyncMock(return_value=scenario == "blind-accepted"))
        context = ToolExecutionContext(call_id=session.call_id, caller_channel_id=session.call_id,
                                       session_store=engine.session_store, ari_client=ari, tool_call_id="synthetic-tool")
        await UnifiedTransferTool()._continue_to_dialplan(context=context, target="5550101", description="example",
            transfer_type="extension", dialplan_context="example", transfer_state="dialplan")
    store = SimpleNamespace(_enabled=True, save=AsyncMock(return_value=True))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=store))
    await engine._persist_call_history(session, session.call_id)
    record = store.save.await_args.args[0]
    projection = {"call_id": record.call_id, "outcome": record.outcome,
                  "diagnostics_snapshot": {"stage_events": record.diagnostics_snapshot["stage_events"]}}
    fixture = Path(__file__).parent / "fixtures" / "call_stage_cases" / f"handler-{scenario}.json"
    historical = json.loads(fixture.read_text())["record"]
    if scenario == "blind-accepted":
        old = historical["diagnostics_snapshot"]["stage_events"]["hangup"]
        assert old["side"] == "unknown"
        actual = projection["diagnostics_snapshot"]["stage_events"]["hangup"]
        assert actual == {**old, "side": "ava"}
        historical["diagnostics_snapshot"]["stage_events"]["hangup"] = actual
    assert historical == projection


def test_native_turn_attribution_requires_an_unambiguous_response_id():
    from src.providers.realtime_stage import RealtimeStageTurn
    turn = RealtimeStageTurn()
    turn.request("greeting")
    turn.created("g")
    assert turn.purpose("g") == "greeting"
    assert turn.purpose("old") is None
    turn.request("model_reply")  # provider committed a caller audio turn
    turn.request("announcement")  # competing AVA-authored no-input response
    turn.created("unattributable")
    assert turn.purpose("unattributable") is None
    turn.created("also-unattributable")
    turn.request("model_reply")
    turn.created("reply")
    assert turn.purpose("reply") == "model_reply"
    assert turn.purpose(None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [204, 404, 503])
async def test_hangup_observer_requires_positive_ari_acceptance(status):
    from src.ari_client import ARIClient
    engine, session = await call()
    client = ARIClient.__new__(ARIClient)
    client.engine = engine
    client.send_command = AsyncMock(return_value={"status": status})
    assert await client.hangup_channel("call") == (status in (204, 404))
    assert bool(session.stage_events.hangup_observation) == (status == 204)


@pytest.mark.asyncio
async def test_realtime_transcription_failure_persists_only_its_class():
    from src.config import OpenAIRealtimeProviderConfig
    from src.providers.openai_realtime import OpenAIRealtimeProvider
    engine, session = await call()
    provider = OpenAIRealtimeProvider(OpenAIRealtimeProviderConfig(api_key="synthetic"), on_event=engine.on_provider_event)
    provider._call_id = "call"
    await provider._handle_event({"type": "conversation.item.input_audio_transcription.failed",
        "error": {"code": "invalid_api_key", "message": "synthetic-private"}})
    block = session.stage_events.to_dict()
    assert block["errors"]["speech_recognised"]["error_class"] == "authentication"
    assert "synthetic-private" not in str(block)


def test_hangup_cause_attaches_after_accepted_agent_hangup():
    from src.core.stage_events import StageRecorder
    rec = StageRecorder()
    rec.hangup(side="ava", source="engine", cause=None)
    rec.hangup(side="unknown", source="asterisk", cause="16")
    row = rec.to_dict()["hangup"]
    assert (row["side"], row["cause"], row["cause_source"]) == ("ava", "16", "asterisk")


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "result", "status"), [
    ("lookup", {"status": "confirmation_required"}, "pending"), ("lookup", {"status": "pending"}, "pending"),
    ("lookup", {"status": "skipped"}, "skipped"), ("lookup", "booked", "ok"),
    ("mcp_lookup", {"content": [{"type": "text", "text": "done"}], "isError": False}, "ok"),
    ("mcp_lookup", {"isError": True}, "failed"), ("lookup", {}, "unknown"),
    ("transfer_call", {"status": "queue_fallback", "queue": "fixture"}, "pending"),
    ("blind_transfer", {"status": "queue_fallback"}, "pending"),  # canonical name for transfer_call
    ("cancel_transfer", {"status": "no_transfer"}, "skipped"),
    ("request_transcript", {"status": "disabled"}, "skipped"),
    ("lookup", {"status": "error", "error": "fixture"}, "failed"),
    ("lookup", {"status": "success", "error": "secondary diagnostic"}, "ok"),
    ("mcp_lookup", {"status": "success", "isError": True}, "failed"),
    ("lookup", {"status": "success", "success": False}, "failed"),
])
async def test_stage_result_uses_actual_tool_contract(name, result, status):
    from src.core.call_stages import compute_stages
    from src.tools.execution_history import execute_in_call_tool, record_in_call_tool_result
    engine, session = await call()
    ctx = ToolExecutionContext(call_id="call", session_store=engine.session_store, tool_call_id="tool")
    tool = SimpleNamespace(execute=AsyncMock(return_value=result))
    assert await execute_in_call_tool(tool, {}, ctx, name) == result
    await record_in_call_tool_result(session_store=engine.session_store, call_id="call", tool_call_id="tool",
                                     tool_name=name, parameters={}, result=result)
    block = session.stage_events.to_dict()
    assert block["tools"][0]["status"] == status
    observed = compute_stages({"diagnostics_snapshot": {"stage_events": block}})[6]
    assert observed.status == {"failed": "failed", "unknown": "unknown"}.get(status, "ok")


@pytest.mark.asyncio
async def test_destroyed_after_stasis_cleanup_updates_only_owner_row(tmp_path, monkeypatch):
    from src.core.call_history import CallHistoryStore
    from src.core.call_stages import compute_stages
    engine, session = await call()
    engine._pre_stasis_channels = set()
    engine._outbound_awaiting_amd_channel_ids = set()
    engine.pending_audiosocket_channels = {}
    engine._handle_outbound_channel_destroyed = AsyncMock()
    history = CallHistoryStore(str(tmp_path / "history.db"))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    async def cleanup(channel, *, stasis_end_channel=None, stasis_end_timestamp=None):
        if stasis_end_channel is not None:
            assert stasis_end_channel == {"id": "call"}
        if channel == "call" and await engine.session_store.get_by_call_id(channel):
            await engine._persist_call_history(session, channel)
            await engine.session_store.remove_call(channel)
    engine._cleanup_call = cleanup
    await engine._handle_stasis_end({"channel": {"id": "call"}})
    assert await history.get_by_call_id("call")
    await engine._handle_channel_destroyed({"channel": {"id": "helper"}, "cause": 34})
    channel = {"id": "call", "name": "PJSIP/example-0001",
               "channelvars": {"CHANNEL(hangupsource)": "PJSIP/example-0001"}}
    await engine._handle_channel_destroyed({"channel": channel, "cause": 16})
    row = await history.get_by_call_id("call")
    hangup = row.diagnostics_snapshot["stage_events"]["hangup"]
    assert (hangup["side"], hangup["cause"]) == ("remote", "16")
    assert compute_stages(vars(row))[-1].status == "ok"


@pytest.mark.asyncio
async def test_resource_cause_does_not_identify_the_initiator():
    engine, session = await call()
    engine._pre_stasis_channels = set()
    engine.pending_audiosocket_channels = {}
    engine._handle_outbound_channel_destroyed = AsyncMock()
    engine._cleanup_call = AsyncMock()
    await engine._handle_channel_destroyed({"channel": {"id": "call"}, "cause": 34})
    assert session.stage_events.to_dict()["hangup"]["side"] == "remote"


@pytest.mark.asyncio
async def test_continuous_provider_turns_keep_stage_label_with_buffered_audio(monkeypatch):
    import asyncio
    from tests.test_google_long_audio_playback import bare_engine
    rig = await make_stream(monkeypatch, kind="streaming-response", delay=0)
    engine, _ = bare_engine(SimpleNamespace(_call_id="call"))
    engine.session_store = rig.manager.session_store
    engine.streaming_playback_manager = rig.manager
    queue = engine._provider_stream_queues["call"] = asyncio.Queue()
    rig.manager.frame_remainders["call"] = b""
    rig.info["sentinel_seen"] = False
    for purpose, payload in [("greeting", rig.frame * 2), ("model_reply", rig.frame)]:
        await engine.on_provider_event(dict(type="AgentAudio", call_id="call", data=payload,
                                           encoding="ulaw", sample_rate=8000, stage_purpose=purpose))
        if purpose == "greeting":
            await engine.on_provider_event(dict(type="AgentAudioDone", call_id="call"))
    assert queue.qsize() == 2
    jitter = rig.manager.jitter_buffers["call"]
    while not queue.empty():
        jitter.put_nowait(queue.get_nowait())
    for expected in [False, False, True]:
        assert await rig.tick() == "sent"
        assert rig.session.stage_events.seen_greeting_audio
        assert rig.session.stage_events.seen_reply_audio is expected
    assert rig.session.stage_events.seen_model_output


@pytest.mark.asyncio
@pytest.mark.parametrize("family", ["deepgram", "google_live", "google_live_3_8", "elevenlabs", "openai_realtime", "grok", "local"])
async def test_full_agent_native_audio_purposes_and_caller_evidence(family, monkeypatch):
    import base64
    import json
    from src.config import GoogleProviderConfig, GrokProviderConfig, LLMConfig, LocalProviderConfig, OpenAIRealtimeProviderConfig
    from src.providers.deepgram import DeepgramProvider
    from src.providers.elevenlabs_agent import ElevenLabsAgentProvider, ElevenLabsAgentConfig
    from src.providers.google_live import GoogleLiveProvider
    from src.providers.grok import GrokProvider
    from src.providers.local import LocalProvider
    from src.providers.openai_realtime import OpenAIRealtimeProvider
    from tests.test_deepgram_wideband_override import _EventWebSocket
    import asyncio
    from src.core.stage_events import StageRecorder
    from tests.test_google_long_audio_playback import bare_engine
    rig = await make_stream(monkeypatch, kind="streaming-response", delay=0)
    engine, _ = bare_engine(SimpleNamespace(_call_id="call"))
    session = rig.session
    session.stage_events = StageRecorder(clock=lambda: 10.0)
    engine.session_store = rig.manager.session_store
    engine.streaming_playback_manager = rig.manager
    engine._consume_attended_transfer_screening_audio = lambda *_: True
    engine._observe_no_input_audio = AsyncMock()
    engine._update_transport_profile = AsyncMock()
    engine._pipeline_forced = {}
    engine.conn_to_channel = {"conn":"call"}
    engine.audio_capture = Mock()
    engine.config.barge_in = SimpleNamespace(enabled=False)
    await Engine._save_session(engine, session, new=True)
    await engine._audiosocket_handle_audio("conn", AudioSocketAudioFrame(bytes(320), 0x10, "slin", 8000))
    rig.manager.frame_remainders["call"] = b""
    queue = engine._provider_stream_queues["call"] = asyncio.Queue()
    audio = base64.b64encode(b"\x01\x02" * 640).decode()
    received = []
    async def events(event):
        received.append(event)
        await engine.on_provider_event(event)
    if family == "deepgram":
        provider = DeepgramProvider({}, LLMConfig(), events)
        provider.call_id = "call"
        provider._session_store = engine.session_store
        provider.websocket = _EventWebSocket([])
        provider.websocket._messages = iter([b"\x21" * 320, json.dumps({"type": "AgentAudioDone"}),
            json.dumps({"type": "ConversationText", "role": "user", "content": "hello"}), b"\x21" * 320])
        await provider._receive_loop()
    elif family.startswith("google_live"):
        model = "gemini-3.8-live" if family.endswith("3_8") else "gemini-2.5-flash-native-audio-preview-09-2025"
        provider = GoogleLiveProvider(GoogleProviderConfig(greeting="Hello", playback_prefill_ms=0,
                                     llm_model=model,
                                     long_audio_playback_enabled=False), events)
        provider._call_id = "call"
        provider._session_store = engine.session_store
        provider.websocket = SimpleNamespace(state=SimpleNamespace(name="OPEN"), send=AsyncMock())
        await provider._send_greeting()
        await provider._handle_audio_output(audio)
        await provider._handle_server_content({"serverContent": {"turnComplete": True, "interactionStatus": "IDLE"}})
        await provider._handle_server_content({"serverContent": {"inputTranscription": {"text": "hello"}}})
        await provider._handle_audio_output(audio)
        await provider._handle_server_content({"serverContent": {"turnComplete": True, "interactionStatus": "IDLE"}})
    elif family == "elevenlabs":
        provider = ElevenLabsAgentProvider(ElevenLabsAgentConfig(), events)
        provider._call_id = "call"
        provider._schedule_audio_idle_completion = Mock()
        await provider._handle_audio({"audio": audio})
        await provider._handle_agent_response_complete({})
        await provider._handle_user_transcript({"user_transcript": "hello"})
        await provider._handle_audio({"audio": audio})
    elif family == "local":
        provider = LocalProvider(LocalProviderConfig(), events)
        provider._schedule_agent_audio_done = Mock()
        provider._stage_greeting_request_id = "synthetic"
        await provider._emit_agent_audio("call", b"\x21"*320, encoding="ulaw", sample_rate=8000,
                                         source_mode="tts", request_id="synthetic")
        await events({"type":"AgentAudioDone", "call_id":"call"})
        provider.websocket = _EventWebSocket([{"type":"stt_result","call_id":"call","text":"hello","is_final":True}])
        await provider._receive_loop()
        await provider._emit_agent_audio("call", b"\x21"*320, encoding="ulaw", sample_rate=8000, source_mode="full")
    else:
        provider = (OpenAIRealtimeProvider(OpenAIRealtimeProviderConfig(api_key="test"), events) if family == "openai_realtime"
                    else GrokProvider(GrokProviderConfig(api_key="test"), events))
        provider._call_id = "call"
        provider._egress_pacer_enabled = False
        provider.websocket = SimpleNamespace(state=SimpleNamespace(name="OPEN"), send=AsyncMock())
        await provider._send_json({"type": "response.create", "response": {"instructions": "Please greet the user with the following: hello"}})
        await provider._handle_event({"type":"response.created","response":{"id":"greet"}})
        await provider._handle_output_audio(audio, response_id="greet")
        await events({"type":"AgentAudioDone", "call_id":"call"})
        await provider._emit_transcript("hello", is_final=True, role="user")
        await provider._handle_event({"type":"input_audio_buffer.committed","item_id":"user"})
        await provider._handle_event({"type":"response.created","response":{"id":"reply"}})
        await provider._handle_output_audio(audio, response_id="reply")
    assert [e.get("stage_purpose") for e in received if e.get("type") == "AgentAudio"] == ["greeting", "model_reply"]
    while not queue.empty():
        rig.manager.jitter_buffers["call"].put_nowait(queue.get_nowait())
    for _ in range(100):
        await rig.tick()
        if session.stage_events.seen_reply_audio:
            break
    assert set(session.stage_events.to_dict()["events"]) == {
        "session_registered", "caller_frame_first_received", "user_transcript_first_final",
        "greeting_audio_first_sent", "model_output_first", "reply_audio_first_sent",
    }
    if family == "google_live":
        from pathlib import Path
        # The current producer uses the third real-shaped terminal sequence.
        trace_file = Path(__file__).parent / "fixtures/ari_hangup_observations.json"
        for event in json.loads(trace_file.read_text())[2]:
            await engine._record_channel_hangup({**event, "channel": {"id": "call", "name": "PJSIP/test"}},
                                                destroyed=event["type"] == "ChannelDestroyed")
        store = SimpleNamespace(_enabled=True, save=AsyncMock(return_value=True))
        monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=store))
        await engine._persist_call_history(session, session.call_id)
        record = store.save.await_args.args[0]
        projection = {"call_id": record.call_id, "outcome": record.outcome,
                      "diagnostics_snapshot": {"stage_events": record.diagnostics_snapshot["stage_events"]}}
        fixture = Path(__file__).parent / "fixtures/call_stage_cases/handler-google-continuous.json"
        historical = json.loads(fixture.read_text())["record"]
        old_hangup = historical["diagnostics_snapshot"]["stage_events"]["hangup"]
        assert old_hangup["side"] == "caller"  # immutable evaluated recording
        fresh_hangup = projection["diagnostics_snapshot"]["stage_events"]["hangup"]
        assert fresh_hangup == {**old_hangup, "side": "remote"}
        historical["diagnostics_snapshot"]["stage_events"]["hangup"] = fresh_hangup
        assert historical == projection


def test_unnumbered_burst_keeps_its_identity_on_overlap_and_skips_announcements():
    from src.providers.realtime_stage import NativeAudioTurn
    turn = NativeAudioTurn(hosted_greeting=True)
    turn.start_audio()
    turn.requested("model_reply")
    assert turn.active == "greeting"
    turn.requested("announcement")
    turn.start_audio()
    assert turn.active is None
    turn.requested("announcement")
    turn.start_audio()
    assert turn.active is None
    turn.requested("model_reply")
    turn.start_audio()
    assert turn.active == "model_reply"


@pytest.mark.asyncio
async def test_buffered_greeting_tail_cannot_prove_a_silent_reply(monkeypatch):
    from src.core.stage_events import StageAudioChunk
    rig = await make_stream(monkeypatch, kind="streaming-response", delay=0)
    rig.manager.frame_remainders["call"] = rig.frame[:12]
    jitter = rig.manager.jitter_buffers["call"]
    jitter.put_nowait(StageAudioChunk(b"\xff" * 2 * len(rig.frame), "model_reply"))
    assert await rig.tick() == "sent"
    assert not rig.session.stage_events.seen_reply_audio


def test_earlier_pbx_cause_survives_later_accepted_agent_hangup():
    from src.core.stage_events import StageRecorder
    recorder = StageRecorder()
    recorder.hangup(side="unknown", cause="16", source="asterisk")
    recorder.hangup(side="ava", cause=None, source="engine")
    row = recorder.hangup_observation
    assert (row["side"], row["cause"], row["cause_source"]) == ("ava", "16", "asterisk")


@pytest.mark.asyncio
@pytest.mark.parametrize("ack", [True, False, None])
async def test_only_pbx_accepted_blind_destination_reaches_persisted_history(
    tmp_path, monkeypatch, ack
):
    from src.core.call_history import CallHistoryStore

    history = CallHistoryStore(str(tmp_path / "calls.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history)
    )
    engine, session = await call()
    ctx = ToolExecutionContext(
        call_id="call",
        caller_channel_id="call",
        session_store=engine.session_store,
        ari_client=SimpleNamespace(continue_in_dialplan=AsyncMock(return_value=ack)),
        tool_call_id="initial",
    )
    await UnifiedTransferTool()._continue_to_dialplan(
        context=ctx,
        target="204",
        description="Desk 204",
        transfer_type="extension",
        dialplan_context="local",
        transfer_state="transferring",
    )
    await engine._persist_call_history(session, "call")
    record = await history.get_by_call_id("call")
    assert record.transfer_destination == ("Desk 204" if ack is True else None)
    transfer = record.diagnostics_snapshot["stage_events"]["transfer"]
    assert transfer["state"] == {True: "pbx_accepted", False: "failed", None: "requested"}[ack]


@pytest.mark.asyncio
async def test_superseded_accepted_transfer_cannot_replace_current_destination():
    engine, session = await call()

    async def late_ack(*_args, **_kwargs):
        session.stage_events.transfer(
            "extension", "requested", evidence="dialplan handoff requested", attempt_id="new"
        )
        session.transfer_target = "Desk 205"
        return True

    ctx = ToolExecutionContext(
        call_id="call",
        caller_channel_id="call",
        session_store=engine.session_store,
        ari_client=SimpleNamespace(continue_in_dialplan=late_ack),
        tool_call_id="old",
    )
    await UnifiedTransferTool()._continue_to_dialplan(
        context=ctx,
        target="204",
        description="Desk 204",
        transfer_type="extension",
        dialplan_context="local",
        transfer_state="transferring",
    )
    assert session.stage_events.to_dict()["transfer"]["state"] == "requested"
    assert session.transfer_destination is None
