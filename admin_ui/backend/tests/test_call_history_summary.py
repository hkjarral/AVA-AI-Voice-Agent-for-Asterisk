"""Call history page aggregates (B6): summary, list additions, details and note search.

Synthetic SQLite only: ~60 generated calls across 40 days plus one older call.
"""
import logging
import sqlite3
import statistics
from datetime import datetime, timedelta, timezone

import pytest
from admin_session_fixture import authorize_admin
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import calls

NOW = datetime(2026, 11, 26, 12, 30, tzinfo=timezone.utc)
SYNTHETIC_NUMBER = "+15550100999"


def _outcome(i):
    return {0: "transferred", 1: "abandoned", 2: "no_input_timeout", 3: "error", 4: "custom"}.get(i % 10, "completed")


def _bucket(i):
    return {"transferred": "transferred", "abandoned": "abandoned", "no_input_timeout": "no_response",
            "error": "failed", "custom": "other"}.get(_outcome(i), "completed")


def _latencies(i):
    return [100 * k for k in range(1, i % 4 + 2)] if i % 4 else []


def _tools(i):
    ok = lambda name, n: {"name": name, "tool_call_id": f"t{i}-{n}", "status": "success",
                          "params": {"date": "2026-11-28"}, "result": {"status": "success"}}
    bad = lambda name, n: {"name": name, "tool_call_id": f"t{i}-{n}", "status": "failure",
                           "params": {}, "result": {"status": "error"}, "error": "unavailable"}
    return {0: [ok("google_calendar", 0), ok("hangup_call", 1)],
            1: [bad("transfer_call", 0)],
            2: [bad("google_calendar", 0), ok("send_email", 1), ok("send_email", 2)],
            3: [ok("hangup_call", 0), ok("hangup_call", 1)]}.get(i % 5, [])


def _snapshot(i):
    side = {0: ("ava", "engine"), 1: ("remote", "asterisk")}.get(i % 3)
    if side is None:
        return {}
    return {"stage_events": {"v": 1, "events": {"session_registered": {"source": "engine", "at_ms": 0}},
                             "tools": [], "transfer": None,
                             "hangup": {"side": side[0], "cause": "16", "source": side[1], "at_ms": 5000}}}


# Offsets in hours; 48-95 h is a deliberate gap so 7d has empty days.
INDEXES = [i for i in range(62) if not 48 <= 16 * i < 96]


def _start(i):
    return NOW - timedelta(hours=16 * i, minutes=5)


@pytest.fixture
def api(tmp_path, monkeypatch):
    from src.core.call_history import CallHistoryStore, CallRecord
    import asyncio

    store = CallHistoryStore(str(tmp_path / "calls.db"))
    records = {}

    async def seed():
        for i in INDEXES:
            start = _start(i)
            lat = _latencies(i)
            row = CallRecord(
                call_id=f"syn-{i}", caller_number=SYNTHETIC_NUMBER, caller_name="Synthetic Caller" if i % 2 else None,
                start_time=start, end_time=start + timedelta(seconds=60 + i), duration_seconds=60 + i,
                provider_name="local", pipeline_name="local_hybrid" if i % 2 else None,
                context_name="sales" if i % 2 else "support", routing_method="ai_agent",
                outcome=_outcome(i), total_turns=len(lat), barge_in_count=i % 3,
                avg_turn_latency_ms=sum(lat) / len(lat) if lat else 0.0,
                conversation_history=[{"role": "user", "content": "I need a refund" if i == 13 else "hello"}] if i % 7 else [],
                tool_calls=_tools(i), diagnostics_snapshot=_snapshot(i))
            assert await store.save(row, turns=[{"turn_index": n, "total_ms": v, "stack": "s"} for n, v in enumerate(lat)])
            records[i] = row
        old = CallRecord(call_id="syn-ancient", start_time=NOW - timedelta(days=400),
                         end_time=NOW - timedelta(days=400), context_name="support", routing_method="ai_agent")
        assert await store.save(old)
        records["ancient"] = old

    asyncio.run(seed())
    with sqlite3.connect(tmp_path / "calls.db") as db:
        db.execute("INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,kind,origin)"
                   " VALUES('n1',?,'op','Operator','Caller asked about a REFUND callback',1,0,?,?,1,'call_back','operator')",
                   (records[15].id, _start(15).isoformat(), _start(15).isoformat()))
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    (recordings / "syn-7.wav").write_bytes(b"R" * 200)
    monkeypatch.setattr(calls, "_RECORDING_BASE", recordings)
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    monkeypatch.setattr(calls, "_agent_name_map", lambda: {})
    monkeypatch.setattr(calls, "_utcnow", lambda: NOW)
    app = FastAPI()
    authorize_admin(app)
    app.include_router(calls.router, prefix="/api")
    return TestClient(app), records


def _in_window(start):
    return [i for i in INDEXES if _start(i) >= start]


@pytest.mark.parametrize("period,days", [("7d", 7), ("15d", 15), ("30d", 30)])
def test_daily_buckets_include_empty_days_and_sum_to_total(api, period, days):
    client, _ = api
    body = client.get("/api/calls/summary", params={"period": period}).json()
    first = datetime(2026, 11, 26, tzinfo=timezone.utc) - timedelta(days=days - 1)
    assert body["period"] == period and body["total"]["bucket"] == "day"
    buckets = body["total"]["buckets"]
    assert [b["start"] for b in buckets] == [(first + timedelta(days=n)).isoformat() for n in range(days)]
    expected = [sum(1 for i in INDEXES if first + timedelta(days=n) <= _start(i) < first + timedelta(days=n + 1))
                for n in range(days)]
    assert [b["count"] for b in buckets] == expected
    assert 0 in expected  # the 48-95 h gap leaves empty days
    assert body["total"]["count"] == sum(expected) == len(_in_window(first))


def test_hourly_buckets_for_24h(api):
    client, _ = api
    body = client.get("/api/calls/summary", params={"period": "24h"}).json()
    first = datetime(2026, 11, 25, 13, tzinfo=timezone.utc)
    assert body["total"]["bucket"] == "hour" and len(body["total"]["buckets"]) == 24
    assert body["total"]["buckets"][0]["start"] == first.isoformat()
    assert body["total"]["count"] == 2 == sum(b["count"] for b in body["total"]["buckets"])
    assert sum(1 for b in body["total"]["buckets"] if b["count"] == 0) == 22


def test_all_period_uses_weekly_buckets_capped_at_52(api):
    client, _ = api
    body = client.get("/api/calls/summary").json()
    assert body["period"] == "all" and body["total"]["bucket"] == "week"
    buckets = body["total"]["buckets"]
    assert len(buckets) == 52
    assert buckets[-1]["start"] == datetime(2026, 11, 23, tzinfo=timezone.utc).isoformat()
    assert all(datetime.fromisoformat(b["start"]).weekday() == 0 for b in buckets)
    assert body["total"]["count"] == len(INDEXES) + 1  # the 400-day-old call counts, outside the buckets
    assert sum(b["count"] for b in buckets) == len(INDEXES)


def test_outcome_totals_use_dashboard_taxonomy_with_other(api):
    client, _ = api
    outcomes = client.get("/api/calls/summary").json()["outcomes"]
    expected = dict.fromkeys(("completed", "transferred", "abandoned", "no_response", "failed", "other"), 0)
    for i in INDEXES:
        expected[_bucket(i)] += 1
    expected["completed"] += 1  # ancient call
    assert outcomes == expected


def test_hangup_split_counts_unknowns(api):
    client, _ = api
    quality = client.get("/api/calls/summary").json()["quality"]
    assert quality["agent_hangups"] == sum(1 for i in INDEXES if i % 3 == 0)
    assert quality["caller_hangups"] == sum(1 for i in INDEXES if i % 3 == 1)
    assert quality["unknown_hangups"] == sum(1 for i in INDEXES if i % 3 == 2) + 1


def test_medians_exclude_unmeasured_calls(api):
    client, _ = api
    quality = client.get("/api/calls/summary").json()["quality"]
    measured = [i for i in INDEXES if _latencies(i)]
    assert quality["measured_calls"] == len(measured) < len(INDEXES)
    assert quality["median_turns"] == statistics.median(len(_latencies(i)) for i in measured)
    assert quality["median_latency_ms"] == statistics.median(statistics.median(_latencies(i)) for i in measured)
    assert quality["median_interruptions"] == statistics.median([i % 3 for i in INDEXES] + [0])


def test_top_three_tools_exclude_hangup_call(api):
    client, _ = api
    tools = client.get("/api/calls/summary").json()["tools"]
    assert tools["excluded"] == ["hangup_call"]
    assert tools["top"] == [
        {"name": "google_calendar", "count": sum(1 for i in INDEXES if i % 5 in (0, 2)),
         "ok": sum(1 for i in INDEXES if i % 5 == 0), "failed": sum(1 for i in INDEXES if i % 5 == 2)},
        {"name": "send_email", "count": 2 * sum(1 for i in INDEXES if i % 5 == 2),
         "ok": 2 * sum(1 for i in INDEXES if i % 5 == 2), "failed": 0},
        {"name": "transfer_call", "count": sum(1 for i in INDEXES if i % 5 == 1),
         "ok": 0, "failed": sum(1 for i in INDEXES if i % 5 == 1)},
    ]
    assert tools["calls_with_tools"] == sum(1 for i in INDEXES if i % 5 in (0, 1, 2))


def test_agent_filter_applies_to_every_block(api):
    client, _ = api
    body = client.get("/api/calls/summary", params={"agent": "sales", "period": "30d"}).json()
    first = datetime(2026, 11, 26, tzinfo=timezone.utc) - timedelta(days=29)
    sales = [i for i in _in_window(first) if i % 2]
    assert body["total"]["count"] == len(sales) == sum(b["count"] for b in body["total"]["buckets"])
    assert sum(body["outcomes"].values()) == len(sales)
    q = body["quality"]
    assert q["agent_hangups"] + q["caller_hangups"] + q["unknown_hangups"] == len(sales)
    assert q["measured_calls"] == sum(1 for i in sales if _latencies(i))
    assert body["tools"]["calls_with_tools"] == sum(1 for i in sales if i % 5 in (0, 1, 2))
    assert client.get("/api/calls/summary", params={"agent": "all"}).json()["total"]["count"] == len(INDEXES) + 1


def test_summary_honours_existing_list_filters(api):
    client, _ = api
    body = client.get("/api/calls/summary", params={"outcome": "completed", "transcript_search": "hello"}).json()
    expected = [i for i in INDEXES if _outcome(i) == "completed" and i % 7 and i != 13]
    assert body["total"]["count"] == len(expected)
    assert body["outcomes"]["completed"] == len(expected)


def test_bad_period_is_rejected(api):
    client, _ = api
    assert client.get("/api/calls/summary", params={"period": "today"}).status_code == 422
    assert client.get("/api/calls/summary", params={"period": "90d"}).status_code == 422


def test_list_rows_carry_measures_and_media_flags(api):
    client, records = api
    rows = {r["call_id"]: r for r in client.get("/api/calls", params={"page_size": 100}).json()["calls"]}
    seven, eight, nine = rows["syn-7"], rows["syn-8"], rows["syn-9"]
    assert seven["caller_name"] == "Synthetic Caller" and eight["caller_name"] is None
    assert (seven["ended_by"], rows["syn-6"]["ended_by"], eight["ended_by"]) == ("caller", "agent", "unknown")
    assert seven["turns"] == 4 and seven["median_latency_ms"] == 250 and seven["interruptions"] == 1
    assert eight["turns"] is None and eight["median_latency_ms"] is None
    assert nine["has_transcript"] is True and rows["syn-7"]["has_transcript"] is False
    assert seven["has_recording"] is True and nine["has_recording"] is False
    assert seven["match_in"] == []


def test_transcript_search_matches_notes_and_reports_where(api):
    client, _ = api
    body = client.get("/api/calls", params={"transcript_search": "refund"}).json()
    rows = {r["call_id"]: r["match_in"] for r in body["calls"]}
    assert rows == {"syn-13": ["transcript"], "syn-15": ["notes"]}
    assert body["total"] == 2
    summary = client.get("/api/calls/summary", params={"transcript_search": "refund"}).json()
    assert summary["total"]["count"] == 2
    for key in ("role", "content"):
        # Transcript JSON structure must not become a match; notes still use
        # their own text search and are reported as notes above.
        assert client.get("/api/calls", params={"transcript_search": key}).json()["total"] == 0


def _details(client, records, key):
    resp = client.get(f"/api/calls/{records[key].id}/details")
    assert resp.status_code == 200
    return resp.json()


def test_details_object_with_comparison_available(api):
    client, records = api
    body = _details(client, records, 7)
    assert body["outcome"] == "completed" and body["ended_by"] == "caller"
    assert body["duration_s"] == 67 and body["turns"] == 4 and body["median_latency_ms"] == 250
    assert body["interruptions"] == 1 and body["provider_or_pipeline"] == "local_hybrid"
    prior = [i for i in INDEXES if i > 7 and i % 2 and _outcome(i) == "completed"][:50]
    assert len(prior) >= 10
    measured = [statistics.median(_latencies(i)) for i in prior if _latencies(i)]
    assert body["comparison"] == {
        "available": True, "against": "median of this agent's last 50 completed calls",
        "latency_delta_ms": 250 - statistics.median(measured),
        "turns_delta": 4 - statistics.median(len(_latencies(i)) for i in prior if _latencies(i))}
    assert body["recording"] == {"available": True, "url": f"/api/calls/{records[7].id}/recording/audio", "duration_s": 67}
    assert body["transcript"] == {"available": False, "url": f"/api/calls/{records[7].id}/transcript"}
    stages = [e for e in body["timeline"] if e["kind"] == "stage"]
    assert {"at_ms": 5000, "kind": "stage", "label": "Caller ended the call", "status": "info",
            "duration_ms": None, "tool": None} in stages


def test_details_comparison_unavailable_and_tool_entries(api):
    client, records = api
    oldest_sales = max(i for i in INDEXES if i % 2 and _outcome(i) == "completed")
    assert _details(client, records, oldest_sales)["comparison"] == {
        "available": False, "against": None, "latency_delta_ms": None, "turns_delta": None}
    body = _details(client, records, 7)  # google_calendar failure + two send_email calls
    tools = [e for e in body["timeline"] if e["kind"] == "tool"]
    assert [(e["tool"]["name"], e["status"]) for e in tools] == [
        ("google_calendar", "failed"), ("send_email", "ok"), ("send_email", "ok")]
    assert tools[1]["tool"]["argument"] == "2026-11-28"
    assert tools[1]["tool"]["request"] == {"date": "2026-11-28"} and tools[0]["tool"]["error"] == "unavailable"
    other = _details(client, records, 12)
    assert other["outcome"] == "no_response" and other["recording"]["available"] is False
    assert other["ended_by"] == "agent" and other["turns"] is None
    notes = [e for e in _details(client, records, 15)["timeline"] if e["kind"] == "note"]
    assert notes == [{"at_ms": 0, "kind": "note", "label": "Call back", "status": "info",
                      "duration_ms": None, "tool": None}]
    assert client.get("/api/calls/missing/details").status_code == 404


def test_summary_list_and_details_never_log_caller_numbers(api, caplog):
    client, records = api
    caplog.set_level(logging.DEBUG)
    client.get("/api/calls/summary")
    client.get("/api/calls", params={"transcript_search": "refund"})
    client.get(f"/api/calls/{records[7].id}/details")
    assert SYNTHETIC_NUMBER not in caplog.text and "5550100999" not in caplog.text


@pytest.fixture
def roster(api, tmp_path, monkeypatch):
    from services import dashboard

    with sqlite3.connect(tmp_path / "agents.db") as db:
        db.execute("CREATE TABLE agents(slug TEXT, display_name TEXT, provider TEXT, extra_json TEXT, is_active INTEGER)")
        db.executemany("INSERT INTO agents VALUES(?,?,?,?,?)",
                       [("sales", "Sales", "local", None, 1), ("support", "Support", "missing", None, 1),
                        ("idle", "Idle", "local", None, 1)])
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    config = {"providers": {"local": {"type": "local"}}, "pipelines": {}}
    monkeypatch.setattr(dashboard, "effective_config", lambda: config)
    catalog = dashboard.agent_catalog(dashboard._roster(), config)
    return api[0], {row["slug"]: len(row["issues"]) for row in catalog["rows"]}


def test_by_agent_lists_every_configured_agent_including_zero_calls(roster):
    client, issues = roster
    body = client.get("/api/calls/summary/by-agent", params={"period": "30d"}).json()
    rows = {row["agent"]: row for row in body["agents"]}
    assert body["period"] == "30d" and set(rows) == {"sales", "support", "idle"}
    assert rows["idle"] == {"agent": "idle", "calls": 0, "transfers": 0, "abandoned": 0, "median_duration_s": None,
                            "median_latency_ms": None, "measured_calls": 0, "issues": issues["idle"]}
    assert rows["support"]["issues"] == issues["support"] and issues["support"] > 0


def test_by_agent_applies_period_and_excludes_unmeasured_from_medians(roster):
    client, _ = roster
    first = datetime(2026, 11, 26, tzinfo=timezone.utc) - timedelta(days=29)
    body = client.get("/api/calls/summary/by-agent", params={"period": "30d"}).json()
    sales = [i for i in _in_window(first) if i % 2 == 0]  # support: every fourth call is unmeasured
    row = next(r for r in body["agents"] if r["agent"] == "support")
    measured = [i for i in sales if _latencies(i)]
    assert row["calls"] == len(sales) and row["measured_calls"] == len(measured) < len(sales)
    assert row["transfers"] == sum(1 for i in sales if _outcome(i) == "transferred")
    assert row["abandoned"] == sum(1 for i in sales if _outcome(i) == "abandoned")
    assert row["median_latency_ms"] == statistics.median(statistics.median(_latencies(i)) for i in measured)
    assert row["median_duration_s"] == statistics.median(60 + i for i in sales)
    window = _in_window(first)
    assert body["totals"] == {
        "calls": len(window), "transfers": sum(1 for i in window if _outcome(i) == "transferred"),
        "median_duration_s": statistics.median(60 + i for i in window),
        "median_latency_ms": statistics.median(statistics.median(_latencies(i)) for i in window if _latencies(i))}
    assert client.get("/api/calls/summary/by-agent", params={"period": "1y"}).status_code == 422


def test_by_agent_counts_legacy_context_names_by_slug(api, tmp_path, monkeypatch):
    from src.core.call_history import CallRecord
    from services import dashboard
    import asyncio

    client, _ = api
    store = calls._get_call_history_store()
    with sqlite3.connect(tmp_path / "agents.db") as db:
        db.execute("CREATE TABLE agents(slug TEXT, display_name TEXT, provider TEXT, extra_json TEXT, is_active INTEGER)")
        db.executemany("INSERT INTO agents VALUES(?,?,?,?,?)",
                       [("sales_east", "East Desk", "local", None, 1), ("sales", "Sales", "local", None, 1)])
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setattr(dashboard, "effective_config", lambda: {"providers": {"local": {"type": "local"}}, "pipelines": {}})
    for call_id, context in (("syn-legacy-1", "Sales-East"), ("syn-legacy-2", "East Desk"), ("syn-legacy-3", "sales_east")):
        record = CallRecord(call_id=call_id, start_time=NOW - timedelta(hours=1), end_time=NOW - timedelta(hours=1),
                            duration_seconds=30, context_name=context, routing_method="ai_agent", outcome="completed")
        assert asyncio.run(store.save(record))
    body = client.get("/api/calls/summary/by-agent", params={"period": "24h"}).json()
    rows = {row["agent"]: row for row in body["agents"]}
    assert rows["sales_east"]["calls"] == 3
    assert body["totals"]["calls"] == len(_in_window(NOW - timedelta(hours=24))) + 3


# Probe reproduction: calls exactly on the explicit bounds must count in the list and the summaries alike.
BOUND_DAYS = {"24h": 1, "7d": 7, "15d": 15, "30d": 30}


@pytest.fixture
def bounded(api):
    from src.core.call_history import CallRecord
    import asyncio

    store = calls._get_call_history_store()

    async def seed():
        for n, start in enumerate([NOW, *(NOW - timedelta(days=d) for d in BOUND_DAYS.values())]):
            assert await store.save(CallRecord(
                call_id=f"syn-bound-{n}", start_time=start, end_time=start + timedelta(seconds=30),
                duration_seconds=30, context_name="sales" if n % 2 else "support", routing_method="ai_agent"))

    asyncio.run(seed())
    return api[0]


@pytest.mark.parametrize("agent", [None, "sales"])
@pytest.mark.parametrize("period", ["24h", "7d", "15d", "30d", "all"])
def test_summary_window_matches_the_list_for_identical_bounds(bounded, period, agent):
    params = {} if period == "all" else {"start_date": (NOW - timedelta(days=BOUND_DAYS[period])).isoformat(),
                                         "end_date": NOW.isoformat()}
    listed = bounded.get("/api/calls", params={**params, **({"context_name": agent} if agent else {})}).json()["total"]
    summary = bounded.get("/api/calls/summary", params={**params, "period": period, **({"agent": agent} if agent else {})})
    by_agent = bounded.get("/api/calls/summary/by-agent", params={**params, "period": period,
                                                                 **({"context_name": agent} if agent else {})})
    assert summary.status_code == by_agent.status_code == 200
    assert summary.json()["total"]["count"] == listed == by_agent.json()["totals"]["calls"]
    if period != "all":
        assert listed == sum(1 for i in INDEXES if NOW - timedelta(days=BOUND_DAYS[period]) <= _start(i) <= NOW
                             and (agent is None or i % 2)) + sum(
            1 for n, d in enumerate([0, *BOUND_DAYS.values()]) if d <= BOUND_DAYS[period] and (agent is None or n % 2))


def test_period_without_bounds_still_supplies_the_start(bounded):
    body = bounded.get("/api/calls/summary", params={"period": "7d"}).json()
    assert body["total"]["count"] == sum(body["total"]["buckets"][n]["count"] for n in range(7))


ROW_FIELDS = ("caller_name", "median_latency_ms", "turns", "interruptions", "has_transcript", "has_recording", "ended_by")


@pytest.mark.parametrize("grants,named", [(("calls.read", "calls.content"), True), (("calls.read",), False)])
def test_list_rows_carry_every_contract_field_for_each_user_class(api, grants, named):
    from services.principal import Principal, get_principal

    client, _ = api
    client.app.dependency_overrides[get_principal] = lambda: Principal("user", "fixture", "fixture", frozenset(grants), False)
    body = client.get("/api/calls", params={"page_size": 100})
    assert body.status_code == 200
    rows = {r["call_id"]: r for r in body.json()["calls"]}
    assert all(field in row for row in rows.values() for field in ROW_FIELDS)
    seven, eight = rows["syn-7"], rows["syn-8"]
    assert (seven["turns"], seven["median_latency_ms"], seven["interruptions"]) == (4, 250, 1)
    assert (seven["ended_by"], seven["has_transcript"], seven["has_recording"]) == ("caller", False, True)
    assert eight["caller_name"] is None and eight["median_latency_ms"] is None
    assert seven["caller_name"] == ("Synthetic Caller" if named else "[IDENTITY_REDACTED]")
    assert ("Synthetic Caller" in body.text) is named


@pytest.mark.parametrize("grants,timed", [(("calls.read", "calls.content"), True), (("calls.read",), False)])
def test_transcript_turns_keep_at_ms_only_for_content_access(api, grants, timed):
    import asyncio
    from fastapi import Depends
    from services.principal import Principal, get_principal
    from services.route_policy import enforce
    from src.core.call_history import CallRecord

    row = CallRecord(call_id="syn-timed", start_time=NOW, end_time=NOW + timedelta(seconds=20), context_name="sales",
                     routing_method="ai_agent", conversation_history=[
                         {"role": "user", "content": "hello", "at_ms": 7000}, {"role": "assistant", "content": "hi"}])
    assert asyncio.run(calls._get_call_history_store().save(row))
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(calls.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: Principal("user", "fixture", "fixture", frozenset(grants), False)
    client = TestClient(app)
    detail = client.get(f"/api/calls/{row.id}")
    transcript = client.get(f"/api/calls/{row.id}/transcript")
    assert detail.status_code == 200
    if timed:
        assert detail.json()["conversation_history"] == [{"role": "user", "content": "hello", "at_ms": 7000},
                                                         {"role": "assistant", "content": "hi"}]
        assert transcript.status_code == 200 and transcript.json()["conversation_history"][0]["at_ms"] == 7000
    else:
        assert "conversation_history" not in detail.json() and "at_ms" not in detail.text
        assert transcript.status_code == 403


def test_system_phone_calls_count_in_the_summary_like_the_list(api):
    import asyncio
    from src.core.call_history import CallRecord

    client, _ = api
    start = NOW - timedelta(hours=2)
    assert asyncio.run(calls._get_call_history_store().save(CallRecord(
        call_id="syn-system-phone", start_time=start, end_time=start + timedelta(seconds=30),
        context_name="sales", routing_method="system_phone")))
    params = {"start_date": (NOW - timedelta(days=1)).isoformat(), "end_date": NOW.isoformat()}
    listed = client.get("/api/calls", params=params).json()["total"]
    assert listed == sum(1 for i in INDEXES if NOW - timedelta(days=1) <= _start(i)) + 1
    assert client.get("/api/calls/summary", params={**params, "period": "24h"}).json()["total"]["count"] == listed
    assert client.get("/api/calls/summary/by-agent", params={**params, "period": "24h"}).json()["totals"]["calls"] == listed


# §7 by-provider: a separate synthetic store so provider groups are exact.
def _events(**at):
    return {"stage_events": {"v": 1, "events": {name: {"source": "engine", "at_ms": ms} for name, ms in at.items()}}}


@pytest.fixture
def providers(tmp_path, monkeypatch):
    import asyncio
    from src.core.call_history import CallHistoryStore, CallRecord
    from services.principal import Principal, get_principal

    store = CallHistoryStore(str(tmp_path / "providers.db"))
    hybrid = {"stt": "local_stt", "llm": "openai_llm", "tts": "local_tts"}
    calls_ = [  # (hours ago, provider, pipeline, components, outcome, error, turn latencies, snapshot)
        (1, "google_live", None, {}, "completed", None, [800], {}),
        (2, "google_live", None, {}, "error", "quota exceeded, call +15550100999", [1000, 1200], {}),
        (3, "google_live", None, {}, "error", "older failure", [], {}),
        (24 * 40, "openai_realtime", None, {}, "completed", None, [500], {}),
        (4, "local", "local_hybrid", hybrid, "completed", None, [], _events(
            caller_frame_first_received=1000, user_transcript_first_final=1400, model_output_first=2000,
            reply_audio_first_sent=2300)),
        (5, "local", "mixed", {**hybrid, "stt": "deepgram_stt"}, "completed", None, [], _events(
            caller_frame_first_received=0, user_transcript_first_final=500, model_output_first=1300)),
        (6, "local", "local_hybrid", {**hybrid, "tts": "elevenlabs_tts"}, "completed", None, [], {}),
    ]

    async def seed():
        for n, (hours, provider, pipeline, components, result, error, lat, snapshot) in enumerate(calls_):
            start = NOW - timedelta(hours=hours)
            assert await store.save(CallRecord(
                call_id=f"syn-prov-{n}", start_time=start, end_time=start + timedelta(seconds=30), duration_seconds=30,
                provider_name=provider, pipeline_name=pipeline, pipeline_components=components, context_name="sales",
                routing_method="ai_agent", outcome=result, error_message=error, diagnostics_snapshot=snapshot,
            ), turns=[{"turn_index": i, "total_ms": v, "stack": "s"} for i, v in enumerate(lat)])

    asyncio.run(seed())
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    monkeypatch.setattr(calls, "_utcnow", lambda: NOW)
    app = FastAPI()
    app.include_router(calls.router, prefix="/api")

    def client(*grants, admin=False):
        app.dependency_overrides[get_principal] = lambda: Principal("user", "fixture", "fixture", frozenset(grants), admin)
        return TestClient(app)
    return client


def _by_provider(client, **params):
    body = client.get("/api/calls/summary/by-provider", params=params)
    assert body.status_code == 200
    return body.json()


def test_by_provider_full_agent_medians_failures_and_last_error(providers):
    body = _by_provider(providers("calls.read", "calls.content", admin=True), period="30d")
    assert body["stages"] == {"stt": "speech recognised", "llm": "first reply token", "tts": "first audio"}
    assert body["full_agents"] == [{"provider": "google_live", "calls": 3, "median_first_reply_ms": 950,
                                    "measured_calls": 2, "failed_calls": 2,
                                    "last_error": "quota exceeded, call +15550100999"}]


def test_by_provider_last_error_is_redacted_for_masked_users(providers):
    client = providers("calls.read")
    text = client.get("/api/calls/summary/by-provider", params={"period": "30d"}).text
    assert "+15550100999" not in text and "quota exceeded" in text


def test_by_provider_attributes_modular_stages_to_configured_providers(providers):
    rows = {(r["provider"], r["kind"]): r for r in _by_provider(providers("calls.read", admin=True), period="30d")["modular"]}
    assert set(rows) == {("local_stt", "stt"), ("deepgram_stt", "stt"), ("openai_llm", "llm"),
                         ("local_tts", "tts"), ("elevenlabs_tts", "tts")}
    assert rows[("local_stt", "stt")] == {"provider": "local_stt", "kind": "stt", "calls": 2,
                                          "median_stage_ms": 400, "measured_calls": 1}
    assert rows[("deepgram_stt", "stt")]["median_stage_ms"] == 500
    assert (rows[("openai_llm", "llm")]["calls"], rows[("openai_llm", "llm")]["median_stage_ms"]) == (3, 700)
    assert (rows[("local_tts", "tts")]["median_stage_ms"], rows[("local_tts", "tts")]["measured_calls"]) == (300, 1)


def test_by_provider_stage_is_null_when_no_event_exists(providers):
    rows = {(r["provider"], r["kind"]): r for r in _by_provider(providers("calls.read", admin=True), period="30d")["modular"]}
    assert rows[("elevenlabs_tts", "tts")] == {"provider": "elevenlabs_tts", "kind": "tts", "calls": 1,
                                               "median_stage_ms": None, "measured_calls": 0}


def test_by_provider_applies_period_and_the_shared_window(providers):
    client = providers("calls.read", admin=True)
    assert [r["provider"] for r in _by_provider(client, period="30d")["full_agents"]] == ["google_live"]
    assert {r["provider"] for r in _by_provider(client, period="all")["full_agents"]} == {"google_live", "openai_realtime"}
    bounded = _by_provider(client, period="24h", start_date=(NOW - timedelta(hours=2)).isoformat(), end_date=NOW.isoformat())
    assert bounded["full_agents"][0]["calls"] == 2 and bounded["modular"] == []
    assert client.get("/api/calls/summary/by-provider", params={"period": "1y"}).status_code == 422
