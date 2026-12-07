"""Exercise published v1 HTTPS shapes through FastAPI and the dispatcher contract."""
import json
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from services.principal import Principal, get_principal
from services.route_policy import enforce


ROUTES = {
    "/calls": ("list_calls", {"calls": []}),
    "/calls/stats": ("call_stats", {"window_hours": 24, "total": 0, "completed": 0, "transferred": 0,
                                    "failed": 0, "answered": 0, "answer_unknown": 0, "avg_duration_seconds": 0.0}),
    "/calls/fixture": ("get_call", {"found": False, "call": None}),
    "/calls/fixture/stages": ("get_call_stages", {"found": False, "stages": [], "explain": None}),
    "/agents": ("list_agents", {"agents": [], "next_after": None}),
    "/agents/desk": ("get_agent", {"found": False, "agent": None}),
    "/health": ("system_health", {"state": "ready", "components": [], "alerts": []}),
    "/changes": ("list_changes", {"revisions": [], "next_before": None}),
    "/changes/1": ("get_change", {"found": False, "revision": None}),
}
ROOT = Path(__file__).resolve().parents[3]


pytestmark = pytest.mark.usefixtures("isolated_read_audit")


def client_for(principal):
    from api import v1
    app = FastAPI(dependencies=[Depends(enforce)], openapi_url=None)
    app.dependency_overrides[get_principal] = lambda: principal
    app.include_router(v1.router, prefix='/api/v1')
    return TestClient(app)


def actor(scopes, kind="token"):
    return Principal(kind, "synthetic", "fixture", frozenset(scopes), False)


@pytest.mark.parametrize("kind", ["user","token"])
def test_all_routes_delegate_to_the_corresponding_tool_as_the_requesting_principal(monkeypatch, kind):
    from api import v1
    principal = actor({"calls.read", "calls.content", "config.read"}, kind)
    client = client_for(principal)
    for path, (name, result) in ROUTES.items():
        dispatch = AsyncMock(return_value=result)
        monkeypatch.setattr(v1, "call_tool", dispatch)
        response = client.get("/api/v1" + path)
        assert response.status_code == 200 and response.json() == result
        assert dispatch.await_args.args[:2] == (principal, name)
        if path == "/calls/fixture":
            assert dispatch.await_args.args[2] == {"call_id": "fixture"}

def test_v1_call_statistics_always_describe_a_sliding_window(monkeypatch):
    from api import v1
    client = client_for(actor({"calls.read"}))
    result = {**ROUTES["/calls/stats"][1], "window_hours": 8}
    dispatch = AsyncMock(return_value=result)
    monkeypatch.setattr(v1, "call_tool", dispatch)
    response = client.get("/api/v1/calls/stats?window_hours=8")
    assert response.status_code == 200 and response.json() == result
    assert client.get("/api/v1/calls/stats?period=today").status_code == 422
    assert dispatch.await_count == 1



def test_pagination_filter_and_capability_failures_do_not_dispatch_or_echo_invalid_values(monkeypatch):
    from api import v1
    dispatch = AsyncMock()
    monkeypatch.setattr(v1, "call_tool", dispatch)
    client = client_for(actor({"calls.read"}))
    for path in ("/calls?limit=0", "/calls?limit=51", "/calls/stats?window_hours=721",
                 "/calls?since=private-invalid-date", "/calls?since=2026-11-24T00:00:00Z&until=2026-11-23T00:00:00Z"):
        resp = client.get("/api/v1" + path)
        assert resp.status_code == 422 and "private-invalid-date" not in resp.text
    assert client.get("/api/v1/agents").status_code == 403
    for path in ("/agents?after=x&limit=51", "/changes?before=0", "/changes?limit=51", "/changes/0"):
        assert client_for(actor({"config.read"})).get("/api/v1" + path).status_code == 422
    assert client_for(None).get("/api/v1/calls").status_code == 401
    assert client_for(actor({"calls.read"}, "service")).get("/api/v1/calls").status_code == 403
    dispatch.assert_not_awaited()


def test_schema_exposes_only_v1_and_the_callers_granted_response_shape():
    read = client_for(actor({"calls.read"})).get("/api/v1/openapi.json").json()
    config = client_for(actor({"config.read"})).get("/api/v1/openapi.json").json()
    assert set(read["paths"]) == {"/api/v1/calls", "/api/v1/calls/stats", "/api/v1/calls/{id}", "/api/v1/calls/{id}/stages"}
    assert set(config["paths"]) == {"/api/v1/agents", "/api/v1/agents/{slug}","/api/v1/health",
                                    "/api/v1/changes", "/api/v1/changes/{rev}"}
    assert "conversation_history" not in json.dumps(read) and "caller_contains" not in json.dumps(read)
    full = client_for(actor({"calls.read","calls.content","config.read"})).get("/api/v1/openapi.json").json()
    assert "conversation_history" in json.dumps(full) and set(full["paths"]) == set(config["paths"]) | set(read["paths"])
    assert all(set(methods) == {"get"} for methods in full["paths"].values())


def test_actual_call_projection_keeps_transcripts_and_caller_search_inside_the_content_grant(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from assistant.tools import calls
    from src.core.call_history import CallRecord
    now = datetime.now(timezone.utc)
    row = CallRecord(call_id="fixture", start_time=now, end_time=now, caller_number="+12025550143",
                     conversation_history=[{"role":"user", "content":"synthetic transcript"}])
    store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=row), list=AsyncMock(return_value=[row]))
    monkeypatch.setattr(calls,"get_call_history_store_async",AsyncMock(return_value=store))
    client = client_for(actor({"calls.read"}))
    response = client.get("/api/v1/calls/fixture")
    assert response.status_code == 200
    assert "conversation_history" not in response.text and "2025550143" not in response.text
    assert response.json()["call"]["caller_number"].endswith("0143")
    assert client.get("/api/v1/calls?caller_contains=555").status_code == 403
    store.list.assert_not_awaited()
    granted = client_for(actor({"calls.read","calls.content"})).get("/api/v1/calls/fixture")
    assert granted.json()["call"]["conversation_history"][0]["content"] == "synthetic transcript"


def assert_shape_kept(old, new, *, request=False):
    """A server still accepts published inputs and fulfills published response guarantees."""
    for key in ("type", "$ref", "format", "const"):
        if key in old:
            assert new.get(key) == old[key], f"changed {key}"

    # New inputs may be more permissive. New responses may be more specific.
    subset, superset = (old, new) if request else (new, old)
    if "enum" in superset:
        assert "enum" in subset and set(subset["enum"]) <= set(superset["enum"])
    for limit in ("minimum", "exclusiveMinimum", "minItems", "minLength", "minProperties"):
        if limit in superset:
            assert limit in subset and subset[limit] >= superset[limit], f"changed {limit}"
    for limit in ("maximum", "exclusiveMaximum", "maxItems", "maxLength", "maxProperties"):
        if limit in superset:
            assert limit in subset and subset[limit] <= superset[limit], f"changed {limit}"
    assert set(superset.get("required", [])) <= set(subset.get("required", [])), "changed required fields"
    for name, field in old.get("properties", {}).items():
        assert name in new.get("properties", {}), f"removed published field {name}"
        assert_shape_kept(field, new["properties"][name], request=request)
    if "items" in old:
        assert_shape_kept(old["items"], new["items"], request=request)
    if "anyOf" in old or "anyOf" in new:
        def variants(schema):
            return {(v.get("type"), v.get("$ref"), v.get("const")): v
                    for v in schema.get("anyOf", [schema])}
        before, after = variants(old), variants(new)
        if request:
            assert before.keys() <= after.keys(), "removed accepted input type"
        else:
            assert after.keys() <= before.keys(), "added unpublished response type"
        for key in before.keys() & after.keys():
            assert_shape_kept(before[key], after[key], request=request)


def test_published_v1_response_models_routes_and_parameters_are_additive():
    from api.v1 import schema_for
    from scripts.gen_api_v1_docs import render
    old = json.loads((ROOT / "tests/snapshots/api_v1.json").read_text())
    new = schema_for(calls_read=True, calls_content=True, config_read=True)
    for path, methods in old["paths"].items():
        for name, op in methods.items():
            current = new["paths"][path][name]
            assert op["x-capability"] == current["x-capability"]
            original = {(p["in"], p["name"]): p for p in op.get("parameters", [])}
            latest = {(p["in"], p["name"]): p for p in current.get("parameters", [])}
            assert original.keys() <= latest.keys()
            for key, param in latest.items():
                assert not param["required"] or (key in original and original[key]["required"])
            for key, param in original.items():
                assert_shape_kept(param["schema"], latest[key]["schema"], request=True)
            for status, response in op["responses"].items():
                assert_shape_kept(response["content"]["application/json"]["schema"],
                                  current["responses"][status]["content"]["application/json"]["schema"])
    for name, model in old["components"]["schemas"].items():
        assert_shape_kept(model, new["components"]["schemas"][name])
    assert render(new) == (ROOT / "docs/api/v1.md").read_text()


def test_compatibility_check_accepts_new_fields_and_rejects_renames():
    original = {"type":"object", "properties":{"voice":{"type":"string"}}}
    assert_shape_kept(original, {"type":"object", "properties":{"voice":{"type":"string"}, "language":{"type":"string"}}})
    with pytest.raises(AssertionError, match="removed published field voice"):
        assert_shape_kept(original, {"type":"object", "properties":{"language":{"type":"string"}}})


def test_compatibility_preserves_required_and_directional_bounds():
    published = {"type": "object", "required": ["value"], "properties": {"value": {"type": "integer"}}}
    with pytest.raises(AssertionError):
        assert_shape_kept(published, {**published, "required": []})
    with pytest.raises(AssertionError):
        assert_shape_kept({"type":"integer", "maximum":10}, {"type":"integer", "maximum":15})
    with pytest.raises(AssertionError):
        assert_shape_kept({"type":"integer", "maximum":10}, {"type":"integer", "maximum":5}, request=True)
    assert_shape_kept({"type":"integer", "maximum":10}, {"type":"integer", "maximum":15}, request=True)
    assert_shape_kept(published, {**published, "properties": {**published["properties"], "extra": {"type":"boolean"}}})


def test_health_response_preserves_size_markers_and_exposes_only_reviewed_alert_fields(monkeypatch):
    from api import v1

    visible = {"id":"episode-1", "kind":"provider_down", "subject":"fixture_provider",
               "severity":"danger", "summary":"Provider unavailable", "href":"/providers"}
    result = {"state":"degraded", "components":[], "truncated":True, "omitted":3,
              "alerts":[{**visible, "detail":"private fixture", "acknowledged_by":"private actor"}]}
    monkeypatch.setattr(v1, "call_tool", AsyncMock(return_value=result))
    response = client_for(actor({"config.read"})).get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {**result, "alerts":[visible]}
