from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from api import users
from services import api_tokens
from services.accounts import AccountStore
from services.revisions import RevisionStore


@pytest.fixture
def access(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "api-token-fixture-signing")
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("fixture-admin")}})
    app=FastAPI()
    app.include_router(users.router,prefix="/api/users")
    client=TestClient(app)
    client.headers["Authorization"]="Bearer "+auth.create_access_token({"sub":"admin"})
    return client,tmp_path


def test_token_disclosed_once_with_read_only_scopes_and_value_free_audit(access):
    client,root=access
    headers={"Idempotency-Key":str(uuid.uuid4())}
    data={"name":"Reporting","scopes":["calls.read","config.read"]}
    created=client.post("/api/users/tokens",json=data,headers=headers)
    assert created.status_code==201 and "no-store" in created.headers["cache-control"]
    result=created.json()
    token, ident=result["token"],result["id"]
    assert re.fullmatch(r"ava_[A-Za-z0-9_-]{43}",token)
    retry=client.post("/api/users/tokens",json=data,headers=headers)
    assert retry.status_code==409 and token not in retry.text
    listed=client.get("/api/users/tokens")
    assert [r["id"] for r in listed.json()["tokens"]]==[ident] and token not in listed.text and 'token_hash' not in listed.text
    principal=api_tokens.verify_token(token)
    assert principal.id==ident and principal.scopes=={"calls.read","config.read"}
    assert api_tokens.verify_token(token[:-1]+"!") is None
    for _ in range(2): assert client.delete("/api/users/tokens/"+ident).status_code==204
    assert api_tokens.verify_token(token) is None
    rows=RevisionStore().list(target="api_token:"+ident)
    assert len(rows)==2 and {r.actor_id for r in rows}=={"admin"}
    for file in [*root.glob("accounts.db*"), *root.glob("config_revisions.db*")]:
        assert token.encode() not in file.read_bytes()


def test_token_expiry_and_minute_bounded_usage(access,monkeypatch):
    client,_=access
    now=datetime(2030,1,1,tzinfo=timezone.utc)
    monkeypatch.setattr(api_tokens,"_now",lambda:now)
    res=client.post("/api/users/tokens",json={"name":"short","scopes":["calls.read"],"expires_at":(now+timedelta(minutes=2)).isoformat()})
    token=res.json()["token"]
    assert api_tokens.verify_token(token)
    first=client.get("/api/users/tokens").json()["tokens"][0]["last_used_at"]
    now+=timedelta(seconds=59)
    assert api_tokens.verify_token(token)
    assert client.get("/api/users/tokens").json()["tokens"][0]["last_used_at"]==first
    now+=timedelta(seconds=1)
    assert api_tokens.verify_token(token)
    assert client.get("/api/users/tokens").json()["tokens"][0]["last_used_at"]!=first
    now+=timedelta(minutes=1)
    assert api_tokens.verify_token(token) is None


def test_invalid_scopes_expiry_and_viewer_cannot_manage_tokens(access):
    client,_=access
    for data in [{"scopes":["outbound.call"]},{"scopes":[]},{"expires_at":"2020-01-01T00:00:00Z"},{"expires_at":"2040-01-01"}]:
        assert client.post("/api/users/tokens",json={"name":"bad","scopes":["calls.read"],**data}).status_code==422
    assert client.get("/api/users/tokens").json()["tokens"]==[]
    viewer=AccountStore().create("viewer","fixture-pass","viewer")
    client.headers["Authorization"]="Bearer "+auth.create_access_token({"sub":"u:"+viewer.id,"tv":viewer.token_version})
    assert client.get("/api/users/tokens").status_code==403
    assert client.post("/api/users/tokens",json={"name":"test","scopes":["calls.read"]}).status_code==403
    assert client.delete("/api/users/tokens/unknown").status_code==403


def test_real_token_scope_filters_transcript_and_revocation_returns_401(access, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from fastapi import Depends
    from api import v1
    from assistant.tools import calls
    from services.route_policy import enforce
    from src.core.call_history import CallRecord
    admin,_=access
    now=datetime.now(timezone.utc)
    row=CallRecord(call_id="fixture",start_time=now,end_time=now,caller_number="+12025550143",
                   conversation_history=[{"role":"user","content":"private fixture transcript"}])
    store=SimpleNamespace(get_by_call_id=AsyncMock(return_value=row))
    monkeypatch.setattr(calls,"get_call_history_store_async",AsyncMock(return_value=store))
    app=FastAPI(dependencies=[Depends(enforce)],openapi_url=None)
    app.include_router(v1.router,prefix="/api/v1")
    client=TestClient(app)
    monkeypatch.setattr(api_tokens,"_now",lambda:now)
    expiring=admin.post("/api/users/tokens",json={"name":"Expired fixture","scopes":["calls.read"],
                                                 "expires_at":(now+timedelta(seconds=1)).isoformat()}).json()
    now+=timedelta(seconds=1)
    assert client.get("/api/v1/calls/fixture",headers={"Authorization":"Bearer "+expiring["token"]}).status_code==401
    for grants, visible in [(["calls.read"],False),(["calls.read","calls.content"],True)]:
        token=admin.post("/api/users/tokens",json={"name":"API fixture","scopes":grants}).json()
        headers={"Authorization":"Bearer "+token["token"]}
        result=client.get("/api/v1/calls/fixture",headers=headers)
        assert result.status_code==200, result.text
        assert ("private fixture transcript" in result.text) is visible
        assert ("conversation_history" in result.json()["call"]) is visible
        assert admin.delete("/api/users/tokens/"+token["id"]).status_code==204
        assert client.get("/api/v1/calls/fixture",headers=headers).status_code==401


@pytest.mark.asyncio
async def test_every_non_versioned_route_rejects_a_real_api_bearer_before_handler(access, monkeypatch):
    import importlib.util
    from fastapi import HTTPException
    from fastapi.routing import iter_route_contexts
    from starlette.requests import Request
    from services.principal import get_principal
    import settings
    admin,_=access
    monkeypatch.setattr(settings,"USERS_PATH",auth.USERS_PATH)
    monkeypatch.setenv("ENABLE_API_DOCS","true")
    spec=importlib.util.spec_from_file_location("api_token_fixture_main",Path(__file__).resolve().parents[1]/"main.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    token=admin.post("/api/users/tokens",json={"name":"Enumerate","scopes":["calls.read","calls.content","config.read"]}).json()["token"]
    checked=set()
    for resolved in iter_route_contexts(module.app.routes):
        if resolved.path.startswith("/api/v1/") and resolved.path != "/api/v1/mcp":
            continue
        endpoint=getattr(resolved.route,"endpoint",getattr(resolved.route,"app",None))
        for method in (resolved.methods or {"MOUNT"}):
            request=Request({"type":"http","scheme":"http","server":("fixture.invalid",80),"method":method,
                             "path":resolved.path,"query_string":b"","endpoint":endpoint,
                             "headers":[(b"authorization",("Bearer "+token).encode())]})
            with pytest.raises(HTTPException) as denied:
                principal = await get_principal(request)
                if resolved.path == "/api/v1/mcp":
                    from services.route_policy import enforce
                    await enforce(request, principal)
            assert denied.value.status_code==403
            checked.add((method,resolved.path))
    assert {("POST","/api/auth/login"),("GET","/api/users/tokens"),("GET","/v1/models"),("GET","/docs")} <= checked


def test_concurrent_issuance_shares_one_receipt_and_reveal(access):
    client, _ = access
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    def issue_once(_):
        return client.post("/api/users/tokens",json={"name":"Concurrent","scopes":["config.read"]},headers=headers)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(issue_once, range(2)))
    assert sorted(result.status_code for result in results) == [201,409]
    assert sum("token" in result.json() for result in results) == 1
    tokens = client.get("/api/users/tokens").json()["tokens"]
    assert len(tokens) == 1 and len(RevisionStore().list(target="api_token:"+tokens[0]["id"])) == 1


def test_unexpected_stored_scope_shape_fails_closed(access):
    client, _ = access
    token = client.post("/api/users/tokens",json={"name":"Scope shape","scopes":["calls.read"]}).json()
    with AccountStore().transaction() as db:
        db.execute("UPDATE api_tokens SET scopes=? WHERE id=?",(json.dumps({"calls.read":False}),token["id"]))
    assert api_tokens.verify_token(token["token"]) is None


def test_creator_state_controls_scopes_and_status_on_each_request(access):
    _, _root = access
    store = AccountStore()
    creator = store.create('token-owner','long-fixture-password','admin')
    issued = api_tokens.issue(store,name='Report',scopes=['calls.content'],expires_at=None,actor=creator.username,creator_id=creator.id)
    token = issued['token']
    for role, disabled, reason in [('admin',False,None),('viewer',False,'creator no longer has calls.content'),('admin',True,'creator disabled'),('admin',False,None)]:
        store.update(creator.id,role=role)
        store.set_disabled(creator.id,disabled)
        assert bool(api_tokens.verify_token(token)) == (reason is None)
        assert api_tokens.list_tokens(store)[0]['suspended_reason']==reason
    store.delete(creator.id)
    assert api_tokens.verify_token(token) is None


def test_recovery_token_follows_host_recovery_state(access):
    client, _ = access
    item = client.post('/api/users/tokens',json={'name':'Recovery report','scopes':['calls.read']}).json()
    users=auth.load_users(); users['admin']['disabled']=True;auth.save_users(users)
    assert api_tokens.verify_token(item['token']) is None
    assert api_tokens.list_tokens(AccountStore())[0]['suspended_reason']=='creator disabled'


def test_access_audit_authenticates_immutable_actor_not_just_the_name(access):
    client,_=access
    record=client.post('/api/users/tokens',json={'name':'Audit check','scopes':['calls.read']}).json()
    rev=RevisionStore().list(target='api_token:'+record['id'])[0]
    assert rev.actor_id=='admin' and rev.actor_principal_id=='recovery'


def test_each_host_recovery_token_follows_its_issuing_login(access):
    client,_=access
    entries=auth.load_users();entries['secondary']={'username':'secondary','hashed_password':auth.get_password_hash('long-fixture-password')};auth.save_users(entries)
    store=AccountStore()
    first=api_tokens.issue(store,name='Primary',scopes=['calls.read'],expires_at=None,actor='admin',creator_id='recovery')
    second=api_tokens.issue(store,name='Secondary',scopes=['calls.read'],expires_at=None,actor='secondary',creator_id='recovery')
    assert api_tokens.verify_token(second['token'])
    entries['secondary']['disabled']=True;auth.save_users(entries)
    assert api_tokens.verify_token(first['token']) and not api_tokens.verify_token(second['token'])
