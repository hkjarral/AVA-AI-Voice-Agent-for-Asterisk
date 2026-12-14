"""A required migration must not make populated scheduling data look empty."""
import asyncio
import sqlite3
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from api import outbound
import src.core.outbound_store as module


@pytest.mark.asyncio
async def test_populated_legacy_store_reports_unavailable_then_recovers(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "legacy.db")
    # A genuine pre-claim schema, not a routing/owner row cleared in a live DB.
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for statement in module.OutboundStore._CREATE_TABLES_SQL:
            conn.execute(statement.replace("            action_owner TEXT,\n", ""))
        conn.execute("INSERT INTO outbound_campaigns (id,name,status,created_at_utc,updated_at_utc) VALUES (?,?,?,?,?)",
                     ("legacy-campaign", "Populated campaign", "running", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"))
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 10)
    monkeypatch.setattr(module, "_SCHEMA_INIT_RETRY_DELAY_SECONDS", 0)
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    try:
        store = module.OutboundStore(path)
        assert store._configured_enabled and not store._initialized and not store._enabled
        monkeypatch.setattr(module, "_outbound_store", store)
        monkeypatch.setattr(outbound, "_store_lookup", None)
        app = FastAPI(); app.include_router(outbound.router)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
            responses = await asyncio.wait_for(asyncio.gather(
                client.get("/outbound/campaigns"), client.get("/outbound/summary"),
            ), 5)
            assert [response.status_code for response in responses] == [503, 503]
            writer.rollback()
            writer.close()
            writer = None
            recovered = await client.get("/outbound/campaigns")
            assert recovered.status_code == 200
            assert [row["id"] for row in recovered.json()] == ["legacy-campaign"]
            summary = await client.get("/outbound/summary")
            assert summary.status_code == 200 and summary.json()["campaigns_active"] == 1
            assert await outbound._get_outbound_store_async() is store
            assert store._initialized and store._enabled
    finally:
        if writer is not None:
            writer.rollback(); writer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [True, False])
async def test_ready_empty_and_configured_disabled_keep_empty_success(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true" if configured else "false")
    path = tmp_path / "empty.db"
    store = module.OutboundStore(str(path))
    monkeypatch.setattr(module, "_outbound_store", store)
    monkeypatch.setattr(outbound, "_store_lookup", None)
    app = FastAPI(); app.include_router(outbound.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        response = await client.get("/outbound/campaigns")
    assert response.status_code == 200 and response.json() == []
    assert await outbound._get_outbound_store_async() is store
    assert store._initialized is configured
    if not configured:
        assert not path.exists()
