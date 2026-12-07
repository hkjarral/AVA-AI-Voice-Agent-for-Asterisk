"""Port the archived Local-primary admission scenarios without any PBX I/O."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.engine import Engine

ATTEMPT = "a" * 32
JOB = "b" * 32
from src.core.oneshot_content import TOOLS, agent_hash

AGENT = {
    "slug": "desk",
    "is_active": 1,
    "is_default": 0,
    "email_enabled": 0,
    "tools_json": json.dumps(sorted(TOOLS)),
    "tool_configs_json": json.dumps(
        {
            "transfer": {
                "destination_policy": "selected",
                "destination_keys": ["desk"],
            },
            "microsoft_calendar": {
                "account_policy": "selected",
                "account_keys": ["main"],
            },
        }
    ),
    "extra_json": "{}",
}
BOUND = {
    "attempt_id": ATTEMPT,
    "job_id": JOB,
    "agent_slug": "desk",
    "canonical_number": "15555550123",
    "accountcode": JOB,
    "greeting": "One call greeting",
    "prompt": "One call instructions",
    "max_duration_seconds": 30,
    "ring_timeout_seconds": 10,
    "custom_vars_json": json.dumps({"job_id": JOB}),
    "baseline": agent_hash(AGENT),
}


def event():
    return {
        "type": "StasisStart",
        "args": ["oneshot", ATTEMPT],
        "channel": {
            "id": ATTEMPT,
            "name": "Local/15555550123@from-internal-00000069;1",
            "state": "Up",
            "accountcode": JOB,
            "caller": {"number": "15555550000", "name": "Test"},
        },
    }


@pytest.fixture
def fixture(monkeypatch):
    import sys

    jobs = SimpleNamespace(
        admit=Mock(return_value=dict(BOUND)),
        finish=Mock(),
        mark_unknown=Mock(),
        mark_running=Mock(),
        reconcile=Mock(),
        recovery_attempts=Mock(return_value=[]),
        can_originate=Mock(return_value=True),
        pending_dispatches=Mock(return_value=[dict(BOUND)]),
        claim_dispatch=Mock(return_value=dict(BOUND)),
    )
    jobs.agent_row = Mock(return_value=dict(AGENT))
    monkeypatch.setitem(sys.modules, "src.core.oneshot_jobs", jobs)
    import src.core

    monkeypatch.setattr(src.core, "oneshot_jobs", jobs, raising=False)
    from src.core import oneshot_admission as admission

    values = admission.variables(BOUND)
    values["TIMEOUT(absolute)"] = "30"
    e = Engine.__new__(Engine)
    from src.core.session_store import SessionStore

    e.session_store = SessionStore()
    e._pre_stasis_channels = set()
    e._seen_caller_stasis_channels = set()
    e._seen_aux_channels = set()
    e.pending_local_channels = {}
    e.pending_audiosocket_channels = {}
    e.pending_websocket_channels = {}
    e.websocket_media_channels = {}
    e.call_media_lifecycle = None
    e.config = SimpleNamespace(
        asterisk=SimpleNamespace(app_name="asterisk-ai-voice-agent")
    )
    e._outbound_extension_identity = "6789"
    e._tool_generation = SimpleNamespace()
    monkeypatch.setenv("AAVA_OUTBOUND_CALLERID_NAME", "Asterisk AI")

    async def send(method, path, **kwargs):
        if method == "GET" and path.endswith("/variable"):
            return {"value": values.get(kwargs["params"]["variable"])}
        if method == "POST" and path == "channels":
            return {"id": ATTEMPT}
        return {"status": 204}

    e.ari_client = SimpleNamespace(
        send_command=AsyncMock(side_effect=send),
        hangup_channel=AsyncMock(return_value=True),
        set_channel_var=AsyncMock(return_value=True),
    )
    for name in [
        "_handle_caller_stasis_start_hybrid",
        "_handle_local_stasis_start_hybrid",
        "_handle_websocket_media_stasis_start",
        "_handle_agent_action_stasis",
        "_handle_outbound_stasis",
        "_cleanup_call",
    ]:
        setattr(e, name, AsyncMock())
    return e, jobs, values, admission


@pytest.mark.asyncio
async def test_marked_answered_primary_uses_normal_caller_lifecycle(fixture):
    e, jobs, _, admission = fixture
    await e._handle_stasis_start(event())
    e._handle_caller_stasis_start_hybrid.assert_awaited_once_with(
        ATTEMPT, event()["channel"], oneshot=True
    )
    bound = (await e.session_store.oneshot(ATTEMPT))["override"]
    assert bound["agent_tools"] == sorted(TOOLS)
    assert await admission.text_overrides(e, ATTEMPT) == {
        "greeting": BOUND["greeting"],
        "prompt": BOUND["prompt"],
    }
    e._handle_local_stasis_start_hybrid.assert_not_awaited()
    await admission.close(e)


@pytest.mark.asyncio
async def test_hangup_only_agent_without_tool_scope_admits(fixture):
    e, jobs, _, admission = fixture
    agent = {**AGENT, "tools_json": '["hangup_call"]', "tool_configs_json": None}
    jobs.agent_row.return_value = agent
    jobs.admit.return_value = {**BOUND, "baseline": agent_hash(agent)}
    await e._handle_stasis_start(event())
    e._handle_caller_stasis_start_hybrid.assert_awaited_once_with(
        ATTEMPT, event()["channel"], oneshot=True
    )
    from src.core.models import CallSession
    from src.tools.registry import ToolRegistry
    from src.tools.runtime_config import resolve_agent_tool_config

    bound = (await e.session_store.oneshot(ATTEMPT))["override"]
    e._tool_generation = SimpleNamespace(
        generation_id=1,
        config_hash="snapshot",
        registry=ToolRegistry.isolated(),
        for_agent=lambda policy: resolve_agent_tool_config({"tools": {}}, policy),
    )
    session = CallSession(
        call_id=ATTEMPT,
        caller_channel_id=ATTEMPT,
        oneshot_attempt_id=ATTEMPT,
        oneshot_tool_configs=bound["agent_tool_configs"],
    )
    Engine._resolve_session_tool_runtime(e, session)
    assert session.tool_runtime_config["tools"]["hangup_call"]["policy"]
    await admission.close(e)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "Local/15555550123@from-internal-00000069;2"),
        ("name", "Local/15555550123@wrong-00000069;1"),
        ("state", "Ringing"),
        ("accountcode", "wrong"),
        ("id", "123.4"),
    ],
)
async def test_wrong_identity_fails_closed_before_caller_start(fixture, field, value):
    e, jobs, _, _ = fixture
    ev = event()
    ev["channel"][field] = value
    await e._handle_stasis_start(ev)
    e._handle_caller_stasis_start_hybrid.assert_not_awaited()
    e.ari_client.hangup_channel.assert_awaited_once()


@pytest.mark.asyncio
async def test_variable_mismatch_and_unapproved_admission_fail_closed(fixture):
    e, jobs, values, _ = fixture
    jobs.admit.return_value = None
    await e._handle_stasis_start(event())
    e._handle_caller_stasis_start_hybrid.assert_not_awaited()
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_duplicate_concurrent_events_start_once(fixture):
    e, jobs, _, admission = fixture
    entered = asyncio.Event()
    release = asyncio.Event()

    async def startup(*args, **kwargs):
        entered.set()
        await release.wait()

    e._handle_caller_stasis_start_hybrid.side_effect = startup
    first = asyncio.create_task(e._handle_stasis_start(event()))
    await entered.wait()
    await e._handle_stasis_start(event())
    release.set()
    await first
    await e._handle_stasis_start(event())
    assert jobs.admit.call_count == 1
    e._handle_caller_stasis_start_hybrid.assert_awaited_once()
    await admission.close(e)


@pytest.mark.asyncio
async def test_known_media_and_ordinary_inbound_are_not_adopted(fixture):
    e, jobs, _, _ = fixture
    e.call_media_lifecycle = SimpleNamespace(
        is_aux_channel=Mock(return_value=True), handle_aux_channel=AsyncMock()
    )
    await e._handle_stasis_start(event())
    jobs.admit.assert_not_called()
    e.call_media_lifecycle = None
    ev = event()
    ev["args"] = []
    ev["channel"]["name"] = "PJSIP/2765-00000001"
    await e._handle_stasis_start(ev)
    e._handle_caller_stasis_start_hybrid.assert_awaited_once()
    e.ari_client.send_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_claim_one_originate_even_when_response_is_lost(fixture):
    e, jobs, _, admission = fixture
    jobs.claim_dispatch.side_effect = [dict(BOUND), None]
    e.ari_client.send_command.side_effect = asyncio.TimeoutError()
    await admission.poll_once(e)
    await admission.poll_once(e)
    assert e.ari_client.send_command.await_count == 1
    jobs.mark_unknown.assert_called_once_with(ATTEMPT)
    jobs.mark_running.assert_not_called()


@pytest.mark.asyncio
async def test_originate_binds_channel_id_endpoint_and_exact_vars(fixture):
    e, jobs, _, admission = fixture
    await admission.poll_once(e)
    args = e.ari_client.send_command.await_args
    assert args.args == ("POST", "channels")
    assert args.kwargs["params"]["channelId"] == ATTEMPT
    assert args.kwargs["params"]["endpoint"] == "Local/15555550123@from-internal/n"
    assert args.kwargs["params"]["callerId"] == "Asterisk AI <6789>"
    assert args.kwargs["data"]["variables"]["CHANNEL(accountcode)"] == JOB
    jobs.mark_running.assert_called_once_with(ATTEMPT)
    await admission.close(e)


@pytest.mark.asyncio
async def test_cancelled_read_closes_leg_and_propagates(fixture):
    e, jobs, _, _ = fixture
    e.ari_client.send_command.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await e._handle_stasis_start(event())
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_duration_cap_survives_transfer_and_uses_absolute_pbx_limit(fixture):
    e, jobs, _, admission = fixture
    await e._handle_stasis_start(event())
    e.ari_client.set_channel_var.assert_awaited_once_with(
        ATTEMPT, "TIMEOUT(absolute)", "30"
    )
    # Timer ownership is separate from per-call cleanup tasks cancelled when a
    # transfer hands the caller to the dialplan.
    assert (await e.session_store.oneshot(ATTEMPT))["cap"]
    await admission.expire(e, ATTEMPT)
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)
    await admission.close(e)


@pytest.mark.asyncio
async def test_unconfirmed_duration_limit_refuses_before_start(fixture):
    e, jobs, values, admission = fixture
    values["TIMEOUT(absolute)"] = "31"
    await e._handle_stasis_start(event())
    e._handle_caller_stasis_start_hybrid.assert_not_awaited()
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_startup_failure_and_cancellation_use_normal_cleanup(fixture):
    e, jobs, _, admission = fixture
    e._handle_caller_stasis_start_hybrid.side_effect = RuntimeError("synthetic failure")
    await e._handle_stasis_start(event())
    e._cleanup_call.assert_awaited_once_with(ATTEMPT, force_caller_hangup=True)
    await admission.close(e)


@pytest.mark.asyncio
async def test_admission_cancellation_after_start_closes_through_normal_cleanup(
    fixture,
):
    e, jobs, _, admission = fixture
    e._handle_caller_stasis_start_hybrid.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await e._handle_stasis_start(event())
    e._cleanup_call.assert_awaited_once_with(ATTEMPT, force_caller_hangup=True)
    await admission.close(e)


@pytest.mark.asyncio
async def test_frozen_text_is_call_local_and_agent_database_bytes_are_unchanged(
    tmp_path, fixture
):
    import sqlite3
    from src.core.transport_orchestrator import ContextConfig
    from src.core.models import CallSession

    e, jobs, _, admission = fixture
    path = tmp_path / "agents.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agents(slug TEXT,prompt TEXT,greeting TEXT)")
        db.execute(
            "INSERT INTO agents VALUES('desk','Saved instructions','Saved greeting')"
        )
    before = path.read_bytes()
    context = ContextConfig(prompt="Saved instructions", greeting="Saved greeting")
    await e.session_store.update_oneshot(ATTEMPT, override=dict(BOUND))
    e._apply_prompt_template_substitution = lambda text, session: text
    own = CallSession(
        call_id=ATTEMPT, caller_channel_id=ATTEMPT, oneshot_attempt_id=ATTEMPT
    )
    own.provider_overrides.update(await admission.text_overrides(e, ATTEMPT))
    inbound = CallSession(call_id="inbound", caller_channel_id="inbound")
    own.provider_overrides = e._agent_provider_text(context, own)
    assert (
        own.provider_overrides["greeting"] == BOUND["greeting"]
        and own.provider_overrides["prompt"] == BOUND["prompt"]
    )
    fresh = e._agent_provider_text(context, inbound)
    assert (
        fresh["greeting"] == "Saved greeting"
        and fresh["prompt"] == "Saved instructions"
    )
    provider = SimpleNamespace(
        config={"prompt": "Saved instructions", "greeting": "Saved greeting"}
    )
    e._apply_provider_overrides(provider, own)
    assert provider.config["prompt"] == BOUND["prompt"]
    assert (
        context.prompt == "Saved instructions" and context.greeting == "Saved greeting"
    )
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_invalid_trusted_caller_id_or_boot_fence_never_originates(fixture):
    e, jobs, _, admission = fixture
    e._outbound_extension_identity = "bad\r\nCallerId: other"
    await admission.poll_once(e)
    jobs.claim_dispatch.assert_not_called()
    e.ari_client.send_command.assert_not_awaited()
    e._outbound_extension_identity = "6789"
    jobs.can_originate.return_value = False
    await admission.poll_once(e)
    e.ari_client.send_command.assert_not_awaited()
    jobs.mark_unknown.assert_called_once_with(ATTEMPT)


@pytest.mark.asyncio
async def test_missing_immutable_tool_runtime_refuses_before_claim_or_originate(
    fixture,
):
    e, jobs, _, admission = fixture
    e._tool_generation = None
    await admission.poll_once(e)
    jobs.claim_dispatch.assert_not_called()
    e.ari_client.send_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_shot_never_runs_global_hooks_or_nonapproved_incall_tools(
    fixture, monkeypatch
):
    from src.core.models import CallSession

    e, jobs, _, _ = fixture
    session = CallSession(
        call_id=ATTEMPT, caller_channel_id=ATTEMPT, oneshot_attempt_id=ATTEMPT
    )
    e.config = SimpleNamespace(
        default_provider="local",
        tools={
            "crm_hook": {"enabled": True, "phase": "pre_call"},
            "unsafe_http": {"enabled": True, "phase": "in_call"},
        },
        mcp={"enabled": True},
    )
    e._tool_registry_for_session = Mock(
        side_effect=AssertionError("Global hooks must not resolve")
    )
    assert await Engine._execute_pre_call_tools(e, ATTEMPT, session) == {}
    assert await Engine._execute_post_call_tools(e, ATTEMPT, session) is None
    e._tool_registry_for_session.assert_not_called()
    from src.core.oneshot_content import TOOLS

    session.oneshot_tools = sorted(TOOLS)
    names = [*sorted(TOOLS), "unsafe_http", "mcp_hijack"]
    assert set(e._apply_vicidial_tool_policy(session, names)) == TOOLS
    inbound = CallSession(call_id="inbound", caller_channel_id="inbound")
    assert e._apply_vicidial_tool_policy(inbound, names) == names
    registry = SimpleNamespace(
        is_tool_allowed=lambda name, allowed: name in allowed,
        canonicalize_tool_name=lambda name: name,
        get=Mock(),
    )
    e._tool_registry_for_session = Mock(return_value=registry)
    e._call_providers = {}
    session.allowed_tools = names
    monkeypatch.setattr("src.engine.record_in_call_tool_result", AsyncMock())
    result = await Engine._execute_provider_tool(
        e, ATTEMPT, "unsafe_http", "tool1", {}, session
    )
    assert result["status"] == "error" and "not allowed" in result["message"]
    registry.get.assert_not_called()


@pytest.mark.asyncio
async def test_persona_resolution_cannot_fall_back_to_a_broader_or_default_agent(
    fixture, monkeypatch
):
    from src.core.models import CallSession

    e, jobs, _, _ = fixture
    jobs.agent_row = Mock(return_value=None)
    await e.session_store.update_oneshot(
        ATTEMPT, override={**BOUND, "baseline": "frozen"}
    )
    e.transport_orchestrator = SimpleNamespace(
        agent_store=None, get_context_config=Mock()
    )
    e._save_session = AsyncMock()
    monkeypatch.setattr("src.engine.agent_selector", lambda *args: ("other", "default"))
    session = CallSession(
        call_id=ATTEMPT, caller_channel_id=ATTEMPT, oneshot_attempt_id=ATTEMPT
    )
    with pytest.raises(ValueError, match="Approved outbound agent changed"):
        await Engine._resolve_audio_profile(e, session, ATTEMPT)
    e._save_session.assert_not_awaited()


def test_later_agent_or_global_tool_inventory_cannot_broaden_frozen_resource_scope(
    fixture,
):
    from src.core.models import CallSession
    from src.tools.runtime_config import resolve_agent_tool_config
    from src.tools.registry import ToolRegistry

    e, _, _, _ = fixture
    global_config = {
        "tools": {
            "transfer": {
                "destinations": {
                    "desk": {"type": "extension", "target": "6001"},
                    "other": {"type": "extension", "target": "6002"},
                }
            },
            "microsoft_calendar": {
                "accounts": {
                    "main": {"calendar_id": "main"},
                    "other": {"calendar_id": "other"},
                }
            },
        }
    }
    e._tool_generation = SimpleNamespace(
        generation_id=1,
        config_hash="snapshot",
        registry=ToolRegistry.isolated(),
        for_agent=lambda policy: resolve_agent_tool_config(global_config, policy),
    )
    session = CallSession(
        call_id=ATTEMPT,
        caller_channel_id=ATTEMPT,
        oneshot_attempt_id=ATTEMPT,
        oneshot_tool_configs=json.loads(AGENT["tool_configs_json"]),
    )
    # The mutable current context now requests the wider inheritance policy and
    # an HTTP hook. One-shot runtime uses its captured selected resources.
    context = SimpleNamespace(
        tool_configs={"transfer": {"destination_policy": "inherit"}},
        hangup_policy=None,
        in_call_http_tools={"new_hook": {"enabled": True}},
    )
    Engine._resolve_session_tool_runtime(e, session, context)
    assert set(session.tool_runtime_config["tools"]["transfer"]["destinations"]) == {
        "desk"
    }
    assert session.tool_runtime_config["tools"]["microsoft_calendar"][
        "selected_accounts"
    ] == ["main"]
    assert "other" in global_config["tools"]["transfer"]["destinations"]


@pytest.mark.asyncio
@pytest.mark.parametrize('dial', ['+12025550123', '00447700900123', '90123456789012345678'])
async def test_originate_keeps_approved_literal_destination(fixture, dial):
    e, jobs, _, admission = fixture
    jobs.claim_dispatch.return_value = {**BOUND, 'canonical_number': dial}
    await admission.poll_once(e)
    args = e.ari_client.send_command.await_args
    assert args.kwargs['params']['endpoint'] == f'Local/{dial}@from-internal/n'
    assert args.kwargs['data']['variables']['AAVA_OUTBOUND_PHONE'] == dial
    await admission.close(e)


def test_oneshot_tools_use_selected_frozen_agent_and_fail_closed():
    session = SimpleNamespace(oneshot_attempt_id=ATTEMPT, oneshot_tools=['hangup_call', 'google_calendar'])
    assert Engine._apply_vicidial_tool_policy(session, ['hangup_call', 'google_calendar', 'microsoft_calendar', 'unsafe_http']) == ['hangup_call', 'google_calendar']
    session.oneshot_tools = None
    assert Engine._apply_vicidial_tool_policy(session, ['hangup_call']) == []
