import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from api import users
from services.accounts import AccountStore
from services.revisions import RevisionStore


@pytest.fixture()
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "test-only-account-signing")
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("fixture-recovery")}})
    app = FastAPI()
    app.include_router(users.router, prefix="/api/users")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub":"admin"})
    return client, tmp_path


def test_viewer_cannot_read_or_mutate_and_recovery_is_immutable(site):
    client, _ = site
    recovery = client.get("/api/users").json()["users"][0]
    assert recovery["id"] == "recovery" and recovery["is_recovery"] and "outbound.call" not in recovery["capabilities"]
    for method, path, body in [("PATCH","/recovery",{"role":"viewer"}),("POST","/recovery/password",{"password":"ignored-fixture"}),
                                ("POST","/recovery/disabled",{"disabled":True})]:
        assert client.request(method,"/api/users"+path,json=body).status_code == 409
    viewer = AccountStore().create("viewer","fixture-viewer","viewer")
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub":"u:"+viewer.id,"tv":viewer.token_version})
    for method,path,body in [("GET","",None),("POST","",{"username":"test","password":"ignored-fixture","role":"viewer"}),
             ("PATCH","/recovery",{"role":"viewer"}),("POST","/recovery/password",{"password":"ignored-fixture"}),
             ("POST","/recovery/disabled",{"disabled":True})]:
        assert client.request(method,"/api/users"+path,json=body).status_code == 403


def test_named_writes_record_operator_once_and_keep_password_out_of_all_public_fields(site):
    client, root = site
    created = client.post("/api/users",json={"username":"staff","password":"private-create-fixture","role":"viewer"})
    assert created.status_code == 201, created.text
    target = created.json()["id"]
    request_headers={"Idempotency-Key":str(uuid.uuid4())}
    for _ in range(2):
        assert client.patch("/api/users/"+target,json={"extra_capabilities":["outbound.call"]}).status_code == 200
        assert client.post(f"/api/users/{target}/disabled",json={"disabled":True}).status_code == 200
        assert client.post(f"/api/users/{target}/password",json={"password":"private-reset-fixture"},headers=request_headers).status_code == 200
    history = RevisionStore().list(target="user:"+target)
    assert len(history) == 4 and all(row.actor_id == "admin" and row.state == "committed" for row in history)
    reset = [r for r in history if "password" in r.summary.lower()][0]
    assert reset.changes == [{"path":"password","before":{"secret":True},"after":{"secret":True}}]
    listing = client.get("/api/users").text
    assert "password" not in listing and "token_version" not in listing
    for file in [*root.glob("config_revisions.db*"),*root.glob("accounts.db*")]:
        assert b"private-create-fixture" not in file.read_bytes() and b"private-reset-fixture" not in file.read_bytes()


def test_journal_outage_event_commits_with_account_and_redrives_exactly_once(site, monkeypatch):
    from services.account_audit import flush_pending
    client, _ = site
    with monkeypatch.context() as m:
        def offline(*args, **kwargs): raise OSError("private-fixture")
        m.setattr(RevisionStore,"append_access_event",offline)
        response=client.post("/api/users",json={"username":"dispatched","password":"fixture-password","role":"viewer"})
        assert response.status_code == 201 and "private-fixture" not in response.text
    target=response.json()["id"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: flush_pending(),range(3)))
    assert len(RevisionStore().list(target="user:"+target)) == 1
    data = AccountStore().get(target)
    assert data.username == "dispatched"


def test_malformed_password_request_does_not_reflect_submitted_value(site):
    client,_=site
    marker="private-submitted-fixture"
    result=client.post("/api/users",json={"username":"bad","role":"viewer","password":{"invalid":marker}})
    assert result.status_code == 422 and marker not in result.text


def test_deliberate_same_password_reset_revokes_old_sessions_and_replay_is_harmless(site):
    client,_=site
    store=AccountStore()
    account=store.create("reset-check","same-fixture-password","viewer")
    target="/api/users/"+account.id+"/password"
    key={"Idempotency-Key":str(uuid.uuid4())}
    for _ in range(2):
        assert client.post(target,json={"password":"same-fixture-password"},headers=key).status_code==200
    assert store.get(account.id).token_version==account.token_version+1
    assert client.post(target,json={"password":"new-fixture-password"}).status_code==200
    assert client.post(target,json={"password":"same-fixture-password"},headers=key).status_code==200
    assert store.verify("reset-check","new-fixture-password") is not None


def test_retry_after_history_append_does_not_duplicate_audit(site, monkeypatch):
    from services.account_audit import flush_pending
    client, _ = site
    append = RevisionStore.append_access_event
    def lost_ack(store, event):
        append(store, event)
        raise OSError("fixture-lost-ack")

    with monkeypatch.context() as m:
        m.setattr(RevisionStore, "append_access_event", lost_ack)
        result=client.post("/api/users",json={"username":"retry","password":"fixture-password","role":"viewer"})
        assert result.status_code == 201
    target = "user:"+result.json()["id"]
    assert len(RevisionStore().list(target=target)) == 1
    flush_pending()
    assert len(RevisionStore().list(target=target)) == 1


@pytest.mark.parametrize("action", ["access", "disabled"])
def test_delayed_retry_preserves_intervening_operator_decision(site, action):
    client, _ = site
    user = client.post("/api/users", json={"username":"staff", "role":"viewer", "password":"fixture-password"}).json()
    base = "/api/users/"+user["id"]
    submit = (lambda value, headers: client.patch(base, json={"extra_capabilities":value},headers=headers)
              ) if action == "access" else (
              lambda value, headers: client.post(base+"/disabled",json={"disabled":value},headers=headers))
    first, second = (["calls.content"], []) if action == "access" else (False, True)
    if action == "disabled":
        user = submit(True,{}).json()
    first_headers={"Idempotency-Key":str(uuid.uuid4()),"If-Match":'"'+user["edit_version"]+'"'}
    once = submit(first,first_headers)
    assert once.status_code == 200
    assert submit(second,{}).status_code == 200
    current = next(r for r in client.get("/api/users").json()["users"] if r["id"]==user["id"])
    before = len(RevisionStore().list(target="user:"+user["id"]))
    replay = submit(first,first_headers)
    assert replay.status_code == 200 and replay.json() == current
    assert submit(first,{**first_headers,"Idempotency-Key":str(uuid.uuid4())}).status_code == 412
    assert len(RevisionStore().list(target="user:"+user["id"])) == before


def test_compacted_receipt_cannot_reapply_grant_and_restore_rejects_old_intent(site):
    client, _ = site
    user = client.post("/api/users",json={"username":"staff","role":"viewer","password":"fixture-password"}).json()
    path = "/api/users/"+user["id"]
    first={"Idempotency-Key":str(uuid.uuid4()),"If-Match":'"'+user["edit_version"]+'"'}
    body = {"extra_capabilities":["calls.content"]}
    assert client.patch(path,json=body,headers=first).status_code == 200
    from services.accounts import AccountAction
    store = AccountStore()
    current = client.patch(path,json={"extra_capabilities":[]}).json()
    # Only the newest 64 versioned receipts per actor/target/operation are kept.
    for _ in range(65):
        store.update(user["id"], extra_capabilities=[], actor="admin",
                     action=AccountAction("recovery", str(uuid.uuid4()), current["edit_version"]))
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM account_mutation_receipts WHERE account_id=?",
                          (user["id"],)).fetchone()[0] == 64
    assert client.patch(path,json=body,headers=first).status_code == 412
    from services import account_backup
    saved = account_backup.parse(account_backup.export_snapshot())
    account_backup.restore(saved, uuid.uuid4().hex, "admin")
    stale={"Idempotency-Key":str(uuid.uuid4()),"If-Match":'"'+current["edit_version"]+'"'}
    assert client.patch(path,json=body,headers=stale).status_code == 412
    assert not AccountStore().get(user["id"]).extra_capabilities

def test_key_only_request_replays_after_restore_and_returns_current_account(site):
    from services import account_backup
    client, _ = site
    user = client.post("/api/users",json={"username":"staff","role":"viewer","password":"fixture-password"}).json()
    path = "/api/users/"+user["id"]+"/disabled"
    headers={"Idempotency-Key":str(uuid.uuid4())}
    assert client.post(path,json={"disabled":True},headers=headers).status_code == 200
    assert client.post(path,json={"disabled":False}).status_code == 200
    snapshot=account_backup.parse(account_backup.export_snapshot())
    account_backup.restore(snapshot, uuid.uuid4().hex, "admin")
    replay=client.post(path,json={"disabled":True},headers=headers)
    assert replay.status_code == 200 and not replay.json()["disabled"]
    assert replay.json()["edit_version"] == AccountStore().get(user["id"]).edit_version
