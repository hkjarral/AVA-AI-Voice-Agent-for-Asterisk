"""Completed Grok transfer speech must survive talk-over until drain (#909)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import GrokProviderConfig
from src.core.models import CallSession
from src.providers.grok import GrokProvider
from src.tools.context import ToolExecutionContext
from src.tools.telephony.cancel_transfer import CancelTransferTool
from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session


async def _setup(monkeypatch, *, configured=False):
    engine = _build_engine()
    engine.config.tools["transfer"]["deferred_silent_commit_timeout_sec"] = 0
    session = await _armed_session(engine, "grok-handoff")
    session.provider_name = "grok"
    session.media_rx_confirmed = True
    session.pending_deferred_transfer["source_tool"] = "blind_transfer"
    if configured:
        session.pending_deferred_transfer["handoff"] = {
            "owner": "provider", "message": "Please leave a message.",
            "start_timeout_sec": 4, "finish_timeout_sec": 20,
        }
    events = []

    async def on_event(event):
        events.append(event)

    provider = GrokProvider(GrokProviderConfig(api_key="test"), on_event)
    provider._call_id = session.call_id
    provider._session_store = engine.session_store
    provider._greeting_completed = True
    provider._assistant_audio_response_id = "handoff-response"
    provider._assistant_audio_item_id = "handoff-item"
    engine._call_providers[session.call_id] = provider
    provider.emit_caller_speech = AsyncMock(wraps=provider.emit_caller_speech)
    # The default transfer reports caller VAD after delivering its tool result.
    await provider.handoff_result_sent(
        {"status": "success", "deferred_transfer": session.pending_deferred_transfer},
        session.call_id,
    )
    events.clear()
    monkeypatch.setattr(engine.streaming_playback_manager, "stop_streaming_playback", AsyncMock(return_value=True))
    monkeypatch.setattr(provider, "truncate_assistant_audio", AsyncMock(return_value=True))
    return engine, session, provider, events


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [False, True], ids=["default", "announcement"])
async def test_completed_handoff_keeps_provider_tail_and_caller_vad(monkeypatch, configured):
    engine, session, provider, events = await _setup(monkeypatch, configured=configured)
    tail = b"remaining handoff audio"
    provider._outbuf.extend(tail)
    provider._pacer_running = True
    provider._in_audio_burst = True
    action = dict(session.pending_deferred_transfer)

    for _ in range(3):
        await provider._handle_event({"type": "input_audio_buffer.speech_started"})
        await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})

    assert bytes(provider._outbuf) == tail
    assert provider._pacer_running and provider._in_audio_burst
    assert session.pending_deferred_transfer == action
    assert not {"ProviderBargeIn", "AgentAudioDone"} & {e["type"] for e in events}
    assert provider.emit_caller_speech.await_count == 6
    provider.emit_caller_speech.assert_any_await(session.call_id, started=True)
    provider.emit_caller_speech.assert_any_await(session.call_id, started=False)
    if not configured:
        assert [e["type"] for e in events] == ["CallerSpeechStarted", "CallerSpeechStopped"] * 3
    engine.streaming_playback_manager.stop_streaming_playback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["provider_event", "local_vad_fallback", "talkdetect"])
async def test_platform_barge_in_preserves_stream_queue_and_provider_tail(monkeypatch, source):
    engine, session, provider, _ = await _setup(monkeypatch)
    queue = asyncio.Queue()
    queue.put_nowait(b"handoff in platform queue")
    engine._provider_stream_queues[session.call_id] = queue
    engine._provider_coalesce_buf[session.call_id] = bytearray(b"coalesced tail")
    provider._outbuf.extend(b"provider tail")
    provider._pacer_running = True
    provider.handle_local_barge_in = AsyncMock(wraps=provider.handle_local_barge_in)

    await engine._apply_barge_in_action(session.call_id, source=source, reason="caller speech")

    assert engine._provider_stream_queues[session.call_id] is queue
    assert queue.get_nowait() == b"handoff in platform queue"
    assert engine._provider_coalesce_buf[session.call_id] == b"coalesced tail"
    assert provider._outbuf == b"provider tail" and provider._pacer_running
    assert session.barge_in_count == 0
    assert not session.vad_state.get("output_suppression")
    engine.streaming_playback_manager.stop_streaming_playback.assert_not_awaited()
    provider.truncate_assistant_audio.assert_not_awaited()
    provider.handle_local_barge_in.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_drain_commits_once_only_after_handoff_tail_leaves_playback(monkeypatch):
    engine, session, provider, _ = await _setup(monkeypatch)
    transfer = engine.config.tools["transfer"]
    transfer["deferred_audio_drain_timeout_sec"] = 1
    transfer["deferred_audio_drain_quiet_ms"] = 1
    tail = bytearray(b"the final caller-facing handoff frames")
    stream = {"buffered_bytes": len(tail)}
    engine.streaming_playback_manager.active_streams[session.call_id] = stream
    observed_pending_audio = asyncio.Event()
    snapshot = engine._call_audio_drain_snapshot

    async def observe_snapshot(call_id):
        result = await snapshot(call_id)
        if result["pending_stream_bytes"]:
            observed_pending_audio.set()
        return result

    async def destination(action, context):
        assert not tail
        return {"status": "success"}

    commit = AsyncMock(side_effect=destination)
    registry = SimpleNamespace(get=lambda _: SimpleNamespace(commit_deferred_action=commit))
    monkeypatch.setattr(engine, "_tool_registry_for_session", lambda _: registry)
    monkeypatch.setattr(engine, "_call_audio_drain_snapshot", observe_snapshot)
    monkeypatch.setattr(engine, "_play_deferred_transfer_local_handoff", AsyncMock(return_value=False))
    task = asyncio.create_task(engine._commit_pending_deferred_transfer_for_call(session.call_id, session))
    try:
        await asyncio.wait_for(observed_pending_audio.wait(), 1)
        for _ in range(3):
            await provider._handle_event({"type": "input_audio_buffer.speech_started"})
            await engine._apply_barge_in_action(session.call_id, source="talkdetect", reason="caller speech")
            await provider._handle_event({"type": "input_audio_buffer.speech_stopped"})
        assert tail == b"the final caller-facing handoff frames"
        assert not task.done()
        commit.assert_not_awaited()
        engine.streaming_playback_manager.stop_streaming_playback.assert_not_awaited()
        tail.clear()  # The transport has now consumed the complete handoff.
        stream["buffered_bytes"] = 0
        assert await asyncio.wait_for(task, 1) == {"status": "success"}
        assert session.pending_deferred_transfer is None
        assert not await provider.should_preserve_transfer_playback()
        # A second completion cannot repeat the routing action.
        assert await engine._commit_pending_deferred_transfer_for_call(session.call_id, session) is None
        commit.assert_awaited_once()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["no-transfer", "preparing", "attended", "voicemail", "active-response", "cleanup", "other-call"])
async def test_normal_barge_in_is_not_protected(monkeypatch, case):
    _, session, provider, events = await _setup(monkeypatch)
    if case == "no-transfer":
        session.pending_deferred_transfer = None
    elif case == "preparing":
        session.pending_deferred_transfer["_preparing"] = True
    elif case in {"attended", "voicemail"}:
        session.pending_deferred_transfer["source_tool"] = case + "_transfer" if case == "attended" else "leave_voicemail"
    elif case == "active-response":
        provider._current_response_id = "still-generating"
    elif case == "cleanup":
        session.cleanup_in_progress = True
    else:
        provider._call_id = "other-call"
    provider._outbuf.extend(b"interruptible audio")
    provider._in_audio_burst = True
    assert not await provider.should_preserve_transfer_playback(session)

    await provider._handle_event({"type": "input_audio_buffer.speech_started"})

    assert provider._outbuf == bytearray()
    assert "ProviderBargeIn" in [e["type"] for e in events]


@pytest.mark.asyncio
async def test_cancellation_during_drain_prevents_commit_and_restores_barge_in(monkeypatch):
    from src.tools.telephony import deferred_transfer

    engine, session, provider, events = await _setup(monkeypatch)
    draining, release = asyncio.Event(), asyncio.Event()

    async def drain(call_id):
        draining.set()
        await release.wait()
        return True

    monkeypatch.setattr(engine, "_wait_for_deferred_transfer_audio_drain", drain)
    monkeypatch.setattr(engine, "_play_deferred_transfer_local_handoff", AsyncMock(return_value=False))
    commit = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(deferred_transfer, "commit_pending_deferred_transfer", commit)
    engine.ari_client.send_command = AsyncMock(return_value=True)
    context = ToolExecutionContext(
        call_id=session.call_id, caller_channel_id=session.caller_channel_id,
        session_store=engine.session_store, ari_client=engine.ari_client,
        config={"tools": engine.config.tools},
    )
    task = asyncio.create_task(engine._commit_pending_deferred_transfer_for_call(session.call_id, session))
    try:
        await asyncio.wait_for(draining.wait(), 1)
        assert await provider.should_preserve_transfer_playback()
        result = await CancelTransferTool().execute({}, context)
        assert result["status"] == "success"
        assert session.pending_deferred_transfer is None
        assert not await provider.should_preserve_transfer_playback()
        provider._outbuf.extend(b"interruptible after cancellation")
        await provider._handle_event({"type": "input_audio_buffer.speech_started"})
        assert not provider._outbuf
        assert "ProviderBargeIn" in [e["type"] for e in events]
        await engine._apply_barge_in_action(session.call_id, source="local_vad", reason="cancelled")
        engine.streaming_playback_manager.stop_streaming_playback.assert_awaited()
        release.set()
        assert await asyncio.wait_for(task, 1) is None
        commit.assert_not_awaited()
        assert session.call_id not in engine._deferred_transfer_committing
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["drain-timeout", "commit-failed"])
async def test_failure_recovery_clears_protection_before_apology(monkeypatch, failure):
    from src.tools.telephony import deferred_transfer

    engine, session, provider, _ = await _setup(monkeypatch)
    monkeypatch.setattr(engine, "_play_deferred_transfer_local_handoff", AsyncMock(return_value=False))
    monkeypatch.setattr(engine, "_wait_for_deferred_transfer_audio_drain", AsyncMock(return_value=failure != "drain-timeout"))
    commit = AsyncMock(return_value={"status": "failed", "message": "Destination unavailable"})
    monkeypatch.setattr(deferred_transfer, "commit_pending_deferred_transfer", commit)

    async def apology(call_id, text, kind):
        assert session.pending_deferred_transfer is None
        assert not await provider.should_preserve_transfer_playback()
        # Recovery speech is interruptible again on both output paths.
        provider._outbuf.extend(b"recovery audio")
        await provider._handle_event({"type": "input_audio_buffer.speech_started"})
        assert not provider._outbuf
        await engine._apply_barge_in_action(call_id, source="local_vad", reason="recovery")
        return True

    speak = AsyncMock(side_effect=apology)
    monkeypatch.setattr(engine, "_speak_no_input_announcement", speak)
    result = await engine._commit_pending_deferred_transfer_for_call(session.call_id, session)

    assert result["status"] == "failed" and result["transfer_cancelled"]
    assert result["apology_spoken"]
    assert result["error_code"] == ("deferred_audio_drain_timeout" if failure == "drain-timeout" else "deferred_transfer_commit_failed")
    assert commit.await_count == int(failure == "commit-failed")
    speak.assert_awaited_once()
    engine.streaming_playback_manager.stop_streaming_playback.assert_awaited()
    assert session.audio_capture_enabled
    assert session.call_id not in engine._deferred_transfer_committing


@pytest.mark.asyncio
async def test_replaced_or_removed_session_does_not_keep_old_protection(monkeypatch):
    engine, session, provider, _ = await _setup(monkeypatch)
    assert await provider.should_preserve_transfer_playback()
    replacement = CallSession(call_id=session.call_id, caller_channel_id=session.caller_channel_id)
    await engine.session_store.upsert_call(replacement)
    assert not await provider.should_preserve_transfer_playback()
    await engine.session_store.remove_call(session.call_id)
    assert not await provider.should_preserve_transfer_playback()
