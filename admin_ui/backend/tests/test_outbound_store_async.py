"""Admin store initialization is blocking work, not request-loop work."""
import asyncio
import sqlite3
import threading
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api import outbound
import src.core.outbound_store as module


def legacy_database(path):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        for statement in module.OutboundStore._CREATE_TABLES_SQL:
            conn.execute(statement.replace("            agent_routing_method TEXT,\n", ""))
        from src.core.oneshot_jobs import create_tables
        create_tables(conn)
        now = "2026-01-01T00:00:00+00:00"
        conn.execute("INSERT INTO outbound_campaigns (id,name,created_at_utc,updated_at_utc) VALUES ('camp','Fixture',?,?)", (now,now))


@pytest.mark.asyncio
async def test_locked_cached_retry_keeps_unrelated_admin_request_responsive(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(module, "_SCHEMA_INIT_ATTEMPTS", 3)
    monkeypatch.setattr(module, "_SCHEMA_INIT_BUSY_TIMEOUT_MS", 20)
    monkeypatch.setattr(module, "_SCHEMA_INIT_RETRY_DELAY_SECONDS", 0)
    path = str(tmp_path / "locked.db")
    legacy_database(path)
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    store = module.OutboundStore(db_path=path)
    assert not store._enabled and not store._initialized
    monkeypatch.setattr(module, "_outbound_store", store)
    loop_thread = threading.get_ident()
    locked_retry = threading.Event()
    probe_ran = threading.Event()
    lookup_finished = threading.Event()
    schema_threads = []
    original_schema = store._ensure_schema_sync
    original_get = module.get_outbound_store

    def observe_schema(conn):
        schema_threads.append(threading.get_ident())
        try:
            return original_schema(conn)
        except sqlite3.OperationalError:
            locked_retry.set()
            raise

    def observed_get():
        try:
            result = original_get()
            # Hold the lookup's response publication until the unrelated route
            # executes. This removes timing thresholds from the responsiveness
            # assertion; the real SQLite lock has already been encountered.
            probe_ran.wait(2)
            return result
        finally:
            lookup_finished.set()

    monkeypatch.setattr(store, "_ensure_schema_sync", observe_schema)
    monkeypatch.setattr(module, "get_outbound_store", observed_get)
    app = FastAPI()
    app.include_router(outbound.router)

    @app.get("/unrelated-probe")
    async def probe():
        completed = lookup_finished.is_set()
        probe_ran.set()
        return {"lookup_finished": completed}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        request = asyncio.create_task(client.get("/outbound/campaigns"))
        try:
            assert await asyncio.to_thread(locked_retry.wait, 3)
            response = await client.get("/unrelated-probe")
            assert response.status_code == 200
            assert response.json() == {"lookup_finished": False}
            assert schema_threads and all(ident != loop_thread for ident in schema_threads)
        finally:
            writer.rollback()
            writer.close()
            probe_ran.set()
            result = await request
        assert result.status_code == 200
    # An exhausted request remains retryable, with the same owner after release.
    recovered = await asyncio.to_thread(original_get)
    assert recovered is store and store._initialized and store._enabled
    assert len(await store.list_campaigns()) == 1


@pytest.mark.asyncio
async def test_parallel_first_admin_lookup_publishes_one_store(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setattr(module, "_outbound_store", None)
    original_class = module.OutboundStore
    original_get = module.get_outbound_store
    first_constructor = threading.Event()
    second_constructor = threading.Event()
    second_lookup = threading.Event()
    release = threading.Event()
    count_lock = threading.Lock()
    constructed, returned, lookups = [], [], []
    path = str(tmp_path / "first.db")

    class TrackedStore(original_class):
        def __init__(self):
            with count_lock:
                constructed.append(self)
                index = len(constructed)
            if index == 1:
                first_constructor.set()
                assert release.wait(3)
            else:
                second_constructor.set()
            super().__init__(db_path=path)

    def observed_get():
        with count_lock:
            lookups.append(True)
            if len(lookups) == 2:
                second_lookup.set()
        value = original_get()
        returned.append(value)
        return value

    monkeypatch.setattr(module, "OutboundStore", TrackedStore)
    monkeypatch.setattr(module, "get_outbound_store", observed_get)
    app = FastAPI()
    app.include_router(outbound.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture.invalid") as client:
        first = asyncio.create_task(client.get("/outbound/campaigns"))
        joined = second = lookup = None
        try:
            assert await asyncio.to_thread(first_constructor.wait, 2)
            lookup = outbound._store_lookup
            # A concurrent request joins the in-flight lookup instead of taking
            # another executor worker; a direct worker lookup still races the
            # factory and must not construct a second store.
            joined = asyncio.create_task(client.get("/outbound/campaigns"))
            second = asyncio.create_task(asyncio.to_thread(outbound._get_outbound_store))
            assert await asyncio.to_thread(second_lookup.wait, 2)
            duplicate = await asyncio.to_thread(second_constructor.wait, 0.05)
        finally:
            release.set()
            pending = [task for task in (joined, second) if task is not None]
            lookup = lookup or outbound._store_lookup
            try:
                if lookup is not None:
                    await asyncio.wait_for(asyncio.shield(asyncio.gather(lookup, return_exceptions=True)), 5)
                responses = await asyncio.wait_for(asyncio.gather(first, *pending), 5)
            finally:
                for task in (first, *pending):
                    if not task.done():
                        task.cancel()
                await asyncio.wait_for(asyncio.gather(first, *pending, return_exceptions=True), 5)
        assert not duplicate and len(constructed) == 1
        assert len(returned) == 2 and returned[0] is returned[1] is module._outbound_store
        assert responses[-1] is module._outbound_store
        assert all(response.status_code == 200 for response in responses[:-1])


@pytest.mark.asyncio
async def test_admin_worker_respects_configured_disabled_store(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "false")
    path = tmp_path / "disabled.db"
    store = module.OutboundStore(db_path=str(path))
    monkeypatch.setattr(module, "_outbound_store", store)
    assert await outbound._get_outbound_store_async() is store
    assert not store._enabled and not store._initialized and not path.exists()


@pytest.mark.asyncio
async def test_concurrent_admin_lookups_share_one_executor_worker(monkeypatch):
    calls, entered, release = [], threading.Event(), threading.Event()
    store = object()
    lookup = None

    def blocked_lookup():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(3)
        return store

    monkeypatch.setattr(outbound, "_get_outbound_store", blocked_lookup)
    monkeypatch.setattr(outbound, "_store_lookup", None)
    waiters = [asyncio.create_task(outbound._get_outbound_store_async()) for _ in range(5)]
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        lookup = outbound._store_lookup
        await asyncio.sleep(0.05)
        waiters[0].cancel()
        await asyncio.sleep(0)
        assert len(calls) == 1
    finally:
        release.set()
        lookup = lookup or outbound._store_lookup
        try:
            if lookup is not None:
                await asyncio.wait_for(asyncio.shield(asyncio.gather(lookup, return_exceptions=True)), 5)
            results = await asyncio.wait_for(asyncio.gather(*waiters, return_exceptions=True), 5)
        finally:
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
            await asyncio.wait_for(asyncio.gather(*waiters, return_exceptions=True), 5)
    assert isinstance(results[0], asyncio.CancelledError)
    assert all(result is store for result in results[1:])
    assert len(calls) == 1 and outbound._store_lookup is None
    # A settled lookup is not cached: the next request reads the store again.
    assert await outbound._get_outbound_store_async() is store and len(calls) == 2
