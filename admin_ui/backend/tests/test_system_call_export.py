"""Exercise the authenticated router's saved-only probe and local-engine bridge."""
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND.parents[1]))
from api import call_export, config, system
import settings
from services.secret_keys import is_secret_key


def client():
    app = FastAPI()
    app.include_router(system.router, prefix="/api/system")
    app.include_router(config.router, prefix="/api/config")
    return TestClient(app)


def test_probe_only_reads_saved_destination(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text('AAVA_EXPORT_DB_URL=postgresql://exporter:synthetic@127.0.0.1/report\nAAVA_EXPORT_NUMBERS=omit\n')
    monkeypatch.setattr(settings, 'ENV_PATH', str(path))
    probe = Mock(return_value={'ok': True, 'error': None})
    monkeypatch.setattr(call_export, '_probe_call_export', probe)
    response = client().post('/api/system/export/test', json={})
    assert response.json() == {'ok': True, 'error': None}
    assert probe.call_args.args[0]['numbers'] == 'omit'
    assert probe.call_args.args[0]['url'].startswith('postgresql://exporter:synthetic@')
    probe.reset_mock()
    rejected = client().post('/api/system/export/test', json={'url': 'synthetic-private-override'})
    assert rejected.status_code == 422 and 'synthetic-private-override' not in rejected.text
    probe.assert_not_called()
    path.write_text('AAVA_EXPORT_DB_URL=sqlite:////private/synthetic.db\n')
    assert client().post('/api/system/export/test').status_code == 400
    probe.assert_not_called()


def test_export_secret_marker_retained_and_recreate_tracked(tmp_path, monkeypatch):
    path = tmp_path / '.env'
    path.write_text('AAVA_EXPORT_DB_URL=postgresql://localhost/report\n')
    monkeypatch.setattr(settings, 'ENV_PATH', str(path))
    monkeypatch.setattr(config, '_credential_env_references', lambda: set())
    monkeypatch.setattr(config, '_running_container_names', lambda: {'ai_engine'})
    assert is_secret_key('AAVA_EXPORT_DB_URL')
    assert client().get('/api/config/env').json()['AAVA_EXPORT_DB_URL'] == {'set': True}
    result = client().post('/api/config/env', json={'AAVA_EXPORT_DB_URL': {'set': True}, 'AAVA_EXPORT_ENABLED': 'true'})
    assert result.status_code == 200
    assert 'postgresql://localhost/report' in path.read_text() and 'postgresql:' not in result.text
    assert result.json()['apply_plan'][0]['service'] == 'ai_engine'
    invalid = client().post('/api/config/env', json={'AAVA_EXPORT_DB_URL':'sqlite:////tmp/synthetic'})
    assert invalid.status_code == 400 and 'synthetic' not in invalid.text
    assert 'sqlite:' not in path.read_text()


def test_backfill_bridges_only_valid_aware_range(monkeypatch):
    bridge = AsyncMock(return_value={'enqueued': 3})
    monkeypatch.setattr(call_export, '_call_export_engine', bridge)
    for since, until in [('2026-02-01','2026-02-02'), ('2026-02-02T00:00:00Z','2026-02-01T00:00:00Z'),
                         ('2026-02-01T00:00:00Z','2026-02-01T00:00:00Z')]:
        assert client().post('/api/system/export/backfill', json={'since': since,'until': until}).status_code == 422
    bridge.assert_not_awaited()
    since, until = '2026-02-01T00:00:00Z', '2026-02-02T00:00:00Z'
    assert client().post('/api/system/export/backfill', json={'since':since,'until':until}).json() == {'enqueued':3}
    assert bridge.await_count == 1


def test_status_preserves_gap_and_reexport_state(monkeypatch):
    status = {'enabled':True,'ready':True,'backlog':8,'oldest_enqueued_at':1750000000,
              'last_gap_at':1750000000,'gap_since_ts':1749900000,'gap_until_ts':1750000000,
              'last_error':None,'last_error_at':None,'last_success_at':None,
              'quarantine_errors':{'IntegrityError':2},
              'privacy_reexport':{'enqueued':4,'initial_count':8,'scanning':True}}
    monkeypatch.setattr(call_export, '_call_export_engine', AsyncMock(return_value={**status,'url':'synthetic-private'}))
    result = client().get('/api/system/export/status')
    assert result.status_code == 200 and result.json() == status and 'synthetic-private' not in result.text


def test_engine_bridge_keeps_tokens_on_loopback_and_discards_error_bodies(monkeypatch):
    import httpx

    monkeypatch.setenv('AI_ENGINE_HEALTH_URL', 'https://untrusted.invalid')
    monkeypatch.setattr(system, '_configured_ai_engine_health_port', lambda: 15333)
    monkeypatch.setattr(system, '_get_health_api_token', lambda: 'synthetic-test-token')
    requests = []

    def exchange(request):
        requests.append(request)
        if request.url.path == '/export/status':
            return httpx.Response(307, headers={'Location': 'https://untrusted.invalid/redirect'})
        return httpx.Response(409, json={'error': 'synthetic-private-details'})

    original = httpx.AsyncClient
    def stub_client(**kwargs):
        assert not kwargs['trust_env'] and not kwargs['follow_redirects']
        return original(transport=httpx.MockTransport(exchange), **kwargs)

    monkeypatch.setattr(call_export.httpx, 'AsyncClient', stub_client)
    response = client().get('/api/system/export/status')
    assert response.status_code == 503
    response = client().post('/api/system/export/backfill', json={
        'since': '2026-01-01T00:00:00Z', 'until': '2026-01-02T00:00:00Z',
    })
    assert response.status_code == 409 and 'synthetic' not in response.text
    assert len(requests) == 2
    assert all(r.url.host == '127.0.0.1' and r.url.port == 15333 for r in requests)
    assert all(r.headers['authorization'] == 'Bearer synthetic-test-token' for r in requests)


def test_probe_uses_disposable_namespace_and_releases_connection(tmp_path):
    from sqlalchemy import create_engine, text

    url = f'sqlite:///{tmp_path / "db"}'
    result = call_export._probe_call_export(dict(url=url, prefix='test_', transcripts='omit', numbers='omit'))
    assert result == {'ok': True, 'error': None}
    reader = create_engine(url)
    try:
        with reader.connect() as conn:
            assert conn.scalar(text('SELECT COUNT(*) FROM test_calls')) == 0
    finally:
        reader.dispose()
