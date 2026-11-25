"""Real named session, route policy, stores, adapter and fake upstream only."""

import httpx
import pytest
from fastapi import FastAPI, Depends
from fastapi.testclient import TestClient
from services.route_policy import enforce
from test_preview import site, Native


@pytest.fixture
def mounted(site, monkeypatch, tmp_path):
    import auth
    from api.frogman_preview import router

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "fixture-preview-session-signing-key")
    store, actor = site
    account = store.get(actor.id)
    token = auth.create_access_token(
        {
            "sub": "u:" + account.id,
            "tv": account.token_version,
            "ag": account.session_generation,
        }
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/frogman", dependencies=[Depends(enforce)])
    native = Native()
    constructor = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: constructor(**{**kw, "transport": httpx.MockTransport(native)}),
    )
    with TestClient(app) as client:
        yield client, {"Authorization": "Bearer " + token}, native, store, actor


def test_real_preview_route_no_commit_path_and_no_extra_confirmation(mounted):
    client, headers, native, _, _ = mounted
    body = {
        "operation": "add",
        "group_id": "600",
        "member": "202",
        "connection_version": 2,
        "group_version": 2,
    }
    reply = client.post("/api/frogman/ring-groups/preview", headers=headers, json=body)
    assert reply.status_code == 200 and reply.json()["state"] == "preview"
    assert reply.headers["cache-control"] == "no-store"
    count = len(native.requests)
    reply = client.post(
        "/api/frogman/ring-groups/preview",
        headers=headers,
        json={**body, "confirm": True},
    )
    assert reply.status_code == 422 and len(native.requests) == count
    assert (
        client.post(
            "/api/frogman/ring-groups/execute", headers=headers, json=body
        ).status_code
        == 404
    )
    assert client.post("/api/frogman/ring-groups/preview", json=body).status_code in {
        401,
        403,
    }


@pytest.mark.parametrize("change", ["disable", "password", "demote"])
def test_real_session_changed_during_preview_suppresses_full_response(mounted, change):
    client, headers, native, store, actor = mounted

    def revoke():
        if change == "disable":
            store.set_disabled(actor.id, True)
        if change == "password":
            store.set_password(actor.id, "replacement-invented-password")
        if change == "demote":
            store.update(actor.id, role="viewer")

    native.before_preview = revoke
    reply = client.post(
        "/api/frogman/ring-groups/preview",
        headers=headers,
        json={
            "operation": "add",
            "group_id": "600",
            "member": "202",
            "connection_version": 2,
            "group_version": 2,
        },
    )
    assert reply.status_code in {401, 403}
    assert "current_members" not in reply.text and "Fixture group" not in reply.text


def test_stale_reviewed_connection_or_group_refuses_before_remote(mounted):
    client, headers, native, _, _ = mounted
    for connection, group in [(1, 2), (2, 1)]:
        reply = client.post(
            "/api/frogman/ring-groups/preview",
            headers=headers,
            json={
                "operation": "add",
                "group_id": "600",
                "member": "202",
                "connection_version": connection,
                "group_version": group,
            },
        )
        assert reply.status_code == 409 and not native.requests
