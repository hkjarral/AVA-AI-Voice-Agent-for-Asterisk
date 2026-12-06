"""MCP is an explicit access decision recorded in the private access outbox."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from api import users
from services import mcp_settings
from services.accounts import AccountStore, account_db_path
from services.revisions import RevisionStore


@pytest.fixture
def settings_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "mcp-transport-fixture")
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("fixture-admin")}})
    app = FastAPI()
    app.include_router(users.router, prefix="/api/users")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub":"admin"})
    return client


URL = "/api/users/mcp-server"


def test_observation_is_fail_closed_and_creates_no_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path))
    assert not mcp_settings.is_enabled()
    assert not list(tmp_path.iterdir())
    path = account_db_path()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=7")
    assert not mcp_settings.is_enabled()
    path.write_bytes(b"not a database")
    assert not mcp_settings.is_enabled()


def test_enabled_state_persists_is_audited_once_and_stale_writes_refused(settings_client):
    client = settings_client
    assert client.get(URL).json() == {"enabled":False}
    def set_on():
        return client.put(URL,json={"expected":False,"enabled":True}).status_code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _:set_on(), range(2))) == [200,409]
    assert mcp_settings.is_enabled()
    assert client.put(URL,json={"expected":True,"enabled":True}).status_code == 200
    history = RevisionStore().list(target="mcp_server")
    assert len(history) == 1
    assert history[0].changes == [{"path":"enabled","before":False,"after":True}]
    assert history[0].actor_id == "admin"
    assert client.put(URL,json={"expected":True,"enabled":False}).json() == {"enabled":False}
    assert not mcp_settings.is_enabled()
    assert len(RevisionStore().list(target="mcp_server")) == 2


def test_admin_only_strict_boolean_and_no_expanded_inputs(settings_client):
    client = settings_client
    assert client.put(URL,json={"expected":False,"enabled":"true"}).status_code == 422
    assert client.put(URL,json={"expected":False,"enabled":True,"allow":["other"]}).status_code == 422
    viewer = AccountStore().create("observer","fixture-password","viewer",[],actor="admin")
    client.headers["Authorization"] = "Bearer "+auth.create_access_token({"sub":"u:"+viewer.id,"tv":viewer.token_version})
    assert client.get(URL).status_code == 403
    assert client.put(URL,json={"expected":False,"enabled":True}).status_code == 403
    assert not mcp_settings.is_enabled()


def test_upgrade_from_previous_schema_preserves_operator_and_creates_disabled_setting(settings_client):
    store = AccountStore()
    created = store.create("deskoperator", "fixture-password", "viewer", [], actor="admin")
    with store.transaction() as db:
        db.execute("DROP TABLE mcp_access")
        db.execute("DELETE FROM schema_migrations WHERE version >= 8")
        db.execute("PRAGMA user_version=7")
    assert not mcp_settings.is_enabled()
    assert settings_client.put(URL,json={"expected":False,"enabled":True}).status_code == 200
    assert AccountStore().get(created.id).username == "deskoperator"
    assert mcp_settings.is_enabled()


def test_interrupted_history_delivery_keeps_one_durable_access_event(settings_client, monkeypatch):
    from services import account_audit
    monkeypatch.setattr(mcp_settings, "deliver_after_write", lambda store: None)
    assert settings_client.put(URL,json={"expected":False,"enabled":True}).status_code == 200
    assert mcp_settings.is_enabled()
    account_audit.flush_pending()
    account_audit.flush_pending()
    assert len(RevisionStore().list(target="mcp_server")) == 1
