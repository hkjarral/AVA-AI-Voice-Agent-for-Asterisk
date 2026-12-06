"""Replay the allowlisted terminal fields captured on three matched SIP legs."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.core.call_history import CallHistoryStore
from src.core.call_stages import compute_stages
from tests.test_stage_marks import call

TRACES = json.loads(
    (Path(__file__).parent / "fixtures/ari_hangup_observations.json").read_text()
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "trace", TRACES, ids=("two-soft", "three-soft", "no-soft-then-soft")
)
@pytest.mark.parametrize("late", (False, True), ids=("registered", "already-persisted"))
async def test_owning_sip_terminal_release_completes_without_claiming_caller(
    trace, late, tmp_path, monkeypatch
):
    engine, session = await call()
    engine._pre_stasis_channels = set()
    engine._outbound_awaiting_amd_channel_ids = set()
    engine.pending_audiosocket_channels = {}
    engine._handle_outbound_channel_destroyed = AsyncMock()
    engine._cleanup_call = AsyncMock()
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=history),
    )
    channel = {"id": "call", "name": "PJSIP/test-fixture", "state": "Up"}
    if late:
        await engine._handle_stasis_end({"type": "StasisEnd", "channel": channel})
        await engine._persist_call_history(session, "call")
        await engine.session_store.remove_call("call")
    for observed in trace:
        event = {**observed, "channel": channel}
        if event["type"] == "ChannelDestroyed":
            await engine._handle_channel_destroyed(event)
        else:
            await engine._record_channel_hangup(event)
    if not late:
        await engine._persist_call_history(session, "call")
    row = await history.get_by_call_id("call")
    recorded = row.diagnostics_snapshot["stage_events"]["hangup"]
    assert (recorded["side"], recorded["cause"]) == ("remote", "16")
    hangup = compute_stages(vars(row))[-1]
    assert (
        hangup.status == "ok"
        and "caller's side or by the PBX, not by AVA" in hangup.detail
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status_side", ("unknown", "remote"))
async def test_accepted_agent_delete_can_override_provisional_attribution(
    status_side, tmp_path
):
    from src.core.stage_events import StageRecorder
    from src.core.call_history import CallRecord

    recorder = StageRecorder()
    recorder.hangup(side=status_side, source="asterisk", cause="32")
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    row = CallRecord(
        id="row",
        call_id="call",
        start_time=now,
        end_time=now,
        diagnostics_snapshot={"stage_events": recorder.to_dict()},
    )
    assert await history.save(row)
    recorder.hangup(side="ava", source="engine", cause=None)
    assert recorder.hangup_observation["side"] == "ava"
    assert await history.update_stage_hangup("call", recorder.hangup_observation)
    assert (await history.get_by_call_id("call")).diagnostics_snapshot["stage_events"][
        "hangup"
    ]["side"] == "ava"


@pytest.mark.asyncio
async def test_request_fields_never_identify_caller_or_pbx():
    engine, session = await call()
    channel = {"id": "call", "name": "PJSIP/test-fixture"}
    event = {
        "type": "ChannelHangupRequest",
        "channel": channel,
        "cause": 16,
        "soft": False,
    }
    await engine._record_channel_hangup(event)
    assert session.stage_events.hangup_observation["side"] == "unknown"
    channel["channelvars"] = {"HANGUPSOURCE": channel["name"]}
    await engine._record_channel_hangup(event)
    assert session.stage_events.hangup_observation["side"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "expected"), ((204, "ava"), (404, "remote")))
async def test_local_delete_ack_after_destroy_and_history_save(
    tmp_path, monkeypatch, status, expected
):
    from src.ari_client import ARIClient

    engine, session = await call()
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=history),
    )
    engine.ari_client = ARIClient.__new__(ARIClient)
    engine.ari_client.engine = engine
    channel = {"id": "call", "name": "PJSIP/test-fixture"}

    async def deliver_before_http_response(method, resource, **kwargs):
        assert (method, resource) == ("DELETE", "channels/call")
        await engine._record_channel_hangup(
            {
                "type": "ChannelHangupRequest",
                "channel": channel,
                "soft": True,
                "cause": 32,
            }
        )
        await engine._record_channel_hangup(
            {"type": "ChannelDestroyed", "channel": channel, "cause": 16},
            destroyed=True,
        )
        await engine._persist_call_history(session, "call")
        await engine.session_store.remove_call("call")
        return {"status": status}

    engine.ari_client.send_command = AsyncMock(side_effect=deliver_before_http_response)
    assert await engine._terminate_call_after_audio(
        "call", reason="synthetic", audio_already_drained=True
    )
    await asyncio.gather(*getattr(engine, "_stage_hangup_writes", ()))
    assert engine.ari_client.send_command.await_count == 1
    recorded = (await history.get_by_call_id("call")).diagnostics_snapshot[
        "stage_events"
    ]["hangup"]
    assert (recorded["side"], recorded["cause"]) == (expected, "16")


@pytest.mark.asyncio
async def test_recent_record_for_other_session_cannot_receive_an_owners_event(
    monkeypatch,
):
    from src.core.models import CallSession

    engine, previous = await call()
    await engine.session_store.remember_persisted_hangup(previous)
    await engine.session_store.remove_call("call")
    await engine.session_store.upsert_call(CallSession("call", "call"))
    writer = AsyncMock()
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", writer)
    channel = {"id": "call", "name": "PJSIP/test-fixture"}
    await engine._record_channel_hangup(
        {"type": "ChannelDestroyed", "channel": channel, "cause": 16}, destroyed=True
    )
    writer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", (16, 34, 32, None))
async def test_owning_channel_destruction_uses_remote_for_every_cause(code):
    engine, session = await call()
    await engine._record_channel_hangup(
        {"type": "ChannelDestroyed", "channel": {"id": "call"}, "cause": code},
        destroyed=True,
    )
    assert session.stage_events.hangup_observation["side"] == "remote"


@pytest.mark.asyncio
async def test_direct_engine_teardown_accepted_for_owner_only():
    from src.ari_client import ARIClient

    engine, session = await call()
    client = ARIClient.__new__(ARIClient)
    client.engine = engine
    client.send_command = AsyncMock(return_value={"status": 204})
    session.external_media_id = "media-helper"
    await engine._save_session(session)
    await engine._record_channel_hangup(
        {"type": "ChannelHangupRequest", "channel": {"id": "media-helper"}}
    )
    await client.hangup_channel("media-helper")
    assert session.stage_events.hangup_observation is None
    await client.hangup_channel("call")
    assert session.stage_events.hangup_observation["side"] == "ava"


@pytest.mark.asyncio
async def test_reactive_stasis_cleanup_success_cannot_claim_a_terminal_action():
    from src.ari_client import ARIClient

    engine, session = await call()
    engine._outbound_awaiting_amd_channel_ids = set()
    client = ARIClient.__new__(ARIClient)
    client.engine = engine
    client.send_command = AsyncMock(return_value={"status": 204})
    async def cleanup(channel_id, *, stasis_end_channel=None, stasis_end_timestamp=None):
        assert stasis_end_channel == {"id": "call"}
        await client.hangup_channel(channel_id)

    engine._cleanup_call = cleanup
    await engine._handle_stasis_end({"type": "StasisEnd", "channel": {"id": "call"}})
    client.send_command.assert_awaited_once()
    assert session.stage_events.hangup_observation is None


@pytest.mark.parametrize("legacy", ("agent", "caller", "pbx"))
def test_late_evidence_does_not_rewrite_an_older_known_side(legacy):
    from src.core.stage_events import merge_hangup

    prior = {"side": legacy, "source": "asterisk", "at_ms": 1, "cause": "32"}
    newer = {"side": "remote", "source": "asterisk", "at_ms": 2, "cause": "16"}
    assert merge_hangup(prior, newer, terminal_cause=True) == prior


@pytest.mark.asyncio
async def test_confirmed_transfer_after_persistence_updates_the_same_history_row(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.unified_transfer import UnifiedTransferTool

    engine, session = await call()
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=history),
    )

    await engine._record_channel_hangup(
        {"type": "ChannelHangupRequest", "channel": {"id": "call"}}
    )

    async def handoff(*_, **__):
        await engine._persist_call_history(session, "call")
        return True

    ctx = ToolExecutionContext(
        call_id="call",
        caller_channel_id="call",
        session_store=engine.session_store,
        ari_client=SimpleNamespace(engine=engine, continue_in_dialplan=handoff),
        tool_call_id="test-handoff",
    )
    await UnifiedTransferTool()._continue_to_dialplan(
        context=ctx,
        target="fixture",
        description="test",
        transfer_type="extension",
        dialplan_context="test",
        transfer_state="dialplan",
    )
    await asyncio.gather(*getattr(engine, "_stage_hangup_writes", ()))
    row = await history.get_by_call_id("call")
    assert row.diagnostics_snapshot["stage_events"]["hangup"]["side"] == "ava"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "trace", TRACES, ids=("two-soft", "three-soft", "no-soft-then-soft")
)
@pytest.mark.parametrize(
    "request_first", (True, False), ids=("request-first", "issued-first")
)
async def test_first_signal_controls_late_delete_ack(
    trace, request_first, tmp_path, monkeypatch
):
    """Supply a known local ordering independently of the captured ARI event order."""
    from src.ari_client import ARIClient

    engine, session = await call()
    engine.ari_client = ARIClient.__new__(ARIClient)
    engine.ari_client.engine = engine
    history = CallHistoryStore(str(tmp_path / "history.db"))
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store_async",
        AsyncMock(return_value=history),
    )
    remaining = [{**row, "channel": {"id": "call"}} for row in trace]
    if request_first:
        await engine._record_channel_hangup(remaining.pop(0))

    async def acknowledge_after_recording(method, resource, **_):
        assert (method, resource) == ("DELETE", "channels/call")
        for event in remaining:
            await engine._record_channel_hangup(
                event, destroyed=event["type"] == "ChannelDestroyed"
            )
        await engine._persist_call_history(session, "call")
        await engine.session_store.remove_call("call")
        return {"status": 204}

    engine.ari_client.send_command = AsyncMock(side_effect=acknowledge_after_recording)
    assert await engine._terminate_call_after_audio(
        "call", reason="farewell", audio_already_drained=True
    )
    await asyncio.gather(*getattr(engine, "_stage_hangup_writes", ()))
    row = await history.get_by_call_id("call")
    observed = row.diagnostics_snapshot["stage_events"]["hangup"]
    assert (observed["side"], observed["cause"]) == (
        "remote" if request_first else "ava",
        "16",
    )


@pytest.mark.asyncio
async def test_causeless_owning_request_precedes_media_disconnect_cleanup():
    from src.ari_client import ARIClient

    engine, session = await call()
    client = ARIClient.__new__(ARIClient)
    client.engine = engine
    client.send_command = AsyncMock(return_value={"status": 204})

    async def cleanup(call_id, *, force_caller_hangup):
        assert force_caller_hangup
        assert await client.hangup_channel(call_id)

    engine._cleanup_call = cleanup
    await engine._record_channel_hangup(
        {"type": "ChannelHangupRequest", "channel": {"id": "call"}}
    )
    await engine._websocket_handle_disconnect("call", "fixture media closed")
    await engine._record_channel_hangup(
        {"type": "ChannelDestroyed", "channel": {"id": "call"}, "cause": 16},
        destroyed=True,
    )
    assert session.stage_events.hangup_observation["side"] == "remote"
    client.send_command.assert_awaited_once()


@pytest.mark.asyncio
async def test_request_receipt_wins_before_scheduled_history_handler_runs():
    from src.ari_client import ARIClient

    engine, session = await call()
    client = ARIClient("test", "test", "http://mock.invalid/ari", "fixture")
    client.engine = engine
    client.running = True
    client.send_command = AsyncMock(return_value={"status": 204})
    handled = asyncio.Event()

    async def record(event):
        await engine._record_channel_hangup(event)
        handled.set()

    client.on_event("ChannelHangupRequest", record)

    async def messages():
        yield json.dumps({"type": "ChannelHangupRequest", "channel": {"id": "call"}})
        # The frame was read and its handler queued. A ready media/farewell task can
        # run before the handler gets its first turn on the event loop.
        assert not handled.is_set()
        assert await client.hangup_channel("call")
        await handled.wait()
        client._should_reconnect = False

    client.websocket = messages()
    await client._listen_with_reconnect()
    await engine._record_channel_hangup(
        {"channel": {"id": "call"}, "cause": 16}, destroyed=True
    )
    assert session.stage_events.hangup_observation["side"] == "remote"
