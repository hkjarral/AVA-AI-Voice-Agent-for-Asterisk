"""query_calls, search_logs and query_metrics against local fixtures."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from assistant.dispatcher import ToolError, call_tool, call_tool_envelope
from assistant.tools import primitives
from .conftest import ADMIN, NOW, NUMBERS, SECRET, VIEWER

ALL = {"period": "all"}


@pytest.fixture
def new_york(monkeypatch):
    monkeypatch.setattr(primitives, "_business_tz", lambda: (ZoneInfo("America/New_York"), "America/New_York", False))


@pytest.mark.asyncio
async def test_totals_exclude_system_phone_and_state_their_coverage(site, new_york):
    result = await call_tool(ADMIN, "query_calls", {**ALL, "metrics": ["count", "duration"]})
    assert result["status"] == "ok" and result["totals"]["calls"] == 3
    assert result["totals"]["duration_avg_s"] == 31.0
    coverage = result["coverage"]
    assert coverage["scanned"] == 3 and coverage["matched"] == 3 and coverage["complete"] is True
    assert coverage["denominator"] == 3 and coverage["tz"] == "America/New_York" and coverage["tz_fallback"] is False
    assert coverage["period_resolved"] == {"label": "all", "start": None, "end": None}
    assert coverage["trunk_unknown"] == 2


@pytest.mark.asyncio
async def test_agent_aliases_trunks_and_groups(site):
    by_agent = await call_tool(ADMIN, "query_calls", {**ALL, "group_by": "agent"})
    assert [(g["group"], g["calls"]) for g in by_agent["groups"]] == [("desk", 3)]  # "Front Desk" is desk's name.
    named = await call_tool(ADMIN, "query_calls", {**ALL, "agent": "Front Desk"})
    assert named["totals"]["calls"] == 3
    by_trunk = await call_tool(ADMIN, "query_calls", {**ALL, "group_by": "trunk"})
    assert {g["group"]: g["calls"] for g in by_trunk["groups"]} == {"unknown": 2, "fixture-trunk": 1}
    unknown = await call_tool(ADMIN, "query_calls", {**ALL, "agent": "context:Elsewhere"})
    assert unknown["totals"]["calls"] == 0


@pytest.mark.asyncio
async def test_turn_latency_weights_each_turn_and_abandonment_has_a_denominator(site):
    result = await call_tool(ADMIN, "query_calls", {**ALL, "metrics": ["latency", "abandoned"]})
    totals = result["totals"]
    assert (totals["latency_p50_ms"], totals["latency_p95_ms"], totals["latency_turns"]) == (200.0, 300.0, 9)
    assert totals["abandoned"] == 1 and totals["abandon_rate"] == round(1 / 3, 4)
    assert result["coverage"]["denominator"] == 3 and result["coverage"]["calls_without_turns"] == 0


@pytest.mark.asyncio
async def test_failing_stage_is_refused_above_the_cap(site, monkeypatch):
    ok = await call_tool(ADMIN, "query_calls", {**ALL, "metrics": ["failing_stage"]})
    assert sum(ok["totals"]["failing_stages"].values()) == 3 and ok["refused"] == {}
    monkeypatch.setattr(primitives, "STAGE_CAP", 2)
    refused = await call_tool(ADMIN, "query_calls", {**ALL, "metrics": ["failing_stage"]})
    assert "failing_stages" not in refused["totals"] or refused["totals"]["failing_stages"] is None
    assert "Narrow the period" in refused["refused"]["failing_stage"]


@pytest.mark.asyncio
async def test_a_timed_out_scan_is_partial_and_its_connection_is_closed(site, monkeypatch):
    monkeypatch.setattr(primitives, "DEADLINE_S", -1)
    result = await call_tool(ADMIN, "query_calls", ALL)
    assert result["status"] == "ok" and result["coverage"]["complete"] is False
    assert primitives._POOL._idle.qsize() == 0


@pytest.mark.asyncio
async def test_the_queue_is_bounded(site, monkeypatch):
    monkeypatch.setitem(primitives._INFLIGHT, "scans", primitives.WORKERS + primitives.QUEUED)
    busy = await call_tool(ADMIN, "query_calls", ALL)
    assert busy["status"] == "busy" and busy["totals"] is None and busy["coverage"] is None


@pytest.mark.asyncio
async def test_caller_filters_and_fields_need_call_content_and_add_taint(site):
    for args in ({"caller_contains": "0142"}, {"include_calls": True, "include_caller": True}):
        with pytest.raises(ToolError, match="forbidden"):
            await call_tool(VIEWER, "query_calls", {**ALL, **args})
    found = await call_tool(ADMIN, "query_calls", {**ALL, "caller_contains": "0142", "include_calls": True})
    assert [row["call_id"] for row in found["calls"]] == ["call-b"] and "caller_number" not in found["calls"][0]
    envelope = await call_tool_envelope(ADMIN, "query_calls", {**ALL, "include_calls": True, "include_caller": True})
    assert envelope["taint_added"] is True and envelope["result"]["calls"][0]["caller_number"] in NUMBERS
    plain = await call_tool_envelope(VIEWER, "query_calls", {**ALL, "include_calls": True})
    assert plain["taint_added"] is False and "caller_number" not in json.dumps(plain["result"])


@pytest.mark.asyncio
async def test_viewers_filter_by_public_labels_only(site):
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(VIEWER, "query_calls", {**ALL, "provider": "private label 202-555-0141"})
    assert (await call_tool(VIEWER, "query_calls", {**ALL, "provider": "openai_realtime"}))["totals"]["calls"] == 3


@pytest.mark.asyncio
async def test_a_missing_history_is_unavailable(site, monkeypatch, tmp_path):
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "absent.db"))
    assert (await call_tool(ADMIN, "query_calls", ALL))["status"] == "unavailable"


def test_periods_resolve_in_the_business_time_zone():
    tz = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 2, 3, 30, tzinfo=timezone.utc)  # Sunday 1 Nov, 22:30 in New York.

    def resolve(period):
        _, start, end = primitives.resolve_period(primitives.QueryCallsArgs(period=period), tz, now)
        return start and start.isoformat(), end and end.isoformat()
    assert resolve("today") == ("2026-11-01T00:00:00-04:00", None)
    assert resolve("yesterday") == ("2026-10-31T00:00:00-04:00", "2026-11-01T00:00:00-04:00")
    assert resolve("this_week") == ("2026-10-26T00:00:00-04:00", None)
    assert resolve("last_month") == ("2026-10-01T00:00:00-04:00", "2026-11-01T00:00:00-04:00")
    with pytest.raises(ValueError):
        primitives.QueryCallsArgs(period="today", **{"from": now})


def _logs(monkeypatch, lines):
    from api import logs
    raw = "\n".join(json.dumps(line) for line in lines).encode()
    monkeypatch.setattr(logs, "_read_container_logs_sync", lambda *a, **k: (raw, "id", "ai_engine"))


LINES = [
    {"timestamp": NOW.isoformat(), "level": "error", "event": "Caller said call me at 202-555-0143",
     "logger": "src.providers.openai", "call_id": "call-a", "provider": "openai_realtime", "stage": "stt",
     "error_class": "timeout", "api_key": SECRET},
    {"timestamp": NOW.isoformat(), "level": "info", "event": "Session ready", "logger": "src.engine", "call_id": "call-b"},
]


@pytest.mark.asyncio
async def test_diagnostic_logs_omit_message_text_and_match_projected_fields_only(site, monkeypatch):
    _logs(monkeypatch, LINES)
    result = await call_tool(VIEWER, "search_logs", {"levels": ["error"]})
    event = result["events"][0]
    assert "message" not in event and event["error_class"] == "timeout" and event["stage"] == "stt"
    text = json.dumps(result)
    assert "555-0143" not in text and SECRET not in text and "Caller said" not in text
    assert (await call_tool(VIEWER, "search_logs", {"q": "Caller said"}))["matched"] == 0
    assert (await call_tool(VIEWER, "search_logs", {"q": "src.engine"}))["matched"] == 1
    assert (await call_tool(VIEWER, "search_logs", {"call_id": "call-a"}))["matched"] == 1


@pytest.mark.asyncio
async def test_full_logs_need_call_content_in_a_direct_conversation(site, monkeypatch):
    from services import chat_authority
    monkeypatch.setattr(chat_authority, "current", lambda principal: True)
    _logs(monkeypatch, LINES)
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(VIEWER, "search_logs", {"projection": "full"})
    group = SimpleNamespace(kind="service", audience="call_content", has=lambda name: True, is_admin=False)
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(group, "search_logs", {"projection": "full"})
    counts = SimpleNamespace(kind="service", audience="counts", has=lambda name: True, is_admin=False)
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(counts, "search_logs", {})
    envelope = await call_tool_envelope(ADMIN, "search_logs", {"projection": "full", "q": "caller said"})
    assert envelope["taint_added"] is True
    assert envelope["result"]["events"][0]["message"].startswith("Caller said")
    assert SECRET not in json.dumps(envelope)


@pytest.mark.asyncio
async def test_metrics_read_the_allowlist_through_the_source_interface(monkeypatch):
    monkeypatch.setattr(primitives, "metrics_source", lambda: None)
    assert (await call_tool(ADMIN, "query_metrics", {"names": ["ai_agent_vad_confidence"]}))["available"] is False
    source = primitives.InMemoryMetricsSource([
        {"metric": "ai_agent_turn_response_seconds", "labels": {"provider": "openai_realtime", "pipeline": "202-555-0141"},
         "current": 0.8, "delta": 0.1, "samples": 12, "stale": False}])
    monkeypatch.setattr(primitives, "metrics_source", lambda: source)
    result = await call_tool(VIEWER, "query_metrics", {"names": ["ai_agent_turn_response_seconds", "ai_agent_unknown_x"]})
    assert result["available"] is True and result["refused"] == ["ai_agent_unknown_x"]
    assert "ai_agent_turn_response_seconds" in result["allowlist"]
    assert result["series"][0]["labels"] == {"provider": "openai_realtime", "pipeline": "unknown"}
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(ADMIN, "query_metrics", {"names": ["process_cpu_seconds_total"]})
