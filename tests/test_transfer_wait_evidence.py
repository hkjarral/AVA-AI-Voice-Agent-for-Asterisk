"""Synthetic owned-leg evidence: no real PBX, provider or transfer effect."""

from types import SimpleNamespace
import pytest
from src.core.models import CallSession
from src.core.transfer_wait import TransferWaitMonitor


def session():
    value = CallSession("private-call", "private-call")
    value.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    return value


def channels(state="Ringing"):
    return [
        {"id": "private-call", "state": "Up"},
        {"id": "private-leg", "state": state},
    ]


def sample(monitor, owner, now, owned=True):
    return monitor.project(
        [owner],
        leg_owners={"private-leg": "private-call"} if owned else {},
        now=float(now),
        known=True,
    )


def test_only_current_owned_leg_continuous_ringing_has_duration():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    first = sample(m, s, 0)[0]
    assert first["reason"] == "ringing" and first["wait_seconds"] == 0
    m.reconcile(channels(), now=15.0)
    row = sample(m, s, 15)[0]
    assert row["subject"] == first["subject"] and row["wait_seconds"] == 15
    assert all(
        secret not in str(row)
        for secret in ("private-call", "private-leg", "attempt-a")
    )
    assert m.lookup(row["subject"], [s], now=15.0) == {
        "call_id": s.call_id,
        "record_id": s.history_record_id,
        "caller_channel_id": s.caller_channel_id,
    }
    assert sample(m, s, 16, owned=False)[0]["state"] == "unknown"


def test_gap_reconnect_and_stale_inventory_cannot_invent_elapsed_or_recovery():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    row = sample(m, s, 0)[0]
    assert sample(m, s, 20)[0]["state"] == "unknown"
    m.reconcile(channels(), now=21.0)
    assert sample(m, s, 21)[0]["wait_seconds"] == 0
    m.invalidate()
    assert sample(m, s, 22)[0]["state"] == "unknown"
    m.reconcile(channels(), now=23.0)
    assert sample(m, s, 23)[0]["wait_seconds"] == 0
    assert m.lookup(row["subject"], [], now=23.0) is None


def test_state_events_reset_duration_and_only_confirmed_handoff_resolves():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    subject = sample(m, s, 0)[0]["subject"]
    m.observe(
        {"type": "ChannelStateChange", "channel": {"id": "private-leg", "state": "Up"}},
        now=5.0,
    )
    s.current_action["answered"] = True
    row = sample(m, s, 6)[0]
    assert row["reason"] == "awaiting_acceptance" and row["wait_seconds"] == 1
    s.current_action["decision"] = "accepted"
    assert sample(m, s, 7)[0]["state"] == "unknown"
    s.current_action["waiting_handoff_confirmed"] = True
    assert sample(m, s, 8)[0]["reason"] == "ended"
    assert sample(m, s, 8)[0]["subject"] == subject


def test_removed_leg_is_positive_end_but_removed_session_alone_is_unknown():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    subject = sample(m, s, 0)[0]["subject"]
    assert m.project([], leg_owners={}, now=1.0, known=True)[0]["state"] == "unknown"
    m.reconcile([channels()[0]], now=2.0)
    row = m.project([], leg_owners={}, now=2.0, known=True)[0]
    assert row["subject"] == subject and row["reason"] == "ended"


def test_previous_attempt_never_follows_new_leg_or_wrong_session():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    subject = sample(m, s, 0)[0]["subject"]
    s.current_action = {**s.current_action, "id": "attempt-b"}
    rows = sample(m, s, 1)
    assert (
        len(rows) == 2
        and next(r for r in rows if r["subject"] == subject)["state"] == "unknown"
    )
    assert m.lookup(subject, [s], now=1.0) is None
    assert m.lookup(subject, [session()], now=1.0) is None


def test_no_configured_destination_and_offline_are_distinct_from_people_unavailable():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    s.current_action = None
    s.human_request = {
        "id": "request-a",
        "phase": "no_destination_configured",
        "target": None,
    }
    m.reconcile(channels(), now=0.0)
    row = sample(m, s, 0)[0]
    assert row["reason"] == "no_destination_configured" and row["wait_seconds"] is None
    s.human_request = {
        "id": "request-b",
        "phase": "selected",
        "target": ("PJSIP", "100"),
    }
    m.reconcile(
        channels(),
        now=1.0,
        endpoints=[{"technology": "PJSIP", "resource": "100", "state": "offline"}],
    )
    rows = sample(m, s, 1)
    assert any(r["reason"] == "destination_offline" for r in rows)
    m.reconcile(
        channels(),
        now=2.0,
        endpoints=[{"technology": "PJSIP", "resource": "100", "state": "online"}],
    )
    assert all(r["reason"] != "destination_offline" for r in sample(m, s, 2))
    assert "person" not in str(rows) and "unavailable" not in str(rows)


def test_resource_limit_never_publishes_truncated_known_evidence():
    m = TransferWaitMonitor(key=b"x" * 32, capacity=1)
    s = session()
    m.reconcile(channels(), now=0.0)
    assert sample(m, s, 0)[0]["state"] == "unknown"


def test_busy_requires_fresh_native_proof_and_online_does_not_resolve_busy():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    s.current_action = None
    s.human_request = {"id": "request", "phase": "selected", "target": ("PJSIP", "100")}
    s.human_availability = {"PJSIP/100": {"state": "BUSY", "at": 0.0}}
    endpoints = [{"technology": "PJSIP", "resource": "100", "state": "online"}]
    m.reconcile(channels(), now=0.0, endpoints=endpoints)
    assert sample(m, s, 0)[0]["reason"] == "destination_busy"
    m.reconcile(channels(), now=16.0, endpoints=endpoints)
    assert sample(m, s, 16)[0]["state"] == "unknown"
    s.human_availability["PJSIP/100"] = {"state": "UNKNOWN", "at": 16.0}
    assert sample(m, s, 16)[0]["state"] == "unknown"
    s.human_availability["PJSIP/100"] = {"state": "NOT_INUSE", "at": 17.0}
    assert sample(m, s, 17)[0]["reason"] == "ended"


@pytest.mark.asyncio
async def test_normal_live_agent_request_tracks_only_configured_unambiguous_scope(
    monkeypatch,
):
    from src.core.session_store import SessionStore
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.live_agent_transfer import LiveAgentTransferTool
    from src.tools.telephony.unified_transfer import UnifiedTransferTool
    from unittest.mock import AsyncMock

    store = SessionStore()
    s = session()
    s.current_action = None
    await store.upsert_call(s)
    context = ToolExecutionContext(
        call_id=s.call_id,
        caller_channel_id=s.caller_channel_id,
        session_store=store,
        tool_call_id="request-1",
        config={"tools": {"transfer": {}, "extensions": {"internal": {}}}},
    )
    result = await LiveAgentTransferTool().execute({}, context)
    assert (
        result["status"] == "failed"
        and s.human_request["phase"] == "no_destination_configured"
    )
    original = s.human_request["id"]
    await LiveAgentTransferTool().execute({}, context)
    assert s.human_request["id"] == original
    context.tool_call_id = "request-2"
    context.config["tools"]["extensions"]["internal"] = {
        "100": {"live_agent": True},
        "101": {"live_agent": True},
    }
    await LiveAgentTransferTool().execute({}, context)
    assert s.human_request["phase"] == "unknown"
    context.tool_call_id = "request-3"
    context.config["tools"]["extensions"]["internal"] = {
        "100": {"live_agent": True, "dial_string": "PJSIP/100"}
    }
    effect = AsyncMock(
        return_value={"status": "failed", "message": "synthetic unrelated failure"}
    )
    monkeypatch.setattr(
        UnifiedTransferTool, "prepare_or_execute_extension_transfer", effect
    )
    await LiveAgentTransferTool().execute({}, context)
    assert s.human_request["phase"] == "selected" and s.human_request["target"] == (
        "PJSIP",
        "100",
    )
    effect.assert_awaited_once()
    await store.remove_call(s.call_id)
    assert (
        s.human_request is None
        and s.human_availability == {}
        and s.human_invocations == {}
    )


@pytest.mark.asyncio
async def test_native_check_tool_records_affirmative_evidence_not_unknown_or_custom(
    monkeypatch,
):
    from src.core.session_store import SessionStore
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.check_extension_status import CheckExtensionStatusTool

    store = SessionStore()
    s = session()
    await store.upsert_call(s)
    context = ToolExecutionContext(
        call_id=s.call_id,
        caller_channel_id=s.caller_channel_id,
        session_store=store,
        ari_client=SimpleNamespace(),
        config={
            "tools": {"extensions": {"internal": {"100": {"dial_string": "PJSIP/100"}}}}
        },
    )

    class ARI:
        state = "BUSY"

        async def send_command(self, **kwargs):
            if kwargs.get("resource") == "deviceStates/PJSIP%2F100":
                return {"name": "PJSIP/100", "state": self.state}
            if kwargs.get("resource") == "deviceStates/PJSIP/100":
                return {"name": "PJSIP/100", "state": self.state}
            if kwargs.get("resource") == "endpoints/PJSIP/100":
                return {"channel_ids": [], "state": "online"}
            return []

    context.ari_client = ARI()
    result = await CheckExtensionStatusTool().execute({"extension": "100"}, context)
    assert (
        result["status"] == "success"
        and s.human_availability["PJSIP/100"]["state"] == "BUSY"
    )
    started = s.human_availability["PJSIP/100"]["at"]
    await store.note_human_availability(
        s,
        s.caller_channel_id,
        {
            **result,
            "availability_source": "device_state+endpoint_channels_lookup_failed",
        },
        started + 1,
    )
    assert s.human_availability["PJSIP/100"]["state"] == "unknown"
    prior = dict(s.human_availability)
    await store.note_human_availability(s, "wrong-channel", result, started + 2)
    assert s.human_availability == prior
    await store.note_human_availability(s, s.caller_channel_id, result, started)
    assert s.human_availability == prior  # older late read cannot revive busy
    s.human_availability["PJSIP/100"]["at"] = (
        started - 1
    )  # return from synthetic future-clock ordering case
    context.ari_client.state = "UNKNOWN"
    await CheckExtensionStatusTool().execute({"extension": "100"}, context)
    assert s.human_availability["PJSIP/100"]["state"] == "unknown"
    context.ari_client.state = "NOT_INUSE"
    await CheckExtensionStatusTool().execute({"extension": "100"}, context)
    assert s.human_availability["PJSIP/100"]["state"] == "NOT_INUSE"


@pytest.mark.asyncio
async def test_actual_engine_guarded_state_includes_only_safe_bound_waiter(tmp_path):
    import json
    from src.engine import Engine
    from src.core.pbx_observation import PBXObservation
    from src.core.session_store import SessionStore
    from src.core.admin_request_auth import AdminRequestVerifier
    from tests.test_admin_request_auth import signed, publish, NOW
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    owner = session()
    await engine.session_store.upsert_call(owner)
    engine._attended_transfer_agent_channel_to_call_id = {"private-leg": "private-call"}
    clock = [0.0]

    async def fetch(path):
        return channels() if path == "channels" else []

    engine.pbx_observation = PBXObservation(
        SimpleNamespace(),
        fetch=fetch,
        clock=lambda: clock[0],
        wall=lambda: 1000.0 + clock[0],
    )
    engine.pbx_observation.connected(1)
    assert await engine.pbx_observation.reconcile()
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "admin.pub"
    publish(path, key)
    engine._admin_request_verifier = AdminRequestVerifier(path, clock=lambda: NOW)
    for t in (0.0, 10.0):
        clock[0] = t
        response = await engine._pbx_state_handler(
            signed(key, method="GET", path="/pbx/state", body=b"")
        )
        assert response.status == 200
    row = json.loads(response.body)["waiters"][0]
    assert row["reason"] == "ringing" and row["wait_seconds"] == 10
    assert all(
        s not in json.dumps(row) for s in ("private-call", "private-leg", "attempt-a")
    )


@pytest.mark.asyncio
async def test_scope_narrows_configured_requests_and_invocation_and_subject_caps(
    monkeypatch,
):
    from src.core.session_store import SessionStore
    from src.tools.context import ToolExecutionContext
    from src.tools.runtime_config import resolve_agent_tool_config
    from src.tools.telephony.live_agent_transfer import LiveAgentTransferTool

    cfg = {
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {
                    "desk": {"type": "extension", "target": "100", "live_agent": True}
                },
            },
            "extensions": {
                "internal": {"100": {"live_agent": True, "dial_string": "PJSIP/100"}}
            },
        }
    }
    scoped = resolve_agent_tool_config(
        cfg, {"transfer": {"destination_policy": "none"}}
    ).config
    store = SessionStore()
    s = session()
    s.current_action = None
    await store.upsert_call(s)
    context = ToolExecutionContext(
        call_id=s.call_id,
        caller_channel_id=s.caller_channel_id,
        session_store=store,
        config=scoped,
        tool_call_id="first",
    )
    from uuid import UUID

    opaque_request_id = UUID("00000100-0000-4000-8000-000000000001")
    with monkeypatch.context() as request_ids:
        request_ids.setattr("uuid.uuid4", lambda: opaque_request_id)
        result = await LiveAgentTransferTool().execute({}, context)
    assert s.human_request["id"] == opaque_request_id.hex
    assert result["status"] == "failed"
    assert s.human_request["phase"] == "no_destination_configured"
    # Destination privacy concerns routing fields, not coincidental digits in the opaque identity.
    assert {key: value for key, value in s.human_request.items() if key != "id"} == {
        "phase": "no_destination_configured",
        "target": None,
    }
    for i in range(40):
        await store.begin_human_request(s, s.caller_channel_id, str(i))
    assert len(s.human_invocations) == 32 and s.human_request is None
    assert await store.begin_human_request(s, "wrong-channel", "new") is None
    s.cleanup_in_progress = True
    assert await store.begin_human_request(s, s.caller_channel_id, "new") is None


def test_duplicate_events_preserve_duration_and_private_lookup_expires():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    m.reconcile(channels(), now=0.0)
    subject = sample(m, s, 0)[0]["subject"]
    for t in (1.0, 2.0, 3.0):
        m.observe(
            {
                "type": "ChannelStateChange",
                "channel": {"id": "private-leg", "state": "Ringing"},
            },
            now=t,
        )
    assert sample(m, s, 10)[0]["wait_seconds"] == 10
    assert m.lookup(subject, [s], now=11.0)
    assert m.lookup(subject, [s], now=30.0) is None


def test_native_availability_before_reconnect_cannot_authorize_post_reconnect_alert():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    s.current_action = None
    s.human_request = {"id": "request", "phase": "selected", "target": ("PJSIP", "100")}
    s.human_availability = {"PJSIP/100": {"state": "BUSY", "at": 0.0}}
    endpoints = [{"technology": "PJSIP", "resource": "100", "state": "online"}]
    m.reconcile(channels(), now=0.0, endpoints=endpoints)
    assert sample(m, s, 0)[0]["reason"] == "destination_busy"
    m.invalidate(now=1.0)
    m.reconcile(channels(), now=2.0, endpoints=endpoints)
    assert sample(m, s, 2)[0]["state"] == "unknown"
    s.human_availability["PJSIP/100"] = {"state": "BUSY", "at": 3.0}
    assert sample(m, s, 3)[0]["reason"] == "destination_busy"


def test_owned_predial_leg_waits_for_handoff_but_dialplan_transfer_is_not_owned():
    m = TransferWaitMonitor(key=b"x" * 32)
    s = session()
    s.current_action = {
        "type": "predial_transfer",
        "deferred_action_id": "attempt-p",
        "predial_channel_id": "private-leg",
        "answered": False,
        "bridged": False,
    }
    m.reconcile(channels(), now=0.0)
    assert sample(m, s, 0)[0]["reason"] == "ringing"
    m.observe(
        {"type": "ChannelStateChange", "channel": {"id": "private-leg", "state": "Up"}},
        now=1.0,
    )
    s.current_action["answered"] = True
    assert sample(m, s, 2)[0]["reason"] == "awaiting_handoff"
    s.current_action["bridged"] = True
    assert sample(m, s, 3)[0]["reason"] == "ended"
    s.current_action = {"type": "transfer", "id": "plain", "target": "100"}
    assert all(row["state"] == "unknown" for row in sample(m, s, 4))


def test_private_lookup_requires_new_projection_after_reconnect():
    monitor = TransferWaitMonitor()
    owner = session()
    monitor.reconcile(channels(), now=0.0)
    subject = sample(monitor, owner, 0)[0]["subject"]
    monitor.invalidate(now=1.0)
    monitor.reconcile(channels(), now=2.0)
    assert monitor.lookup(subject, [owner], now=2.0) is None


def test_duration_starts_again_after_leg_ownership_was_unknown():
    monitor = TransferWaitMonitor()
    owner = session()
    monitor.reconcile(channels(), now=0.0)
    sample(monitor, owner, 0)
    assert sample(monitor, owner, 5, owned=False)[0]["state"] == "unknown"
    assert sample(monitor, owner, 10)[0]["wait_seconds"] == 0
