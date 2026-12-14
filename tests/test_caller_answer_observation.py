from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from src.ari_client import ARIClient
from src.core.stage_events import StageRecorder


@pytest.mark.asyncio
@pytest.mark.parametrize(('response','confirmed'), [({'status':204},True),({'status':409},False),({'status':500},False),({},False),(None,False)])
async def test_answer_observation_requires_a_positive_ari_response(response, confirmed):
    client = SimpleNamespace(send_command=AsyncMock(return_value=response))
    assert await ARIClient.answer_channel(client, 'fixture-channel') is confirmed
    client.send_command.assert_awaited_once_with('POST', 'channels/fixture-channel/answer')


def test_repeated_caller_answer_is_one_asterisk_observation():
    events = StageRecorder()
    assert events.mark('caller_answered',source='asterisk')
    assert not events.mark('caller_answered',source='asterisk')
    assert events.to_dict()['events']['caller_answered']['source'] == 'asterisk'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('state', 'confirmed', 'expected'),
    [('Ringing', True, True), ('Up', False, True), ('Ringing', False, False)],
)
async def test_bridge_failure_and_repeated_cleanup_preserve_only_confirmed_answers(
    monkeypatch, state, confirmed, expected
):
    from src.core.session_store import SessionStore
    from src.engine import Engine

    channel_id = 'fixture-pre-registration'
    engine = Engine.__new__(Engine)
    engine._outbound_attempt_meta_by_attempt_id = {}
    engine._outbound_attempt_meta_by_channel_id = {}
    engine.session_store = SessionStore()
    engine._seen_caller_stasis_channels = {channel_id}
    engine._attended_transfer_agent_channel_to_call_id = {}
    engine.ari_client = SimpleNamespace(
        send_command=AsyncMock(return_value={}),
        answer_channel=AsyncMock(return_value=confirmed),
        create_bridge=AsyncMock(return_value=None),
        hangup_channel=AsyncMock(),
    )
    store = SimpleNamespace(_enabled=True, save=AsyncMock(return_value=True))
    monkeypatch.setattr('src.core.call_history.get_call_history_store', lambda: store)
    await engine._handle_caller_stasis_start_hybrid(channel_id, {'state': state})
    await engine._cleanup_call(channel_id)
    store.save.assert_awaited_once()
    snapshot = store.save.await_args.args[0].diagnostics_snapshot['stage_events']
    assert snapshot['pre_registration'] is True
    assert ('caller_answered' in snapshot['events']) is expected
    assert not await engine.session_store.take_pre_registration_answer(channel_id)
    engine.ari_client.answer_channel.assert_awaited_once_with(channel_id)


@pytest.mark.asyncio
async def test_pre_registration_observations_expire_and_have_fixed_capacity(monkeypatch):
    from src.core import session_store
    store = session_store.SessionStore()
    monkeypatch.setattr(session_store, "MAX_PRE_REGISTRATION_ANSWERS", 2)
    clock = [100.]
    monkeypatch.setattr(session_store, "_answer_clock", lambda: clock[0])
    for channel in ("oldest", "second", "third"):
        await store.note_pre_registration_answer(channel)
    assert not await store.take_pre_registration_answer("oldest")
    assert await store.take_pre_registration_answer("second")
    assert not await store.take_pre_registration_answer("second")
    clock[0] += session_store.PRE_REGISTRATION_TTL
    assert not await store.take_pre_registration_answer("third")


@pytest.mark.asyncio
async def test_registering_transfers_the_answer_to_the_session_exactly_once():
    from src.core.models import CallSession
    from src.core.session_store import SessionStore

    store = SessionStore()
    session = CallSession(call_id="registration", caller_channel_id="registration")
    await store.note_pre_registration_answer(session.call_id)
    await store.upsert_call(session)
    assert session.stage_events.to_dict()["events"]["caller_answered"]["source"] == "asterisk"
    assert not await store.take_pre_registration_answer(session.call_id)


@pytest.mark.asyncio
async def test_answered_inbound_stasis_start_registers_and_continues_to_media(monkeypatch):
    """Exercise the handler past real registration, not just answer bookkeeping."""
    from structlog.testing import capture_logs
    from src import engine as engine_module
    from src.core.session_store import SessionStore

    channel_id = 'fixture-answered-inbound'
    engine = engine_module.Engine.__new__(engine_module.Engine)
    engine._outbound_attempt_meta_by_attempt_id = {}
    engine._outbound_attempt_meta_by_channel_id = {}
    engine.config = SimpleNamespace(default_provider='fixture-provider', audio_transport='audiosocket')
    engine.session_store = SessionStore()
    engine.conversation_coordinator = None
    engine.ari_client = SimpleNamespace(
        send_command=AsyncMock(return_value={}),
        answer_channel=AsyncMock(return_value=True),
        create_bridge=AsyncMock(return_value='fixture-bridge'),
        add_channel_to_bridge=AsyncMock(return_value=True),
    )
    engine.bridges = {}
    engine._seen_caller_stasis_channels = {channel_id}
    engine._called_number_cache = {channel_id: 'synthetic-destination'}
    engine._get_provider_kind = lambda provider: provider
    engine._resolve_session_tool_runtime = lambda session: None
    engine._should_use_local_vad = lambda provider: False
    engine.vad_manager = None
    # Stop at the selected media boundary; no provider, socket or PBX is started.
    engine.call_media_lifecycle = object()
    engine._setup_selected_call_media = AsyncMock()
    engine._select_stasis_destination = AsyncMock(return_value=True)
    for operation in ('_export_config_metrics', '_hydrate_transport_from_dialplan',
                      '_detect_caller_codec', '_hydrate_vicidial_session', '_resolve_audio_profile'):
        setattr(engine, operation, AsyncMock())
    engine._cleanup_call = AsyncMock()
    monkeypatch.setattr(engine_module, '_call_start_times', {})

    with capture_logs() as events:
        await engine._handle_caller_stasis_start_hybrid(channel_id, {'state': 'Ringing'})

    session = await engine.session_store.get_by_call_id(channel_id)
    assert session is not None
    assert session.status == 'connected'
    assert not session.is_outbound
    stages = session.stage_events.to_dict()['events']
    assert stages['caller_answered']['source'] == 'asterisk'
    assert stages['session_registered']['source'] == 'engine'
    assert not await engine.session_store.take_pre_registration_answer(channel_id)
    errors = [event.get('error') for event in events if event.get('log_level') == 'error']
    assert not errors, errors
    assert session.called_number == 'synthetic-destination'
    engine.ari_client.answer_channel.assert_awaited_once_with(channel_id)
    engine._setup_selected_call_media.assert_awaited_once_with(session)
    engine._cleanup_call.assert_not_awaited()
