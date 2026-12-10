"""Only one outbound initialization may occupy the shared executor per loop."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from api import outbound
import src.core.outbound_store as module

@pytest.mark.asyncio
async def test_concurrent_schema_lookups_leave_default_executor_capacity(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    path = str(tmp_path / "writer.db")
    writer = sqlite3.connect(path); writer.execute("PRAGMA journal_mode=WAL"); writer.execute("BEGIN IMMEDIATE")
    monkeypatch.setattr(module, "_SCHEMA_INIT_ATTEMPTS", 3)
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 10)
    monkeypatch.setattr(module, "_SCHEMA_INIT_RETRY_DELAY_SECONDS", 0)
    store = module.OutboundStore(path)
    assert not store._initialized and not store._enabled
    monkeypatch.setattr(module, "_outbound_store", store)
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 200)
    monkeypatch.setattr(outbound, "_store_lookup", None, raising=False)
    loop = asyncio.get_running_loop()
    await asyncio.to_thread(lambda: None)
    original_executor = loop._default_executor
    pool = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(pool)
    original_async, original_get = outbound._get_outbound_store_async, outbound._get_outbound_store
    both_requests, lookup_entered = asyncio.Event(), asyncio.Event(); publication_release = threading.Event(); requested = 0; lookups = []
    async def observed_async():
        nonlocal requested
        requested += 1
        if requested == 2: both_requests.set()
        return await original_async()
    def observed_get():
        lookups.append(threading.get_ident())
        loop.call_soon_threadsafe(lookup_entered.set)
        value = original_get()
        # Keep publication pending after the real SQLite attempt, so an
        # exhausted retry cannot make the negative control timing-dependent.
        assert publication_release.wait(5)
        return value
    monkeypatch.setattr(outbound, "_get_outbound_store_async", observed_async)
    monkeypatch.setattr(outbound, "_get_outbound_store", observed_get)
    app = FastAPI(); app.include_router(outbound.router)
    @app.get("/worker-probe")
    async def worker_probe():
        return {"ok": await asyncio.to_thread(lambda: True)}
    tasks = []; probe = None
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
            tasks = [asyncio.create_task(client.get("/outbound/campaigns")) for _ in range(2)]
            await asyncio.wait_for(both_requests.wait(), timeout=3)
            await asyncio.wait_for(lookup_entered.wait(), timeout=3)
            probe = asyncio.create_task(client.get("/worker-probe"))
            response = await asyncio.wait_for(asyncio.shield(probe), timeout=3)
            assert response.status_code == 200 and response.json() == {"ok": True}
            assert len(lookups) == 1
            assert not store._enabled
    finally:
        writer.rollback(); writer.close(); publication_release.set()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, *([probe] if probe else []), return_exceptions=True), timeout=5)
        finally:
            loop.set_default_executor(original_executor)
            pool.shutdown(wait=True)
    assert await outbound._get_outbound_store_async() is store
    assert store._initialized and store._enabled

@pytest.mark.asyncio
async def test_canceling_one_request_does_not_cancel_shared_lookup(tmp_path, monkeypatch):
    monkeypatch.setattr(outbound, "_store_lookup", None, raising=False)
    started, second_entered = asyncio.Event(), asyncio.Event()
    release = threading.Event(); calls = []; result = object(); loop = asyncio.get_running_loop()
    def lookup():
        calls.append(1); loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return result
    monkeypatch.setattr(outbound, "_get_outbound_store", lookup)
    first = asyncio.create_task(outbound._get_outbound_store_async()); second = None; worker = None
    async def another():
        second_entered.set()
        return await outbound._get_outbound_store_async()
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        worker = getattr(outbound, "_store_lookup", None)
        second = asyncio.create_task(another())
        await asyncio.wait_for(second_entered.wait(), timeout=3)
        first.cancel()
        with pytest.raises(asyncio.CancelledError): await asyncio.wait_for(asyncio.shield(first), timeout=3)
        assert calls == [1]
        release.set()
        assert await asyncio.wait_for(asyncio.shield(second), timeout=3) is result
    finally:
        release.set()
        worker = worker or getattr(outbound, "_store_lookup", None)
        try:
            if worker is not None:
                await asyncio.wait_for(asyncio.shield(asyncio.gather(worker, return_exceptions=True)), timeout=5)
        finally:
            for task in [first, *([second] if second else [])]:
                if not task.done(): task.cancel()
            await asyncio.wait_for(asyncio.gather(first, *([second] if second else []), return_exceptions=True), timeout=5)

@pytest.mark.asyncio
async def test_failed_lookup_is_shared_then_next_request_can_retry(monkeypatch):
    monkeypatch.setattr(outbound, "_store_lookup", None, raising=False)
    entered = asyncio.Event(); release = threading.Event(); loop = asyncio.get_running_loop(); calls = []
    result = object()
    def lookup():
        calls.append(1)
        if len(calls) == 1:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            raise RuntimeError("Synthetic lookup failure")
        return result
    monkeypatch.setattr(outbound, "_get_outbound_store", lookup)
    first = asyncio.create_task(outbound._get_outbound_store_async()); second = None; worker = None
    second_entered = asyncio.Event()
    async def another():
        second_entered.set()
        return await outbound._get_outbound_store_async()
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        worker = getattr(outbound, "_store_lookup", None)
        second = asyncio.create_task(another()); await asyncio.wait_for(second_entered.wait(), timeout=3)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), timeout=3)
        assert len(calls) == 1 and all(isinstance(value, RuntimeError) for value in results)
        assert await outbound._get_outbound_store_async() is result
        assert len(calls) == 2
    finally:
        release.set()
        worker = worker or getattr(outbound, "_store_lookup", None)
        try:
            if worker is not None:
                await asyncio.wait_for(asyncio.shield(asyncio.gather(worker, return_exceptions=True)), timeout=5)
        finally:
            for task in [first, *([second] if second else [])]:
                if not task.done(): task.cancel()
            await asyncio.wait_for(asyncio.gather(first, *([second] if second else []), return_exceptions=True), timeout=5)

@pytest.mark.asyncio
async def test_configured_disabled_store_is_shared_without_initialization(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    path = tmp_path / "disabled.db"
    store = module.OutboundStore(str(path))
    monkeypatch.setattr(module, "_outbound_store", store)
    monkeypatch.setattr(outbound, "_store_lookup", None, raising=False)
    stores = await asyncio.gather(*(outbound._get_outbound_store_async() for _ in range(4)))
    assert all(value is store for value in stores)
    assert not store._initialized and not store._enabled and not path.exists()
