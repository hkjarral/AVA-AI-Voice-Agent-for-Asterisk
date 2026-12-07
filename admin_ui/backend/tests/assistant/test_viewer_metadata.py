"""Real reads with arbitrary synthetic prose stored in normally short labels."""
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import sqlite3

import pytest

from assistant.dispatcher import call_tool
from assistant.tools import calls, system
from services.config_actor import SYSTEM
from services.config_diff import _path
from services.principal import Principal
from services.revisions import RevisionStore
from src.core.call_history import CallRecord

PROSE = "Unpublished synthetic visitor feedback"
GRANTS = frozenset({"config.read", "calls.read", "calls.content"})
ADMIN = Principal("user", "fixture", "operator", GRANTS, True)
VIEWER = Principal("user", "fixture-viewer", "reader", GRANTS, False)
TOKEN = Principal("token", "fixture-token", "reader", GRANTS, False)
GATEWAY = Principal("service", "gateway", "gateway", GRANTS, False, ADMIN)


@pytest.fixture
def metadata(tmp_path, monkeypatch):
    path = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE agents(slug,display_name,provider,voice,audio_profile,is_default,is_active)")
        db.executemany("INSERT INTO agents VALUES (?,?,?,?,?,0,1)",
                       [(slug, PROSE, PROSE, PROSE, PROSE) for slug in ("alpha", "alpha " + PROSE, "beta")])
    store = RevisionStore()
    change = [{"path": _path((PROSE,)), "before": {"note": PROSE}, "after": PROSE}]
    rev = store.begin(target="agent:" + PROSE, actor=SYSTEM, summary=PROSE, changes=change, inverse=[],
                      has_secret_change=False, base_hash="previous", new_hash="current")
    store.commit(rev)
    return rev


@pytest.mark.asyncio
@pytest.mark.parametrize("principal", [VIEWER, TOKEN, GATEWAY])
async def test_scoped_config_reads_hide_arbitrary_metadata_and_page_by_public_slug(metadata, principal):
    args = {"rev": metadata}
    revision = (await call_tool(principal, "get_change", args))["revision"]
    assert revision["summary"] == "Configuration change"
    assert revision["target"] == "agent:unknown"
    assert revision["changes"] == [{"path": "Field 1", "before": {"values_hidden": True},
                                    "after": {"values_hidden": True}}]
    page = await call_tool(principal, "list_changes", {})
    assert PROSE not in str(page)
    first = await call_tool(principal, "list_agents", {"limit": 1})
    assert first["next_after"] == "alpha" and first["agents"][0]["display_name"] == "alpha"
    assert PROSE not in str(first)
    second = await call_tool(principal, "list_agents", {"after": first["next_after"], "limit": 1})
    assert second["agents"][0]["slug"] == "beta" and second["next_after"] is None
    assert PROSE not in str(await call_tool(principal, "get_agent", {"slug": "alpha"}))
    assert not (await call_tool(principal, "get_agent", {"slug": "alpha " + PROSE}))["found"]


@pytest.mark.usefixtures("isolated_read_audit")
def test_v1_real_reads_share_scoped_projection_and_direct_admin_keeps_metadata(metadata):
    from test_api_v1 import client_for
    for suffix in ("/changes", f"/changes/{metadata}", "/agents", "/agents/alpha"):
        scoped = client_for(TOKEN).get("/api/v1" + suffix)
        direct = client_for(ADMIN).get("/api/v1" + suffix)
        assert scoped.status_code == direct.status_code == 200
        assert PROSE not in scoped.text and PROSE in direct.text


@pytest.mark.asyncio
async def test_routing_labels_and_health_components_project_private_prose(monkeypatch):
    from services import connection_check
    monkeypatch.setattr(connection_check, "run_checks", AsyncMock(return_value=[]))
    now = datetime.now(timezone.utc)
    record = CallRecord(call_id="sample", start_time=now, provider_name=PROSE, pipeline_name=PROSE,
                        context_name=PROSE, outcome=PROSE, voice=PROSE, routing_method=PROSE,
                        conversation_history=[{"role":"user","content":"explicitly granted transcript"}])
    previous = CallRecord(call_id="sample-prev", start_time=now, provider_name="local")
    store = SimpleNamespace(get_by_call_id=AsyncMock(side_effect=lambda value: record if value=="sample" else previous),
                            list=AsyncMock(return_value=[record]),latency_by_stack=AsyncMock(return_value=[
                                {"stack":PROSE,"samples":1,"median_ms":20,"p95_ms":20}]))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    monkeypatch.setattr(calls, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value={
        "active_calls":1, "sessions":[{"call_id":"sample","provider":PROSE,"status":PROSE}]}))
    monkeypatch.setattr(system.live_status, "get_live_status", AsyncMock(return_value={
        "summary":{"state":"ready"},"components":{PROSE:{"state":"ready"},
        "ai_engine":{"state":"ready","details":{"providers":{"local":{"ready":True}, PROSE:{"ready":True}}}}}}))
    for name, args in (("get_call",{"call_id":"sample"}),("list_calls",{}),("list_active_calls",{}),
                       ("latency_by_stack",{}),("compare_calls",{"call_id":"sample","other":"sample-prev"}),
                       ("system_health",{}), ("provider_health",{})):
        result = await call_tool(TOKEN, name, args)
        assert PROSE not in str(result), name
        if name == "get_call":
            assert result["call"]["conversation_history"][0]["content"] == "explicitly granted transcript"


@pytest.mark.asyncio
async def test_restricted_filtered_reads_do_not_disclose_unprojectable_identifiers(metadata, monkeypatch):
    from assistant.dispatcher import ToolError

    assert await call_tool(TOKEN, "list_changes", {"target": "agent:" + PROSE}) == {
        "revisions": [], "next_before": None}
    hidden_id = "legacy.name@fixture.invalid"
    connection = AsyncMock()
    monkeypatch.setattr(calls, "get_call_history_store_async", connection)
    for tool, args in (("list_calls", {"agent": hidden_id}), ("call_stats", {"agent": hidden_id})):
        with pytest.raises(ToolError, match="forbidden"):
            await call_tool(TOKEN, tool, args)
    # A value that is not a call reference names no call this reader can see: not found, never a permission refusal.
    for tool, args in (("get_call", {"call_id": hidden_id}), ("get_call_stages", {"call_id": hidden_id}),
                       ("compare_calls", {"call_id": "published", "other": hidden_id}),
                       ("get_call_logs", {"call_id": hidden_id})):
        with pytest.raises(ToolError, match="not_found"):
            await call_tool(TOKEN, tool, args)
    connection.assert_not_awaited()


def test_ordinary_change_listing_cannot_confirm_an_unpublished_target(metadata):
    from api import changes
    from test_viewer_config_projections import client

    reader = client(changes.router, "/api/changes")
    response = reader.get("/api/changes", params={"target": "agent:" + PROSE})
    assert response.status_code == 200 and response.json()["revisions"] == []
    public = reader.get("/api/changes").json()["revisions"]
    assert len(public) == 1 and public[0]["target"] == "agent:unknown"


@pytest.mark.asyncio
async def test_call_routing_identifiers_cannot_repeat_a_known_private_name(monkeypatch):
    now = datetime.now(timezone.utc)
    label = "SyntheticVisitor"
    row = CallRecord(call_id="current", start_time=now, provider_name=label, caller_name=label)
    other = CallRecord(call_id="previous", start_time=now, provider_name="local")
    store = SimpleNamespace(list=AsyncMock(return_value=[row]),
                            get_by_call_id=AsyncMock(side_effect=lambda ref: row if ref == "current" else other))
    monkeypatch.setattr(calls, "get_call_history_store_async", AsyncMock(return_value=store))
    for name, args in (("list_calls", {}), ("get_call", {"call_id":"current"}),
                       ("compare_calls", {"call_id":"current","other":"previous"})):
        assert label not in str(await call_tool(TOKEN, name, args)), name
