from unittest.mock import AsyncMock

import httpx
import pytest

from api import live_status, system as system_api
from assistant.dispatcher import ToolError, call_tool
from assistant.testing import FakePrincipal
from services.status_hub import StatusHub

READ = FakePrincipal("config.read")


@pytest.mark.asyncio
async def test_status_hub_provider_readiness_expiry_and_component_shape(monkeypatch):
    from services import connection_check
    monkeypatch.setattr(connection_check, "run_checks", AsyncMock(return_value=[]))
    now = [0]
    hub = StatusHub(monotonic_clock=lambda: now[0])
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)
    results = {"health": {"ai_engine": {"status": "connected", "details": {"providers": {
        "fixture": {"ready": False, "reason": "private probe text"}}}}}}
    await hub.upsert_components(live_status.normalize_probe_results(results))
    snapshot = await call_tool(READ, "system_health", {})
    assert {component["name"] for component in snapshot["components"]} >= {"ai_engine", "local_ai_server"}
    assert "private probe text" not in str(snapshot)
    assert next(item for item in snapshot["components"] if item["name"] == "ai_engine")["state"] == "degraded"
    assert await call_tool(READ, "provider_health", {}) == {
        "available": True, "providers": [{"name": "fixture", "ready": False}]}
    for now[0] in (16, 60):
        assert await call_tool(READ, "provider_health", {}) == {"available": False, "providers": []}


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "expected"), [
    ({"disk_config_valid": True, "runtime": {"vad_mode": "auto"}}, None),
    ({"section": "llm", "settings": {"prompt": "private prose"}}, None),
    ({"section": "vad", "settings": {"vad_mode": "auto", "confidence_threshold": 0.4,
                                      "notes": "private prose", "energy_threshold": "private prose"}},
     {"vad_mode": "auto", "confidence_threshold": 0.4}),
])
async def test_effective_settings_uses_explicit_health_url_and_only_public_values(monkeypatch, body, expected):
    monkeypatch.delenv("AI_ENGINE_HEALTH_URL", raising=False)
    monkeypatch.delenv("HEALTH_API_TOKEN", raising=False)
    monkeypatch.setattr(system_api, "_dotenv_value", lambda key: {
        "AI_ENGINE_HEALTH_URL": "http://fixture:16322/base", "HEALTH_API_TOKEN": "synthetic-token"
    }.get(key))
    seen = []
    def respond(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json=body)
    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw))
    assert await call_tool(READ, "effective_settings", {"section": "vad"}) == {
        "section": "vad", "available": expected is not None, "settings": expected or {}}
    assert seen == [("http://fixture:16322/base/config/state?section=vad", "Bearer synthetic-token")]


@pytest.mark.asyncio
async def test_effective_settings_rejects_an_unknown_section_before_any_request(monkeypatch):
    client = AsyncMock()
    monkeypatch.setattr(httpx, "AsyncClient", client)
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(READ, "effective_settings", {"section": "providers"})
    client.assert_not_called()


@pytest.mark.asyncio
async def test_discover_compose_engine_but_do_not_follow_health_redirects(monkeypatch):
    monkeypatch.delenv("AI_ENGINE_HEALTH_URL", raising=False)
    monkeypatch.delenv("HEALTH_API_TOKEN", raising=False)
    monkeypatch.setattr(system_api, "_dotenv_value", lambda key: None)
    monkeypatch.setattr(system_api, "_configured_ai_engine_health_port", lambda: 16112)
    seen = []
    def respond(request):
        seen.append(str(request.url))
        if request.url.host == "127.0.0.1":
            raise httpx.ConnectError("fixture unavailable", request=request)
        return httpx.Response(302, headers={"location": "http://elsewhere.invalid/fixture"})
    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_type(transport=httpx.MockTransport(respond), **kw))
    assert await call_tool(READ, "effective_settings", {"section": "llm"}) == {
        "section": "llm", "available": False, "settings": {}}
    assert seen == ["http://127.0.0.1:16112/config/state?section=llm",
                    "http://ai_engine:16112/config/state?section=llm"]


@pytest.mark.asyncio
async def test_status_hub_unknown_push_state_cannot_expose_free_form_text(monkeypatch):
    hub = StatusHub()
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(live_status, "_ensure_probe_loop", lambda: None)
    await hub.upsert_components(live_status.normalize_probe_results({}))
    pushed = live_status.normalize_push_payload({"component": "ai_engine",
        "state": "unrecognized synthetic diagnostic", "summary": "private fixture"})
    await hub.upsert_components(pushed)
    snapshot = await call_tool(READ, "system_health", {})
    assert next(item for item in snapshot["components"] if item["name"] == "ai_engine")["state"] == "unknown"
