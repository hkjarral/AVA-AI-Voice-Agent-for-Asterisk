"""Existing Overview route sections must not couple agent work to call history."""
import asyncio
from datetime import datetime
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
from fastapi import Depends, FastAPI

from api import alerts
from services.principal import Principal, get_principal
from services.route_policy import enforce
from test_dashboard_contract import ADMIN, COUNTS, END, insert, source  # noqa: F401


@pytest.fixture(autouse=True)
def frozen_overview_clock(monkeypatch):
    from services import dashboard

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return END.astimezone(tz) if tz else END.replace(tzinfo=None)

    monkeypatch.setattr(dashboard, 'datetime', FrozenDatetime)


def app_for(actor=ADMIN):
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(alerts.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: actor
    return app


def test_history_section_never_runs_configuration_or_agent_catalog(source, monkeypatch):
    dashboard, _, history = source
    insert(history)
    blocked = Mock(side_effect=AssertionError('agent configuration must not run'))
    monkeypatch.setattr(dashboard, 'effective_config', blocked)
    monkeypatch.setattr(dashboard, 'agent_catalog', blocked)
    result = dashboard.overview(ADMIN, now=END, section='history')
    assert set(result) == {'window', 'observed_at', 'history', 'arrivals', 'period_counts'}
    assert result['history']['state'] == 'ready'
    assert result['history']['total'] == 1
    assert result['history']['recent_calls'][0]['agent_name'] == 'Sales'
    assert result['arrivals']['state'] == 'ready'
    blocked.assert_not_called()


def test_agents_section_never_reads_call_history(source, monkeypatch):
    dashboard, _, _ = source
    blocked = Mock(side_effect=AssertionError('history must not run'))
    monkeypatch.setattr(dashboard, '_history', blocked)
    result = dashboard.overview(ADMIN, now=END, section='agents')
    assert set(result) == {'observed_at', 'agents'}
    assert result['agents']['state'] == 'ready'
    assert result['agents']['total'] == 2
    blocked.assert_not_called()


def test_failed_agent_catalog_keeps_history_and_reports_unavailable_agents(source, monkeypatch):
    dashboard, _, history = source
    insert(history)
    monkeypatch.setattr(dashboard, 'agent_catalog', Mock(side_effect=RuntimeError('synthetic failed agent work')))
    result = dashboard.overview(ADMIN, now=END)
    assert result['history']['state'] == 'ready' and result['history']['total'] == 1
    assert result['arrivals']['state'] == 'ready'
    assert result['agents'] == {'state': 'unavailable', 'enabled': None, 'disabled': None,
                                'total': None, 'issues': None, 'rows': []}


def test_default_all_payload_and_existing_permission_boundaries(source):
    from fastapi.testclient import TestClient
    dashboard, _, _ = source
    assert dashboard.overview(ADMIN, now=END) == dashboard.overview(ADMIN, now=END, section='all')
    with TestClient(app_for()) as client:
        assert set(client.get('/api/home/overview').json()) == {'window', 'observed_at', 'history', 'arrivals', 'period_counts', 'agents'}
        assert client.get('/api/home/overview?section=unknown').status_code == 422
    with TestClient(app_for(COUNTS)) as client:
        history = client.get('/api/home/overview?section=history').json()
        assert history['history']['state'] == history['arrivals']['state'] == 'forbidden'
        assert client.get('/api/home/overview?section=agents').json()['agents']['total'] == 2
    calls_only = Principal('user', 'limited', 'Limited', frozenset({'calls.read'}), False)
    with TestClient(app_for(calls_only)) as client:
        for section in ('all', 'history', 'agents'):
            assert client.get('/api/home/overview?section=' + section).status_code == 403


@pytest.mark.asyncio
async def test_blocked_agents_request_does_not_delay_actual_history_route(source, monkeypatch):
    dashboard, _, history = source
    insert(history)
    started, release = Event(), Event()
    original = dashboard.agent_catalog

    def blocked_agents(*args, **kwargs):
        started.set()
        if not release.wait(5):
            raise RuntimeError('test agent work was not released')
        return original(*args, **kwargs)

    monkeypatch.setattr(dashboard, 'agent_catalog', blocked_agents)
    transport = httpx.ASGITransport(app=app_for())
    async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
        pending = asyncio.create_task(client.get('/api/home/overview?section=agents'))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            response = await asyncio.wait_for(client.get('/api/home/overview?section=history'), timeout=1)
            assert response.status_code == 200
            assert response.json()['history']['state'] == 'ready'
            assert not pending.done()
        finally:
            release.set()
            agents = await pending
        assert agents.status_code == 200 and agents.json()['agents']['state'] == 'ready'


@pytest.mark.asyncio
async def test_locked_roster_name_join_does_not_hold_history_response(source):
    import sqlite3
    dashboard, agents, history = source
    insert(history)
    writer = sqlite3.connect(agents)
    writer.execute('BEGIN EXCLUSIVE')
    transport = httpx.ASGITransport(app=app_for())
    try:
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            response = await asyncio.wait_for(client.get('/api/home/overview?section=history'), timeout=1.5)
            assert response.status_code == 200
            assert response.json()['history']['state'] == 'ready'
            assert response.json()['history']['total'] == 1
    finally:
        writer.rollback()
        writer.close()


def test_history_section_preserves_content_redaction_and_invalid_selector_rejection(source):
    from fastapi.testclient import TestClient
    dashboard, _, history = source
    insert(history)
    reader = Principal('user', 'history-reader', 'Reader', frozenset({'config.read', 'calls.read'}), False)
    with TestClient(app_for(reader)) as client:
        response = client.get('/api/home/overview?section=history')
        assert response.status_code == 200
        row = response.json()['history']['recent_calls'][0]
        assert row['caller_label'] == 'Caller ending 0123' and row['has_transcript'] is None
        assert 'call_id' not in row and 'conversation_history' not in row
        assert client.get('/api/home/overview?section=agents&minutes=6').status_code == 422
    with pytest.raises(ValueError, match='Unknown Overview section'):
        dashboard.overview(ADMIN, now=END, section='unknown')
