"""HTTP contract with the trusted service-policy dependency supplied by the app."""
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from assistant import registry


def test_service_policy_precedes_discovery_dispatch_and_body_validation(monkeypatch):
    from api.assistant import create_tool_router
    from assistant.testing import FakePrincipal, fake_tool

    principal = None
    def authorize():
        if principal is None:
            raise HTTPException(403)
        return principal

    monkeypatch.setattr(registry, "REGISTRY", {})
    monkeypatch.setattr(registry, "load_tools", lambda: None)
    app = FastAPI()
    app.include_router(create_tool_router(authorize))
    client = TestClient(app)
    base = "/api/assistant/tools"
    with fake_tool():
        assert client.get(base).status_code == 403
        assert client.post(base + "/fake_echo", json={"text": "hello"}).status_code == 403
        principal = FakePrincipal("calls.read")
        assert client.get(base).json()["tools"][0]["function"]["name"] == "fake_echo"
        assert client.post(base + "/fake_echo", json={"text": "hello"}).json() == {"text": "hello"}
        assert client.post(base + "/missing", json={}).status_code == 404
        for data in ({"number": 1000}, {"token": "CANARY-source"}, ["CANARY-source"]):
            response = client.post(base + "/fake_echo", json=data)
            assert response.status_code == 422 and "CANARY-source" not in response.text
        principal = FakePrincipal()
        assert client.get(base).json() == {"tools": []}
        assert client.post(base + "/fake_echo", json={"text": "hello"}).status_code == 403


def test_delegated_viewer_cannot_get_logs():
    from api.assistant import create_tool_router
    from assistant.testing import FakePrincipal

    app = FastAPI()
    app.include_router(create_tool_router(lambda: FakePrincipal("calls.read")))
    response = TestClient(app).post("/api/assistant/tools/get_call_logs", json={"call_id": "fixture"})
    assert response.status_code == 403
