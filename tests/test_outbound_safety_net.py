"""Lifecycle and fail-closed verification tests for post-answer outbound safety-net writes (issue #614)."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from src.core.models import CallSession
from src.core.outbound_config import consent_gate_enabled
from src.core.outbound_store import OutboundStore
from src.core.session_store import SessionStore
from src.engine import Engine


def _make_campaign(**overrides):
    campaign = {
        "id": "campaign-1",
        "name": "Safety Net Campaign",
        "default_context": "sales",
        "agent_routing_method": "ai_agent",
        "voicemail_drop_enabled": 1,
        "voicemail_drop_media_uri": "sound:ai-generated/vm-1",
        "consent_enabled": 0,
        "consent_timeout_seconds": 7,
        "consent_media_uri": "sound:custom/consent-prompt",
        "amd_options": {"maximum_number_of_words": 4},
    }
    campaign.update(overrides)
    return campaign


def _make_meta(**overrides):
    meta = {
        "attempt_id": "attempt-1",
        "campaign_id": "campaign-1",
        "lead_id": "lead-1",
        "channel_id": "channel-1",
        "context": "sales",
        "routing_method": "ai_agent",
        "phone_number": "+15559876543",
        "lead_name": "Secret Lead Name",
        "custom_vars": {},
        "custom_vars_valid": True,
    }
    meta.update(overrides)
    return meta


_UNSET = object()


def _make_engine(*, campaign=_UNSET, meta=_UNSET, store=None):
    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace(
        asterisk=SimpleNamespace(app_name="asterisk-ai-voice-agent"),
        default_provider="deepgram",
        audio_transport="audiosocket",
    )
    engine._outbound_amd_context = "aava-outbound-amd"
    engine._outbound_extension_identity = "6789"
    engine._outbound_pbx_type = "generic"
    engine._outbound_awaiting_amd_channel_ids = set()
    engine._seen_outbound_channels = set()
    engine._seen_caller_stasis_channels = set()
    engine._outbound_forced_hangup_tasks = {}
    engine._outbound_attempt_amd = {}
    engine._ari_playback_waiters = {}
    engine._called_number_cache = {}
    engine.bridges = {}
    engine.session_store = SessionStore()
    engine.providers = {}
    engine.vad_manager = None
    engine.transport_orchestrator = SimpleNamespace(get_context_config=Mock(return_value=None))
    engine.playback_manager = SimpleNamespace(on_playback_finished=AsyncMock())

    resolved_meta = _make_meta() if meta is _UNSET else meta
    if resolved_meta:
        engine._outbound_attempt_meta_by_attempt_id = {
            resolved_meta["attempt_id"]: resolved_meta
        }
        engine._outbound_attempt_meta_by_channel_id = (
            {resolved_meta["channel_id"]: resolved_meta}
            if resolved_meta.get("channel_id")
            else {}
        )
    else:
        engine._outbound_attempt_meta_by_attempt_id = {}
        engine._outbound_attempt_meta_by_channel_id = {}

    channel_vars: dict[str, str] = {}

    async def default_write_result(channel_id, variable, value=""):
        channel_vars[variable] = str(value)
        return (True, 204)

    async def default_send_command(method, resource, data=None, params=None, **kwargs):
        if method == "GET" and resource.endswith("/variable") and params:
            var_name = params.get("variable")
            if var_name in channel_vars:
                return {"value": channel_vars[var_name]}
            return {
                "status": 404,
                "reason": '{"message":"Provided variable was not found"}',
            }
        return {"status": 204}

    async def finish_owned_playback(_channel, _uri, playback_id):
        await engine._on_playback_finished(
            {"playback": {"id": playback_id, "state": "done"}}
        )
        return True

    engine.ari_client = SimpleNamespace(
        set_channel_var_result=AsyncMock(side_effect=default_write_result),
        set_channel_var=AsyncMock(return_value=True),
        send_command=AsyncMock(side_effect=default_send_command),
        continue_in_dialplan=AsyncMock(return_value=True),
        hangup_channel=AsyncMock(return_value=True),
        play_media=AsyncMock(return_value={"id": "playback-1"}),
        play_media_on_channel_with_id=AsyncMock(side_effect=finish_owned_playback),
    )
    engine._test_channel_vars = channel_vars

    if store is not None:
        engine.outbound_store = store
    else:
        resolved_campaign = _make_campaign() if campaign is _UNSET else campaign
        engine.outbound_store = SimpleNamespace(
            set_attempt_channel=AsyncMock(),
            set_lead_state=AsyncMock(),
            set_attempt_gate_result=AsyncMock(),
            get_campaign=AsyncMock(return_value=resolved_campaign),
            get_active_attempt_runtime_context=AsyncMock(return_value=None),
            finish_attempt=AsyncMock(),
        )

    engine._handle_caller_stasis_start_hybrid = AsyncMock()
    return engine


# ---------------------------------------------------------------------------
# 1. Strict consent flag decoding & read-back classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, False),
        (0, False),
        (False, False),
        ("0", False),
        (" 0 ", False),
        (1, True),
        (True, True),
        ("1", True),
        (" 1 ", True),
    ],
)
def test_consent_gate_enabled_accepts_valid_values(raw, expected):
    assert consent_gate_enabled(raw) is expected


@pytest.mark.parametrize("raw", ["", "yes", "true", "corrupt", "2", 2, -1, 1.5, {}, []])
def test_consent_gate_enabled_rejects_corrupt_values(raw):
    with pytest.raises((TypeError, ValueError)):
        consent_gate_enabled(raw)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"value": "1"}, ("present", "1")),
        ({"status": 200, "value": "sales"}, ("present", "sales")),
        ({"value": ""}, ("present", "")),
        ({"value": 1}, ("indeterminate", "")),
        ({"value": None}, ("indeterminate", "")),
        ({"status": 200, "value": 1}, ("indeterminate", "")),
        ({"status": 200, "value": None}, ("indeterminate", "")),
        (
            {"status": 404, "reason": '{"message":"Provided variable was not found"}'},
            ("missing_var", ""),
        ),
        (
            {"status": 404, "reason": '{"message":"Channel not found"}'},
            ("channel_missing", ""),
        ),
        ({"status": 404}, ("channel_missing", "")),
        ({"status": 500, "reason": "server error"}, ("indeterminate", "")),
        ({"status": 302, "reason": "redirect"}, ("indeterminate", "")),
        ({"status": 400, "reason": "bad request"}, ("indeterminate", "")),
        ({"status": 200}, ("indeterminate", "")),
        ({}, ("indeterminate", "")),
        (None, ("indeterminate", "")),
    ],
)
async def test_read_outbound_channel_var_state_classification(response, expected):
    engine = _make_engine()
    engine.ari_client.send_command = AsyncMock(return_value=response)

    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_OUTBOUND") == expected


@pytest.mark.asyncio
async def test_read_outbound_channel_var_state_returns_indeterminate_on_exception():
    engine = _make_engine()
    engine.ari_client.send_command = AsyncMock(side_effect=RuntimeError("timeout"))

    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_OUTBOUND") == (
        "indeterminate",
        "",
    )


# ---------------------------------------------------------------------------
# 2. Happy paths: HUMAN (consent disabled/accepted), MACHINE (vm on/off),
#    and consent_denied / consent_timeout idempotent cleanup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("consent_enabled", [0, 1])
async def test_happy_path_answer_to_amd_to_human(consent_enabled):
    engine = _make_engine(campaign=_make_campaign(consent_enabled=consent_enabled))

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    assert "channel-1" in engine._outbound_awaiting_amd_channel_ids
    assert engine._test_channel_vars["AAVA_OUTBOUND"] == "1"
    assert engine._test_channel_vars["AAVA_ATTEMPT_ID"] == "attempt-1"
    assert engine._test_channel_vars["AI_AGENT"] == "sales"
    assert engine._test_channel_vars["AI_CONTEXT"] == "sales"
    assert engine._test_channel_vars["AAVA_VM_ENABLED"] == "1"
    assert engine._test_channel_vars["AAVA_CONSENT_ENABLED"] == str(consent_enabled)
    assert engine._test_channel_vars["AAVA_CONSENT_TIMEOUT"] == "7"
    if consent_enabled:
        assert engine._test_channel_vars["AAVA_CONSENT_PLAYBACK"] == "custom/consent-prompt"
        # Explicit read-back confirmation was performed for AAVA_CONSENT_ENABLED="1".
        engine.ari_client.send_command.assert_any_await(
            "GET",
            "channels/channel-1/variable",
            params={"variable": "AAVA_CONSENT_ENABLED"},
            tolerate_statuses=[404],
        )

    consent_result = "accepted" if consent_enabled else "skipped"
    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "HUMAN", "HUMAN-1000", "1" if consent_enabled else "", consent_result],
    )

    engine._handle_caller_stasis_start_hybrid.assert_awaited_once()
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine.outbound_store.set_lead_state.assert_any_await(
        "lead-1",
        state="in_progress",
        last_outcome="answered_human",
        only_if_active=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("vm_enabled", [0, 1])
async def test_happy_path_answer_to_amd_to_machine(vm_enabled):
    engine = _make_engine(campaign=_make_campaign(voicemail_drop_enabled=vm_enabled))

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )
    assert engine._test_channel_vars["AAVA_VM_ENABLED"] == str(vm_enabled)
    engine.ari_client.continue_in_dialplan.assert_awaited_once()

    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "MACHINE", "LONGGREETING"],
    )

    expected_outcome = "voicemail_dropped" if vm_enabled else "machine_detected"
    assert engine.ari_client.play_media_on_channel_with_id.await_count == vm_enabled
    engine.outbound_store.finish_attempt.assert_awaited_once()
    assert engine.outbound_store.finish_attempt.await_args.kwargs["outcome"] == expected_outcome
    assert engine.outbound_store.finish_attempt.await_args.kwargs["only_if_unfinished"] is True
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("consent_result", ["denied", "timeout"])
async def test_consent_denied_and_timeout_use_idempotent_completion_with_retries(
    consent_result, monkeypatch
):
    engine = _make_engine(campaign=_make_campaign(consent_enabled=1))
    engine.outbound_store.finish_attempt.side_effect = RuntimeError("db busy")
    engine.ari_client.hangup_channel.side_effect = [False, True]
    retry_started = asyncio.Event()
    allow_retry = asyncio.Event()

    async def controlled_sleep(_seconds):
        retry_started.set()
        await allow_retry.wait()

    monkeypatch.setattr("src.engine.asyncio.sleep", controlled_sleep)

    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "HUMAN", "HUMAN-1000", "2" if consent_result == "denied" else "", consent_result],
    )

    await retry_started.wait()
    owner = engine._outbound_attempt_meta_by_attempt_id["attempt-1"]
    assert owner["completion_lead_state"] == "canceled"
    assert owner["completion_result"]["outcome"] == f"consent_{consent_result}"
    assert owner["completion_hangup_pending"] is True
    assert not owner["completion_attempt_saved"]
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()

    # Retry hangup succeeds while DB is still pending -> keeps completion owner.
    retry_task = engine._outbound_forced_hangup_tasks["channel-1"]
    allow_retry.set()
    await retry_task
    assert owner["completion_hangup_pending"] is False
    assert engine._outbound_attempt_meta_by_attempt_id["attempt-1"] is owner

    # DB recovers -> stale cleanup flushes pending completion idempotently.
    engine.outbound_store.finish_attempt.side_effect = None
    owner["completion_retry_at"] = 0
    await engine._outbound_cleanup_stale_attempts()
    assert not engine._outbound_attempt_meta_by_attempt_id
    assert not engine._outbound_attempt_meta_by_channel_id
    engine.outbound_store.set_lead_state.assert_awaited_once_with(
        "lead-1",
        state="canceled",
        last_outcome=f"consent_{consent_result}",
        only_if_active=True,
        expected_attempt_id="attempt-1",
    )


# ---------------------------------------------------------------------------
# 3. Explicit rejection (4xx): required vs recoverable vs optional
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failing_var", "consent_enabled", "routing_method"),
    [
        ("AAVA_OUTBOUND", 0, "ai_agent"),
        ("AAVA_ATTEMPT_ID", 0, "ai_agent"),
        ("AI_AGENT", 0, "ai_agent"),
        ("AI_CONTEXT", 0, "ai_agent"),
        ("AI_CONTEXT", 0, "ai_context"),
        ("AAVA_VM_ENABLED", 0, "ai_agent"),
        ("AAVA_CONSENT_ENABLED", 1, "ai_agent"),
        ("AAVA_CONSENT_TIMEOUT", 1, "ai_agent"),
        ("AAVA_CONSENT_PLAYBACK", 1, "ai_agent"),
    ],
)
async def test_explicit_4xx_rejection_on_required_var_fails_closed(
    failing_var, consent_enabled, routing_method
):
    engine = _make_engine(
        campaign=_make_campaign(consent_enabled=consent_enabled),
        meta=_make_meta(routing_method=routing_method),
    )

    async def write_result(channel_id, variable, value=""):
        if variable == failing_var:
            return (False, 400)
        engine._test_channel_vars[variable] = str(value)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    kwargs = engine.outbound_store.finish_attempt.await_args.kwargs
    assert kwargs["outcome"] == "error"
    assert failing_var in kwargs["error_message"]
    assert kwargs["only_if_unfinished"] is True
    engine.outbound_store.set_lead_state.assert_any_await(
        "lead-1",
        state="failed",
        last_outcome="error",
        only_if_active=True,
        expected_attempt_id="attempt-1",
    )
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failing_var",
    [
        "AAVA_CAMPAIGN_ID",
        "AAVA_LEAD_ID",
        "AAVA_OUTBOUND_PHONE",
        "AAVA_LEAD_NAME",
        "AAVA_AMD_OPTS",
        "AAVA_CONSENT_ENABLED",
        "AAVA_CONSENT_TIMEOUT",
    ],
)
async def test_explicit_4xx_non404_rejection_on_recoverable_or_optional_warns_without_values_and_continues(
    failing_var,
):
    meta = _make_meta(phone_number="+15550009999", lead_name="TopSecret Alice")
    engine = _make_engine(campaign=_make_campaign(consent_enabled=0), meta=meta)

    async def write_result(channel_id, variable, value=""):
        if variable == failing_var:
            return (False, 400)
        engine._test_channel_vars[variable] = str(value)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result
    warnings = []
    with patch(
        "src.engine.logger.warning",
        side_effect=lambda *args, **kwargs: warnings.append((args, kwargs)),
    ):
        await engine._handle_outbound_answered(
            "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
        )

    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_not_awaited()
    assert any(kw.get("variable") == failing_var and kw.get("status") == 400 for _, kw in warnings)
    for args, kw in warnings:
        rendered = f"{args} {kw}"
        assert "+15550009999" not in rendered
        assert "TopSecret Alice" not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["in_memory", "sqlite_recovery"])
async def test_hybrid_attach_hydrates_missing_recoverable_metadata(source):
    meta = _make_meta(
        campaign_id="camp-hydrated",
        lead_id="lead-hydrated",
        phone_number="+15551112222",
    )
    engine = _make_engine(meta=meta if source == "in_memory" else {})
    if source == "sqlite_recovery":
        engine.outbound_store.get_active_attempt_runtime_context = AsyncMock(
            return_value=meta
        )
    # Channel only carries AAVA_OUTBOUND and AAVA_ATTEMPT_ID; recoverable vars are missing.
    engine._test_channel_vars.update({"AAVA_OUTBOUND": "1", "AAVA_ATTEMPT_ID": "attempt-1"})

    # Stub the downstream bridge/session/setup calls after outbound hydration so
    # we exercise the exact real _handle_caller_stasis_start_hybrid hydration block.
    engine._handle_caller_stasis_start_hybrid = Engine._handle_caller_stasis_start_hybrid.__get__(
        engine, Engine
    )
    engine.ari_client.create_bridge = AsyncMock(return_value="bridge-1")
    engine.ari_client.add_channel_to_bridge = AsyncMock(return_value=True)
    engine._get_provider_kind = Mock(return_value="deepgram")
    engine._resolve_session_tool_runtime = Mock()
    engine._should_use_local_vad = Mock(return_value=False)
    engine._save_session = AsyncMock()
    engine._set_outbound_agent_channel_vars = AsyncMock()
    engine._export_config_metrics = AsyncMock(side_effect=RuntimeError("stop-after-hydration"))

    await engine._handle_caller_stasis_start_hybrid(
        "channel-1", {"id": "channel-1", "caller": {"name": "Outbound", "number": ""}}
    )

    saved_sessions = [call.args[0] for call in engine._save_session.await_args_list]
    assert saved_sessions
    final_session = saved_sessions[-1]
    assert final_session.outbound_campaign_id == "camp-hydrated"
    assert final_session.outbound_lead_id == "lead-hydrated"
    assert final_session.outbound_attempt_id == "attempt-1"
    assert final_session.caller_number == "+15551112222"
    assert final_session.called_number == "+15551112222"


# ---------------------------------------------------------------------------
# 4. Indeterminate transport / response loss & bounded reconciliation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_indeterminate_write_reconciles_when_readback_matches():
    engine = _make_engine()
    write_counts: dict[str, int] = {}

    async def write_result(channel_id, variable, value=""):
        write_counts[variable] = write_counts.get(variable, 0) + 1
        engine._test_channel_vars[variable] = str(value)
        if variable == "AAVA_VM_ENABLED":
            return (None, 500)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    assert write_counts["AAVA_VM_ENABLED"] == 1  # No retry needed; read-back matched.
    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    engine.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_succeeds", [True, False])
async def test_indeterminate_write_missing_var_retries_once(retry_succeeds):
    engine = _make_engine()
    write_counts: dict[str, int] = {}

    async def write_result(channel_id, variable, value=""):
        write_counts[variable] = write_counts.get(variable, 0) + 1
        if variable == "AI_AGENT":
            if write_counts[variable] == 1:
                # Simulated response loss where Asterisk did NOT apply the write.
                return (None, 503)
            if retry_succeeds:
                engine._test_channel_vars[variable] = str(value)
                return (True, 204)
            return (False, 409)
        engine._test_channel_vars[variable] = str(value)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    assert write_counts["AI_AGENT"] == 2
    if retry_succeeds:
        engine.ari_client.continue_in_dialplan.assert_awaited_once()
        engine.ari_client.hangup_channel.assert_not_awaited()
    else:
        engine.ari_client.continue_in_dialplan.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")
        assert engine.outbound_store.finish_attempt.await_args.kwargs["outcome"] == "error"


@pytest.mark.asyncio
async def test_indeterminate_write_and_indeterminate_readback_retains_ownership_and_fails_closed(
    monkeypatch,
):
    engine = _make_engine()
    engine.ari_client.hangup_channel.side_effect = [False, True]
    retry_started = asyncio.Event()
    allow_retry = asyncio.Event()

    async def controlled_sleep(_seconds):
        retry_started.set()
        await allow_retry.wait()

    monkeypatch.setattr("src.engine.asyncio.sleep", controlled_sleep)

    async def write_result(channel_id, variable, value=""):
        if variable == "AAVA_OUTBOUND":
            return (None, 503)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result
    engine.ari_client.send_command = AsyncMock(return_value={"status": 503})

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )
    await retry_started.wait()

    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    assert "attempt-1" in engine._outbound_attempt_meta_by_attempt_id
    assert "channel-1" in engine._outbound_attempt_meta_by_channel_id
    assert "channel-1" in engine._outbound_forced_hangup_tasks

    retry_task = engine._outbound_forced_hangup_tasks["channel-1"]
    allow_retry.set()
    await retry_task
    assert not engine._outbound_attempt_meta_by_attempt_id
    assert not engine._outbound_attempt_meta_by_channel_id


# ---------------------------------------------------------------------------
# 5. Channel disappearance (404 Channel not found)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target_var", "via_readback"),
    [
        ("AAVA_OUTBOUND", False),
        ("AAVA_OUTBOUND_PHONE", False),
        ("AAVA_LEAD_NAME", False),
        ("AAVA_LEAD_NAME", True),
    ],
)
async def test_channel_disappearance_404_aborts_amd_even_for_optional_vars(
    target_var, via_readback
):
    engine = _make_engine()

    async def write_result(channel_id, variable, value=""):
        if variable == target_var:
            return (None, 500) if via_readback else (False, 404)
        engine._test_channel_vars[variable] = str(value)
        return (True, 204)

    async def send_cmd(method, resource, data=None, params=None, **kwargs):
        if method == "GET" and params and params.get("variable") == target_var:
            return {"status": 404, "reason": '{"message":"Channel not found"}'}
        return {"value": engine._test_channel_vars.get((params or {}).get("variable", ""), "")}

    engine.ari_client.set_channel_var_result.side_effect = write_result
    engine.ari_client.send_command.side_effect = send_cmd

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    kwargs = engine.outbound_store.finish_attempt.await_args.kwargs
    assert kwargs["outcome"] == "error"
    assert "disappeared" in kwargs["error_message"]
    assert target_var in kwargs["error_message"]
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


# ---------------------------------------------------------------------------
# 6. Consent fail-closed guarantees (AC #3) & HUMAN routing refresh
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "lookup_error",
        "deleted",
        "empty",
        "none",
        "invalid_vm_flag",
        "invalid_consent_flag",
        "invalid_consent_timeout",
    ],
)
async def test_post_answer_campaign_lookup_or_flag_error_fails_closed(case):
    campaign = _make_campaign(consent_enabled=1)
    if case == "empty":
        campaign = {}
    elif case == "none":
        campaign = None
    elif case == "invalid_vm_flag":
        campaign["voicemail_drop_enabled"] = "corrupt"
    elif case == "invalid_consent_flag":
        campaign["consent_enabled"] = "corrupt"
    elif case == "invalid_consent_timeout":
        campaign["consent_timeout_seconds"] = "not-an-int"

    engine = _make_engine(campaign=campaign)
    if case == "lookup_error":
        engine.outbound_store.get_campaign.side_effect = RuntimeError("db unavailable")
    elif case == "deleted":
        engine.outbound_store.get_campaign.side_effect = KeyError("campaign not found")

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    assert engine.outbound_store.finish_attempt.await_args.kwargs["outcome"] == "error"
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "readback_response",
    [
        {"value": "0"},
        {"status": 404, "reason": '{"message":"Provided variable was not found"}'},
        {"status": 404, "reason": '{"message":"Channel not found"}'},
        {"status": 500},
    ],
)
async def test_consent_enabled_readback_mismatch_fails_closed_even_after_204_write(
    readback_response,
):
    engine = _make_engine(campaign=_make_campaign(consent_enabled=1))

    async def send_cmd(method, resource, data=None, params=None, **kwargs):
        if method == "GET" and params and params.get("variable") == "AAVA_CONSENT_ENABLED":
            return readback_response
        return {"value": "1"}

    engine.ari_client.send_command.side_effect = send_cmd

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    kwargs = engine.outbound_store.finish_attempt.await_args.kwargs
    assert kwargs["outcome"] == "error"
    assert "AAVA_CONSENT_ENABLED" in kwargs["error_message"]
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
async def test_stale_sweep_skips_answered_attempt_during_consent_readback():
    meta = _make_meta(originated_at_ts=1.0)
    engine = _make_engine(campaign=_make_campaign(consent_enabled=1), meta=meta)
    channel_vars = engine._test_channel_vars
    sweep_ran = []

    async def send_cmd(method, resource, data=None, params=None, **kwargs):
        if method == "GET" and params and params.get("variable") == "AAVA_CONSENT_ENABLED":
            # The attempt is past the stale threshold while the read-back awaits.
            await engine._outbound_cleanup_stale_attempts()
            sweep_ran.append(True)
            return {"value": channel_vars.get("AAVA_CONSENT_ENABLED", "")}
        return {"status": 204}

    engine.ari_client.send_command.side_effect = send_cmd

    await engine._handle_outbound_answered(
        "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
    )

    assert sweep_ran
    engine.outbound_store.finish_attempt.assert_not_awaited()
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    assert "channel-1" in engine._outbound_awaiting_amd_channel_ids
    assert "attempt-1" not in engine._outbound_post_answer_attempts()


@pytest.mark.asyncio
@pytest.mark.parametrize("consent_result", ["skipped", ""])
async def test_human_amd_return_blocks_skipped_or_empty_consent_when_enabled(consent_result):
    engine = _make_engine(campaign=_make_campaign(consent_enabled=1))

    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "HUMAN", "HUMAN-1000", "", consent_result],
    )

    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    kwargs = engine.outbound_store.finish_attempt.await_args.kwargs
    assert kwargs["outcome"] == "error"
    assert "consent" in kwargs["error_message"].lower()
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unavailable", "corrupt_flag"])
async def test_human_amd_return_fails_closed_when_campaign_unavailable_or_corrupt(case):
    campaign = _make_campaign(consent_enabled="corrupt") if case == "corrupt_flag" else None
    engine = _make_engine(campaign=campaign)

    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "HUMAN", "HUMAN-1000", "", "accepted"],
    )

    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    assert engine.outbound_store.finish_attempt.await_args.kwargs["outcome"] == "error"
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_var", ["AAVA_OUTBOUND", "AI_AGENT", "AI_CONTEXT"])
async def test_human_amd_return_fails_closed_when_routing_refresh_fails(failing_var):
    engine = _make_engine(campaign=_make_campaign(consent_enabled=0))

    async def write_result(channel_id, variable, value=""):
        if variable == failing_var:
            return (False, 400)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result

    await engine._handle_outbound_amd_result(
        "channel-1",
        {"id": "channel-1"},
        ["outbound_amd", "attempt-1", "HUMAN", "HUMAN-1000", "", "skipped"],
    )

    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_awaited_once()
    kwargs = engine.outbound_store.finish_attempt.await_args.kwargs
    assert kwargs["outcome"] == "error"
    assert failing_var in kwargs["error_message"]
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


# ---------------------------------------------------------------------------
# 7. Cleanup idempotency & no sensitive leaks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_rejection_duplicate_events_are_idempotent_and_leak_no_sensitive_values():
    secret_phone = "+15558675309"
    secret_name = "Confidential Customer"
    secret_custom = {"account_secret": "tok-sensitive-999"}
    meta = _make_meta(
        phone_number=secret_phone,
        lead_name=secret_name,
        custom_vars=secret_custom,
    )
    engine = _make_engine(campaign=_make_campaign(consent_enabled=1), meta=meta)
    expected_custom = Engine._serialize_outbound_custom_vars(secret_custom)
    engine._test_channel_vars["AAVA_CUSTOM_VARS_JSON"] = expected_custom

    async def write_result(channel_id, variable, value=""):
        if variable == "AAVA_CONSENT_PLAYBACK":
            return (False, 400)
        engine._test_channel_vars[variable] = str(value)
        return (True, 204)

    engine.ari_client.set_channel_var_result.side_effect = write_result

    captured_logs: list[str] = []

    def _capture(*args, **kwargs):
        captured_logs.append(f"{args} {kwargs}")

    with (
        patch("src.engine.logger.error", side_effect=_capture),
        patch("src.engine.logger.warning", side_effect=_capture),
        patch("src.engine.logger.info", side_effect=_capture),
    ):
        await engine._handle_outbound_answered(
            "channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"]
        )

    assert engine.outbound_store.finish_attempt.await_count == 1
    persisted_error = engine.outbound_store.finish_attempt.await_args.kwargs["error_message"]
    for sensitive in (secret_phone, secret_name, "tok-sensitive-999"):
        assert sensitive not in persisted_error
        for entry in captured_logs:
            assert sensitive not in entry

    # Duplicate ChannelDestroyed, late AMD, and stale cleanup must not overwrite
    # the error outcome or disturb a replacement owner.
    replacement = _make_meta(attempt_id="attempt-2", channel_id="channel-2")
    engine._outbound_attempt_meta_by_attempt_id["attempt-2"] = replacement
    engine._outbound_attempt_meta_by_channel_id["channel-2"] = replacement

    await engine._handle_outbound_channel_destroyed(
        {"channel": {"id": "channel-1"}, "cause_txt": "Normal Clearing"}
    )
    await engine._handle_outbound_amd_result(
        "channel-1", {"id": "channel-1"}, ["outbound_amd", "attempt-1", "HUMAN", "", "", "accepted"]
    )
    await engine._outbound_cleanup_stale_attempts()

    assert engine.outbound_store.finish_attempt.await_count == 1
    assert engine._outbound_attempt_meta_by_attempt_id["attempt-2"] is replacement
    assert engine._outbound_attempt_meta_by_channel_id["channel-2"] is replacement
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()


# ---------------------------------------------------------------------------
# 8. Engine restart / recovery (while ringing & across AMD hop)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_restart_while_ringing_recovers_campaign_ai_agent_routing_and_hands_off(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / "restart_ringing.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": "Restart Ringing",
            "timezone": "UTC",
            "default_context": "sales",
            "agent_routing_method": "ai_agent",
            "voicemail_drop_enabled": False,
            "consent_enabled": False,
        }
    )
    await store.import_leads_csv(campaign["id"], b"name,phone_number\nAlice,+15552223333\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    # Simulate legacy lead agent_routing_method column while context_override is absent.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_leads SET context_override=NULL, agent_routing_method='ai_context' WHERE id=?",
            (lead["id"],),
        )
        conn.commit()
    attempt_id = await store.create_attempt(campaign["id"], lead["id"], context="sales")
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt_id)

    # Fresh engine after restart has empty in-memory maps.
    engine = _make_engine(meta={}, store=store)
    await engine._handle_outbound_answered(
        "channel-ring-1", {"id": "channel-ring-1"}, ["outbound", attempt_id]
    )

    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    assert engine._test_channel_vars["AI_AGENT"] == "sales"
    assert engine._test_channel_vars["AI_CONTEXT"] == "sales"
    assert engine._test_channel_vars["AAVA_VM_ENABLED"] == "0"
    assert engine._outbound_attempt_meta_by_attempt_id[attempt_id]["routing_method"] == "ai_agent"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "amd_args"),
    [
        ("human_no_consent", ["outbound_amd", "{attempt_id}", "HUMAN", "HUMAN-1000", "", "skipped"]),
        ("human_consent_accepted", ["outbound_amd", "{attempt_id}", "HUMAN", "HUMAN-1000", "1", "accepted"]),
        ("human_consent_skipped_blocked", ["outbound_amd", "{attempt_id}", "HUMAN", "HUMAN-1000", "", "skipped"]),
        ("machine", ["outbound_amd", "{attempt_id}", "MACHINE", "LONGGREETING", "", ""]),
        ("human_attempt_id_from_channel_var", ["outbound_amd", "", "HUMAN", "HUMAN-1000", "", "skipped"]),
    ],
)
async def test_restart_during_amd_hop_recovers_and_enforces_policy(
    tmp_path, monkeypatch, scenario, amd_args
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / f"restart_amd_{scenario}.db")
    store = OutboundStore(db_path=db_path)
    consent_on = scenario in ("human_consent_accepted", "human_consent_skipped_blocked")
    campaign = await store.create_campaign(
        {
            "name": f"Restart AMD {scenario}",
            "timezone": "UTC",
            "default_context": "sales",
            "agent_routing_method": "ai_agent",
            "voicemail_drop_enabled": False,
            "consent_enabled": consent_on,
        }
    )
    await store.import_leads_csv(campaign["id"], b"name,phone_number\nBob,+15553334444\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt_id = await store.create_attempt(campaign["id"], lead["id"], context="sales")
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt_id)
    await store.set_lead_state(lead["id"], state="amd_pending")

    # Fresh engine after restart during AMD hop has empty in-memory maps.
    engine = _make_engine(meta={}, store=store)
    if scenario == "human_attempt_id_from_channel_var":
        engine._test_channel_vars["AAVA_ATTEMPT_ID"] = attempt_id

    resolved_args = [arg.replace("{attempt_id}", attempt_id) for arg in amd_args]
    await engine._handle_outbound_amd_result("channel-amd-1", {"id": "channel-amd-1"}, resolved_args)

    if scenario in ("human_no_consent", "human_consent_accepted", "human_attempt_id_from_channel_var"):
        engine._handle_caller_stasis_start_hybrid.assert_awaited_once()
        assert engine._test_channel_vars["AAVA_OUTBOUND"] == "1"
        assert engine._test_channel_vars["AI_AGENT"] == "sales"
        assert engine._test_channel_vars["AI_CONTEXT"] == "sales"
        saved_lead = (await store.list_leads(campaign["id"]))["leads"][0]
        assert saved_lead["state"] == "in_progress"
    elif scenario == "human_consent_skipped_blocked":
        engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_awaited_once_with("channel-amd-1")
        saved_attempt = (await store.list_attempts(campaign["id"]))["attempts"][0]
        assert saved_attempt["outcome"] == "error"
        assert "consent" in (saved_attempt["error_message"] or "").lower()
    else:
        engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_awaited_once_with("channel-amd-1")
        saved_attempt = (await store.list_attempts(campaign["id"]))["attempts"][0]
        assert saved_attempt["outcome"] == "machine_detected"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing_metadata", "corrupt_custom_vars"])
async def test_restart_during_amd_hop_fails_closed_on_missing_or_corrupt_metadata(
    tmp_path, monkeypatch, case
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    db_path = str(tmp_path / f"restart_amd_fail_{case}.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {"name": "Restart AMD Fail", "timezone": "UTC", "default_context": "sales"}
    )
    await store.import_leads_csv(campaign["id"], b"name,phone_number\nBob,+15553334444\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt_id = await store.create_attempt(campaign["id"], lead["id"], context="sales")
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt_id)

    if case == "corrupt_custom_vars":
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE outbound_leads SET custom_vars_json='not-valid-json' WHERE id=?",
                (lead["id"],),
            )
            conn.commit()
        target_attempt = attempt_id
    else:
        target_attempt = "nonexistent-attempt"

    engine = _make_engine(meta={}, store=store)
    await engine._handle_outbound_amd_result(
        "channel-amd-fail",
        {"id": "channel-amd-fail"},
        ["outbound_amd", target_attempt, "HUMAN", "HUMAN-1000", "", "accepted"],
    )

    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-amd-fail")
    if case == "corrupt_custom_vars":
        saved_attempt = (await store.list_attempts(campaign["id"]))["attempts"][0]
        assert saved_attempt["outcome"] == "error"
        assert "custom_vars" in (saved_attempt["error_message"] or "")


async def _make_snapshot_missing_attempt_after_campaign_switch(tmp_path, name: str):
    db_path = str(tmp_path / f"{name}.db")
    store = OutboundStore(db_path=db_path)
    campaign = await store.create_campaign(
        {
            "name": f"Legacy Switch {name}",
            "timezone": "UTC",
            "default_context": "sales",
            "agent_routing_method": "ai_context",
            "voicemail_drop_enabled": False,
            "consent_enabled": False,
        }
    )
    await store.import_leads_csv(campaign["id"], b"name,phone_number\nAlice,+15554445555\n")
    lead = (await store.lease_pending_leads(campaign["id"], limit=1))[0]
    attempt_id = await store.create_attempt(
        campaign["id"],
        lead["id"],
        context="sales",
        routing_method="ai_context",
    )
    assert await store.mark_lead_dialing(lead["id"], attempt_id=attempt_id)
    # Simulate a legacy attempt row that still lacks a routing snapshot.
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE outbound_attempts SET agent_routing_method=NULL WHERE id=?",
            (attempt_id,),
        )
        conn.commit()
    # Campaign switches from ai_context -> ai_agent before restart recovery.
    await store.update_campaign(
        campaign["id"],
        {"default_context": "sales", "agent_routing_method": "ai_agent"},
    )
    return store, campaign["id"], lead["id"], attempt_id


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["answered", "amd_human"])
async def test_restart_recovery_fails_closed_when_attempt_routing_snapshot_missing(
    tmp_path, monkeypatch, stage
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store, campaign_id, _lead_id, attempt_id = (
        await _make_snapshot_missing_attempt_after_campaign_switch(tmp_path, stage)
    )
    engine = _make_engine(meta={}, store=store)
    warnings: list[str] = []
    with patch(
        "src.engine.logger.warning",
        side_effect=lambda *args, **kwargs: warnings.append(f"{args} {kwargs}"),
    ):
        if stage == "answered":
            await engine._handle_outbound_answered(
                "channel-snap-1", {"id": "channel-snap-1"}, ["outbound", attempt_id]
            )
        else:
            await engine._handle_outbound_amd_result(
                "channel-snap-1",
                {"id": "channel-snap-1"},
                ["outbound_amd", attempt_id, "HUMAN", "HUMAN-1000", "", "skipped"],
            )

    assert any("routing snapshot missing" in entry.lower() for entry in warnings)
    engine.ari_client.continue_in_dialplan.assert_not_awaited()
    engine._handle_caller_stasis_start_hybrid.assert_not_awaited()
    assert "AI_AGENT" not in engine._test_channel_vars
    assert "AI_CONTEXT" not in engine._test_channel_vars
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-snap-1")

    saved_attempt = (await store.list_attempts(campaign_id))["attempts"][0]
    assert saved_attempt["outcome"] == "error"
    assert "routing snapshot" in (saved_attempt["error_message"] or "")
    if stage == "amd_human":
        assert saved_attempt["amd_status"] == "HUMAN"
    saved_lead = (await store.list_leads(campaign_id))["leads"][0]
    assert saved_lead["state"] == "failed"
    assert saved_lead["last_outcome"] == "error"


@pytest.mark.asyncio
@pytest.mark.parametrize("lookup_path", ["preseed_lookup", "fallback_lookup"])
async def test_hybrid_attach_fails_closed_when_attempt_routing_snapshot_missing(
    tmp_path, monkeypatch, lookup_path
):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    store, campaign_id, _lead_id, attempt_id = (
        await _make_snapshot_missing_attempt_after_campaign_switch(
            tmp_path, f"hybrid_{lookup_path}"
        )
    )
    engine = _make_engine(meta={}, store=store)
    engine._test_channel_vars.update(
        {"AAVA_OUTBOUND": "1", "AAVA_ATTEMPT_ID": attempt_id}
    )

    if lookup_path == "fallback_lookup":
        original_send = engine.ari_client.send_command.side_effect
        attempt_reads = [0]

        async def flaky_first_attempt_read(method, resource, data=None, params=None, **kwargs):
            if (
                method == "GET"
                and resource.endswith("/variable")
                and (params or {}).get("variable") == "AAVA_ATTEMPT_ID"
            ):
                attempt_reads[0] += 1
                if attempt_reads[0] == 1:
                    raise RuntimeError("transient read failure on first pre-seed GET")
            return await original_send(method, resource, data=data, params=params, **kwargs)

        engine.ari_client.send_command = AsyncMock(side_effect=flaky_first_attempt_read)

    engine._handle_caller_stasis_start_hybrid = Engine._handle_caller_stasis_start_hybrid.__get__(
        engine, Engine
    )
    engine.ari_client.create_bridge = AsyncMock(return_value="bridge-1")
    engine.ari_client.add_channel_to_bridge = AsyncMock(return_value=True)
    engine._get_provider_kind = Mock(return_value="deepgram")
    engine._resolve_session_tool_runtime = Mock()
    engine._should_use_local_vad = Mock(return_value=False)
    engine._save_session = AsyncMock()
    engine._set_outbound_agent_channel_vars = AsyncMock()
    engine._export_config_metrics = AsyncMock()
    engine._resolve_audio_profile = AsyncMock()

    warnings: list[str] = []
    with patch(
        "src.engine.logger.warning",
        side_effect=lambda *args, **kwargs: warnings.append(f"{args} {kwargs}"),
    ):
        await engine._handle_caller_stasis_start_hybrid(
            "channel-hybrid-snap",
            {"id": "channel-hybrid-snap", "caller": {"name": "Outbound", "number": ""}},
        )

    assert any("routing snapshot missing" in entry.lower() for entry in warnings)
    engine._set_outbound_agent_channel_vars.assert_not_awaited()
    engine._export_config_metrics.assert_not_awaited()
    engine._resolve_audio_profile.assert_not_awaited()
    engine.ari_client.hangup_channel.assert_awaited_once_with("channel-hybrid-snap")

    saved_attempt = (await store.list_attempts(campaign_id))["attempts"][0]
    assert saved_attempt["outcome"] == "error"
    assert "routing snapshot" in (saved_attempt["error_message"] or "")
    saved_lead = (await store.list_leads(campaign_id))["leads"][0]
    assert saved_lead["state"] == "failed"
    assert saved_lead["last_outcome"] == "error"
