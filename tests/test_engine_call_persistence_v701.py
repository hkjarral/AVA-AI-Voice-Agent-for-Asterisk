"""HIGH-1a: pre-session-registration call failures must still leave a history row.

Calls that end before a CallSession is registered (StasisStart exception, codec
abort, immediate hangup before setup) used to produce no row in `call_records`,
making them invisible in Call History. The no-session cleanup path must persist a
minimal "abandoned" record keyed by the channel id, without double-writing when a
session does exist.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.core.session_store import SessionStore
from src.engine import Engine


@pytest.mark.asyncio
async def test_cleanup_without_session_persists_stasis_caller_abandoned_record(monkeypatch):
    """A caller channel that entered AAVA Stasis still leaves an abandoned record."""
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()  # empty: get_by_* returns None
    engine._attended_transfer_agent_channel_to_call_id = {}
    channel_id = "channel-no-session-123"
    engine._seen_caller_stasis_channels = {channel_id}

    saved_records = []

    class _FakeStore:
        _enabled = True

        async def save(self, record):
            saved_records.append(record)
            return True

    fake_store = _FakeStore()
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store", lambda: fake_store
    )

    await engine._cleanup_call(channel_id)

    assert len(saved_records) == 1, "expected exactly one persisted record"
    rec = saved_records[0]
    assert rec.call_id == channel_id
    assert rec.outcome in ("abandoned", "error")
    assert rec.start_time is not None
    assert rec.end_time is not None
    assert channel_id not in engine._seen_caller_stasis_channels


@pytest.mark.asyncio
async def test_cleanup_non_aava_channel_does_not_persist_abandoned_record(monkeypatch):
    """PBX/FreePBX channels observed by ARI but never handled by AAVA must not pollute history."""
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()  # empty: get_by_* returns None
    engine._attended_transfer_agent_channel_to_call_id = {}
    engine._seen_aux_channels = set()
    engine._seen_outbound_channels = set()
    engine._seen_caller_stasis_channels = set()

    saved_records = []

    class _FakeStore:
        _enabled = True

        async def save(self, record):
            saved_records.append(record)
            return True

    fake_store = _FakeStore()
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store", lambda: fake_store
    )

    await engine._cleanup_call("PJSIP/freepbx-extension-00000001")

    assert saved_records == [], "non-AAVA channel must not persist an abandoned record"


@pytest.mark.asyncio
async def test_outbound_amd_human_path_marks_caller_before_attach(monkeypatch):
    """Outbound human-call returns with Stasis args but still represents an AAVA caller channel."""
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    channel_id = "PJSIP-outbound-human-001"
    engine._outbound_awaiting_amd_channel_ids = {channel_id}
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-123": {
            "attempt_id": "attempt-123",
            "lead_id": "lead-123",
            "campaign_id": "campaign-123",
            "phone_number": "15551234567",
            "lead_name": "Test Lead",
            "context": "sales",
        }
    }
    engine._outbound_attempt_meta_by_channel_id = {}
    engine._outbound_attempt_amd = {}
    engine._seen_caller_stasis_channels = set()
    handled = []
    claimed_tokens = []
    released_tokens = []

    class _FakeOutboundStore:
        async def get_campaign(self, campaign_id):
            return {"id": campaign_id, "consent_enabled": 0}

        async def set_attempt_gate_result(self, *args, **kwargs):
            return None

        async def set_lead_state(self, *args, **kwargs):
            return None

        async def admit_human_attempt(self, lead_id, attempt_id, *, action_owner, channel_id):
            assert (lead_id, attempt_id) == ("lead-123", "attempt-123")
            assert channel_id in engine._seen_caller_stasis_channels
            assert channel_id == engine._outbound_attempt_meta_by_attempt_id[attempt_id]["channel_id"]
            assert isinstance(action_owner, str) and len(action_owner) == 65
            claimed_tokens.append(action_owner)
            return "admitted"

        async def release_attempt_action(self, attempt_id, action_owner):
            assert attempt_id == "attempt-123"
            assert action_owner in claimed_tokens
            released_tokens.append(action_owner)

    class _FakeAriClient:
        async def set_channel_var(self, *args, **kwargs):
            return True

    engine.outbound_store = _FakeOutboundStore()
    engine.ari_client = _FakeAriClient()

    async def _fake_handle_caller_stasis_start_hybrid(observed_channel_id, channel):
        handled.append((observed_channel_id, channel))
        assert observed_channel_id in engine._seen_caller_stasis_channels

    monkeypatch.setattr(
        engine,
        "_handle_caller_stasis_start_hybrid",
        _fake_handle_caller_stasis_start_hybrid,
    )

    await engine._handle_outbound_amd_result(
        channel_id,
        {"id": channel_id, "name": "PJSIP/outbound-human-00000001"},
        ["outbound_amd", "attempt-123", "HUMAN"],
    )

    assert handled[0][0] == channel_id
    assert handled[0][1]["caller"] == {"name": "Test Lead", "number": "15551234567"}
    assert channel_id in engine._seen_caller_stasis_channels

    assert len(claimed_tokens) == 1
    assert released_tokens == claimed_tokens


@pytest.mark.asyncio
async def test_outbound_amd_machine_path_does_not_mark_caller(monkeypatch):
    """Machine/voicemail outbound AMD results are finalized outside Call History."""
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    channel_id = "PJSIP-outbound-machine-001"
    engine._outbound_awaiting_amd_channel_ids = {channel_id}
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-456": {
            "attempt_id": "attempt-456",
            "lead_id": "lead-456",
            "campaign_id": "campaign-456",
            "context": "sales",
        }
    }
    engine._outbound_attempt_meta_by_channel_id = {
        channel_id: engine._outbound_attempt_meta_by_attempt_id["attempt-456"]
    }
    engine._outbound_attempt_amd = {}
    engine._seen_caller_stasis_channels = set()
    finished = []
    hung_up = []
    claimed_tokens = []

    class _FakeOutboundStore:
        def __init__(self):
            self.action_owner = None

        async def claim_machine_attempt(self, lead_id, attempt_id, action_owner, *, channel_id):
            assert (lead_id, attempt_id) == ("lead-456", "attempt-456")
            assert channel_id == "PJSIP-outbound-machine-001"
            assert self.action_owner is None
            self.action_owner = action_owner
            claimed_tokens.append(action_owner)
            return "claimed"

        async def release_attempt_action(self, attempt_id, action_owner):
            assert attempt_id == "attempt-456"
            if self.action_owner == action_owner:
                self.action_owner = None

        async def set_attempt_gate_result(self, *args, **kwargs):
            return None

        async def get_campaign(self, campaign_id):
            return {"voicemail_drop_enabled": 1, "voicemail_drop_media_uri": "sound:fixture"}

        async def finish_attempt(self, attempt_id, **kwargs):
            assert attempt_id == "attempt-456"
            assert kwargs["expected_action_owner"] == self.action_owner
            assert self.action_owner is not None
            finished.append((attempt_id, kwargs))
            self.action_owner = None
            return "committed"

        async def set_lead_state(self, *args, **kwargs):
            return None

    class _FakeAriClient:
        async def play_media(self, *args, **kwargs):
            return {"id": "fixture-playback"}

        async def hangup_channel(self, channel_id):
            hung_up.append(channel_id)
            return True

    engine.outbound_store = _FakeOutboundStore()
    engine.ari_client = _FakeAriClient()
    engine._ari_playback_waiters = {}
    async def complete_owned_playback(_channel, _uri, playback_id):
        await engine._on_playback_finished({"playback": {"id": playback_id, "state": "done"}})
        return True
    engine.ari_client.play_media_on_channel_with_id = complete_owned_playback

    await engine._handle_outbound_amd_result(
        channel_id,
        {"id": channel_id, "name": "PJSIP/outbound-machine-00000001"},
        ["outbound_amd", "attempt-456", "MACHINE"],
    )

    assert channel_id not in engine._seen_caller_stasis_channels
    assert finished[0][1]["outcome"] == "voicemail_dropped"
    assert hung_up == [channel_id]

    assert len(claimed_tokens) == 1
    assert len(finished) == 1
    assert finished[0][1]["expected_action_owner"] == claimed_tokens[0]
    assert engine.outbound_store.action_owner is None


@pytest.mark.asyncio
async def test_cleanup_aux_channel_does_not_persist_abandoned_record(monkeypatch):
    """Codex P1: an auxiliary/media channel (Local/AudioSocket/ExternalMedia) destroyed
    after the main session is already cleaned up must NOT persist its own 'abandoned'
    row. A single call has many channels; recording each aux leg pollutes call history
    and inflates abandoned stats for otherwise-successful calls.
    """
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()  # empty: get_by_* returns None
    engine._attended_transfer_agent_channel_to_call_id = {}
    # Aux leg was recorded as such when it entered Stasis (Local/AudioSocket/UnicastRTP).
    aux_channel_id = "UnicastRTP-aux-leg-999"
    engine._seen_aux_channels = {aux_channel_id}
    engine._seen_caller_stasis_channels = set()

    saved_records = []

    class _FakeStore:
        _enabled = True

        async def save(self, record):
            saved_records.append(record)
            return True

    fake_store = _FakeStore()
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store", lambda: fake_store
    )

    await engine._cleanup_call(aux_channel_id)

    assert saved_records == [], "aux channel must not persist an abandoned record"
    # And a genuine pre-session caller channel (never recorded as aux) still persists.
    caller_channel_id = "PJSIP-caller-leg-001"
    engine._seen_caller_stasis_channels.add(caller_channel_id)
    await engine._cleanup_call(caller_channel_id)
    assert len(saved_records) == 1, "genuine pre-session caller must still persist (HIGH-1a)"
    assert saved_records[0].call_id == caller_channel_id
    assert saved_records[0].outcome in ("abandoned", "error")


@pytest.mark.asyncio
async def test_cleanup_outbound_channel_does_not_persist_abandoned_record(monkeypatch):
    """P2 (bot re-review): an OUTBOUND dial channel destroyed before a CallSession exists
    (busy/no-answer/originate timeout) is finalized by _handle_outbound_channel_destroyed,
    which records it in _seen_outbound_channels. The subsequent _cleanup_call must NOT
    write a duplicate 'abandoned' row for that already-accounted-for outbound attempt,
    while a genuine pre-session INBOUND caller channel still persists (HIGH-1a).
    """
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()  # empty: get_by_* returns None
    engine._attended_transfer_agent_channel_to_call_id = {}
    engine._seen_aux_channels = set()
    # Outbound channel already finalized by _handle_outbound_channel_destroyed.
    outbound_channel_id = "PJSIP-outbound-leg-777"
    engine._seen_outbound_channels = {outbound_channel_id}
    engine._seen_caller_stasis_channels = {outbound_channel_id}

    saved_records = []

    class _FakeStore:
        _enabled = True

        async def save(self, record):
            saved_records.append(record)
            return True

    fake_store = _FakeStore()
    monkeypatch.setattr(
        "src.core.call_history.get_call_history_store", lambda: fake_store
    )

    await engine._cleanup_call(outbound_channel_id)
    assert saved_records == [], "outbound channel must not persist a duplicate abandoned record"
    assert outbound_channel_id not in engine._seen_outbound_channels
    assert outbound_channel_id not in engine._seen_caller_stasis_channels

    # A genuine pre-session INBOUND caller channel (never recorded as outbound) still persists.
    inbound_channel_id = "PJSIP-inbound-caller-002"
    engine._seen_caller_stasis_channels.add(inbound_channel_id)
    await engine._cleanup_call(inbound_channel_id)
    assert len(saved_records) == 1, "genuine pre-session inbound caller must still persist (HIGH-1a)"
    assert saved_records[0].call_id == inbound_channel_id
    assert saved_records[0].outcome in ("abandoned", "error")


@pytest.mark.asyncio
@pytest.mark.parametrize("race_point", ["preseed_write", "custom_vars_read"])
@pytest.mark.parametrize("cleanup_mode", ["removed", "cleanup_in_progress"])
async def test_outbound_setup_saves_skip_session_already_in_cleanup(
    race_point, cleanup_mode
):
    """Outbound pre-seed and metadata saves must not re-insert a session after cleanup starts."""
    engine = Engine.__new__(Engine)
    channel_id = "PJSIP-outbound-race-001"
    engine.session_store = SessionStore()
    engine.conversation_coordinator = SimpleNamespace(
        register_call=AsyncMock(),
        sync_from_session=AsyncMock(),
    )
    engine.config = SimpleNamespace(
        asterisk=SimpleNamespace(app_name="asterisk-ai-voice-agent"),
        default_provider="deepgram",
        audio_transport="audiosocket",
    )
    engine._seen_caller_stasis_channels = set()
    engine.bridges = {}
    engine._called_number_cache = {channel_id: "+15551234567"}
    engine._outbound_extension_identity = "6789"
    attempt_meta = {
        "attempt_id": "attempt-1",
        "campaign_id": "campaign-1",
        "lead_id": "lead-1",
        "context": "sales",
        "routing_method": "ai_agent",
        "phone_number": "+15551234567",
    }
    engine._outbound_attempt_meta_by_attempt_id = {"attempt-1": attempt_meta}
    engine._outbound_attempt_meta_by_channel_id = {channel_id: attempt_meta}
    engine.vad_manager = None
    engine._get_provider_kind = Mock(return_value="deepgram")
    engine._resolve_session_tool_runtime = Mock()
    engine._should_use_local_vad = Mock(return_value=False)

    channel_vars = {
        "AAVA_OUTBOUND": "1",
        "AAVA_ATTEMPT_ID": "attempt-1",
        "AAVA_OUTBOUND_PHONE": "+15551234567",
        "AAVA_CAMPAIGN_ID": "campaign-1",
        "AAVA_LEAD_ID": "lead-1",
        "AAVA_CUSTOM_VARS_JSON": '{"tier":"vip"}',
    }
    preseed_store_state_after_save = []

    async def trigger_cleanup():
        stored = await engine.session_store.get_by_call_id(channel_id)
        assert stored is not None
        if cleanup_mode == "removed":
            await engine.session_store.remove_call(channel_id)
        else:
            stored.cleanup_in_progress = True

    async def set_agent_vars(_channel_id, _context_name, _routing_method):
        if race_point == "preseed_write":
            await trigger_cleanup()

    async def send_command(method, resource, data=None, params=None, **kwargs):
        if method == "GET" and resource.endswith("/variable") and params:
            var_name = params.get("variable")
            if var_name == "AAVA_OUTBOUND_PHONE" and race_point == "preseed_write":
                preseed_store_state_after_save.append(
                    await engine.session_store.get_by_call_id(channel_id)
                )
            if var_name == "AAVA_CUSTOM_VARS_JSON" and race_point == "custom_vars_read":
                await trigger_cleanup()
            if var_name in channel_vars:
                return {"value": channel_vars[var_name]}
        return {"status": 404}

    engine._set_outbound_agent_channel_vars = AsyncMock(side_effect=set_agent_vars)
    engine._export_config_metrics = AsyncMock()
    engine.ari_client = SimpleNamespace(
        create_bridge=AsyncMock(return_value="bridge-1"),
        add_channel_to_bridge=AsyncMock(return_value=True),
        send_command=AsyncMock(side_effect=send_command),
    )

    await engine._handle_caller_stasis_start_hybrid(
        channel_id,
        {"id": channel_id, "caller": {"name": "6789", "number": ""}},
    )
    engine._export_config_metrics.assert_not_awaited()

    if cleanup_mode == "removed":
        if race_point == "preseed_write":
            assert preseed_store_state_after_save == [None]
        assert await engine.session_store.get_by_call_id(channel_id) is None
        assert await engine.session_store.get_by_channel_id(channel_id) is None
    else:
        stored = await engine.session_store.get_by_call_id(channel_id)
        assert stored is not None
        assert stored.cleanup_in_progress is True

    # Before the outbound block, only the called_number save calls sync_from_session (1).
    # For preseed_write, both outbound saves are skipped (count stays 1).
    # For custom_vars_read, only the pre-seed save runs before cleanup starts (count is 2).
    expected_syncs = 1 if race_point == "preseed_write" else 2
    assert engine.conversation_coordinator.sync_from_session.await_count == expected_syncs


@pytest.mark.parametrize("kind,pipeline,expected", [
    ("local", None, 3), ("local", "hybrid", 1), ("deepgram", None, 1),
])
def test_local_full_turn_count_independent_of_latency_samples(kind, pipeline, expected):
    from src.core.models import CallSession

    engine = Engine.__new__(Engine)
    engine.provider_kinds = {"custom": kind}
    session = CallSession(call_id="local-history", caller_channel_id="channel")
    session.provider_name = "custom"
    session.pipeline_name = pipeline
    session.turn_latencies_ms = [123]
    assert engine._history_turn_count(session) == 1
    session.conversation_history = [
        {"role": "user", "content": "hello"}, {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "question"}, {"role": "user", "content": " "},
        {"role": "user", "content": "bye"}, {"role": "tool", "content": "result"},
    ]
    assert engine._history_turn_count(session) == expected
    assert session.turn_latencies_ms == [123]
