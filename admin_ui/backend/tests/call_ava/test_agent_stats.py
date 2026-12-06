"""System phone usage is visible in history but never attributed to a business Agent."""

import sqlite3
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import aiohttp
import pytest
from api import agents
from agents_store import AgentsStore


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True])
async def test_agent_statistics_exclude_system_calls_and_preserve_unclassified_legacy_calls(
    tmp_path, monkeypatch, modern
):
    store = AgentsStore(db_path=str(tmp_path / "agents.db"))
    store.create(display_name="Fixture", provider="local", prompt="ordinary")
    monkeypatch.setattr(agents, "_store", lambda: store)
    db = tmp_path / "history.db"
    monkeypatch.setattr(agents, "CALL_HISTORY_DB", str(db))
    with sqlite3.connect(db) as c:
        c.execute(
            "CREATE TABLE call_records (context_name TEXT, outcome TEXT, start_time TEXT, duration_seconds REAL"
            + (", routing_method TEXT" if modern else "")
            + ")"
        )

        def add(ctx, outcome, when, duration, method):
            values = (ctx, outcome, when, duration, method) if modern else (ctx, outcome, when, duration)
            values = tuple(
                (
                    datetime.now(timezone.utc).strftime("%Y-%m-%d") + "T" + v[-2:] + ":00:00"
                    if isinstance(v, str) and v.startswith("2020-")
                    else v
                )
                for v in values
            )
            c.execute("INSERT INTO call_records VALUES (" + ",".join("?" for _ in values) + ")", values)

        add("Fixture", "completed", "2020-01-01", 10, "ai_agent")
        add(None, "transferred", "2020-01-02", 20, None)
        if modern:
            add("Fixture", "transferred", "2020-01-09", 900, "system_phone")
            add(None, "completed", "2020-01-10", 800, "system_phone")
    reply = MagicMock(status=200)
    reply.json = AsyncMock(
        return_value={"active_calls": 3, **({"active_agent_calls": 2} if modern else {})}
    )
    socket = MagicMock()
    client = MagicMock()
    client.get.return_value.__aenter__.return_value = reply
    socket.__aenter__.return_value = client
    monkeypatch.setattr(aiohttp, "ClientSession", lambda: socket)
    summary = await agents.summary()
    assert (summary["total_routed"], summary["total_transfers"], summary["active_calls"]) == (
        2,
        1,
        2 if modern else 3,
    )
    assert agents.distribution() == [{"context_name": "Fixture", "count": 1}]
    stats = agents.stats_batch()[0]
    assert (stats["calls"], stats["transfers"], stats["avg_duration_seconds"]) == (1, 0, 10.0)
    detail = agents.stats("fixture")
    assert detail["calls_30d"] == 1
    routes = agents.routing_methods()
    assert sum(routes.values()) == 2
