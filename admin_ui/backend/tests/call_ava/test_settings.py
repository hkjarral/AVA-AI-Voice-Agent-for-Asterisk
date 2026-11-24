from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from api import call_ava as api
from services import call_ava as settings
from services.principal import Principal, get_principal
from services.revisions import RevisionStore
from services.route_policy import enforce

ADMIN = Principal("user","fixture-admin","operator",frozenset({"config.read","config.approve"}),True)
VIEWER = Principal("user","fixture-viewer","reader",frozenset({"config.read"}),False)


@pytest.fixture
def client(tmp_path,monkeypatch):
    state=tmp_path/"admin"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(state))
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(api.router,prefix="/api/call-ava")
    app.dependency_overrides[get_principal]=lambda: ADMIN
    with TestClient(app) as c:
        yield c, app, state


def test_lazy_pin_install_is_idempotent_across_simultaneous_reads(client):
    c, _, state = client
    for _ in range(2):
        settings.initialize()
    with sqlite3.connect(state/"accounts.db") as db:
        assert db.execute("SELECT enabled,pin FROM call_ava_settings").fetchall()==[(1,None)]
    with ThreadPoolExecutor(4) as pool:
        pins = list(pool.map(lambda _: c.get("/api/call-ava").json()["pin"], range(8)))
    assert len(set(pins)) == 1 and len(pins[0]) == 6 and pins[0].isdigit()
    assert settings.valid_pin(pins[0])
    assert c.get("/api/call-ava").json()["extension"] is None


@pytest.mark.parametrize("bad", ["000000","456789","987654","890123","098765","１２３４５６"])
def test_reject_obvious_pins(bad):
    assert not settings.valid_pin(bad)


def test_settings_scope_revision_and_pin_projection(client):
    c, app, state = client
    original=c.get("/api/call-ava").json()
    spec={"expected_version":original["version"],"enabled":True,"allowlist":["41","42"],"engine":None}
    assert c.put("/api/call-ava",json=spec).status_code==200
    assert c.put("/api/call-ava",json=spec).status_code==409
    saved=c.get("/api/call-ava").json()
    resp=c.post("/api/call-ava/regenerate-pin",json={"expected_version":saved["version"]})
    assert resp.status_code==200 and not resp.json().get("pin")
    new=c.get("/api/call-ava").json()
    assert original["pin"]!=new["pin"] and new["allowlist"]==["41","42"]
    revisions=RevisionStore().list(target="call_ava")
    assert len(revisions)==2 and revisions[0].summary=="Call AVA PIN regenerated"
    evidence=json.dumps([r.changes for r in revisions])
    assert original["pin"] not in evidence and new["pin"] not in evidence and '"41"' not in evidence
    app.dependency_overrides[get_principal]=lambda: VIEWER
    public=c.get("/api/call-ava")
    assert public.status_code==200 and public.json()["pin_set"] and new["pin"] not in public.text
    assert c.post("/api/call-ava/regenerate-pin",json={"expected_version":new["version"]}).status_code==403


def test_shared_legacy_location_never_receives_phone_pin(client,monkeypatch):
    c, _, _=client
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR")
    assert c.get("/api/call-ava").status_code==503


def test_upgrade_existing_accounts_preserves_users_and_excludes_pin_from_export(client):
    from services import account_backup
    from services.accounts import AccountStore

    c, _, state = client
    store = settings.initialize()
    store.create("desk-admin", "synthetic-password", "admin", ())
    before = account_backup.export_snapshot()
    with sqlite3.connect(state / "accounts.db") as db:
        db.execute("DROP TABLE call_ava_settings")
        db.execute("DELETE FROM schema_migrations WHERE version=10")
        db.execute("PRAGMA user_version=9")
    first = c.get("/api/call-ava")
    assert first.status_code == 200 and first.headers["Cache-Control"] == "no-store"
    pin = first.json()["pin"]
    assert c.get("/api/call-ava").json()["pin"] == pin
    assert account_backup.export_snapshot() == before and pin.encode() not in before
    with AccountStore().transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM schema_migrations WHERE version=10").fetchone()[0] == 1
