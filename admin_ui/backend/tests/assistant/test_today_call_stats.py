from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.tools import calls
from services.principal import Principal

READER = Principal('user', 'reader', 'reader', frozenset({'calls.read'}), False)


@pytest.mark.asyncio
@pytest.mark.parametrize(('now', 'midnight'), [
    ('2026-03-09T06:59:00+00:00', '2026-03-08T08:00:00+00:00'),
    ('2026-11-02T07:59:00+00:00', '2026-11-01T07:00:00+00:00'),
    ('2026-11-02T08:00:00+00:00', '2026-11-02T08:00:00+00:00'),
])
async def test_today_uses_site_midnight_and_current_instant(monkeypatch, now, midnight):
    instant = datetime.fromisoformat(now)
    class Frozen(datetime):
        @classmethod
        def now(cls, tz):
            return instant.astimezone(tz)

    monkeypatch.setenv('TZ', 'America/Los_Angeles')
    monkeypatch.setattr(calls, 'datetime', Frozen)
    store = SimpleNamespace(get_stats=AsyncMock(return_value={'total_calls': 3, 'outcomes': {}}))
    monkeypatch.setattr(calls, 'get_call_history_store_async', AsyncMock(return_value=store))
    result = await call_tool(READER, 'call_stats', {'period':'today'})
    assert result['period'] == 'today' and result['total'] == 3
    assert 'window_hours' not in result
    args = store.get_stats.await_args.kwargs
    assert args['start_date'] == datetime.fromisoformat(midnight) and args['end_date'] == instant


@pytest.mark.asyncio
async def test_conflicting_period_and_window_are_rejected():
    with pytest.raises(ToolError, match='bad_args'):
        await call_tool(READER, 'call_stats', {'period':'today', 'window_hours':24})


@pytest.mark.asyncio
async def test_yesterday_uses_both_site_midnights_across_clock_change(monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 11, 2, 19, tzinfo=timezone.utc)

    monkeypatch.setenv('TZ', 'America/Los_Angeles')
    monkeypatch.setattr(calls, 'datetime', Frozen)
    store = SimpleNamespace(get_stats=AsyncMock(return_value={'total_calls': 2, 'outcomes': {}}))
    monkeypatch.setattr(calls, 'get_call_history_store_async', AsyncMock(return_value=store))
    result = await call_tool(READER, 'call_stats', {'period': 'yesterday'})
    assert result['total'] == 2
    args = store.get_stats.await_args.kwargs
    assert args['start_date'].isoformat() == '2026-11-01T07:00:00+00:00'
    assert args['end_date'].isoformat() == '2026-11-02T07:59:59.999999+00:00'
