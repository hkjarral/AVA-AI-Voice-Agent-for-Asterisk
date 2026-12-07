"""D137: the model's copy of a call result carries display values it copies verbatim; the raw fields stay."""
import json
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest

from assistant.dispatcher import call_tool
from assistant.model_results import display_fields, model_result

from test_call_tools import CONTENT, NOW, READ, history  # noqa: F401 - the synthetic history fixture

ZONE = ZoneInfo("America/Chicago")


def view(principal, *, server_zone=False):
    return {"full": principal.has("calls.content"), "zone": ZONE, "now": NOW, "server_zone": server_zone}


def shown(principal, name, value, arguments=None, **kw):
    return display_fields(name, value, arguments, **view(principal, **kw))


@pytest.mark.asyncio
async def test_list_calls_display_per_viewer(history):
    for principal, caller in ((CONTENT, "+1 202 555 0143"), (READ, "…0143")):
        result = shown(principal, "list_calls", await call_tool(principal, "list_calls", {"agent": "desk", "limit": 1}))
        row = result["calls"][0]
        assert row["caller_display"] == caller
        assert row["duration_display"] == "10 s" and re.fullmatch(r"(?:\w{3} )?\d\d:\d\d", row["time_display"])
        assert "start_time" in row and "duration_seconds" in row and "caller_number" in row  # Raw fields stay.


@pytest.mark.asyncio
async def test_get_call_and_stages_display(history):
    for principal, caller in ((CONTENT, "+1 202 555 0143"), (READ, "…0143")):
        call = shown(principal, "get_call", await call_tool(principal, "get_call", {"call_id": "latest"}))["call"]
        assert call["caller_display"] == caller and call["duration_display"] == "10 s"
        assert call["time_display"] and call["end_display"]
    stages = shown(CONTENT, "get_call_stages", await call_tool(CONTENT, "get_call_stages", {"call_id": "latest"}))
    for stage in stages["stages"]:
        if stage.get("at_ms") is not None:
            assert stage["at_display"].endswith(" s")


def test_query_calls_rows_and_measures():
    result = {"status": "ok", "totals": {"calls": 3, "duration_avg_s": 130.4, "duration_p50_s": 45},
              "calls": [{"call_id": "a", "start_time": (NOW - timedelta(minutes=5)).isoformat(), "duration_seconds": 3900,
                         "caller_number": "••••0101"}]}
    out = shown(CONTENT, "query_calls", result)
    assert out["totals"]["duration_avg_display"] == "2 min 10 s" and out["totals"]["duration_p50_display"] == "45 s"
    row = out["calls"][0]
    assert row["duration_display"] == "1 h 05 min" and row["caller_display"] == "…0101"  # Masked stays masked.
    assert "times_in" not in out


def test_catalog_rows_only_for_call_and_home_resources():
    data = {"data": {"calls": [{"start_time": NOW.isoformat(), "duration_seconds": 61, "caller_number": "5550101234"}]},
            "truncated": False, "next_cursor": None}
    out = shown(CONTENT, "ava_read", data, {"resource": "calls.list"})
    assert out["data"]["calls"][0]["caller_display"] == "+1 555 010 1234"
    assert out["data"]["calls"][0]["duration_display"] == "1 min 1 s"
    overview = shown(READ, "ava_read", {"data": {"history": {"duration": {"average_seconds": 75, "median_seconds": None}},
                                                 "observed_at": NOW.isoformat()}}, {"resource": "home.overview"})
    assert overview["data"]["history"]["duration"]["average_display"] == "1 min 15 s"
    assert overview["data"]["observed_display"]
    other = {"data": {"duration_seconds": 5}}
    assert shown(CONTENT, "ava_read", other, {"resource": "agents.list"}) == other
    assert shown(CONTENT, "system_health", {"uptime_seconds": 5}) == {"uptime_seconds": 5}


def test_server_zone_is_named_once():
    out = shown(READ, "list_calls", {"calls": [{"start_time": NOW.isoformat()}, {"start_time": NOW.isoformat()}]},
                server_zone=True)
    assert out["times_in"].startswith(("CST", "CDT")) and "server time" in out["times_in"]
    assert "times_in" not in out["calls"][0]


def test_redacted_identity_gets_no_display():
    out = shown(CONTENT, "get_call", {"found": True, "call": {"caller_number": "[IDENTITY_REDACTED]", "called_number": None}})
    assert "caller_display" not in out["call"] and "called_display" not in out["call"]


def test_ask_model_copy_carries_display_fields():
    value = {"calls": [{"call_id": "a", "start_time": NOW.isoformat(), "duration_seconds": 130,
                        "caller_number": "5550101234", "outcome": "completed"}]}
    copy = json.loads(model_result("list_calls", value, {}, display=view(CONTENT)))["untrusted_tool_result"]
    row = copy["calls"][0]
    assert row["caller_display"] == "+1 555 010 1234" and row["duration_display"] == "2 min 10 s" and row["time_display"]
    plain = json.loads(model_result("list_calls", value, {}))["untrusted_tool_result"]
    assert "duration_display" not in plain["calls"][0]  # Without a view (published DTO callers) nothing is added.
