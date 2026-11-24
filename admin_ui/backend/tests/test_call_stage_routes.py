import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
