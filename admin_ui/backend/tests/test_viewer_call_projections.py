from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import calls
from services.principal import Principal, get_principal
from src.core.call_history import CallRecord

PHONE = "+12025550148"
PRIVATE = "synthetic private note"


@pytest.fixture
def api(monkeypatch):
    now = datetime.now(timezone.utc)
    row = CallRecord(call_id="call-fixture", start_time=now, caller_number=PHONE, called_number=PHONE,
                     caller_name=PRIVATE, context_name="desk", provider_name="local",
                     error_message=PRIVATE, conversation_history=[{"role":"user","content":"fixture conversation"}],
                     diagnostics_snapshot={"trace": PRIVATE}, call_metadata={"notes":PRIVATE},
                     tool_calls=[{"name":"fixture","result":PRIVATE}])
    store = SimpleNamespace(get=AsyncMock(return_value=row), list=AsyncMock(return_value=[row]),
                            count=AsyncMock(return_value=1), get_stats=AsyncMock(return_value={
                                "total_calls":1,"top_callers":[{"number":PHONE,"count":1}]}))
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    monkeypatch.setattr(calls, "_agent_name_map", lambda: {})
    # Isolate engine telemetry.
    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", lambda: (_ for _ in ()).throw(OSError("offline fixture")))
    app=FastAPI()
    app.include_router(calls.router, prefix="/api")
    def client(*grants, admin=False):
        app.dependency_overrides[get_principal]=lambda: Principal("user","fixture","fixture",frozenset(grants),admin)
        return TestClient(app)
    return client, row, store


def test_viewers_receive_safe_call_views_while_admin_retains_record(api):
    client, row, _ = api
    viewer = client("calls.read","config.read")
    for path in ("/api/calls", f"/api/calls/{row.id}", "/api/calls/stats"):
        resp=viewer.get(path)
        assert resp.status_code == 200
        assert PHONE not in resp.text and PRIVATE not in resp.text and "0148" in resp.text
        assert "conversation_history" not in resp.text and "diagnostics_snapshot" not in resp.text
    admin = client("calls.read","calls.content",admin=True)
    assert admin.get(f"/api/calls/{row.id}").json()["conversation_history"][0]["content"] == "fixture conversation"
    extra = client("calls.read","calls.content")
    obj=extra.get(f"/api/calls/{row.id}").json()
    assert obj["caller_number"] == PHONE and obj["conversation_history"][0]["content"] == "fixture conversation"
    assert "diagnostics_snapshot" not in obj


@pytest.mark.parametrize("filters", [{"transcript_search":"fixture"},{"caller_name":"fixture"},
                                   {"caller_number":"1202555"},{"call_metadata_key":"label","call_metadata_value":"value"}])
def test_content_filters_refused_for_both_aggregate_and_list(api, filters):
    client, _, store=api
    for path in ("/api/calls","/api/calls/stats"):
        assert client("calls.read").get(path, params=filters).status_code == 403
    store.list.assert_not_awaited()
    store.get_stats.assert_not_awaited()


def test_labels_in_calls_filter_stats_latency_and_comparison_do_not_carry_free_text(api,monkeypatch):
    from dataclasses import replace
    from services import revisions
    client, row, store=api
    row.provider_name = PRIVATE
    row.context_name = PHONE
    store.get_distinct_values = AsyncMock(return_value=[PRIVATE, PHONE,'local'])
    store.latency_by_stack = AsyncMock(return_value=[{'stack':PRIVATE,'samples':4,'median_ms':60,'p95_ms':90}])
    store.get_by_call_id = AsyncMock(return_value=row)
    store.previous_successful_call = AsyncMock(return_value=(replace(row,call_id='previous',provider_name='local'), 'same agent'))
    store.get_stats = AsyncMock(return_value={'providers':{PRIVATE:1, PHONE:2,'local':1},'top_tools':{PRIVATE:1}})
    monkeypatch.setattr(revisions,'RevisionStore',lambda **kwargs: pytest.fail('no config.read grant'))
    viewer=client('calls.read')
    for path in ('/api/calls','/api/calls/filters','/api/calls/stats','/api/calls/latency',f'/api/calls/{row.call_id}/compare'):
        response=viewer.get(path)
        assert response.status_code==200, (path,response.text)
        assert PRIVATE not in response.text and PHONE not in response.text, path


@pytest.mark.parametrize("route", ["/api/calls", "/api/calls/stats"])
def test_routing_filters_only_accept_identifiers_in_the_viewers_projection(api, route):
    client, _, store = api
    reader = client("calls.read", "calls.content")
    for key in ("provider_name", "pipeline_name", "context_name", "outcome", "exclude_outcome"):
        value = "completed," + PRIVATE if key.endswith("outcome") else PRIVATE
        response = reader.get(route, params={key: value})
        assert response.status_code == 403 and PRIVATE not in response.text, key
    store.list.assert_not_awaited()
    store.get_stats.assert_not_awaited()
    assert reader.get(route, params={"provider_name":"local","context_name":"front-desk",
                                     "outcome":"completed, transferred"}).status_code == 200
    assert client("calls.read","calls.content", admin=True).get(route,params={"context_name":PRIVATE}).status_code == 200
