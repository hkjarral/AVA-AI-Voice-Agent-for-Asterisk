"""Notification bell notices: assembled from existing sources, read state per account."""
import asyncio

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal, get_principal
from services.route_policy import enforce

ADMIN = Principal('user', 'fixture-admin', 'admin-user', frozenset({'config.read', 'calls.read', 'config.approve'}), True)
VIEWER = Principal('user', 'fixture-viewer', 'viewer-user', frozenset({'config.read', 'calls.read'}), False)

AGENTS = {'state': 'ready', 'rows': [
    {'slug': 'sales', 'name': 'Sales', 'enabled': True,
     'issues': [{'code': 'credential_missing', 'detail': 'A required provider credential is not set.', 'href': '/env'}]},
    {'slug': 'support', 'name': 'Support', 'enabled': True, 'issues': []},
    {'slug': 'old', 'name': 'Old', 'enabled': False, 'issues': []},
]}
SNAPSHOT = {'components': {'ai_engine': {'state': 'degraded', 'details': {'providers': {
    'deepgram': {'ready': False, 'reason': 'API key rejected'},
    'openai': {'ready': True},
}}}}}


@pytest.fixture
def sources(tmp_path, monkeypatch):
    from services import accounts, dashboard, notices
    path = tmp_path / 'accounts.db'
    monkeypatch.setattr(accounts, 'account_db_path', lambda: path)
    state = {'agents': AGENTS, 'snapshot': SNAPSHOT, 'version': '8.0.0',
             'update': {'update_available': True, 'remote': {'latest_tag': 'v8.0.1'}},
             'rollback': {'available': True, 'restores_version': '7.7.5'}}

    def overview(principal, minutes=5, *, section='all', **_):
        assert section == 'agents'
        if isinstance(state['agents'], Exception): raise state['agents']
        return {'observed_at': '2026-11-26T12:00:00+00:00', 'agents': state['agents']}

    async def live_status():
        if isinstance(state['snapshot'], Exception): raise state['snapshot']
        return state['snapshot']

    def update_status():
        if isinstance(state['update'], Exception): raise state['update']
        return state['update'], 1764158400.0

    def rollback():
        if isinstance(state['rollback'], Exception): raise state['rollback']
        return state['rollback']

    monkeypatch.setattr(dashboard, 'overview', overview)
    monkeypatch.setattr(notices, '_live_status', live_status)
    monkeypatch.setattr(notices, '_cached_update_status', update_status)
    monkeypatch.setattr(notices, '_rollback_point', rollback)
    monkeypatch.setattr(notices, '_running_version', lambda: state['version'])
    return state


@pytest.fixture
def client(sources):
    from api import notices as route
    actor = [ADMIN]
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(route.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: actor[0]
    with TestClient(app) as test_client:
        yield test_client, actor


def ids(body):
    return [item['id'] for item in body['items']]


def test_notices_assemble_every_source_with_stable_ids(client):
    test_client, _ = client
    body = test_client.get('/api/notices').json()
    assert ids(body) == ['agents_attention:sales', 'providers_attention:deepgram', 'update:v8.0.1', 'whats_new:8.0']
    assert body['unread'] == 4
    for item in body['items']:
        assert set(item) == {'id', 'kind', 'title', 'detail', 'href', 'severity', 'created_at', 'read'}
        assert item['kind'] == item['id'].split(':', 1)[0] and item['read'] is False
    agent, provider, update, whats_new = body['items']
    assert agent['severity'] == provider['severity'] == 'warn'
    assert update['severity'] == whats_new['severity'] == 'info'
    assert agent['href'] == '/agents/sales/edit' and 'credential' in agent['detail']
    assert provider['href'] == '/providers/deepgram' and 'API key rejected' in provider['detail']
    assert whats_new['href'] == '/setup?tab=whats-new'
    assert update['href'] == '/updates' and 'v8.0.1' in update['title'] and 'rollback' in update['detail'].lower()


def test_failed_source_only_drops_its_own_notices(client, sources):
    test_client, _ = client
    sources['agents'] = RuntimeError('roster locked')
    sources['snapshot'] = RuntimeError('probe failed')
    sources['rollback'] = RuntimeError('git unavailable')
    body = test_client.get('/api/notices').json()
    assert ids(body) == ['update:v8.0.1', 'whats_new:8.0']
    assert 'rollback' not in body['items'][0]['detail'].lower()
    sources['update'] = RuntimeError('cache unreadable')
    sources['version'] = '7.7.5'
    assert test_client.get('/api/notices').json() == {'items': [], 'unread': 0}


def test_slow_source_is_bounded(client, sources, monkeypatch):
    from services import notices
    test_client, _ = client

    async def stalled():
        await asyncio.sleep(30)

    monkeypatch.setattr(notices, '_live_status', stalled)
    monkeypatch.setattr(notices, '_SOURCE_TIMEOUT', 0.05)
    assert 'providers_attention:deepgram' not in ids(test_client.get('/api/notices').json())


def test_update_notice_is_for_administrators_only(client):
    test_client, actor = client
    actor[0] = VIEWER
    assert ids(test_client.get('/api/notices').json()) == ['agents_attention:sales', 'providers_attention:deepgram', 'whats_new:8.0']


def test_read_state_is_per_account_and_stored_in_preferences(client):
    from services import ui_preferences
    test_client, actor = client
    response = test_client.post('/api/notices/agents_attention:sales/read')
    assert response.status_code == 200
    body = response.json()
    assert body['unread'] == 3 and body['items'][0]['read'] is True
    assert ui_preferences.read('fixture-admin')['notices']['read'] == ['agents_attention:sales']
    actor[0] = VIEWER
    assert test_client.get('/api/notices').json()['unread'] == 3


def test_read_state_prunes_notices_that_are_gone(client, sources):
    from services import ui_preferences
    test_client, _ = client
    test_client.post('/api/notices/agents_attention:sales/read')
    sources['agents'] = {'state': 'ready', 'rows': []}
    test_client.post('/api/notices/update:v8.0.1/read')
    assert ui_preferences.read('fixture-admin')['notices']['read'] == ['update:v8.0.1']


def test_dismiss_only_for_whats_new(client):
    test_client, _ = client
    for notice in ('agents_attention:sales', 'providers_attention:deepgram', 'update:v8.0.1'):
        assert test_client.post(f'/api/notices/{notice}/dismiss').status_code == 409
    body = test_client.post('/api/notices/whats_new:8.0/dismiss').json()
    assert 'whats_new:8.0' not in ids(body) and body['unread'] == 3
    assert 'whats_new:8.0' not in ids(test_client.get('/api/notices').json())


def test_unknown_notice_ids_are_not_found(client):
    test_client, _ = client
    assert test_client.post('/api/notices/agents_attention:missing/read').status_code == 404
    assert test_client.post('/api/notices/whats_new:7.0/dismiss').status_code == 404
    assert test_client.post('/api/notices/other:thing/read').status_code == 404


def test_notices_require_configuration_read(client):
    test_client, actor = client
    actor[0] = Principal('user', 'fixture-none', 'none', frozenset({'calls.read'}), False)
    assert test_client.get('/api/notices').status_code == 403
