import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from api import pbx_catalog as api
from services.principal import Principal, get_principal
from services.route_policy import enforce

VIEWER = Principal("user", "invented", "Viewer", frozenset({"config.read"}), False)


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router, prefix="/api/pbx", dependencies=[Depends(enforce)])
    app.dependency_overrides[get_principal] = lambda: VIEWER
    with TestClient(app) as client:
        yield client, app


def test_viewer_may_read_settings_but_not_change(client, monkeypatch):
    c, app = client
    monkeypatch.setattr(
        api.settings,
        "read",
        lambda: {"version": 1, "enabled": {k: False for k in api.settings.GROUPS}},
    )
    assert c.get("/api/pbx/catalog/settings").status_code == 200
    response = c.put(
        "/api/pbx/catalog/settings",
        json={"expected": 1, "enabled": {k: True for k in api.settings.GROUPS}},
    )
    assert response.status_code == 403


def test_refused_and_validation_do_not_echo_input(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(api.catalog, "read", lambda *a: pytest.fail("no helper"))
    for value in ["pjsip show auths", "private-password;core stop now", "x" * 129]:
        response = c.post("/api/pbx/catalog/read", json={"command": value})
        assert response.status_code in (400, 422) and value not in response.text


def test_channel_counts_need_calls_read(client):
    c, _ = client
    assert (
        c.post(
            "/api/pbx/catalog/read", json={"command": "core show channels count"}
        ).status_code
        == 403
    )


def test_service_and_token_rejected(client):
    c, app = client
    for kind in ("service", "token"):
        app.dependency_overrides[get_principal] = lambda: Principal(
            kind, "invented", "x", frozenset({"config.read"}), False
        )
        assert (
            c.post(
                "/api/pbx/catalog/read", json={"command": "core show uptime"}
            ).status_code
            == 403
        )


def test_listing_schema_default_and_explicit_opt_in(client, monkeypatch):
    from unittest.mock import AsyncMock

    c, _ = client
    reader = AsyncMock(
        return_value={"coverage": "unknown", "data": None, "reason": "disabled"}
    )
    monkeypatch.setattr(api.catalog, "read", reader)
    assert (
        c.post(
            "/api/pbx/catalog/read", json={"command": "pjsip show contacts"}
        ).status_code
        == 200
    )
    assert reader.call_args.kwargs == {}
    assert (
        c.post(
            "/api/pbx/catalog/read",
            json={"command": "pjsip show contacts", "listing_schema": 2},
        ).status_code
        == 200
    )
    assert reader.call_args.kwargs == {"listing_schema": 2}
    for value in (True, "2", 3):
        assert (
            c.post(
                "/api/pbx/catalog/read",
                json={"command": "pjsip show contacts", "listing_schema": value},
            ).status_code
            == 422
        )
