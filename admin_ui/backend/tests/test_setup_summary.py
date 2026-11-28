"""Setup summary: four cards from the existing checks; a failing check leaves only its card null."""
import asyncio

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api import calls, setup_summary, system, wizard
from services import connection_check, onboarding
from services.connection_check import Check, Report
from services.principal import Principal, get_principal
from services.route_policy import enforce

ADMIN = Principal('user', 'fixture-admin', 'admin', frozenset({'config.read', 'config.approve', 'calls.read'}), True)
VIEWER = Principal('user', 'fixture-viewer', 'viewer', frozenset({'config.read', 'calls.read'}), False)


def _check(key, status):
    return Check(id=key, title=key, status=status, detail='', fix='', source='fixture')


@pytest.fixture
def sources(monkeypatch):
    async def asterisk_status():
        return {'mode': 'local', 'manifest': None, 'live': {'ari_reachable': True, 'asterisk_version': '20.9.0'}}

    async def system_health():
        return {'ai_engine': {'status': 'connected', 'details': {}}, 'local_ai_server': {'status': 'error'}}

    async def provider_health(principal):
        return calls.ProviderHealthResponse(providers={
            'openai_llm': calls.ProviderHealthStatus(status='error', total=4, failures=3, summary='1/4'),
            'local_stt': calls.ProviderHealthStatus(status='degraded', total=10, failures=1, summary='9/10'),
            'local_tts': calls.ProviderHealthStatus(status='healthy', total=10, failures=0, summary='10/10'),
            'removed_provider': calls.ProviderHealthStatus(status='error', total=1, failures=1, summary='0/1'),
        })

    async def engine_ready():
        return {'reachable': True, 'ready': True, 'ari_connected': True, 'transport_ok': True,
                'provider_ok': True, 'pipeline_ok': True}

    async def report():
        return Report(checks=[_check('ari_reachable', 'pass'), _check('dialplan_loaded', 'fail'),
                              _check('test_call', 'fail'), _check('selinux', 'warn'), _check('rtp_listening', 'unknown')],
                      ports=[])

    config = {'providers': {'OpenAI_LLM': {'enabled': True}, 'local_stt': {}, 'local_tts': {'enabled': False},
                            'notes': 'not a provider'}}
    monkeypatch.setattr(system, 'asterisk_status', asterisk_status)
    monkeypatch.setattr(system, 'get_system_health', system_health)
    monkeypatch.setattr(system, '_running_release', lambda: {'version': '8.0.0', 'updated_at': None})
    monkeypatch.setattr(calls, 'get_providers_health', provider_health)
    monkeypatch.setattr(onboarding, 'effective_config', lambda: config)
    monkeypatch.setattr(wizard, '_probe_engine_readiness', engine_ready)
    monkeypatch.setattr(connection_check, 'report', report)
    return monkeypatch


def _client(principal=ADMIN):
    app = FastAPI(dependencies=[Depends(enforce)])
    from services.route_policy import ADMIN as ADMIN_POLICY, router_policy
    router_policy(setup_summary.router, ADMIN_POLICY)
    app.include_router(setup_summary.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: principal
    return TestClient(app)


def test_four_cards_from_existing_checks(sources):
    body = _client().get('/api/setup/summary').json()
    assert body['asterisk'] == {'connected': True, 'version': '20.9.0'}
    assert body['engine'] == {'healthy': True, 'version': '8.0.0'}
    # Same counts as the Providers header: enabled unless false; failing is error or degraded health.
    assert body['providers'] == {'configured': 3, 'enabled': 2, 'failing': 2}
    assert body['readiness'] == {'ready': True, 'failing_checks': 2}


def test_one_failing_check_nulls_only_its_card(sources):
    async def broken():
        raise RuntimeError('probe failed')
    sources.setattr(system, 'asterisk_status', broken)
    sources.setattr(connection_check, 'report', broken)
    body = _client().get('/api/setup/summary').json()
    assert body['asterisk'] is None and body['readiness'] is None
    assert body['engine'] == {'healthy': True, 'version': '8.0.0'}
    assert body['providers']['configured'] == 3


def test_slow_check_is_bounded(sources):
    async def slow():
        await asyncio.sleep(5)
    sources.setattr(setup_summary, '_TIMEOUT', 0.05)
    sources.setattr(system, 'get_system_health', slow)
    body = _client().get('/api/setup/summary').json()
    assert body['engine'] is None and body['asterisk'] is not None


def test_engine_down_and_unknown_version(sources):
    async def down():
        return {'ai_engine': {'status': 'error', 'details': {'error': 'Unreachable'}}}
    sources.setattr(system, 'get_system_health', down)
    sources.setattr(system, '_running_release', lambda: {'version': 'unknown', 'updated_at': None})
    assert _client().get('/api/setup/summary').json()['engine'] == {'healthy': False, 'version': None}


def test_requires_administrator(sources):
    assert _client(VIEWER).get('/api/setup/summary').status_code == 403
