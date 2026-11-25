from .installations import activate, source
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services import chat_links
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from api import chat
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    viewer = store.create("frontdesk", "fixture-password", "viewer", ())
    admin = store.create("supervisor", "fixture-password", "admin", ())
    actors = {v.role: Principal("user", v.id, v.username, frozenset(v.capabilities), v.role == "admin")
              for v in (viewer, admin)}
    actors["recovery"] = Principal("user", "legacy:admin", "recovery", frozenset(admin.capabilities), True)
    actors["api-token"] = Principal("token", "token", "token", frozenset(admin.capabilities), False)
    actors["assistant"] = Principal("service", "assistant", "assistant", frozenset(), False)
    actors["gateway"] = Principal("service", "gateway", "gateway", frozenset(), False, actors["admin"])
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    who = ["viewer"]
    app.dependency_overrides[get_principal] = lambda: actors.get(who[0])
    return TestClient(app), who, actors


def test_link_lifecycle_keeps_named_sessions_and_admin_controls_separate(site):
    client, who, actors = site
    res = client.post("/api/chat/me/codes", json={"channel":"telegram"})
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    assert chat_links.redeem("telegram", "synthetic-sender", res.json()["code"], **source())
    own = client.get("/api/chat/me/links")
    assert len(own.json()) == 1 and res.json()["code"] not in own.text
    link = own.json()[0]["id"]
    assert client.get("/api/chat/links").status_code == 403
    assert client.put("/api/chat/groups", json={"channel":"telegram","group_id":"test-room","expected_epoch":1}).status_code == 403
    who[0] = "admin"
    assert client.get("/api/chat/me/links").json() == []
    assert client.delete("/api/chat/me/links/"+link).status_code == 404
    assert client.get("/api/chat/links").json()[0]["account_id"] == actors["viewer"].id
    assert client.put("/api/chat/groups", json={"channel":"telegram","group_id":"test-room","expected_epoch":1}).status_code == 204
    assert client.get("/api/chat/groups").json()[0]["audience"] == "counts"
    assert client.delete("/api/chat/groups/telegram/test-room?expected_epoch=1").status_code == 204
    assert client.delete("/api/chat/links/"+link).status_code == 204
    assert chat_links.resolve_account("telegram", "synthetic-sender") is None


@pytest.mark.parametrize("identity,status", [("anonymous",401),("recovery",403),("assistant",403),("gateway",403),("api-token",403)])
def test_issue_only_from_named_account_session(site, identity, status):
    client, who, _ = site
    who[0] = identity
    assert client.post("/api/chat/me/codes", json={"channel":"slack"}).status_code == status


def test_cannot_issue_for_a_different_account_or_echo_submitted_values(site):
    client, _, actors = site
    res = client.post("/api/chat/me/codes",json={"channel":"slack","account_id":actors["admin"].id})
    assert res.status_code == 422 and actors["admin"].id not in res.text
    for _ in range(5):
        assert client.post("/api/chat/me/codes", json={"channel":"telegram"}).status_code == 200
    assert client.post("/api/chat/me/codes", json={"channel":"telegram"}).status_code == 429


def test_channel_credentials_require_admin_and_are_hidden_in_every_admin_response(site):
    client, who, _ = site
    secret = 'xoxb-synthetic-fixture-token'
    data = {"expected":0,"enabled":True,"team_id":"T123","app_id":"A234","bot_user_id":"U345",
            "app_token":"xapp-synthetic-fixture-token","bot_token":secret}
    endpoint = "/api/chat/bot/channels/slack"
    for who[0] in ("viewer","api-token","gateway","assistant"):
        assert client.put(endpoint,json=data).status_code == 403
    who[0] = "admin"
    result = client.put(endpoint,json=data)
    assert result.status_code == 200 and result.json()["bot_token_set"] and secret not in result.text
    status = client.get("/api/chat/bot")
    assert status.json()["channels"]["slack"]["generation"] == 1 and secret not in status.text
    assert client.put(endpoint,json=data).status_code == 409
