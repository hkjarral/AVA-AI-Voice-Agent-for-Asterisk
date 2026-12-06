"""Cross-feature regressions for #905 completion and 8.0 evidence/ownership."""
import json
from unittest.mock import AsyncMock

import pytest

from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.tools.runtime_config import dump_agent_tool_configs
from src.tools.runtime_guidance import build_in_call_tool_runtime_guidance


def completion_config():
    return {"tools": {"hangup_call": {"completion": {"destination_keys": ["menu"], "default_next_step": "menu"}},
                      "transfer": {"destinations": {"menu": {"type": "dialplan", "target": "s", "dialplan_context": "ava-menu", "priority": 1}}}}}


def test_completion_policy_and_knowledge_grant_round_trip_together():
    policies = {"search_knowledge": {"folders": ["General"]},
                "hangup_call": {"destination_keys": ["menu"], "default_next_step": "menu"}}
    assert json.loads(dump_agent_tool_configs(policies)) == policies


def test_completion_guidance_preserves_unavailable_knowledge_and_inbound_scope():
    cfg = completion_config()
    allowed = ["hangup_call", "search_knowledge"]
    prompt = build_in_call_tool_runtime_guidance(cfg, allowed, knowledge_unavailable=True, completion_eligible=True)
    assert "reference notes are unavailable" in prompt
    assert "next_step `menu`" in prompt
    outbound = build_in_call_tool_runtime_guidance(cfg, allowed, knowledge_unavailable=True, completion_eligible=False)
    assert "reference notes are unavailable" in outbound
    assert "next_step `menu`" not in outbound
    assert "hangup" in outbound


@pytest.mark.asyncio
async def test_captured_owner_and_tool_stage_are_one_atomic_history_write():
    store = SessionStore()
    first = CallSession("reused-channel", "reused-channel")
    first.stage_events.tool_started("invocation", "hangup_call")
    await store.upsert_call(first)
    record = {"tool_call_id": "invocation", "name": "hangup_call", "status": "success"}
    assert await store.append_tool_call_and_bind_deferred_origin_if_active(
        first.call_id, record, expected_session=first, stage_status="pending")
    assert first.tool_calls == [record]
    assert first.stage_events.to_dict()["tools"][0]["status"] == "pending"
    await store.remove_call(first.call_id)
    replacement = CallSession(first.call_id, first.caller_channel_id)
    replacement.stage_events.tool_started("invocation", "hangup_call")
    await store.upsert_call(replacement)
    assert not await store.append_tool_call_and_bind_deferred_origin_if_active(
        first.call_id, record, expected_session=first, stage_status="failed")
    assert replacement.tool_calls == []
    assert replacement.stage_events.to_dict()["tools"][0]["end_ms"] is None


@pytest.mark.asyncio
async def test_reentered_conversations_keep_history_uuid_completion_and_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    from src.core.call_history import CallHistoryStore
    from src.engine import Engine
    history = CallHistoryStore(db_path=str(tmp_path / "history.db"))
    monkeypatch.setattr("src.core.call_history.get_call_history_store_async", AsyncMock(return_value=history))
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    sessions = []
    for index in range(2):
        session = CallSession("same-pbx-channel", "same-pbx-channel")
        session.history_call_id = f"{session.call_id}:{session.conversation_id}"
        session.completion_action = {"id": f"action-{index}", "result": "accepted", "next_step": "menu"}
        session.stage_events.mark("session_registered", source="engine")
        await engine._persist_call_history(session, session.call_id)
        sessions.append(session)
    for session in sessions:
        row = await history.get_by_call_id(session.history_call_id)
        assert row is not None
        assert row.id == session.history_record_id
        assert row.diagnostics_snapshot["conversation_completion"] == session.completion_action
        assert row.diagnostics_snapshot["conversation_id"] == session.conversation_id
        assert row.diagnostics_snapshot["caller_channel_id"] == session.caller_channel_id
        assert "session_registered" in row.diagnostics_snapshot["stage_events"]["events"]
    assert sessions[0].history_record_id != sessions[1].history_record_id


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted,stage", [(True, "pbx_accepted"), (False, "failed"), (None, "requested")])
async def test_scoped_dialplan_handoff_keeps_one_correlated_stage_attempt(accepted, stage):
    from types import SimpleNamespace
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.unified_transfer import UnifiedTransferTool
    store = SessionStore()
    session = CallSession("dialplan-owner", "dialplan-owner")
    await store.upsert_call(session)
    ari = SimpleNamespace(dialplan_target_exists=AsyncMock(return_value=True),
                          continue_in_dialplan=AsyncMock(return_value=accepted))
    context = ToolExecutionContext(call_id=session.call_id, caller_channel_id=session.caller_channel_id,
                                   expected_session=session, session_store=store, ari_client=ari,
                                   tool_call_id="provider-operation")
    result = await UnifiedTransferTool()._continue_to_dialplan(
        context=context, target="s", description="Menu", transfer_type="dialplan",
        dialplan_context="ava-menu", transfer_state="blind_transferred", priority=2,
        require_valid_target=True, attempt_id="deferred-operation")
    ari.continue_in_dialplan.assert_awaited_once_with(session.caller_channel_id, context="ava-menu", extension="s", priority=2)
    transfer = session.stage_events.to_dict()["transfer"]
    assert transfer["state"] == stage
    assert transfer["kind"] == "dialplan"
    assert transfer["attempt"] == 1
    assert session.transfer_destination == ("Menu" if accepted is True else None)
    assert session.transfer_active is (accepted is not False)
    assert session.transfer_state == (None if accepted is False else "blind_transferred")
    assert result["status"] == ("success" if accepted is True else "failed")


@pytest.mark.asyncio
async def test_retirement_during_target_validation_cannot_publish_stage_or_redirect():
    from types import SimpleNamespace
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.unified_transfer import UnifiedTransferTool
    store = SessionStore()
    session = CallSession("reused", "reused")
    replacement = CallSession("reused", "reused")
    await store.upsert_call(session)
    async def validate(*args, **kwargs):
        await store.remove_call(session.call_id)
        await store.upsert_call(replacement)
        return True
    ari = SimpleNamespace(dialplan_target_exists=validate, continue_in_dialplan=AsyncMock(return_value=True))
    context = ToolExecutionContext(call_id=session.call_id, caller_channel_id=session.caller_channel_id,
                                   expected_session=session, session_store=store, ari_client=ari)
    result = await UnifiedTransferTool()._continue_to_dialplan(context=context, target="s", description="Menu",
        transfer_type="dialplan", dialplan_context="ava-menu", transfer_state="blind_transferred", require_valid_target=True)
    assert result["ownership_lost"] is True
    ari.continue_in_dialplan.assert_not_awaited()
    assert session.stage_events.to_dict().get("transfer") is None
    assert replacement.stage_events.to_dict().get("transfer") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["redirect", "invalid_url"])
async def test_single_hop_private_ari_failure_never_returns_private_reason(kind):
    import aiohttp
    from types import SimpleNamespace
    from unittest.mock import Mock
    from src.ari_client import ARIClient
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    if kind == "redirect":
        response = SimpleNamespace(status=302, text=AsyncMock(return_value="private-request-value"))
        # Python special-method lookup belongs to the concrete type.
        class ResponseContext:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): return False
        request = Mock(return_value=ResponseContext())
    else:
        request = Mock(side_effect=aiohttp.InvalidURL("private-request-value"))
    client.http_session = SimpleNamespace(request=request)
    result = await client.send_command("POST", "channels/call/continue", private=True, allow_redirects=False)
    assert "private-request-value" not in json.dumps(result)
    assert result["status"] == (302 if kind == "redirect" else 503)
    assert request.call_args.kwargs["allow_redirects"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('arrival', ['destroyed', 'accepted_action', 'during_save'])
async def test_late_hangup_evidence_targets_the_conversation_history_row(tmp_path, monkeypatch, arrival):
    import asyncio
    from src.core.call_history import CallHistoryStore
    from src.engine import Engine
    history = CallHistoryStore(str(tmp_path / 'history.db'))
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', AsyncMock(return_value=history))
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._fire_and_forget = lambda coro, **kwargs: asyncio.create_task(coro)
    session = CallSession('pbx-reentry', 'pbx-reentry')
    session.history_call_id = f'{session.call_id}:{session.conversation_id}'
    session.stage_events.hangup(side='unknown', source='engine', cause=None)
    await engine.session_store.upsert_call(session)
    if arrival == 'during_save':
        original_save = history.save
        async def save_then_release(*args, **kwargs):
            result = await original_save(*args, **kwargs)
            session.stage_events.hangup(side='remote', source='asterisk', cause='16', terminal_cause=True)
            return result
        monkeypatch.setattr(history, 'save', save_then_release)
    await engine._persist_call_history(session, session.call_id)
    await engine.session_store.remove_call(session.call_id)
    if arrival == 'destroyed':
        await engine._record_channel_hangup({'channel': {'id': session.call_id}, 'cause': 16}, destroyed=True)
    elif arrival == 'accepted_action':
        session.stage_events.hangup(side='ava', source='engine', cause=None)
        engine._flush_late_stage_hangup(session)
        await asyncio.gather(*engine._stage_hangup_writes)
    row = await history.get_by_call_id(session.history_call_id)
    assert row.id == session.history_record_id
    assert row.diagnostics_snapshot['stage_events']['hangup']['side'] == ('ava' if arrival == 'accepted_action' else 'remote')


@pytest.mark.asyncio
@pytest.mark.parametrize('arrival', ['destroyed', 'accepted_action'])
async def test_old_terminal_callback_cannot_change_reentered_conversation(tmp_path, monkeypatch, arrival):
    import asyncio
    from src.core.call_history import CallHistoryStore
    from src.engine import Engine
    history = CallHistoryStore(str(tmp_path / 'history.db'))
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', AsyncMock(return_value=history))
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._fire_and_forget = lambda coro, **kwargs: asyncio.create_task(coro)
    sessions = []
    for _ in range(2):
        session = CallSession('returning-pbx', 'returning-pbx')
        session.history_call_id = f'{session.call_id}:{session.conversation_id}'
        session.stage_events.hangup(side='unknown', source='engine', cause=None)
        await engine.session_store.upsert_call(session)
        await engine._persist_call_history(session, session.call_id)
        sessions.append(session)
        if len(sessions) == 1:
            await engine.session_store.remove_call(session.call_id)
    before = [(await history.get_by_call_id(s.history_call_id)).diagnostics_snapshot for s in sessions]
    old, new = sessions
    if arrival == 'destroyed':
        # The queued release callback carries the captured old row identity.
        await engine._record_channel_hangup({'channel': {'id': old.call_id}, 'cause': 16,
                                            '_ava_greeting_record_id': old.history_record_id}, destroyed=True)
    else:
        old.stage_events.hangup(side='ava', source='engine', cause=None)
        engine._flush_late_stage_hangup(old)
        await asyncio.gather(*engine._stage_hangup_writes)
    for index, session in enumerate(sessions):
        row = await history.get_by_call_id(session.history_call_id)
        assert row.id == session.history_record_id
        assert row.diagnostics_snapshot == before[index]
    assert old.history_record_id != new.history_record_id
    assert new.stage_events.hangup_observation['side'] == 'unknown'


@pytest.mark.asyncio
async def test_system_phone_history_stays_owned_by_the_minimal_gate(monkeypatch):
    from src.engine import Engine
    getter = AsyncMock()
    monkeypatch.setattr('src.core.call_history.get_call_history_store_async', getter)
    session = CallSession('system-pbx', 'system-pbx')
    session.history_call_id = f'{session.call_id}:{session.conversation_id}'
    session.routing_method = 'system_phone'
    await Engine.__new__(Engine)._persist_call_history(session, session.call_id)
    getter.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('validation', [None, False])
async def test_unverified_target_is_not_a_failed_transfer_attempt(validation):
    from types import SimpleNamespace
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.dialplan_handoff import continue_to_dialplan
    store = SessionStore()
    session = CallSession('validate-owner', 'validate-owner')
    await store.upsert_call(session)
    ari = SimpleNamespace(dialplan_target_exists=AsyncMock(return_value=validation),
                          continue_in_dialplan=AsyncMock())
    context = ToolExecutionContext(call_id=session.call_id, caller_channel_id=session.caller_channel_id,
                                   expected_session=session, session_store=store, ari_client=ari)
    result = await continue_to_dialplan(context=context, target='s', description='Menu',
        transfer_type='dialplan', dialplan_context='ava-menu', transfer_state='blind_transferred', require_valid_target=True)
    assert result['status'] == 'failed'
    ari.continue_in_dialplan.assert_not_awaited()
    assert not getattr(session, 'transfer_active', False)
    transfer = session.stage_events.to_dict().get('transfer')
    if validation is None:
        assert transfer is None
    else:
        assert transfer['state'] == 'failed'


@pytest.mark.asyncio
async def test_immediate_transfer_preserves_its_action_correlation():
    from types import SimpleNamespace
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.unified_transfer import UnifiedTransferTool
    store = SessionStore()
    session = CallSession('immediate-owner', 'immediate-owner')
    await store.upsert_call(session)
    ari = SimpleNamespace(dialplan_target_exists=AsyncMock(return_value=True),
                          continue_in_dialplan=AsyncMock(return_value=True))
    context = ToolExecutionContext(call_id=session.call_id, caller_channel_id=session.caller_channel_id,
        expected_session=session, session_store=store, ari_client=ari, tool_call_id='provider-operation')
    action = {'id': 'immediate-action', '_immediate': True, 'transfer_type': 'extension',
              'target': '6001', 'description': 'Desk', 'dialplan_context': 'from-internal'}
    result = await UnifiedTransferTool().commit_deferred_action(action, context)
    assert result['status'] == 'success'
    assert session.stage_events.transfer('extension', 'answered', evidence='correlated PBX answer', attempt_id=action['id'])
    assert session.stage_events.to_dict()['transfer']['attempt'] == 1
    ari.continue_in_dialplan.assert_awaited_once()


@pytest.mark.asyncio
async def test_continue_in_dialplan_disables_http_redirects():
    from src.ari_client import ARIClient
    client = ARIClient.__new__(ARIClient)
    client.send_command = AsyncMock(return_value={'status': 204})
    assert await client.continue_in_dialplan('owner', context='ava-menu', extension='s', priority=2) is True
    client.send_command.assert_awaited_once_with('POST', 'channels/owner/continue',
        params={'context': 'ava-menu', 'extension': 's', 'priority': '2'}, allow_redirects=False)


@pytest.mark.asyncio
@pytest.mark.parametrize('refusal', ['retired', 'raised'])
async def test_deferred_store_refusal_precedes_requested_stage(monkeypatch, refusal):
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.deferred_transfer import build_deferred_transfer_action, store_pending_deferred_transfer
    store = SessionStore()
    session = CallSession('deferred-owner', 'deferred-owner')
    replacement = CallSession(session.call_id, session.caller_channel_id)
    await store.upsert_call(session)
    context = ToolExecutionContext(call_id=session.call_id, expected_session=session, session_store=store, config={})
    if refusal == 'retired':
        await store.remove_call(session.call_id)
        await store.upsert_call(replacement)
    else:
        monkeypatch.setattr(store, 'store_deferred_transfer', AsyncMock(side_effect=RuntimeError('synthetic store refusal')))
    action = build_deferred_transfer_action(source_tool='blind_transfer', commit_tool='blind_transfer',
        transfer_type='extension', target='6001', description='Desk')
    if refusal == "retired":
        assert await store_pending_deferred_transfer(context, action, session=session) == ("owned", None)
    else:
        with pytest.raises(RuntimeError):
            await store_pending_deferred_transfer(context, action, session=session)
    assert session.stage_events.to_dict().get('transfer') is None
    assert replacement.stage_events.to_dict().get('transfer') is None
    assert session.pending_deferred_transfer is None
    assert replacement.pending_deferred_transfer is None
