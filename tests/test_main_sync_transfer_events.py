"""Transfer admission must retain 8.0 event identity across upstream sync."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session
from src.tools.telephony.deferred_transfer import store_pending_deferred_transfer


async def test_requested_event_only_on_armed_and_preserves_attempt_id():
    engine = _build_engine()
    session = await _armed_session(engine, "sync-events")
    session.pending_deferred_transfer = None
    recorder = Mock()
    session.stage_events = recorder
    context = SimpleNamespace(call_id=session.call_id, provider_name="grok",
        session_store=engine.session_store, get_session=AsyncMock(return_value=session),
        get_config_value=lambda key: {})
    action = dict(id="first-attempt", source_tool="blind_transfer", commit_tool="blind_transfer",
                  transfer_type="extension", target="6000", dialplan_context="from-internal")
    status, pending = await store_pending_deferred_transfer(context, action)
    assert status == "armed"
    recorder.transfer.assert_called_once_with("extension", "requested", evidence="deferred transfer armed", attempt_id="first-attempt")
    for changed, expected in [({"id": "first-attempt"}, "duplicate"), ({"id": "retry"}, "duplicate"), ({"id": "conflict", "target": "6001"}, "conflict")]:
        status, existing = await store_pending_deferred_transfer(context, {**action, **changed})
        assert status == expected
        assert existing["id"] == "first-attempt"
        assert recorder.transfer.call_count == 1


async def test_owned_call_emits_no_requested_event():
    engine = _build_engine()
    session = await _armed_session(engine, "sync-owned")
    session.pending_deferred_transfer = None
    session.cleanup_in_progress = True
    session.stage_events = Mock()
    context = SimpleNamespace(call_id=session.call_id, provider_name="grok",
        session_store=engine.session_store, get_session=AsyncMock(return_value=session),
        get_config_value=lambda key: {})
    status, pending = await store_pending_deferred_transfer(context, dict(
        id="rejected", source_tool="blind_transfer", transfer_type="extension", target="6000"))
    assert (status, pending) == ("owned", None)
    session.stage_events.transfer.assert_not_called()


async def test_preparation_publication_preserves_attempt_and_emits_once():
    engine = _build_engine()
    session = await _armed_session(engine, "sync-preparation")
    session.pending_deferred_transfer = None
    session.stage_events = Mock()
    context = SimpleNamespace(call_id=session.call_id, provider_name="grok",
        session_store=engine.session_store, get_session=AsyncMock(return_value=session),
        get_config_value=lambda key: {})
    action = dict(id="preparation-attempt", source_tool="blind_transfer", commit_tool="blind_transfer",
                  transfer_type="extension", target="6000", dialplan_context="from-internal", _preparing=True)
    assert (await store_pending_deferred_transfer(context, action))[0] == "armed"
    for changes in ({"target": "6001"}, {"transfer_type": "queue"}):
        status, pending = await store_pending_deferred_transfer(context, {**action, **changes, "_preparing": False})
        assert status == "conflict"
        assert pending["_preparing"] is True
        assert pending["target"] == "6000"
        assert pending["transfer_type"] == "extension"
    ready = {**action, "_preparing": False}
    assert (await store_pending_deferred_transfer(context, ready))[0] == "armed"
    assert session.pending_deferred_transfer["_preparing"] is False
    assert session.pending_deferred_transfer["id"] == "preparation-attempt"
    assert (await store_pending_deferred_transfer(context, ready))[0] == "duplicate"
    assert session.stage_events.transfer.call_count == 1
    assert session.stage_events.transfer.call_args.kwargs["attempt_id"] == "preparation-attempt"


async def test_preparation_publication_cannot_cross_ownership_or_cleanup():
    engine = _build_engine()
    for owner in ("handoff_action_id", "transfer_active", "cleanup_in_progress", "cleanup_completed", "completion_action"):
        session = await _armed_session(engine, "sync-owner-" + owner)
        action = {**session.pending_deferred_transfer, "source_tool": "blind_transfer", "_preparing": True}
        session.pending_deferred_transfer = action.copy()
        session.stage_events = Mock()
        setattr(session, owner, {"kind": "hangup"} if owner == "completion_action" else "owned")
        context = SimpleNamespace(call_id=session.call_id, provider_name="grok",
            session_store=engine.session_store, get_session=AsyncMock(return_value=session),
            get_config_value=lambda key: {})
        assert (await store_pending_deferred_transfer(context, {**action, "_preparing": False}))[0] == "owned"
        assert session.pending_deferred_transfer["_preparing"] is True
        session.stage_events.transfer.assert_not_called()
    session = await _armed_session(engine, "sync-cancelled")
    action = session.pending_deferred_transfer.copy()
    assert await engine.session_store.cancel_deferred_transfer(session, action["id"])
    # A stale owner cannot republish after the authoritative session was removed.
    await engine.session_store.remove_call(session.call_id)
    assert await engine.session_store.store_deferred_transfer(session, {**action, "_preparing": False}) == "owned"
    assert session.pending_deferred_transfer is None


async def test_active_grok_barge_in_keeps_response_identity_and_session_observations(monkeypatch):
    from tests.test_grok_transfer_handoff_barge_in import _setup
    engine, session, provider, events = await _setup(monkeypatch)
    provider._current_response_id = "active-response"
    session.stage_events.mark("user_transcript_first_final", source="provider")
    before = session.stage_events.to_dict()
    topology_before = (await engine.session_store.get_session_stats())["topology_sessions"]
    monkeypatch.setattr(engine.streaming_playback_manager, "is_stream_active", lambda call_id: True)
    await provider._emit_provider_barge_in(event_type="input_audio_buffer.speech_started")
    event, = [item for item in events if item["type"] == "ProviderBargeIn"]
    assert event["audio_response_id"] == "active-response"
    await engine.on_provider_event(event)
    assert session.barge_in_count == 1
    assert session.audio_diagnostics["barge_in_last_source"] == "provider_event"
    assert session.stage_events.to_dict() == before
    topology_after = (await engine.session_store.get_session_stats())["topology_sessions"]
    assert topology_after[0]["reference"] == topology_before[0]["reference"]
    assert topology_after[0]["effective_route"] == topology_before[0]["effective_route"]
    engine.streaming_playback_manager.stop_streaming_playback.assert_awaited_once_with(session.call_id)
