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
    assert not (store.save.await_args.args[0].diagnostics_snapshot or {}).get("stage_events")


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
async def test_channel_destroyed_reports_pbx_cause_without_guessing_caller():
    engine, session = await call()
    engine._pre_stasis_channels = set()
    engine.pending_audiosocket_channels = {}
    engine._handle_outbound_channel_destroyed = AsyncMock()
    engine._cleanup_call = AsyncMock()
    for channel in ("unrelated", "call"):
        await engine._handle_channel_destroyed({"channel": {"id": channel}, "cause": 16})
    hangup = session.stage_events.to_dict()["hangup"]
    assert (hangup["side"], hangup["source"], hangup["cause"]) == ("unknown", "asterisk", "16")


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
    engine.rtp_server = SimpleNamespace(get_session_info=lambda _: {"ssrc": 123}, has_remote_endpoint=lambda _: True)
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
    assert json.loads(fixture.read_text())["record"] == projection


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
    from src.ari_client import ARIClient, observe_hangup_acceptance
    client = ARIClient.__new__(ARIClient)
    client.send_command = AsyncMock(return_value={"status": status})
    received = Mock()
    with observe_hangup_acceptance("synthetic", received):
        assert await client.hangup_channel("synthetic") == (status in (204, 404))
    assert received.call_count == int(status == 204)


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
    rec.hangup(side="agent", source="engine", cause=None)
    rec.hangup(side="unknown", source="asterisk", cause="16")
    row = rec.to_dict()["hangup"]
    assert (row["side"], row["cause"], row["cause_source"]) == ("agent", "16", "asterisk")
