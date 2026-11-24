import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

import auth
from services.accounts import AccountStore
from services.service_identities import issue_service_token, service_token_path, ensure_service_token
from services.principal import get_principal
from services.route_policy import AUTHENTICATED, PUBLIC, cap, enforce, policy, service


@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setattr(auth,"USERS_PATH",str(tmp_path/"users.json"))
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("fixture")}})
    app=FastAPI(dependencies=[Depends(enforce)])
    @app.get("/probe")
    @policy(service("assistant","gateway"))
    def probe(p=Depends(get_principal)):
        return {"id":p.id,"capabilities":sorted(p.capabilities),"on_behalf":p.on_behalf_of.id if p.on_behalf_of else None}
    @app.get("/me")
    @policy(AUTHENTICATED)
    def me(): return True
    @app.get("/health")
    @policy(PUBLIC)
    def health(): return True
    return TestClient(app),AccountStore()


def headers(token, behalf=None):
    result={"Authorization":"Bearer "+token}
    if behalf is not None: result["X-AVA-On-Behalf-Of"]=behalf
    return result


def test_assistant_identity_and_file_rotation(local):
    client,store=local
    first=issue_service_token("assistant")
    path=service_token_path("assistant")
    assert path.read_text().strip()==first and path.stat().st_mode & 0o777==0o600
    assert first.startswith("avs_") and len(first)>=47
    assert client.get("/probe",headers=headers(first)).json()=={"id":"assistant","capabilities":["calls.read","config.read"],"on_behalf":None}
    assert client.get("/probe",headers=headers(first,"recovery")).status_code==403
    for url in ("/me","/health"):
        assert client.get(url,headers=headers(first)).status_code==403
    second=issue_service_token("assistant")
    assert second!=first and client.get("/probe",headers=headers(first)).status_code==401
    assert client.get("/probe",headers=headers(second)).status_code==200
    assert first.encode() not in store.path.read_bytes() and second.encode() not in store.path.read_bytes()


def test_gateway_requires_enabled_named_delegate(local):
    client,store=local
    key=issue_service_token("gateway")
    user=store.create("staff","fixture-password","viewer")
    assert client.get("/probe",headers=headers(key)).status_code==400
    assert client.get("/probe",headers=headers(key,"recovery")).status_code==403
    assert client.get("/probe",headers=headers(key,user.id)).json()=={"id":"gateway","capabilities":["calls.read","config.read"],"on_behalf":user.id}
    store.set_disabled(user.id,True)
    assert client.get("/probe",headers=headers(key,user.id)).status_code==403
    assert client.get("/probe",headers=headers(auth.create_access_token({"sub":"admin"}),user.id)).status_code==403


def test_concurrent_first_provisioning_preserves_credential(local):
    client,_=local
    with ThreadPoolExecutor(max_workers=5) as executor:
        list(executor.map(ensure_service_token,["assistant"]*5))
    first=service_token_path("assistant").read_text().strip()
    ensure_service_token("assistant")
    assert service_token_path("assistant").read_text().strip()==first
    assert client.get("/probe",headers=headers(first)).status_code==200
    with pytest.raises(ValueError):
        issue_service_token("../unknown")


def test_restart_finishes_interrupted_rotation_without_issuing_again(local, monkeypatch):
    from services import service_identities as identities
    client,_=local
    old=issue_service_token("gateway")
    path=service_token_path("gateway")
    original=identities.os.replace
    def interrupted(source,destination):
        if destination==path:
            raise OSError("fixture interrupted")
        return original(source,destination)
    with monkeypatch.context() as m:
        m.setattr(identities.os,"replace",interrupted)
        with pytest.raises(OSError):
            issue_service_token("gateway")
    pending=path.with_suffix(".next").read_text().strip()
    ensure_service_token("gateway")
    assert path.read_text().strip()==pending and pending!=old
    assert not path.with_suffix(".next").exists()
    assert identities.verify_service_token(old) is None and identities.verify_service_token(pending)=="gateway"


def test_each_service_can_mount_its_own_directory_across_rotation(local):
    ensure_service_token("assistant")
    ensure_service_token("gateway")
    assistant = service_token_path("assistant")
    gateway = service_token_path("gateway")
    assert assistant.parent != gateway.parent
    directory = assistant.parent.stat().st_ino
    first = assistant.read_text()
    issue_service_token("assistant")
    assert assistant.parent.stat().st_ino == directory and assistant.read_text() != first
    assert list(assistant.parent.iterdir()) == [assistant]


@pytest.mark.parametrize("prefix", ["avs_", "ava_"])
def test_dedicated_credentials_keep_their_existing_format(local, monkeypatch, prefix):
    from services.route_policy import credential
    from api import live_status

    app = FastAPI(dependencies=[Depends(enforce)])
    @app.post("/push")
    @policy(credential("engine_push"))
    def push():
        return True

    legacy = prefix + "configured-before-upgrade"
    monkeypatch.setattr(live_status, "_push_token", lambda: legacy)
    client = TestClient(app)
    assert client.post("/push", headers=headers(legacy)).status_code == 200
    assert client.post("/push", headers=headers(legacy + "wrong")).status_code == 403


def test_dedicated_setting_cannot_repurpose_an_issued_service_token(local, monkeypatch):
    from api import live_status
    from services.route_policy import credential

    app = FastAPI(dependencies=[Depends(enforce)])
    @app.post("/push")
    @policy(credential("engine_push"))
    def push():
        return True

    issued = issue_service_token("assistant")
    monkeypatch.setattr(live_status, "_push_token", lambda: issued)
    assert TestClient(app).post("/push", headers=headers(issued)).status_code == 403


def test_local_service_cannot_authenticate_as_external_speech_client(local, monkeypatch):
    from api import speech
    from services.route_policy import credential
    monkeypatch.setattr(speech, "_configured_secret", lambda name: "dedicated" if name.endswith("_KEY") else "")
    app = FastAPI(dependencies=[Depends(enforce)])
    @app.get("/speech")
    @policy(credential("speech"))
    def speech_route():
        return True

    key = issue_service_token("gateway")
    assert TestClient(app).get("/speech", headers=headers(key)).status_code == 403
