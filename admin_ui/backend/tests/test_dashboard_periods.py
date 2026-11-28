"""Dashboard period and Calls card window selectors; synthetic SQLite only."""
from datetime import datetime, timedelta

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api import alerts
from services.principal import get_principal
from services.route_policy import enforce
from test_dashboard_contract import ADMIN, COUNTS, END, insert, source  # noqa: F401


def seed(history):
    insert(history, at=END-timedelta(minutes=1))
    insert(history, at=END-timedelta(days=3))
    insert(history, at=END-timedelta(days=10))
    insert(history, at=END-timedelta(days=40))
    insert(history, at=END-timedelta(days=3), method='system_phone')


def test_default_window_keeps_existing_shape_and_adds_period_counts(source):
    dashboard, _, history = source
    seed(history)
    result = dashboard.overview(ADMIN, 5, now=END)
    assert result['window'] == {'since': (END-timedelta(hours=24)).isoformat(), 'until': END.isoformat(),
                                'hours': 24, 'timezone': 'UTC'}
    assert result['history']['total'] == 1
    assert result['period_counts'] == {'24h': 1, '7d': 2, '30d': 3, 'all': 4}
    assert result['arrivals']['minutes'] == 5 and len(result['arrivals']['buckets']) == 5


@pytest.mark.parametrize('window,hours,total', [('7d', 168, 2), ('30d', 720, 3)])
def test_window_selects_history_period(source, window, hours, total):
    dashboard, _, history = source
    seed(history)
    result = dashboard.overview(ADMIN, now=END, window=window)
    assert result['window']['hours'] == hours
    assert result['window']['since'] == (END-timedelta(hours=hours)).isoformat()
    assert result['history']['total'] == total
    assert sum(result['history']['outcomes'].values()) == total
    assert result['period_counts'] == {'24h': 1, '7d': 2, '30d': 3, 'all': 4}


def test_all_window_has_label_and_no_lower_bound(source):
    dashboard, _, history = source
    seed(history)
    result = dashboard.overview(ADMIN, now=END, window='all')
    assert result['window'] == {'since': None, 'until': END.isoformat(), 'hours': None, 'label': 'all', 'timezone': 'UTC'}
    assert result['history']['total'] == 4


@pytest.mark.parametrize('calls_window,minutes,bucket_seconds,count', [
    ('30m', 30, 30, 60), ('1h', 60, 60, 60), ('3h', 180, 180, 60),
    ('6h', 360, 360, 60), ('12h', 720, 720, 60), ('24h', 1440, 1440, 60)])
def test_calls_window_sets_arrival_span_and_bucket_size(source, calls_window, minutes, bucket_seconds, count):
    dashboard, _, history = source
    insert(history, at=END-timedelta(seconds=30))
    insert(history, at=END-timedelta(minutes=minutes)+timedelta(seconds=1))
    insert(history, at=END-timedelta(minutes=minutes, seconds=1))
    arrivals = dashboard.overview(ADMIN, now=END, calls_window=calls_window)['arrivals']
    assert arrivals['minutes'] == minutes and arrivals['bucket_seconds'] == bucket_seconds
    assert len(arrivals['buckets']) == count
    assert arrivals['buckets'][0]['since'] == (END-timedelta(minutes=minutes)).isoformat()
    assert arrivals['buckets'][1]['since'] == (END-timedelta(minutes=minutes)+timedelta(seconds=bucket_seconds)).isoformat()
    assert arrivals['buckets'][0]['calls'] == 1 and arrivals['buckets'][-1]['calls'] == 1
    assert sum(row['calls'] for row in arrivals['buckets']) == 2


def test_unknown_selectors_are_rejected(source):
    dashboard, _, _ = source
    with pytest.raises(ValueError):
        dashboard.overview(ADMIN, now=END, window='2d')
    with pytest.raises(ValueError):
        dashboard.overview(ADMIN, now=END, calls_window='2h')


def test_period_counts_follow_history_access(source, monkeypatch):
    dashboard, _, history = source
    seed(history)
    assert dashboard.overview(COUNTS, now=END)['period_counts'] is None
    assert 'period_counts' not in dashboard.overview(ADMIN, now=END, section='agents')
    monkeypatch.setenv('CALL_HISTORY_DB_PATH', str(history.with_name('missing.db')))
    assert dashboard.overview(ADMIN, now=END)['period_counts'] is None


@pytest.fixture
def client(source, monkeypatch):
    from services import dashboard

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return END.astimezone(tz) if tz else END.replace(tzinfo=None)

    monkeypatch.setattr(dashboard, 'datetime', FrozenDatetime)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(alerts.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: ADMIN
    with TestClient(app) as test_client:
        yield test_client, source[2]


def test_route_passes_selectors_and_defaults_calls_window_to_24h(client):
    test_client, history = client
    seed(history)
    body = test_client.get('/api/home/overview?window=7d&calls_window=1h').json()
    assert body['window']['hours'] == 168 and body['history']['total'] == 2
    assert body['arrivals']['minutes'] == 60 and len(body['arrivals']['buckets']) == 60
    assert body['period_counts'] == {'24h': 1, '7d': 2, '30d': 3, 'all': 4}
    default = test_client.get('/api/home/overview').json()
    assert default['window']['hours'] == 24
    assert default['arrivals']['minutes'] == 1440 and len(default['arrivals']['buckets']) == 60
    assert default['arrivals']['bucket_seconds'] == 1440
    legacy = test_client.get('/api/home/overview?minutes=30').json()
    assert legacy['arrivals']['minutes'] == 30 and legacy['arrivals']['bucket_seconds'] == 60
    assert set(legacy['arrivals']) == set(default['arrivals']) == {'state', 'minutes', 'bucket_seconds', 'buckets'}


@pytest.mark.parametrize('query', ['window=2d', 'window=', 'calls_window=2h', 'calls_window=24H',
                                   'minutes=5&calls_window=1h'])
def test_route_rejects_unknown_selectors(client, query):
    test_client, _ = client
    assert test_client.get('/api/home/overview?' + query).status_code == 422


def test_hangup_counts_use_stage_evidence_over_the_window(source):
    import json
    import sqlite3
    dashboard, _, history = source
    sides = [(insert(history), side) for side in ('remote', 'remote', 'caller', 'ava', 'agent', 'unknown', None, 'broken')]
    sides += [(insert(history, at=END-timedelta(days=3)), 'remote'), (insert(history, method='system_phone'), 'ava')]
    with sqlite3.connect(history) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN diagnostics_snapshot TEXT')
        for record, side in sides:
            snapshot = 'not json' if side == 'broken' else json.dumps({'stage_events': {'hangup': {'side': side}}}) if side else None
            db.execute('UPDATE call_records SET diagnostics_snapshot=? WHERE call_id=?', (snapshot, record))
    assert dashboard.overview(ADMIN, now=END)['history']['hangup'] == {'caller': 3, 'ava': 2, 'unknown': 3}
    assert dashboard.overview(ADMIN, now=END, window='7d')['history']['hangup'] == {'caller': 4, 'ava': 2, 'unknown': 3}


def test_hangup_counts_are_unknown_without_stage_evidence_column(source):
    dashboard, _, history = source
    insert(history)
    insert(history)
    assert dashboard.overview(ADMIN, now=END)['history']['hangup'] == {'caller': 0, 'ava': 0, 'unknown': 2}
    assert dashboard.overview(COUNTS, now=END)['history']['hangup'] is None
