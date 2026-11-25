import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from api import pbx_catalog as api
from services.principal import Principal, get_principal
from services.route_policy import enforce

VIEWER = Principal("user", "invented", "Viewer", frozenset({"config.read"}), False)


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router, prefix="/api/pbx", dependencies=[Depends(enforce)])
    app.dependency_overrides[get_principal] = lambda: VIEWER
    with TestClient(app) as client:
        yield client, app


def test_viewer_may_read_settings_but_not_change(client, monkeypatch):
    c, app = client
    monkeypatch.setattr(
        api.settings,
        "read",
        lambda: {"version": 1, "enabled": {k: False for k in api.settings.GROUPS}},
    )
    assert c.get("/api/pbx/catalog/settings").status_code == 200
    response = c.put(
        "/api/pbx/catalog/settings",
        json={"expected": 1, "enabled": {k: True for k in api.settings.GROUPS}},
    )
    assert response.status_code == 403


def test_refused_and_validation_do_not_echo_input(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(api.catalog, "read", lambda *a: pytest.fail("no helper"))
    for value in ["pjsip show auths", "private-password;core stop now", "x" * 129]:
        response = c.post("/api/pbx/catalog/read", json={"command": value})
        assert response.status_code in (400, 422) and value not in response.text


def test_channel_counts_need_calls_read(client):
    c, _ = client
    assert (
        c.post(
            "/api/pbx/catalog/read", json={"command": "core show channels count"}
        ).status_code
        == 403
    )


def test_service_and_token_rejected(client):
    c, app = client
    for kind in ("service", "token"):
        app.dependency_overrides[get_principal] = lambda: Principal(
            kind, "invented", "x", frozenset({"config.read"}), False
        )
        assert (
            c.post(
                "/api/pbx/catalog/read", json={"command": "core show uptime"}
            ).status_code
            == 403
        )


def test_listing_schema_default_and_explicit_opt_in(client, monkeypatch):
    from unittest.mock import AsyncMock

    c, _ = client
    reader = AsyncMock(
        return_value={"coverage": "unknown", "data": None, "reason": "disabled"}
    )
    monkeypatch.setattr(api.catalog, "read", reader)
    assert (
        c.post(
            "/api/pbx/catalog/read", json={"command": "pjsip show contacts"}
        ).status_code
        == 200
    )
    assert reader.call_args.kwargs == {}
    assert (
        c.post(
            "/api/pbx/catalog/read",
            json={"command": "pjsip show contacts", "listing_schema": 2},
        ).status_code
        == 200
    )
    assert reader.call_args.kwargs == {"listing_schema": 2}
    for value in (True, "2", 3):
        assert (
            c.post(
                "/api/pbx/catalog/read",
                json={"command": "pjsip show contacts", "listing_schema": value},
            ).status_code
            == 422
        )


def test_active_endpoint_api_requires_calls_read_and_forwards_schema3(client, monkeypatch):
    from unittest.mock import AsyncMock
    c, app = client
    observe = AsyncMock(return_value={'coverage': 'unknown', 'data': None, 'reason': 'invalid_evidence'})
    monkeypatch.setattr(api.catalog, '_observe', observe)
    monkeypatch.setattr(api.catalog, 'enabled', lambda key: True)
    monkeypatch.setattr(api.catalog, '_pending', None)
    monkeypatch.setattr(api, '_active_reader', AsyncMock())
    body = {'command': 'pjsip show endpoints', 'listing_schema': 3}
    assert c.post('/api/pbx/catalog/read', json=body).status_code == 403
    observe.assert_not_awaited()
    app.dependency_overrides[get_principal] = lambda: Principal('user', 'invented', 'Admin', frozenset({'config.read', 'calls.read'}), True)
    assert c.post('/api/pbx/catalog/read', json=body).status_code == 200
    assert observe.call_args.kwargs == {'listing_schema': 3}


@pytest.mark.parametrize('change', ['disable', 'password', 'demote', 'unchanged', 'recovery'])
def test_active_endpoint_reauthenticates_real_session_after_paused_helper(tmp_path, monkeypatch, change):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import auth
    from services.accounts import AccountStore

    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(tmp_path))
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'users.json'))
    monkeypatch.setattr(auth, 'SECRET_KEY', 'synthetic-active-read-session-key')
    auth.save_users({'admin': {'username': 'admin', 'hashed_password': auth.get_password_hash('synthetic-recovery')}})
    store = AccountStore()
    person = store.create('SyntheticAdmin', 'synthetic-password', 'admin')
    # Existing recovery semantics remain distinct from named account snapshots.
    if change == 'recovery':
        token = auth.create_access_token({'sub': 'admin', 'pv': auth.recovery_password_version('admin', auth.get_user('admin').hashed_password)})
    else:
        token = auth.create_access_token({'sub': 'u:' + person.id, 'tv': person.token_version, 'ag': person.session_generation})
    app = FastAPI()
    app.include_router(api.router, prefix='/api/pbx', dependencies=[Depends(enforce)])
    entered, release = threading.Event(), threading.Event()
    async def observe(*args, **kwargs):
        entered.set()
        assert await asyncio.to_thread(release.wait, 3)
        return {'coverage': 'known', 'data': {'schema_version': 3, 'in_use_endpoints': 1}}
    monkeypatch.setattr(api.catalog, '_observe', observe)
    monkeypatch.setattr(api.catalog, 'enabled', lambda key: True)
    monkeypatch.setattr(api.catalog, '_pending', None)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, '/api/pbx/catalog/read',
                              json={'command': 'pjsip show endpoints', 'listing_schema': 3},
                              headers={'Authorization': 'Bearer ' + token})
        assert entered.wait(3)
        try:
            if change == 'disable':
                store.set_disabled(person.id, True)
            elif change == 'password':
                store.set_password(person.id, 'replacement-password')
            elif change == 'demote':
                store.update(person.id, role='viewer')
        finally:
            release.set()
        response = pending.result(timeout=5)
    if change in {'disable', 'password', 'demote'}:
        assert response.status_code in {401, 403}
        assert 'in_use_endpoints' not in response.text
    else:
        assert response.status_code == 200 and response.json()['data']['in_use_endpoints'] == 1
