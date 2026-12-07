"""Synthetic private current wait projection; no PBX or caller connection."""

from types import SimpleNamespace
import json
import pytest
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.core.transfer_wait import TransferWaitMonitor
from src.core.wait_details import details


@pytest.mark.asyncio
async def test_exact_current_session_private_projection_under_store_lock():
    store = SessionStore()
    s = CallSession("private-channel", "private-channel")
    s.caller_name = "Synthetic Caller"
    s.caller_number = "15555550123"
    s.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    await store.upsert_call(s)
    monitor = TransferWaitMonitor(key=b"x" * 32)
    monitor.reconcile(
        [
            {"id": s.caller_channel_id, "state": "Up"},
            {"id": "private-leg", "state": "Ringing"},
        ],
        now=1.0,
    )
    row = monitor.project(
        [s], leg_owners={"private-leg": s.call_id}, now=1.0, known=True
    )[0]
    result = await details(
        store,
        monitor,
        row["subject"],
        now=2.0,
        wall=100.0,
        owners={"private-leg": s.call_id},
        known=True,
    )
    assert result["caller"] == {"name": "Synthetic Caller", "number": "15555550123"}
    assert result["reason"] == "ringing" and result["wait_seconds"] == 1.0
    assert not any(
        value in json.dumps(result)
        for value in (s.call_id, s.history_record_id, "private-leg", "attempt-a")
    )
    for changed in ("ended", "ownership", "cleanup", "replaced"):
        s.cleanup_in_progress = False
        owners = {"private-leg": s.call_id}
        if changed == "ended":
            monitor.observe(
                {"type": "ChannelDestroyed", "channel": {"id": "private-leg"}}, now=3.0
            )
        if changed == "ownership":
            owners = {}
        if changed == "cleanup":
            s.cleanup_in_progress = True
        if changed == "replaced":
            s.current_action = {**s.current_action, "id": "new-attempt"}
        result = await details(
            store,
            monitor,
            row["subject"],
            now=3.0,
            wall=101.0,
            owners=owners,
            known=True,
        )
        assert result["caller"] is None


@pytest.mark.asyncio
async def test_unknown_subject_stale_and_overload_do_not_project_identity():
    store = SessionStore()
    monitor = TransferWaitMonitor(key=b"x" * 32)
    for known in (True, False):
        result = await details(
            store,
            monitor,
            "wait:" + "a" * 64,
            now=5.0,
            wall=100.0,
            owners={},
            known=known,
        )
        assert result["state"] == "unknown" and result["caller"] is None


@pytest.mark.asyncio
async def test_real_signed_private_handler_refuses_untrusted_and_keeps_public_state_safe(
    tmp_path,
):
    from src.engine import Engine
    from src.core.pbx_observation import PBXObservation
    from src.core.admin_request_auth import AdminRequestVerifier
    from tests.test_admin_request_auth import signed, publish, NOW
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    owner = CallSession("private-channel", "private-channel")
    owner.caller_name = "Synthetic Caller"
    owner.caller_number = "15555550123"
    owner.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    await engine.session_store.upsert_call(owner)
    engine._attended_transfer_agent_channel_to_call_id = {"private-leg": owner.call_id}

    async def fetch(path):
        return (
            [
                {"id": owner.call_id, "state": "Up"},
                {"id": "private-leg", "state": "Ringing"},
            ]
            if path == "channels"
            else []
        )

    clock = [1.0]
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
    state = await engine._pbx_state_handler(
        signed(key, method="GET", path="/pbx/state", body=b"")
    )
    assert "Synthetic Caller" not in state.text and "15555550123" not in state.text
    subject = json.loads(state.body)["waiters"][0]["subject"]
    body = json.dumps({"subject": subject}).encode()
    response = await engine._pbx_wait_details_handler(
        signed(key, method="POST", path="/pbx/wait-details", body=body)
    )
    assert (
        response.status == 200
        and json.loads(response.body)["caller"]["number"] == "15555550123"
    )
    wrong = Ed25519PrivateKey.generate()
    refused = await engine._pbx_wait_details_handler(
        signed(wrong, method="POST", path="/pbx/wait-details", body=body)
    )
    assert refused.status == 401 and "Synthetic" not in refused.text
    for request_body, route in [
        (b'{"subject":"private-channel"}', "/pbx/wait-details"),
        (body, "/pbx/wait-details?subject=opaque"),
    ]:
        response = await engine._pbx_wait_details_handler(
            signed(key, method="POST", path=route, body=request_body)
        )
        assert response.status in (400, 401) and "private-channel" not in response.text
    assert engine.pbx_observation.receive(
        {"type": "ChannelDestroyed", "channel": {"id": "private-leg"}}, 1
    )
    pending = await engine._pbx_wait_details_handler(
        signed(key, method="POST", path="/pbx/wait-details", body=body)
    )
    assert json.loads(pending.body)["caller"] is None
    engine.pbx_observation.disconnected()
    response = await engine._pbx_wait_details_handler(
        signed(key, method="POST", path="/pbx/wait-details", body=body)
    )
    assert json.loads(response.body)["caller"] is None


@pytest.mark.asyncio
async def test_evidence_is_sampled_only_after_store_lock_is_acquired():
    import asyncio

    store = SessionStore()
    monitor = TransferWaitMonitor(key=b"x" * 32)
    called = []

    def snapshot():
        assert store._lock.locked()
        called.append(True)
        return {"now": 2.0, "wall": 100.0, "owners": {}, "known": False}

    async with store._lock:
        task = asyncio.create_task(
            details(store, monitor, "wait:" + "a" * 64, evidence_snapshot=snapshot)
        )
        await asyncio.sleep(0)
        assert called == []
    result = await task
    assert called == [True] and result["caller"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "cleanup",
        "new_attempt",
        "lost_owner",
        "reused_channel",
        "gap",
        "ended",
        "confirmed_handoff",
        "restart",
        "stale",
    ],
)
async def test_each_lifecycle_change_independently_invalidates_private_identity(change):
    store = SessionStore()
    owner = CallSession("private-channel", "private-channel")
    owner.caller_name = "Synthetic Caller"
    owner.caller_number = "15555550123"
    owner.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    await store.upsert_call(owner)
    monitor = TransferWaitMonitor(key=b"x" * 32)
    monitor.reconcile(
        [
            {"id": owner.call_id, "state": "Up"},
            {"id": "private-leg", "state": "Ringing"},
        ],
        now=1.0,
    )
    owners = {"private-leg": owner.call_id}
    subject = monitor.project([owner], leg_owners=owners, now=1.0, known=True)[0][
        "subject"
    ]
    assert (
        await details(
            store, monitor, subject, now=2.0, wall=100.0, owners=owners, known=True
        )
    )["caller"] is not None
    now = 3.0
    if change == "cleanup":
        owner.cleanup_completed = True
    if change == "new_attempt":
        owner.current_action = {**owner.current_action, "id": "attempt-b"}
    if change == "lost_owner":
        owners = {}
    if change == "reused_channel":
        await store.upsert_call(CallSession(owner.call_id, owner.caller_channel_id))
    if change == "gap":
        monitor.invalidate()
    if change == "ended":
        monitor.observe(
            {"type": "ChannelDestroyed", "channel": {"id": "private-leg"}}, now=3.0
        )
    if change == "confirmed_handoff":
        owner.current_action.update(decision="accepted", waiting_handoff_confirmed=True)
        monitor.observe(
            {
                "type": "ChannelStateChange",
                "channel": {"id": "private-leg", "state": "Up"},
            },
            now=3.0,
        )
    if change == "restart":
        monitor = TransferWaitMonitor(key=b"y" * 32)
    if change == "stale":
        now = 25.0
    result = await details(
        store, monitor, subject, now=now, wall=101.0, owners=owners, known=True
    )
    assert result["caller"] is None and result["state"] == "unknown"


@pytest.mark.asyncio
async def test_same_live_session_changed_routing_context_rotates_private_ownership():
    store = SessionStore()
    owner = CallSession("private-channel", "private-channel")
    owner.caller_name = "Synthetic Caller"
    owner.context_name = "tenant-one"
    owner.current_action = {
        "type": "attended_transfer",
        "id": "attempt-a",
        "agent_channel_id": "private-leg",
        "answered": False,
        "decision": None,
    }
    await store.upsert_call(owner)
    monitor = TransferWaitMonitor(key=b"x" * 32)
    monitor.reconcile(
        [
            {"id": owner.call_id, "state": "Up"},
            {"id": "private-leg", "state": "Ringing"},
        ],
        now=1.0,
    )
    owners = {"private-leg": owner.call_id}
    subject = monitor.project([owner], leg_owners=owners, now=1.0, known=True)[0][
        "subject"
    ]
    first = await details(
        store, monitor, subject, now=2.0, wall=100.0, owners=owners, known=True
    )
    owner.context_name = "tenant-two"
    second = await details(
        store, monitor, subject, now=3.0, wall=101.0, owners=owners, known=True
    )
    assert (
        first["caller"] == second["caller"]
        and first["ownership"] != second["ownership"]
    )
    assert "tenant-" not in json.dumps(second)
