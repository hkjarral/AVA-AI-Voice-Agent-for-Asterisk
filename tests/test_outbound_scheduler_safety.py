from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.engine import Engine, _outbound_attempt_stale_seconds
from src.tools.context import PreCallContext
from src.tools.http.generic_lookup import GenericHTTPLookupTool, HTTPLookupConfig


def _outbound_handoff_engine(outcome, presence):
    engine = Engine.__new__(Engine)
    engine._outbound_amd_context = "aava-outbound-amd"
    engine._outbound_awaiting_amd_channel_ids = set()
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-1": {
            "attempt_id": "attempt-1",
            "campaign_id": "campaign-1",
            "lead_id": "lead-1",
            "context": "sales",
            "routing_method": "ai_agent",
        }
    }
    engine._outbound_attempt_meta_by_channel_id = {}
    engine._outbound_attempt_amd = {}
    engine._outbound_forced_hangup_tasks = {}
    engine._seen_outbound_channels = set()
    engine._set_outbound_agent_channel_vars = AsyncMock()
    engine.ari_client = SimpleNamespace(
        set_channel_var=AsyncMock(return_value=True),
        continue_in_dialplan=AsyncMock(return_value=outcome),
        send_command=AsyncMock(return_value=presence),
        hangup_channel=AsyncMock(return_value=True),
    )
    engine.outbound_store = SimpleNamespace(
        set_attempt_channel=AsyncMock(),
        set_lead_state=AsyncMock(),
        get_campaign=AsyncMock(
            return_value={
                "id": "campaign-1",
                "voicemail_drop_enabled": 1,
                "consent_enabled": 0,
            }
        ),
        finish_attempt=AsyncMock(return_value="committed"),
    )
    return engine


def _campaign(**overrides):
    campaign = {
        "id": "campaign-1",
        "timezone": "UTC",
        "daily_window_start_local": "09:00",
        "daily_window_end_local": "17:00",
        "run_start_at_utc": None,
        "run_end_at_utc": None,
    }
    campaign.update(overrides)
    return campaign


def test_scheduled_outbound_metadata_populates_called_number_for_pre_call_lookup():
    session = SimpleNamespace(
        caller_number="6789",
        called_number="unknown",
        outbound_campaign_id=None,
        outbound_lead_id=None,
        outbound_attempt_id=None,
    )

    Engine._apply_outbound_session_metadata(
        session,
        {
            "AAVA_OUTBOUND_PHONE": "+15551234567",
            "AAVA_CAMPAIGN_ID": "campaign-1",
            "AAVA_LEAD_ID": "lead-1",
            "AAVA_ATTEMPT_ID": "attempt-1",
        },
    )

    assert session.caller_number == "+15551234567"
    assert session.called_number == "+15551234567"
    assert session.outbound_campaign_id == "campaign-1"
    assert session.outbound_lead_id == "lead-1"
    assert session.outbound_attempt_id == "attempt-1"

    context = PreCallContext(
        call_id="call-1",
        caller_number=session.caller_number,
        called_number=session.called_number,
        context_name="sales",
    )
    tool = GenericHTTPLookupTool(
        HTTPLookupConfig(
            name="customer_lookup",
            url="https://example.invalid/api/v1/customers?phone={called_number}",
        )
    )
    assert tool._substitute_variables(tool.config.url, context).endswith("phone=+15551234567")


def test_missing_outbound_phone_does_not_overwrite_existing_number_fields():
    session = SimpleNamespace(caller_number="existing-caller", called_number="existing-called")

    Engine._apply_outbound_session_metadata(session, {"AAVA_CAMPAIGN_ID": "campaign-1"})

    assert session.caller_number == "existing-caller"
    assert session.called_number == "existing-called"
    assert session.outbound_campaign_id == "campaign-1"


@pytest.mark.asyncio
async def test_outbound_agent_vars_prefer_ai_agent_and_keep_compatibility_alias():
    calls = []

    class _AriClient:
        async def set_channel_var(self, channel_id, name, value):
            calls.append((channel_id, name, value))

    engine = Engine.__new__(Engine)
    engine.ari_client = _AriClient()

    await engine._set_outbound_agent_channel_vars("channel-1", "sales")

    assert calls == [
        ("channel-1", "AI_AGENT", "sales"),
        ("channel-1", "AI_CONTEXT", "sales"),
    ]

    calls.clear()
    await engine._set_outbound_agent_channel_vars(
        "channel-2", "sales_east", "ai_context"
    )
    assert calls == [("channel-2", "AI_CONTEXT", "sales_east")]
    assert Engine._outbound_routing_channel_vars("sales", "ai_agent") == {
        "AI_AGENT": "sales",
        "AI_CONTEXT": "sales",
    }
    assert Engine._outbound_routing_channel_vars("sales_east", "ai_context") == {
        "AI_CONTEXT": "sales_east"
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "presence", "guard_retained"),
    [
        (True, None, True),
        (False, None, False),
        (None, {"id": "channel-1", "state": "Up"}, True),
        (None, {"status": 404}, True),
        (None, {"status": 503}, True),
        (None, None, True),
    ],
)
async def test_outbound_amd_handoff_retains_ownership_when_indeterminate(
    outcome,
    presence,
    guard_retained,
):
    engine = _outbound_handoff_engine(outcome, presence)

    await engine._handle_outbound_answered(
        "channel-1",
        {"id": "channel-1"},
        ["outbound", "attempt-1"],
    )

    engine.ari_client.continue_in_dialplan.assert_awaited_once_with(
        "channel-1", context="aava-outbound-amd", extension="s", priority=1,
    )
    assert ("channel-1" in engine._outbound_awaiting_amd_channel_ids) is guard_retained
    engine.ari_client.send_command.assert_not_awaited()
    if guard_retained:
        engine.outbound_store.finish_attempt.assert_not_awaited()
        engine.ari_client.hangup_channel.assert_not_awaited()
    else:
        engine.outbound_store.finish_attempt.assert_awaited_once_with(
            "attempt-1",
            outcome="error",
            error_message="continueInDialplan failed",
            only_if_unfinished=True,
        )
        engine.ari_client.hangup_channel.assert_awaited_once_with("channel-1")


@pytest.mark.asyncio
async def test_outbound_amd_handoff_exceptions_retain_guard():
    engine = _outbound_handoff_engine(None, None)
    engine.ari_client.continue_in_dialplan.side_effect = RuntimeError(
        "continue response lost"
    )
    engine.ari_client.send_command.side_effect = RuntimeError(
        "presence probe unavailable"
    )

    await engine._handle_outbound_answered(
        "channel-1",
        {"id": "channel-1"},
        ["outbound", "attempt-1"],
    )

    assert "channel-1" in engine._outbound_awaiting_amd_channel_ids
    engine.ari_client.send_command.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_not_awaited()
    engine.ari_client.hangup_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_outbound_channel_destroyed_releases_indeterminate_amd_guard():
    engine = Engine.__new__(Engine)
    engine._outbound_awaiting_amd_channel_ids = {"channel-1"}
    engine._outbound_attempt_meta_by_channel_id = {}

    await engine._handle_outbound_channel_destroyed(
        {"channel": {"id": "channel-1"}}
    )

    assert "channel-1" not in engine._outbound_awaiting_amd_channel_ids


def test_outbound_selector_preserves_legacy_rows_and_uses_agent_for_new_rows():
    legacy = Engine._outbound_agent_selector(
        {"default_context": "sales_east"},
        {},
    )
    canonical = Engine._outbound_agent_selector(
        {"default_context": "sales", "agent_routing_method": "ai_agent"},
        {
            "context_override": "support",
            "agent_routing_method": "ai_agent",
        },
    )

    assert legacy == ("sales_east", "ai_context")
    assert canonical == ("support", "ai_agent")


@pytest.mark.parametrize(
    "overrides",
    [
        {"timezone": "Not/A_Timezone"},
        {"daily_window_end_local": "24:00"},
        {"daily_window_end_local": "17:99"},
        {"run_start_at_utc": "not-a-timestamp"},
        {"run_end_at_utc": "not-a-timestamp"},
        {
            "run_start_at_utc": "2026-07-19T13:00:00Z",
            "run_end_at_utc": "2026-07-19T12:00:00Z",
        },
    ],
)
def test_campaign_window_rejects_invalid_configuration(overrides):
    engine = Engine.__new__(Engine)
    now = datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc)

    assert engine._outbound_campaign_in_window(_campaign(**overrides), now) is False


def test_campaign_window_fails_closed_on_unexpected_input():
    engine = Engine.__new__(Engine)
    now = datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc)

    assert engine._outbound_campaign_in_window(None, now) is False
    assert engine._outbound_campaign_in_window(_campaign(), now.replace(tzinfo=None)) is False


def test_campaign_window_normalizes_legacy_and_whitespace_values():
    engine = Engine.__new__(Engine)
    now = datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc)

    assert engine._outbound_campaign_in_window(
        _campaign(daily_window_start_local=" 9:00 ", daily_window_end_local=" 17:00 "),
        now,
    )


def test_invalid_daily_window_warning_is_rate_limited(monkeypatch):
    engine = Engine.__new__(Engine)
    now = datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc)
    warning_calls = []

    monkeypatch.setattr(
        "src.engine.logger.warning",
        lambda *args, **kwargs: warning_calls.append((args, kwargs)),
    )
    campaign = _campaign(daily_window_start_local="invalid")

    assert not engine._outbound_campaign_in_window(campaign, now)
    assert not engine._outbound_campaign_in_window(campaign, now)
    assert len(warning_calls) == 1
    assert warning_calls[0][1]["campaign_id"] == "campaign-1"


def test_campaign_window_preserves_valid_and_cross_midnight_behavior():
    engine = Engine.__new__(Engine)

    assert engine._outbound_campaign_in_window(
        _campaign(), datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc)
    )
    assert engine._outbound_campaign_in_window(
        _campaign(daily_window_start_local="22:00", daily_window_end_local="06:00"),
        datetime(2026, 7, 19, 23, 0, tzinfo=timezone.utc),
    )
    assert engine._outbound_campaign_in_window(
        _campaign(daily_window_start_local="00:00", daily_window_end_local="00:00"),
        datetime(2026, 7, 19, 23, 0, tzinfo=timezone.utc),
    )


def test_campaign_window_enforces_absolute_boundaries():
    engine = Engine.__new__(Engine)
    campaign = _campaign(
        daily_window_start_local="00:00",
        daily_window_end_local="00:00",
        run_start_at_utc="2026-07-19T10:00:00Z",
        run_end_at_utc="2026-07-19T14:00:00Z",
    )

    assert not engine._outbound_campaign_in_window(
        campaign, datetime(2026, 7, 19, 9, 59, tzinfo=timezone.utc)
    )
    assert engine._outbound_campaign_in_window(
        campaign, datetime(2026, 7, 19, 10, 0, tzinfo=timezone.utc)
    )
    assert engine._outbound_campaign_in_window(
        campaign, datetime(2026, 7, 19, 14, 0, tzinfo=timezone.utc)
    )
    assert not engine._outbound_campaign_in_window(
        campaign, datetime(2026, 7, 19, 14, 1, tzinfo=timezone.utc)
    )


def test_stale_attempt_timeout_uses_one_validated_default(monkeypatch):
    monkeypatch.delenv("AAVA_OUTBOUND_ATTEMPT_STALE_SECONDS", raising=False)
    assert _outbound_attempt_stale_seconds() == 120.0

    monkeypatch.setenv("AAVA_OUTBOUND_ATTEMPT_STALE_SECONDS", "45")
    assert _outbound_attempt_stale_seconds() == 45.0

    monkeypatch.setenv("AAVA_OUTBOUND_ATTEMPT_STALE_SECONDS", "1")
    assert _outbound_attempt_stale_seconds() == 10.0

    monkeypatch.setenv("AAVA_OUTBOUND_ATTEMPT_STALE_SECONDS", "invalid")
    assert _outbound_attempt_stale_seconds() == 120.0


def test_amd_defaults_are_human_first_and_campaign_values_override():
    engine = Engine.__new__(Engine)

    assert engine._outbound_build_amd_opts({}) == "2000,2000,1000,5000,100,50,10"
    assert engine._outbound_build_amd_opts({"maximum_number_of_words": 4}) == (
        "2000,2000,1000,5000,100,50,4"
    )


@pytest.mark.asyncio
async def test_campaign_completion_is_independent_of_dialing_window():
    class _Store:
        def __init__(self):
            self.status_updates = []

        async def campaign_stats(self, campaign_id):
            return {"lead_states": {"completed": 2}}

        async def set_campaign_status(self, campaign_id, status, cancel_pending=False):
            self.status_updates.append((campaign_id, status, cancel_pending))

    engine = Engine.__new__(Engine)
    engine.outbound_store = _Store()
    campaign = _campaign(status="running")

    assert not engine._outbound_campaign_in_window(
        campaign, datetime(2026, 7, 19, 20, 0, tzinfo=timezone.utc)
    )
    completed = await engine._outbound_maybe_mark_campaign_completed(
        campaign,
        inflight=0,
        active_outbound=0,
    )

    assert completed is True
    assert engine.outbound_store.status_updates == [
        ("campaign-1", "completed", False)
    ]


def test_empty_pre_call_value_removes_only_its_optional_greeting_phrase():
    engine = Engine.__new__(Engine)
    session = SimpleNamespace(
        call_id="call-1",
        caller_name="Alice",
        caller_number="13164619284",
        context_name="sales",
        is_outbound=True,
        outbound_campaign_id="campaign-1",
        outbound_lead_id="lead-1",
        pre_call_results={"carrier": ""},
    )

    rendered = engine._apply_prompt_template_substitution(
        "Hi {caller_name} from {carrier}, welcome to {unknown}.", session
    )

    assert rendered == "Hi Alice, welcome to {unknown}."

@pytest.mark.asyncio
async def test_active_human_session_is_not_double_counted_against_capacity():
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-1": {"attempt_id": "attempt-1", "campaign_id": "campaign-1"}
    }

    active = CallSession(
        call_id="channel-1",
        caller_channel_id="channel-1",
        provider_name="local",
    )
    active.is_outbound = True
    active.outbound_campaign_id = "campaign-1"
    active.outbound_attempt_id = "attempt-1"
    await engine.session_store.upsert_call(active)

    capacity, tracked, additional_active = await engine._outbound_campaign_capacity("campaign-1", 2)

    assert tracked == 1
    assert additional_active == 0
    assert capacity == 1


@pytest.mark.asyncio
async def test_untracked_active_session_still_consumes_capacity():
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-1": {"attempt_id": "attempt-1", "campaign_id": "campaign-1"}
    }

    active = CallSession(
        call_id="channel-2",
        caller_channel_id="channel-2",
        provider_name="local",
    )
    active.is_outbound = True
    active.outbound_campaign_id = "campaign-1"
    active.outbound_attempt_id = "attempt-not-in-memory"
    await engine.session_store.upsert_call(active)

    capacity, tracked, additional_active = await engine._outbound_campaign_capacity("campaign-1", 2)

    assert tracked == 1
    assert additional_active == 1
    assert capacity == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("maximum", [1, 2, 3, 4, 5])
async def test_campaign_capacity_matrix_respects_configured_limit(maximum):
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._outbound_attempt_meta_by_attempt_id = {
        f"attempt-{index}": {
            "attempt_id": f"attempt-{index}",
            "campaign_id": "campaign-1",
        }
        for index in range(maximum)
    }

    capacity, tracked, additional_active = await engine._outbound_campaign_capacity(
        "campaign-1", maximum
    )

    assert (capacity, tracked, additional_active) == (0, maximum, 0)


@pytest.mark.asyncio
async def test_campaign_capacity_is_independent_between_campaigns():
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._outbound_attempt_meta_by_attempt_id = {
        "attempt-a": {"attempt_id": "attempt-a", "campaign_id": "campaign-a"},
        "attempt-b": {"attempt_id": "attempt-b", "campaign_id": "campaign-b"},
    }

    assert await engine._outbound_campaign_capacity("campaign-a", 2) == (1, 1, 0)
    assert await engine._outbound_campaign_capacity("campaign-b", 3) == (2, 1, 0)
