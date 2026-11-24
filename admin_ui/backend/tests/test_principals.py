import importlib.util
import subprocess
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest
from jose import jwt

import auth
from services.accounts import AccountStore, CAPABILITIES
from services.principal import Principal, get_principal


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "local-fixture-session-signing")
    auth.save_users({"admin":{"username":"admin", "hashed_password":auth.get_password_hash("legacy-fixture")}})
    app = FastAPI()
    app.include_router(auth.router,prefix="/api/auth")
    @app.get("/identity")
    async def identity(p=Depends(get_principal)):
        return {"id":p.id, "kind":p.kind}
    @app.get("/ordinary")
    async def ordinary(_=Depends(auth.get_current_user)):
        return {"ok":True}
    return TestClient(app), AccountStore()


def login(client, username, password):
    res=client.post("/api/auth/login",data={"username":username,"password":password})
    assert res.status_code==200
    return res.json()["access_token"]


def bearer(token):
    return {"Authorization":"Bearer "+token}


def test_existing_admin_token_and_rollback(site,tmp_path):
    client,_=site
    old=auth.create_access_token({"sub":"admin"})
    info=client.get("/api/auth/me",headers=bearer(old)).json()
    assert info["role"]=="admin" and info["is_recovery"] and set(info["capabilities"])==set(CAPABILITIES)-{"outbound.call"}
    token=login(client,"admin","legacy-fixture")
    # The 7.x recovery subject remains verifiable in source distributions and shallow clones.
    claims = jwt.decode(token, auth.SECRET_KEY, algorithms=[auth.ALGORITHM])
    assert claims["sub"] == "admin" and "tv" not in claims
    assert auth.load_users()[claims["sub"]]["username"] == "admin"


def test_previous_release_handler_accepts_new_recovery_token(site, tmp_path):
    client, _ = site
    token = login(client, "admin", "legacy-fixture")
    # Run the original route itself when its Git object is available locally.
    root=Path(__file__).resolve().parents[3]
    import shutil
    if not shutil.which("git"):
        pytest.skip("Git is unavailable for the previous-release handler rehearsal")
    old = subprocess.run(["git", "show", "9f1cdfd2:admin_ui/backend/auth.py"], cwd=root, capture_output=True)
    if old.returncode:
        pytest.skip("Previous-release Git object is unavailable in this checkout")
    source = old.stdout
    path=tmp_path/"legacy_auth.py"
    path.write_bytes(source)
    spec=importlib.util.spec_from_file_location("legacy_auth",path)
    legacy=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    legacy.SECRET_KEY,legacy.USERS_PATH=auth.SECRET_KEY,auth.USERS_PATH
    app=FastAPI()
    app.include_router(legacy.router,prefix="/api/auth")
    assert TestClient(app).get("/api/auth/me",headers=bearer(token)).json()["username"]=="admin"


def test_named_session_reloads_grants_and_rejects_disable_reset_delete(site):
    client,store=site
    acc=store.create("staff","fixture-user","viewer")
    token=login(client,"Staff","fixture-user")
    headers=bearer(token)
    claims=jwt.decode(token,auth.SECRET_KEY,algorithms=[auth.ALGORITHM])
    assert claims["sub"]=="u:"+acc.id and claims["tv"]==acc.token_version
    assert client.get("/identity",headers=headers).json()=={"id":acc.id,"kind":"user"}
    assert client.get("/ordinary",headers=headers).status_code==403
    first=client.get("/api/auth/me",headers=headers).json()
    assert first["username"]=="staff" and not first["is_recovery"] and first["role"]=="viewer"
    assert set(first["capabilities"])=={"calls.read","config.read"}
    store.update(acc.id,extra_capabilities={"calls.content"})
    assert "calls.content" in client.get("/api/auth/me",headers=headers).json()["capabilities"]
    store.set_disabled(acc.id,True)
    assert client.get("/api/auth/me",headers=headers).status_code==401
    store.set_disabled(acc.id,False)
    assert client.get("/api/auth/me",headers=headers).status_code==401
    headers=bearer(login(client,"staff","fixture-user"))
    store.set_password(acc.id,"replacement")
    assert client.get("/identity",headers=headers).status_code==401
    headers=bearer(login(client,"staff","replacement"))
    store.delete(acc.id)
    assert client.get("/identity",headers=headers).status_code==401


def test_shadowed_named_identity_and_forged_version_type_denied(site):
    client,store=site
    acc=store.create("staff","fixture-user","admin")
    token=login(client,"staff","fixture-user")
    for tv in (True, str(acc.token_version), None):
        assert client.get("/identity",headers=bearer(auth.create_access_token({"sub":"u:"+acc.id,"tv":tv}))).status_code==401
    users=auth.load_users()
    users["Staff"]={"username":"Staff","hashed_password":auth.get_password_hash("other")}
    auth.save_users(users)
    assert client.get("/identity",headers=bearer(token)).status_code==401
    assert client.post("/api/auth/login",data={"username":"staff","password":"fixture-user"}).status_code==401


def test_named_user_changes_own_password_without_updating_recovery(site):
    client,store=site
    store.create("staff","old","viewer")
    before=auth.load_users()
    headers=bearer(login(client,"staff","old"))
    assert client.post("/api/auth/change-password",headers=headers,json={"old_password":"incorrect","new_password":"changed"}).status_code==400
    assert client.post("/api/auth/change-password",headers=headers,json={"old_password":"old","new_password":"changed"}).status_code==200
    assert client.get("/api/auth/me",headers=headers).status_code==401 and auth.load_users()==before
    assert login(client,"staff","changed")


def test_delegated_principal_requires_grants_on_both_parties():
    user=Principal("user","one","operator",frozenset({"calls.read","config.read"}),False)
    service=Principal("service","chat","gateway",frozenset({"calls.read","outbound.call"}),False,on_behalf_of=user)
    assert service.has("calls.read") and not service.has("config.read") and not service.has("outbound.call")


@pytest.mark.asyncio
async def test_open_stream_rechecks_grants_then_closes_after_disablement(site, monkeypatch):
    from starlette.requests import Request
    from services import principal as identities
    client, store = site
    account = store.create("stream-viewer", "fixture", "viewer")
    token = login(client, "stream-viewer", "fixture")
    request = Request({"type":"http","method":"GET","path":"/api/system/live-status/stream",
                       "headers":[(b"authorization",("Bearer "+token).encode())]})
    before = await identities.get_principal(request)
    now = [200.]
    monkeypatch.setattr(identities, "_clock", lambda: now[0])
    assert await identities.stream_principal(request,before) == before
    store.update(account.id, extra_capabilities={"calls.content"})
    now[0] += 31
    changed = await identities.stream_principal(request,before)
    assert changed.has("calls.content")
    store.set_disabled(account.id,True)
    now[0] += 31
    assert await identities.stream_principal(request,changed) is None
