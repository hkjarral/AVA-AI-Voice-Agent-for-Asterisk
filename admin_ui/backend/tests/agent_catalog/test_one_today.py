"""One "today": call_stats, query_calls and the chat intro share the business (else server) day."""
from datetime import datetime, timezone

import pytest

from assistant.dispatcher import call_tool
from .conftest import ADMIN, NOW
from services import business_profile, chat_intro


def _zone_at(local_hour):
    """An Etc/GMT zone whose current local hour is `local_hour` (the fixture calls are 1 to 4 hours old)."""
    offset = (local_hour - NOW.hour + 12) % 24 - 12
    return "Etc/GMT" + (f"+{-offset}" if offset <= 0 else f"-{offset}")


@pytest.fixture
def business_zone(monkeypatch):
    def use(name):
        monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(time_zone=name))
    return use


async def _counts():
    stats = await call_tool(ADMIN, "call_stats", {"period": "today"})
    queried = await call_tool(ADMIN, "query_calls", {"period": "today", "routing_method": "ai_agent"})
    return stats["total"], queried["totals"]["calls"], queried["coverage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hour, expected", [(12, 3), (2, 1)])
async def test_both_tools_count_the_same_business_day(site, business_zone, hour, expected):
    business_zone(_zone_at(hour))
    stats, queried, coverage = await _counts()
    assert coverage["tz_fallback"] is False
    assert stats == queried == expected


@pytest.mark.asyncio
async def test_without_a_business_zone_both_use_the_server_zone_not_utc(site, business_zone, monkeypatch):
    business_zone("")
    server = _zone_at(2)
    monkeypatch.setenv("TZ", server)
    stats, queried, coverage = await _counts()
    assert coverage["tz"] == server and coverage["tz_fallback"] is True
    assert stats == queried == 1


@pytest.mark.asyncio
async def test_the_intro_counts_the_same_day_as_query_calls(site, business_zone, monkeypatch):
    business_zone(_zone_at(2))
    starts = []

    def outcomes(start):
        starts.append(start)
        return {"handled": 1, "missed": 0, "failed": 0}
    monkeypatch.setattr(chat_intro, "_outcomes", outcomes)
    line = await chat_intro._today(ADMIN)
    queried = await call_tool(ADMIN, "query_calls", {"period": "today", "routing_method": "ai_agent"})
    assert line.startswith(f"Today so far: *{queried['totals']['calls']} call")  # The count is the bold figure.
    assert starts[0] == datetime.fromisoformat(queried["coverage"]["period_resolved"]["start"])
    assert starts[0].astimezone(timezone.utc) <= NOW
