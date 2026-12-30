import importlib.util
import subprocess
import time
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest
import jwt

import auth
from services.accounts import AccountStore, CAPABILITIES
from services.principal import Principal, get_principal


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "local-fixture-session-signing-key-for-auth-tests-only")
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


def test_session_validation_keeps_expiring_hs256_sessions_only(site):
    client, _ = site
    claims = {"sub": "admin", "exp": int(time.time()) + 600}
    # Older recovery sessions do not require a password version or a token ID.
    legacy = jwt.encode(claims, auth.SECRET_KEY, algorithm="HS256")
    assert client.get("/api/auth/me", headers=bearer(legacy)).status_code == 200

    for token in (
        "invalid",
        jwt.encode(claims, "unrelated-fixture-key-for-admin-tests-only", algorithm="HS256"),
        jwt.encode(claims, auth.SECRET_KEY, algorithm="HS384"),
        jwt.encode({"sub": "admin"}, auth.SECRET_KEY, algorithm="HS256"),
        jwt.encode({**claims, "exp": 1}, auth.SECRET_KEY, algorithm="HS256"),
        jwt.encode({**claims, "exp": "invalid"}, auth.SECRET_KEY, algorithm="HS256"),
        jwt.encode({**claims, "sub": 42}, auth.SECRET_KEY, algorithm="HS256"),
    ):
        response = client.get("/api/auth/me", headers=bearer(token))
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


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
    # The archived handler imports its original JWT library. Only a separate
    # compatibility environment should supply this retired dependency.
    pytest.importorskip("jose", reason="Previous-release JWT library unavailable")
    source = old.stdout
    path=tmp_path/"legacy_auth.py"
    path.write_bytes(source)
    spec=importlib.util.spec_from_file_location("legacy_auth",path)
    legacy=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(legacy)
    legacy.SECRET_KEY,legacy.USERS_PATH=auth.SECRET_KEY,auth.USERS_PATH
    app=FastAPI()
    app.include_router(legacy.router,prefix="/api/auth")
    legacy_client = TestClient(app)
    assert legacy_client.get('/api/auth/me',headers=bearer(token)).json()['username']=='admin'
    previous = login(legacy_client, 'admin', 'legacy-fixture')
    assert client.get('/api/auth/me',headers=bearer(previous)).status_code == 200
    assert client.post('/api/auth/change-password',headers=bearer(token),json={'old_password':'legacy-fixture','new_password':'new-recovery-password'}).status_code == 200
    assert client.get('/api/auth/me',headers=bearer(previous)).status_code == 401
    fresh = login(client,'admin','new-recovery-password')
    assert legacy_client.get('/api/auth/me',headers=bearer(fresh)).status_code == 200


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
    store.create("staff","old-password","viewer")
    before=auth.load_users()
    headers=bearer(login(client,"staff","old-password"))
    assert client.post("/api/auth/change-password",headers=headers,json={"old_password":"incorrect","new_password":"changed-password"}).status_code==400
    assert client.post("/api/auth/change-password",headers=headers,json={"old_password":"old-password","new_password":"changed-password"}).status_code==200
    assert client.get("/api/auth/me",headers=headers).status_code==401 and auth.load_users()==before
    assert login(client,"staff","changed-password")


def test_delegated_principal_requires_grants_on_both_parties():
    user=Principal("user","one","operator",frozenset({"calls.read","config.read"}),False)
    service=Principal("service","chat","gateway",frozenset({"calls.read","outbound.call"}),False,on_behalf_of=user)
    assert service.has("calls.read") and not service.has("config.read") and not service.has("outbound.call")


@pytest.mark.asyncio
async def test_open_stream_rechecks_grants_then_closes_after_disablement(site, monkeypatch):
    from starlette.requests import Request
    from services import principal as identities
    client, store = site
    account = store.create("stream-viewer", "fixture-password", "viewer")
    token = login(client, "stream-viewer", "fixture-password")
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


def test_recovery_password_change_invalidates_current_and_legacy_sessions(site):
    client,_=site
    old=auth.create_access_token({'sub':'admin'})
    new=login(client,'admin','legacy-fixture')
    for token in (old,new):assert client.get('/api/auth/me',headers=bearer(token)).status_code==200
    assert client.post('/api/auth/change-password',headers=bearer(new),json={'old_password':'legacy-fixture','new_password':'longer-replacement'}).status_code==200
    for token in (old,new):assert client.get('/api/auth/me',headers=bearer(token)).status_code==401
    fresh=login(client,'admin','longer-replacement')
    assert client.get('/api/auth/me',headers=bearer(fresh)).status_code==200


def test_unreadable_legacy_file_preserves_named_login_and_reports_recovery_unavailable(site):
    client,store=site
    store.create('weekday','fixture-password','viewer')
    Path(auth.USERS_PATH).write_text('{')
    assert auth.ensure_default_user() is None
    named=login(client,'weekday','fixture-password')
    assert client.get('/api/auth/me',headers=bearer(named)).status_code==200
    assert client.post('/api/auth/login',data={'username':'admin','password':'legacy-fixture'}).status_code==503
    assert Path(auth.USERS_PATH).read_text()=='{'


@pytest.mark.parametrize("outage", ["invalid_json", "read_error"])
def test_failed_logins_share_recovery_outage_response_and_budget(site, monkeypatch, outage):
    from services.login_throttle import LoginThrottle

    client, store = site
    store.create("duty-admin", "named-fixture-password", "admin")
    disabled = store.create("off-duty", "disabled-fixture-password", "viewer")
    store.set_disabled(disabled.id, True)
    if outage == "invalid_json":
        Path(auth.USERS_PATH).write_text("{")
    else:
        def unavailable():
            raise PermissionError("fixture read error")
        monkeypatch.setattr(auth, "load_users", unavailable)

    now = [0.0]
    for name in ("_pair_throttle", "_known_pair_throttle", "_address_throttle",
                 "_username_throttle", "_unregistered_throttle"):
        monkeypatch.setattr(auth, name, LoginThrottle(max_failures=2 if name == "_pair_throttle" else 20, clock=lambda: now[0]))

    verifications = []
    verify = auth.verify_password

    def observe_verifier(password, digest):
        verifications.append(digest == auth._dummy_password_hash)
        return verify(password, digest)

    monkeypatch.setattr(auth, "verify_password", observe_verifier)

    def post(username, password):
        return client.post("/api/auth/login", data={"username": username, "password": password})

    # A missing name and the inaccessible recovery identity use the dummy hash.
    failures = [("duty-admin", "incorrect"), ("off-duty", "disabled-fixture-password"),
                ("unknown-person", "incorrect"), ("admin", "legacy-fixture")]
    for _ in range(2):
        for username, password in failures:
            response = post(username, password)
            assert response.status_code == 503
            assert response.json() == {"detail": "Host recovery credentials are unreadable. Repair users.json."}
            assert "www-authenticate" not in response.headers
    assert verifications == [False, False, True, True] * 2
    for username, password in failures:
        response = post(username, password)
        assert response.status_code == 429
        assert int(response.headers["retry-after"]) > 0
    assert len(verifications) == 8

    now[0] += 901
    named = login(client, "duty-admin", "named-fixture-password")
    assert client.get("/ordinary", headers=bearer(named)).status_code == 200


def test_previous_names_and_passwords_continue_to_sign_in_without_new_account_validation(site):
    client,store=site
    acc=store.create('existing-name','long-fixture-password','viewer')
    with store.transaction() as db:
        db.execute('UPDATE accounts SET username=?,username_key=?,password_hash=? WHERE id=?',('Résumé','résumé',auth.get_password_hash('old'),acc.id))
    token=login(client,'Résumé','old')
    assert client.get('/api/auth/me',headers=bearer(token)).json()['username']=='Résumé'


@pytest.mark.parametrize("enabled", [None, False, True])
def test_api_docs_visibility_is_bound_to_server_and_admin_session(site, enabled):
    client, store = site
    if enabled is not None:
        client.app.state.api_docs_enabled = enabled
    store.create("reader", "fixture-user", "viewer")
    store.create("operator", "fixture-user", "admin")
    for username, password in [("admin", "legacy-fixture"), ("operator", "fixture-user"), ("reader", "fixture-user")]:
        response = client.get("/api/auth/me", headers=bearer(login(client, username, password)))
        assert response.status_code == 200
        info = response.json()
        assert info["api_docs_enabled"] is (enabled is True and username != "reader")
        assert set(info) == set(auth.User.model_fields) | {"api_docs_enabled"}
