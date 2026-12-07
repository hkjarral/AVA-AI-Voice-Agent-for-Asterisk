"""Relative windows: last_minutes on query_calls and search_logs, with the absolute window in the result."""
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from assistant.dispatcher import call_tool
from assistant.registry import REGISTRY, load_tools
from assistant.tools import primitives
from .conftest import ADMIN, VIEWER


def _close(stamp, expected):
    return abs(datetime.fromisoformat(stamp) - expected) < timedelta(seconds=30)


@pytest.mark.asyncio
async def test_query_calls_counts_the_last_minutes_and_states_the_window(site):
    result = await call_tool(ADMIN, "query_calls", {"last_minutes": 150})
    now = datetime.now(timezone.utc)
    assert result["totals"]["calls"] == 1
    assert _close(result["window"]["since"], now - timedelta(minutes=150)) and _close(result["window"]["until"], now)
    assert result["coverage"]["period_resolved"]["label"] == "last_minutes"
    assert (await call_tool(ADMIN, "query_calls", {"last_minutes": 210}))["totals"]["calls"] == 2
    assert "window" not in await call_tool(ADMIN, "query_calls", {"period": "today"})


@pytest.mark.asyncio
async def test_search_logs_reads_the_last_minutes_and_states_the_window(site, monkeypatch):
    from api import logs
    asked = []

    def read(container, since, until, tail):
        asked.append((since, until))
        return b"", "id", container
    monkeypatch.setattr(logs, "_read_container_logs_sync", read)
    result = await call_tool(VIEWER, "search_logs", {"last_minutes": 120, "levels": ["error"]})
    now = datetime.now(timezone.utc)
    assert abs(asked[0][0] - (now - timedelta(hours=2)).timestamp()) < 30
    assert _close(result["window"]["since"], now - timedelta(hours=2)) and _close(result["window"]["until"], now)
    assert "window" not in await call_tool(VIEWER, "search_logs", {})


@pytest.mark.parametrize("args", [{"last_minutes": 0}, {"last_minutes": 10081}, {"last_minutes": 60, "period": "today"},
                                  {"last_minutes": 60, "from": "2026-11-30T00:00:00Z"}])
def test_query_calls_last_minutes_is_bounded_and_exclusive(args):
    with pytest.raises(ValidationError):
        primitives.QueryCallsArgs.model_validate(args)


@pytest.mark.parametrize("args", [{"last_minutes": 0}, {"last_minutes": 10081},
                                  {"last_minutes": 60, "since": "2026-11-30T00:00:00Z"}])
def test_search_logs_last_minutes_is_bounded_and_exclusive(args):
    with pytest.raises(ValidationError):
        primitives.SearchLogsArgs.model_validate(args)


def test_the_tool_descriptions_recommend_last_minutes_for_recent_windows():
    load_tools()
    for name in ("query_calls", "search_logs"):
        field = REGISTRY[name].args.model_json_schema()["properties"]["last_minutes"]
        bounds = next(option for option in field["anyOf"] if option.get("type") == "integer")
        assert "last" in field["description"] and bounds["minimum"] == 1 and bounds["maximum"] == 10080
