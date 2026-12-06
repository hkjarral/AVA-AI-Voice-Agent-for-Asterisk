import pytest
from services.principal import Principal
from .test_apply import draft, people, proposal_model, signed  # noqa: F401
from .test_approval_settings import site


def test_controls_only_accept_an_administrators_own_session(site):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import chat
    from services.principal import get_principal

    store, owner = site
    app = FastAPI()
    app.include_router(chat.router, prefix="/api/chat")
    path = "/api/chat/approval-settings"
    with TestClient(app) as client:
        for actor in [
            Principal("service", "chat", "bot", owner.capabilities, True),
            Principal("token", "api", "token", owner.capabilities, True),
            Principal("user", "viewer", "view", frozenset({"calls.read"}), False),
            Principal("user", owner.id, "delegated", owner.capabilities, True, owner),
        ]:
            app.dependency_overrides[get_principal] = lambda: actor
            assert client.put(path, json={"enabled": False, "expected": 1}).status_code == 403
            assert client.get(path).status_code == 403
        app.dependency_overrides[get_principal] = lambda: owner
        assert client.get(path).json() == {"enabled": True, "version": 1}
        assert client.put(path, json={"enabled": "false", "expected": 1}).status_code == 422
        assert client.put(path, json={"enabled": False, "expected": 1}).json() == {
            "enabled": False,
            "version": 2,
        }


def test_browser_review_delivery_authorizes_just_the_verified_own_link_and_version(draft, people):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import chat
    from services import chat_approval
    from services.principal import get_principal

    _, p, body = draft
    _, (_, q, _) = people
    app = FastAPI()
    app.include_router(chat.router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: q.on_behalf_of
    path = "/api/chat/proposal-review"
    request = {
        "id": body["id"],
        "version": body["version"],
        "content_hash": body["hash"],
        "link_id": q.link_id,
    }
    from assistant import proposals
    from services import chat_approval_settings

    # A proposal drafted outside this person's direct chat requires the browser grant.
    assert chat_approval.review_exact(q, q.external_id, body["id"]) is None
    with TestClient(app) as client:
        assert client.post(path, json={**request, "link_id": p.link_id}).status_code == 409
        assert client.post(path, json={**request, "version": body["version"] + 1}).status_code == 409
        assert client.post(path, json=request).status_code == 204
        assert chat_approval.review_exact(q, q.external_id, body["id"]) is not None
        assert proposals.get(body["id"])["state"] == "pending"
        chat_approval_settings.configure(False, expected=1, actor=q.on_behalf_of)
        assert client.post(path, json=request).status_code == 409
        assert chat_approval.review_exact(q, q.external_id, body["id"]) is None


@pytest.mark.parametrize("already_used", [0, 4])
def test_browser_authorized_signed_dm_apply_and_undo_raise_distinct_core_home_items(
    draft, signed, already_used
):
    from contextlib import closing
    import auth
    from main import app
    from fastapi.testclient import TestClient
    from .test_apply import wire, review_and_deliver

    store, person, proof = draft
    if already_used:
        from services import chat_approval

        with store.transaction() as db:
            db.execute(
                "INSERT INTO chat_apply_usage(day,count) VALUES(?,?)",
                (int(chat_approval._now()) // 86400, already_used),
            )
    auth.save_users({})
    with closing(TestClient(app)) as client:
        login = client.post(
            "/api/auth/login", data={"username": person.on_behalf_of.name, "password": "fictional-password"}
        )
        assert login.status_code == 200
        session_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        client.headers.update(session_headers)
        assert client.get("/api/chat/approval-settings").json() == {"enabled": True, "version": 1}
        assert (
            client.post(
                "/api/chat/proposal-review",
                json={
                    "id": proof["id"],
                    "version": proof["version"],
                    "content_hash": proof["hash"],
                    "link_id": person.link_id,
                },
            ).status_code
            == 204
        )
    review_and_deliver(signed, person, proof, "45")
    decision = "/internal/chat/proposal-decision"
    result = signed(decision, {**wire(person), "action": "apply", "native": "45", "proof": proof}).json()
    assert any("To turn this off" in value for _, value in result["card"]["fields"])
    button = result["card"]["buttons"][0]
    rev = button["version"]
    assert signed(
        "/internal/chat/message", {**wire(person), "kind": "check_delivery", "receipt": result["receipt"]}
    ).json() == {"accepted": True}
    assert signed(
        "/internal/chat/message",
        {**wire(person), "kind": "delivered", "receipt": result["receipt"], "native_ref": "46"},
    ).json() == {"accepted": True}
    undo = {**proof, "action": "undo", "version": rev}
    undone = signed(decision, {**wire(person), "action": "undo", "native": "46", "proof": undo}).json()
    assert "Undone" in undone["text"]
    with closing(TestClient(app)) as client:
        feed = client.get("/api/alerts", headers=session_headers)
        assert feed.status_code == 200
        events = feed.json()["alerts"]
        assert feed.json()["attention"]["href"] in {row["href"] for row in events}
    assert len(events) == 2 and all(person.on_behalf_of.name in r["detail"] for r in events)
    assert sum("To turn this off" in r["detail"] for r in events) == 1
    assert [r["href"] for r in events if "daily limit of five" in r["detail"]] == (
        [f"/changes?rev={rev}"] if already_used == 4 else []
    )
    assert any("undid" in r["detail"] for r in events)
    assert next(r for r in events if r["href"] == f"/changes?rev={rev}")["state"] == "open"


def test_issued_scoped_api_token_cannot_read_or_change_approval_or_share_a_draft(site):
    from contextlib import closing
    from fastapi.testclient import TestClient
    from main import app
    from services import api_tokens, chat_approval_settings

    store, owner = site
    issued = api_tokens.issue(
        store,
        name="fixture",
        scopes=["config.read"],
        expires_at=None,
        actor=owner.name,
        creator_id=owner.id,
    )
    assert api_tokens.verify_token(issued["token"])
    with closing(TestClient(app, headers={"Authorization": "Bearer " + issued["token"]})) as client:
        assert client.get("/api/chat/approval-settings").status_code == 403
        assert (
            client.put("/api/chat/approval-settings", json={"enabled": False, "expected": 1}).status_code
            == 403
        )
        assert (
            client.post(
                "/api/chat/proposal-review",
                json={"id": "a" * 32, "link_id": "c" * 32, "version": 1, "content_hash": "b" * 64},
            ).status_code
            == 403
        )
    assert chat_approval_settings.read() == {"enabled": True, "version": 1}
