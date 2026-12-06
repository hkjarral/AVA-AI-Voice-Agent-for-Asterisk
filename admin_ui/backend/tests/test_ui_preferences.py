"""Per-account Admin UI display preferences stored in the Admin account database."""
import sqlite3

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services.principal import Principal, get_principal
from services.route_policy import enforce

ALICE = Principal('user', 'fixture-alice', 'alice', frozenset({'config.read', 'calls.read'}), False)
BOB = Principal('user', 'fixture-bob', 'bob', frozenset({'config.read'}), False)


@pytest.fixture
def store(tmp_path, monkeypatch):
    from services import accounts, ui_preferences
    path = tmp_path / 'accounts.db'
    monkeypatch.setattr(accounts, 'account_db_path', lambda: path)
    monkeypatch.setattr(accounts, '_legacy', lambda: {})
    return ui_preferences, accounts.AccountStore(path), path


@pytest.fixture
def client(store):
    from api import ui_preferences as route
    actor = [ALICE]
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(route.router, prefix='/api')
    app.dependency_overrides[get_principal] = lambda: actor[0]
    with TestClient(app) as test_client:
        yield test_client, actor


def test_migration_records_version_and_creates_table(store):
    _, _, path = store
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=40').fetchone()
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ui_preferences'").fetchone()
        assert db.execute('PRAGMA user_version').fetchone()[0] >= 40


def test_put_merges_top_level_keys_per_account(client):
    test_client, actor = client
    assert test_client.get('/api/ui/preferences').json() == {}
    first = {'dashboard': {'calls_window': '1h', 'outcomes_period': '7d', 'quality_period': '24h'}}
    assert test_client.put('/api/ui/preferences', json=first).json() == first
    merged = test_client.put('/api/ui/preferences', json={'history': {'period': 'all'}}).json()
    assert merged == {**first, 'history': {'period': 'all'}}
    # Shallow: a top-level key is replaced as a whole.
    replaced = test_client.put('/api/ui/preferences', json={'dashboard': {'calls_window': '24h'}}).json()
    assert replaced == {'dashboard': {'calls_window': '24h'}, 'history': {'period': 'all'}}
    assert test_client.put('/api/ui/preferences', json={'history': None}).json() == {'dashboard': {'calls_window': '24h'}}
    actor[0] = BOB
    assert test_client.get('/api/ui/preferences').json() == {}
    actor[0] = ALICE
    assert test_client.get('/api/ui/preferences').json() == {'dashboard': {'calls_window': '24h'}}


@pytest.mark.parametrize('body', [[], 'text', 5, None])
def test_put_rejects_non_object_body(client, body):
    test_client, _ = client
    assert test_client.put('/api/ui/preferences', json=body).status_code == 422
    assert test_client.get('/api/ui/preferences').json() == {}


def test_put_rejects_blob_over_8kb_without_saving(client):
    test_client, _ = client
    assert test_client.put('/api/ui/preferences', json={'history': {'period': 'all'}}).status_code == 200
    response = test_client.put('/api/ui/preferences', json={'big': 'x' * 8200})
    assert response.status_code == 413
    assert test_client.get('/api/ui/preferences').json() == {'history': {'period': 'all'}}


def test_recovery_logins_keep_separate_preferences(store):
    module, _, _ = store
    first = Principal('user', 'recovery', 'admin', frozenset(), True)
    second = Principal('user', 'recovery', 'operator', frozenset(), True)
    assert module.owner(first) != module.owner(second)
    module.update(module.owner(first), {'history': {'period': '7d'}})
    assert module.read(module.owner(second)) == {}


def test_deleting_account_removes_its_preferences(store):
    module, accounts_store, path = store
    account = accounts_store.create('fixture-user', 'long-enough-password', 'viewer')
    module.update(account.id, {'history': {'period': 'all'}})
    with sqlite3.connect(path) as db:
        db.execute('DELETE FROM accounts WHERE id=?', (account.id,))
    assert module.read(account.id) == {}


def test_service_and_token_principals_are_refused(client):
    test_client, actor = client
    actor[0] = Principal('token', 'fixture-token', 'token', frozenset({'config.read'}), False)
    assert test_client.get('/api/ui/preferences').status_code == 403


def test_put_cannot_overwrite_server_owned_notice_state(client, store):
    module, _, _ = store
    test_client, _ = client
    module.mutate('fixture-alice', lambda prefs: {**prefs, 'notices': {'read': ['update:v8.0.1'], 'dismissed': []}})
    for value in ({'read': []}, None):
        assert test_client.put('/api/ui/preferences', json={'notices': value, 'history': {'period': '7d'}}).status_code == 422
    assert test_client.get('/api/ui/preferences').json() == {'notices': {'read': ['update:v8.0.1'], 'dismissed': []}}
