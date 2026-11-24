"""Synthetic call fixtures. All data sources, including engine logs, stay local."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from assistant.tools import calls
from assistant.dispatcher import ToolError, call_tool
from assistant.registry import REGISTRY
from src.core.call_history import CallHistoryStore, CallRecord

NOW = datetime.now(timezone.utc)
NUMBER = "+12025550143"
PRIVATE = "unshared synthetic annotation"


def grants(*names):
    return SimpleNamespace(has=lambda name: name in names)


READ = grants("calls.read")
CONTENT = grants("calls.read", "calls.content")
CONFIG = grants("calls.read", "config.read")


@pytest_asyncio.fixture
async def history(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    monkeypatch.setenv("AAVA_EXPORT_ENABLED", "false")
    store = CallHistoryStore(str(tmp_path / "fixture.db"))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    for call_id, hours, agent, outcome, duration in [
        ("old", 50, "desk", "completed", 100), ("good", 5, "desk", "completed", 20),
        ("other-agent", 4, "other", "completed", 59), ("transfer", 3, "desk", "transferred", 30),
        ("latest", 2, "desk", "error", 10),
    ]:
        start = NOW - timedelta(hours=hours)
        if call_id == "good":
            start = start.astimezone(timezone(timedelta(hours=9)))
        record = CallRecord(
            call_id=call_id, start_time=start, end_time=start + timedelta(seconds=duration),
            context_name=agent, routing_method="ai_agent", provider_name="fixture", outcome=outcome,
            duration_seconds=duration, caller_number=NUMBER if call_id == "latest" else "unknown",
            caller_name=PRIVATE, called_number="private destination", error_message=PRIVATE,
            conversation_history=[{"role": "user", "content": "fixture question", "metadata": PRIVATE},
                                  {"role": "assistant", "content": "fixture answer"},
                                  {"role": "system", "content": PRIVATE}],
            call_metadata={"custom": PRIVATE}, external_metadata={"private": PRIVATE},
            diagnostics_snapshot={"private": PRIVATE}, tool_calls=[{"name": "fixture", "args": PRIVATE}],
        )
        assert await store.save(record, turns=[{"turn_index": 0, "stack": "fixture",
                                                "total_ms": 200 if call_id == "latest" else 300}])
    return store


@pytest.mark.parametrize(("name", "capability"), [
    ("list_calls", "calls.read"), ("call_stats", "calls.read"), ("list_active_calls", "calls.read"),
    ("get_call", "calls.read"), ("get_call_stages", "calls.read"), ("compare_calls", "calls.read"),
    ("get_call_logs", "calls.content"), ("latency_by_stack", "calls.read"),
])
def test_capability(name, capability):
    assert REGISTRY[name].capability == capability


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args"), [
    ("list_calls", {"limit": 51}), ("list_calls", {"since": NOW.isoformat(),
                                                   "until": (NOW - timedelta(days=1)).isoformat()}),
    ("list_calls", {"caller_contains": "%"}), ("list_calls", {"unexpected": True}),
    ("get_call_logs", {"call_id": "latest", "limit": 201}),
    ("call_stats", {"window_hours": 721}), ("latency_by_stack", {"window_hours": 0}),
])
async def test_bounds(name, args):
    with pytest.raises(ToolError, match="invalid_args|bad_args"):
        await call_tool(CONTENT, name, args)


@pytest.mark.asyncio
async def test_filters_executed_before_limit_and_custom_data_projected_out(history):
    result = await call_tool(READ, "list_calls", {"agent": "desk", "limit": 2, "outcome": "completed",
                                                  "since": (NOW - timedelta(hours=6)).isoformat(),
                                                  "until": (NOW - timedelta(hours=4)).isoformat()})
    assert [row["call_id"] for row in result["calls"]] == ["good"]
    latest = await call_tool(READ, "list_calls", {"agent": "desk", "limit": 1})
    row = latest["calls"][0]
    assert row["call_id"] == "latest"
    assert row["caller_number"].endswith("0143")
    assert NUMBER not in str(row) and PRIVATE not in str(row)
    assert "private destination" not in str(row) and "conversation_history" not in row


@pytest.mark.asyncio
async def test_caller_search_requires_content_before_touching_store(history, monkeypatch):
    with monkeypatch.context() as scoped:
        source = AsyncMock(side_effect=AssertionError("unauthorized access"))
        scoped.setattr(calls, "get_call_history_store_async", source)
        with pytest.raises(ToolError, match="forbidden"):
            await call_tool(READ, "list_calls", {"caller_contains": "555"})
        source.assert_not_awaited()
    result = await call_tool(CONTENT, "list_calls", {"caller_contains": "0143"})
    assert [row["call_id"] for row in result["calls"]] == ["latest"]


@pytest.mark.asyncio
async def test_stats_and_latency_use_actual_window(history):
    import sqlite3
    with sqlite3.connect(history._db_path) as db:
        db.execute("UPDATE call_records SET diagnostics_snapshot=? WHERE call_id='good'", (
            json.dumps({"stage_events":{"v":1,"events":{"caller_answered":{"source":"asterisk","at_ms":0}}}}),))
    by_agent = await call_tool(READ, "call_stats", {"agent": "desk", "window_hours": 6})
    assert by_agent == {"window_hours": 6, "total": 3, "completed": 1, "transferred": 1,
                        "failed": 1, "avg_duration_seconds": 20.0, "answered": 1, "answer_unknown": 2}
    assert (await call_tool(READ, "call_stats", {"agent": "missing"}))["total"] == 0
    latency = await call_tool(READ, "latency_by_stack", {"window_hours": 4})
    assert latency["window_hours"] == 4
    assert latency["stacks"] == [{"stack": "fixture", "samples": 2, "median_ms": 250, "p95_ms": 295}]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["get_call", "get_call_stages", "compare_calls", "get_call_logs"])
async def test_missing_is_typed(history, name):
    assert (await call_tool(CONTENT, name, {"call_id": "absent"}))["found"] is False


@pytest.mark.asyncio
async def test_detail_and_stages_preserve_only_granted_data(history):
    basic = await call_tool(READ, "get_call", {"call_id": "latest"})
    assert basic["found"] and "conversation_history" not in basic["call"]
    privileged = (await call_tool(CONTENT, "get_call", {"call_id": "latest"}))["call"]
    assert privileged["caller_number"] == NUMBER
    assert privileged["conversation_history"] == [{"role": "user", "content": "fixture question", "at_ms": None},
                                                   {"role": "assistant", "content": "fixture answer", "at_ms": None}]
    stages = await call_tool(READ, "get_call_stages", {"call_id": "latest"})
    assert stages["found"] and stages["stages"][0]["name"] == "reached"
    assert stages["explain"]["legacy"] and stages["explain"]["not_observed"]
    assert PRIVATE not in str([basic, privileged, stages])


@pytest.mark.asyncio
async def test_compare_projects_both_records_and_scopes_revisions(history, monkeypatch):
    accesses = []
    class Revisions:
        def __init__(self, *, read_only):
            assert read_only is True

        def committed_between(self, earlier, later, agent):
            accesses.append((earlier, later, agent))
            return [SimpleNamespace(rev=3, ts=NOW.isoformat(), summary=PRIVATE, changes=[{"before": PRIVATE}])]
    monkeypatch.setattr(calls, "RevisionStore", Revisions)
    selected = await call_tool(READ, "compare_calls", {"call_id": "latest"})
    assert selected["basis"] == "legacy record" and selected["other_call_id"] == "good"
    assert selected["revisions_between"] == [] and not accesses
    assert {"field": "outcome", "this": "error", "other": "completed"} in selected["differences"]
    explicit = await call_tool(CONFIG, "compare_calls", {"call_id": "good", "other": "latest"})
    assert explicit["found"] and explicit["other_call_id"] == "latest"
    assert explicit["revisions_between"] == [{"rev": 3, "ts": NOW.isoformat()}]
    assert accesses[0][0] < accesses[0][1] and accesses[0][2] == "desk"
    assert PRIVATE not in str([selected, explicit])
    assert not (await call_tool(READ, "compare_calls", {"call_id": "good", "other": "absent"}))["found"]


@pytest.mark.asyncio
async def test_active_projects_only_engine_session_shape(monkeypatch):
    monkeypatch.setattr(calls, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value={
        "active_calls": 1, "sessions": [{"call_id": "current", "context": "desk", "provider": "fixture",
            "status": "active", "caller_name": PRIVATE, "private_nested": {"body": PRIVATE}}]}))
    result = await call_tool(READ, "list_active_calls", {})
    assert result["available"] and result["active_calls"] == 1
    assert result["sessions"][0]["call_id"] == "current" and PRIVATE not in str(result)
    monkeypatch.setattr(calls, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value=None))
    assert not (await call_tool(READ, "list_active_calls", {}))["available"]


@pytest.mark.asyncio
async def test_logs_scope_by_owned_ids_and_never_include_raw_payloads(history, monkeypatch):
    lines = [{"event": "begin", "call_id": "latest", "channel_id": "leg", "bridge_id": "bridge"},
             {"event": "owned channel", "channel_id": "leg", "debug_payload": PRIVATE},
             {"event": "owned bridge", "bridge_id": "bridge"},
             {"event": PRIVATE, "call_id": "other", "bridge_id": "bridge"},
             {"event": PRIVATE, "call_id": "latest-extra"},
             {"event": "merely mentions latest " + PRIVATE}]
    monkeypatch.setattr(calls, "_read_container_logs_sync",
                        lambda *args, **kwargs: ("\n".join(map(json.dumps, lines)).encode(), "id", "name"))
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(READ, "get_call_logs", {"call_id": "latest"})
    result = await call_tool(CONTENT, "get_call_logs", {"call_id": "latest", "limit": 2})
    assert result["found"] and result["available"] and len(result["events"]) <= 2
    assert "owned channel" in str(result)
    assert PRIVATE not in str(result)


@pytest.mark.asyncio
async def test_inclusive_microsecond_bounds_and_stable_equal_instants(history):
    instant = NOW - timedelta(hours=1)
    for key, shift, offset in [("tie-a", 0, 8), ("tie-z", 0, -7), ("too-early", -1, 12), ("too-late", 1, -12)]:
        ts = (instant + timedelta(microseconds=shift)).astimezone(timezone(timedelta(hours=offset)))
        assert await history.save(CallRecord(id=key, call_id=key, context_name="ties", start_time=ts, end_time=ts))
    result = await call_tool(READ, "list_calls", {"agent": "ties", "since": instant.isoformat(),
                                                  "until": instant.isoformat(), "limit": 2})
    assert [row["call_id"] for row in result["calls"]] == ["tie-z", "tie-a"]


@pytest.mark.asyncio
async def test_future_call_not_in_elapsed_latency_window(history):
    assert await history.save(CallRecord(call_id="future-call", start_time=NOW + timedelta(hours=20), end_time=NOW + timedelta(hours=20)),
                              turns=[{"turn_index": 0, "total_ms": 999, "stack": "future"}])
    result = await call_tool(READ, "latency_by_stack", {"window_hours": 6})
    assert [row["stack"] for row in result["stacks"]] == ["fixture"]


@pytest.mark.asyncio
async def test_log_bridge_correlation_rejects_other_calls_and_scrubs_reflected_fields(history, monkeypatch):
    secret = "generated-private-value"
    lines = [
        {"call_id": "latest", "channel_id": "target-leg", "bridge_id": "target-bridge",
         "event": "provider reports " + secret, "response": {"api_key": secret}},
        {"event": "bridge update", "bridge_id": "target-bridge"},
        {"event": "another call", "call_id": "other", "channel_id": "other-leg"},
        {"event": PRIVATE, "channel_id": "other-leg", "bridge_id": "target-bridge"},
        {"event": {"unexpected": "shape"}},
    ]
    monkeypatch.setattr(calls, "_read_container_logs_sync",
                        lambda *args, **kwargs: ("\n".join(map(json.dumps, lines)).encode(), "id", "name"))
    result = await call_tool(CONTENT, "get_call_logs", {"call_id": "latest"})
    assert len(result["events"]) == 2 and "bridge update" in str(result)
    assert PRIVATE not in str(result) and secret not in str(result)


@pytest.mark.asyncio
async def test_call_detail_drops_reflected_structured_credentials(history):
    secret = "test-generated-detail-private"
    assert await history.save(CallRecord(call_id="private-call", start_time=NOW, end_time=NOW, caller_name="private fixture name",
        conversation_history=[{"role": "user", "content": "operation reports " + secret}],
        tool_calls=[{"params": {"api_key": secret}}]))
    result = await call_tool(CONTENT, "get_call", {"call_id": "private-call"})
    assert "operation reports" in str(result) and secret not in str(result)


@pytest.mark.asyncio
async def test_compare_can_read_calls_without_upgrading_or_creating_revision_history(history, tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    folder = tmp_path / "operator-fixture"
    folder.mkdir()
    monkeypatch.setenv("AGENTS_DB_PATH", str(folder / "agents.db"))
    journal = folder / "config_revisions.db"
    for create_old in (False, True):
        if create_old:
            with closing(sqlite3.connect(journal)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE schema_migrations(version INTEGER)")
                db.execute("INSERT INTO schema_migrations VALUES (5)")
                db.commit()
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        result = await call_tool(CONFIG, "compare_calls", {"call_id": "good", "other": "latest"})
        assert result["found"] and result["revisions_available"] is False and result["revisions_between"] == []
        assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
