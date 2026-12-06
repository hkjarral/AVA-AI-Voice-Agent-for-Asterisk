from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api import agent_test
from services.principal import get_principal


def test_proxy_binds_target_and_charges_only_model_requests(monkeypatch):
    app = FastAPI()
    app.include_router(agent_test.router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(id="fixture-account")
    expected = {
        "reply": "",
        "greeting": "Hi",
        "would_call": [],
        "trace": [],
        "total_ms": 0,
        "engine": {"provider": "fixture", "model": None, "mode": "native_text"},
        "notes": [],
    }
    proxy = AsyncMock(return_value=expected)
    limits = Mock()
    monkeypatch.setattr(agent_test, "forward_turn", proxy)
    monkeypatch.setattr(agent_test, "AskLimits", lambda: limits)
    with TestClient(app) as client:
        assert client.post("/api/agents/desk/test/turn", json={"messages": []}).json() == expected
        assert proxy.await_args.args[0]["agent"] == {"slug": "desk"}
        limits.acquire.assert_not_called()
        assert (
            client.post(
                "/api/agents/desk/test/turn", json={"messages": [{"role": "user", "content": "Hello"}]}
            ).status_code
            == 200
        )
        limits.acquire.assert_called_once_with("fixture-account")
        limits.release.assert_called_once()
        assert (
            client.post(
                "/api/agents/desk/test/turn", json={"agent": {"slug": "another"}, "messages": []}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/agents/test/turn",
                json={"agent": {"draft": {"display_name": "Unsaved", "engine": "local"}}, "messages": []},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/agents/test/turn", json={"agent": {"slug": "other"}, "messages": []}
            ).status_code
            == 422
        )


def test_proxy_rate_limit_and_validation_are_value_free(monkeypatch):
    from assistant.limits import Limited
    from services.route_policy import policy_of, cap

    app = FastAPI()
    app.include_router(agent_test.router, prefix="/api")
    assert all(policy_of(route) == cap("config.approve") for route in agent_test.router.routes)
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(id="account")
    limits = Mock()
    limits.acquire.side_effect = Limited
    forward = AsyncMock()
    monkeypatch.setattr(agent_test, "AskLimits", lambda: limits)
    monkeypatch.setattr(agent_test, "forward_turn", forward)
    with TestClient(app) as client:
        response = client.post(
            "/api/agents/desk/test/turn", json={"messages": [{"role": "user", "content": "sample"}]}
        )
        assert response.status_code == 429 and response.json()["error"] == "rate_limit"
        response = client.post(
            "/api/agents/desk/test/turn",
            json={"messages": [{"role": "system", "content": "private synthetic phrase"}]},
        )
        assert response.status_code == 422 and "private synthetic phrase" not in response.text
        response = client.post(
            "/api/agents/desk/test/turn",
            content=b" " * (128 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413
    forward.assert_not_called()
    limits.release.assert_not_called()


@pytest.mark.asyncio
async def test_proxy_refuses_redirect_and_never_relays_arbitrary_engine_errors(tmp_path, monkeypatch):
    import httpx
    from api import system

    from services import engine_pairing
    state, trust = tmp_path / "state", tmp_path / "trust"
    state.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    captured = []

    async def respond(request):
        captured.append(request)
        return httpx.Response(302, headers={"Location": "https://untrusted.invalid/"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        agent_test.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw)
    )
    monkeypatch.setattr(
        system, "_ai_engine_health_urls", lambda _: ["http://127.0.0.1:9999/agents/test/turn"]
    )
    monkeypatch.setattr(system, "_get_health_api_token", lambda: "synthetic-health-token")
    with pytest.raises(agent_test.TurnError) as failure:
        await agent_test.forward_turn({"messages": []})
    assert failure.value.code == "unavailable" and len(captured) == 1
    assert captured[0].url.host == "127.0.0.1"
