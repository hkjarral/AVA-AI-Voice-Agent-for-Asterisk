import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from admin_session_fixture import authorize_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import calls, support


@pytest.fixture
def routes(monkeypatch):
    path = Path(__file__).resolve().parents[3] / "tests/fixtures/call_stage_cases/key-full-rtp.json"
    row = SimpleNamespace(**json.loads(path.read_text())["record"])
    store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=row), latency_by_stack=AsyncMock(return_value=[]))
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    app = FastAPI()
    authorize_admin(app)
    app.include_router(calls.router, prefix="/api")
    return TestClient(app), store, row


def test_stages_and_support_share_one_verdict(routes):
    client, store, row = routes
    response = client.get("/api/calls/synthetic/stages")
    assert response.status_code == 200
    data = response.json()
    assert len(data["stages"]) == 9
    assert data["explain"]["failing_stage"] == "greeting"
    store.get_by_call_id.assert_awaited_once_with("synthetic")
    analysis = support._analysis(row, [], "")
    assert analysis["failing_stage"] == data["explain"]["failing_stage"]
    assert analysis["recommendation"] == data["explain"]["next_step"]
    assert analysis["lifecycle"]


def test_missing_call_is_404(routes):
    client, store, _ = routes
    store.get_by_call_id.return_value = None
    assert client.get("/api/calls/missing/stages").status_code == 404


def test_empty_latency_window_and_aggregation(routes):
    client, store, _ = routes
    response = client.get("/api/calls/latency?hours=6")
    assert response.status_code == 200
    assert response.json() == {"window_hours": 6, "stacks": []}
    assert store.latency_by_stack.await_args.kwargs["since_ts"] > 0
    store.latency_by_stack.return_value = [dict(stack="pipeline", samples=1, median_ms=500, p95_ms=500)]
    assert client.get("/api/calls/latency").json()["stacks"] == store.latency_by_stack.return_value
    assert client.get("/api/calls/latency?hours=0").status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("basis", ["8.0 evidence", "legacy record"])
async def test_compare_uses_recent_confirmed_success_and_redacts_revision_values(tmp_path, monkeypatch, basis):
    from datetime import datetime, timedelta, timezone
    from src.core.call_history import CallHistoryStore, CallRecord
    from services.revisions import RevisionStore, Actor
    anchor = datetime(2026, 1, 15, tzinfo=timezone.utc)
    store = CallHistoryStore(str(tmp_path / "calls.db"))
    app = FastAPI()
    authorize_admin(app)
    app.include_router(calls.router, prefix="/api")
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    from api import config
    from services.config_writers import write_yaml

    override = tmp_path / "local.yaml"
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(override))
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    revision_time = (anchor - timedelta(minutes=30)).isoformat()
    monkeypatch.setattr(RevisionStore, "_now", staticmethod(lambda: revision_time))
    override.write_text("providers:\n  demo:\n    api_key: synthetic-old-value\n")
    rev = write_yaml("providers:\n  demo:\n    api_key: synthetic-new-value\n",
                     actor=Actor("operator", "user"), summary="Provider key updated")
    assert "synthetic-new-value" in override.read_text()
    success = json.loads((Path(__file__).resolve().parents[3] /
        "tests/fixtures/call_stage_cases/complete-no-tools.json").read_text())["record"]["diagnostics_snapshot"]
    for call_id, age, slug, outcome, diagnostics, conversation in [
        ("original", 0, "agent-a", "error", None, []),
        ("unknown", 1, "agent-a", "completed", None, []),
        ("greeting-only", 2, "agent-a", "completed", None, [{"role":"assistant", "content":"Greeting"}]),
        ("other-agent", 3, "agent-b", "completed", success, []),
        ("abandoned", 4, "agent-a", "abandoned", success, []),
        ("good", 60, "agent-a", "completed", success if basis == "8.0 evidence" else None,
         [{"role":"user","content":"Hello"},{"role":"assistant","content":"Reply"}]),
        ("too-old", 31*24*60, "agent-a", "completed", success, []),
    ]:
        stamp = anchor - timedelta(minutes=age)
        row = CallRecord(call_id=call_id, context_name=slug, outcome=outcome, diagnostics_snapshot=diagnostics,
                         conversation_history=conversation, start_time=stamp, end_time=stamp,
                         provider_name="current" if call_id == "original" else "previous")
        assert await store.save(row)
    with TestClient(app) as client:
        resp = client.get("/api/calls/original/compare?with=last_good")
        assert resp.status_code == 200
        assert "synthetic-old-value" not in resp.text and "synthetic-new-value" not in resp.text
        data = resp.json()
        assert (data["other_call_id"], data["basis"]) == ("good", basis)
        assert data["revisions_between"] == [{"rev":rev, "ts":revision_time, "summary":"Provider key updated"}]
        assert {"field":"providers.demo.api_key", "other":"changed", "this":"changed"} in data["differences"]
        assert {"field":"provider_name", "other":"previous", "this":"current"} in data["differences"]
        await store.delete((await store.get_by_call_id("good")).id)
        assert client.get("/api/calls/original/compare").json()["other_call_id"] is None
        assert client.get("/api/calls/missing/compare").status_code == 404


def test_support_keeps_unspecified_recorded_failure_with_complete_observations():
    record = json.loads((Path(__file__).resolve().parents[3] /
        "tests/fixtures/call_stage_cases/complete-no-tools.json").read_text())["record"]
    record.update(outcome="error", error_message="Synthetic call error")
    analysis = support._analysis(SimpleNamespace(**record), [], "")
    assert analysis["status"] == "issues_found"
    assert analysis["failing_stage"] is None
    assert "error" in analysis["headline"].lower()
    assert "completed" not in analysis["recommendation"].lower()
