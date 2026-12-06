"""Normal tool -> signed engine state -> typed Admin -> durable alert, synthetic only."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import httpx
import pytest
from services import (
    alerts,
    chat_alert_sources as sources,
    chat_alert_evaluator as evaluator,
)
from services import chat_alert_settings, engine_pairing as pairing


@pytest.fixture
def site(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    trust = tmp_path / "trust"
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "absent-history.db"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "absent-agents.db"))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    policy = chat_alert_settings.defaults()
    policy["thresholds"]["wait_hold"] = 10
    monkeypatch.setattr(chat_alert_settings, "read", lambda: policy)
    monkeypatch.setattr(sources, "_bounded_local", AsyncMock(return_value=(None, ())))
    from services import pbx_registration_monitor

    monkeypatch.setattr(pbx_registration_monitor, "observations", lambda *args: ())
    return trust


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["attended", "predial"])
async def test_normal_tool_signed_state_open_gap_positive_end_and_grants(
    site, monkeypatch, mode
):
    from src.core.models import CallSession
    from src.core.session_store import SessionStore
    from src.core.pbx_observation import PBXObservation
    from src.core.admin_request_auth import AdminRequestVerifier
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.attended_transfer import AttendedTransferTool

    engine = SimpleNamespace(session_store=SessionStore())
    engine._attended_transfer_agent_channel_to_call_id = {}
    engine._predial_transfer_channel_to_call_id = {}
    engine.register_predial_transfer_channel = (
        lambda call, leg: engine._predial_transfer_channel_to_call_id.update(
            {leg: call}
        )
    )
    engine.start_attended_transfer_timeout_guard = Mock()
    engine.register_attended_transfer_agent_channel = (
        lambda call, leg: engine._attended_transfer_agent_channel_to_call_id.update(
            {leg: call}
        )
    )
    clock = [0.0]
    inventory = {
        "channels": [
            {"id": "private-call", "state": "Up"},
            {"id": "private-leg", "state": "Ringing"},
        ]
    }

    async def fetch(path):
        return inventory["channels"] if path == "channels" else []

    runtime = PBXObservation(
        SimpleNamespace(),
        fetch=fetch,
        clock=lambda: clock[0],
        wall=lambda: 1000.0 + clock[0],
    )
    engine.pbx_observation = runtime
    engine._admin_request_verifier = AdminRequestVerifier(site / "admin.pub")
    owner = CallSession("private-call", "private-call")
    owner.caller_number = "+15551234567"
    owner.caller_name = "PRIVATE PERSON"
    await engine.session_store.upsert_call(owner)

    class ARI:
        async def send_command(self, **kwargs):
            return (
                {"id": "private-leg"} if kwargs.get("resource") == "channels" else True
            )

    ari = ARI()
    ari.engine = engine
    context = ToolExecutionContext(
        call_id=owner.call_id,
        caller_channel_id=owner.caller_channel_id,
        session_store=engine.session_store,
        ari_client=ari,
        config={
            "tools": {
                "transfer": {
                    "defer_until_playback_complete": False,
                    "destinations": {
                        "desk": {
                            "type": "extension",
                            "target": "100",
                            "attended_allowed": True,
                        }
                    },
                }
            }
        },
    )
    monkeypatch.setattr(
        AttendedTransferTool,
        "_prepare_announcement_audio",
        AsyncMock(return_value=(True, True)),
    )
    if mode == "attended":
        result = await AttendedTransferTool().execute({"destination": "desk"}, context)
        assert owner.current_action["agent_channel_id"] == "private-leg"
        assert engine._attended_transfer_agent_channel_to_call_id == {
            "private-leg": "private-call"
        }
    else:
        from src.tools.telephony.unified_transfer import UnifiedTransferTool

        context.config["tools"]["transfer"].update(
            defer_until_playback_complete=True, deferred_strategy="predial_then_bridge"
        )
        result = await UnifiedTransferTool().execute({"destination": "desk"}, context)
        assert owner.current_action["predial_channel_id"] == "private-leg"
        assert engine._predial_transfer_channel_to_call_id == {
            "private-leg": "private-call"
        }
    assert result["status"] == "success"
    runtime.connected(1)
    assert await runtime.reconcile()
    real_client = httpx.AsyncClient
    responses = []

    async def transport(request):
        async def chunks(_):
            yield request.content

        signed = SimpleNamespace(
            method=request.method,
            raw_path=request.url.raw_path.decode(),
            headers=request.headers,
            content_length=len(request.content),
            content=SimpleNamespace(iter_chunked=chunks),
            transport=Mock(get_extra_info=Mock(return_value=("127.0.0.1", 12345))),
        )
        body = await engine._admin_request_verifier.read(signed)
        response = await runtime.handle(engine, signed, body)
        assert response.status == 200
        responses.append(json.loads(response.body))
        return httpx.Response(200, stream=httpx.ByteStream(response.body))

    from services.pbx_state import PBXStateClient

    monkeypatch.setattr(
        sources, "_client", PBXStateClient(clock=lambda: 1000.0 + clock[0])
    )
    monkeypatch.setattr(
        "services.pbx_state.model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path],
    )
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(
            **kwargs, transport=httpx.MockTransport(transport)
        ),
    )
    await evaluator.evaluate(now=1000.0)
    clock[0] = 10.0
    await evaluator.evaluate(now=1010.0)
    await evaluator.evaluate(now=1010.0)
    with alerts._db() as db:
        row = db.execute("SELECT * FROM alerts WHERE kind='caller_waiting'").fetchone()
        assert (
            row["state"] == "open"
            and "10 seconds" in row["detail"]
            and "ringing" in row["detail"]
        )
        assert (
            db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0] == 1
        )
        assert all(
            secret not in str(tuple(row))
            for secret in ("private-call", "private-leg", "PRIVATE", "15551234567")
        )
    subject = responses[-1]["waiters"][0]["subject"]
    assert (
        runtime.wait_monitor.lookup(subject, [owner], now=10.0)["record_id"]
        == owner.history_record_id
    )
    runtime.gap()
    clock[0] = 11.0
    await evaluator.evaluate(now=1011.0)
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "open"
    inventory["channels"] = [inventory["channels"][0]]
    assert await runtime.reconcile()
    clock[0] = 12.0
    await evaluator.evaluate(now=1012.0)
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "resolved"
        assert (
            db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0] == 2
        )
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from services.principal import Principal, get_principal
    from services.route_policy import enforce
    from api import alerts as routes

    principal = [
        Principal("user", "reader", "viewer", frozenset({"config.read"}), False)
    ]
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: principal[0]
    with TestClient(app) as client:
        assert client.get("/api/alerts").json()["alerts"] == []
        principal[0] = Principal(
            "user", "reader", "viewer", frozenset({"config.read", "calls.read"}), False
        )
        public = client.get("/api/alerts").json()
        assert len(public["alerts"]) == 1 and all(
            secret not in json.dumps(public)
            for secret in ("PRIVATE", "15551234567", "private-call", "private-leg")
        )
        principal[0] = Principal("user", "reader", "viewer", frozenset(), False)
        assert client.get("/api/alerts").status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason,words",
    [
        ("destination_busy", "phone reports busy or in use"),
        ("destination_offline", "selected extension's phone is offline"),
        ("no_destination_configured", "no default live-agent destination"),
        ("awaiting_acceptance", "awaiting acceptance"),
    ],
)
async def test_condition_details_duplicate_and_unknown_never_mean_people_unavailable(
    site, monkeypatch, reason, words
):
    from services.pbx_state import PBXState

    def snapshot(t, state="known", outcome=reason):
        return PBXState(
            observed_at=t,
            coverage={"state": "known", "since": t},
            live_channels=1,
            queued_callers=0,
            waiters=[
                {
                    "subject": "wait:" + "a" * 64,
                    "state": state,
                    "reason": outcome if state == "known" else "unknown",
                    "wait_seconds": (
                        20.0
                        if outcome == "awaiting_acceptance" and state == "known"
                        else None
                    ),
                }
            ],
        )

    read = AsyncMock(return_value=snapshot(1000.0))
    monkeypatch.setattr(sources.PBXStateClient, "read", read)
    await evaluator.evaluate(now=1000.0)
    await evaluator.evaluate(now=1000.0)
    with alerts._db() as db:
        row = db.execute("SELECT * FROM alerts").fetchone()
        assert row["state"] == "open" and words in row["detail"]
        assert "nobody" not in row["detail"]
        assert (
            "all people are unavailable" not in row["detail"]
            or "not proof that all people are unavailable" in row["detail"]
            or "does not show that all people are unavailable" in row["detail"]
        )
        assert (
            db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0] == 1
        )
    read.return_value = snapshot(1001.0, state="unknown")
    await evaluator.evaluate(now=1001.0)
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "open"
    read.return_value = snapshot(1002.0, outcome="ended")
    await evaluator.evaluate(now=1002.0)
    with alerts._db() as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "resolved"
        assert (
            db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0] == 2
        )
