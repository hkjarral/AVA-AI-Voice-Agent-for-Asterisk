"""discover and ava_read: bounds, audiences, needs, errors and the dispatcher envelope."""
from types import SimpleNamespace

import pytest

import catalog
from assistant.dispatcher import ToolError, call_tool, call_tool_envelope
from assistant.registry import AGENT_TOOLS, tool_schemas
from assistant.testing import FakePrincipal
from conftest import ADMIN, VIEWER


def _group(audience, *caps):
    return SimpleNamespace(kind="service", audience=audience, capabilities=frozenset(caps),
                           has=lambda name: name in caps, is_admin=False, on_behalf_of=None)


@pytest.fixture
def fresh_links(monkeypatch):
    from services import chat_authority
    monkeypatch.setattr(chat_authority, "current", lambda principal: True)


@pytest.mark.asyncio
async def test_discover_is_bounded_ordered_and_names_missing_access(site):
    first = await call_tool(ADMIN, "discover", {})
    assert first == await call_tool(ADMIN, "discover", {})
    assert len(first["resources"]) == 25 and first["total"] == 30 and first["truncated"] is True
    names = [row["resource"] for row in first["resources"]]
    assert names == sorted(names) and all(row["needs"] is None for row in first["resources"])
    calls_only = await call_tool(FakePrincipal("calls.read"), "discover", {"topic": "agents"})
    assert {row["needs"] for row in calls_only["resources"]} == {"config.read"}
    found = await call_tool(VIEWER, "discover", {"query": "latency stack"})
    assert [row["resource"] for row in found["resources"]] == ["calls.latency"]
    assert "title" not in found["resources"][0]["params"]


@pytest.mark.asyncio
async def test_group_audiences_read_only_resources_that_declare_them(site, fresh_links):
    counts = _group("counts", "calls.read", "config.read")
    rows = {row["resource"]: row["needs"] for row in (await call_tool(counts, "discover", {"topic": "system"}))["resources"]}
    assert rows == {"system.health": None, "system.connection_check": "direct conversation",
                    "system.live_status": "direct conversation"}
    health = await call_tool(counts, "ava_read", {"resource": "system.health"})
    assert health["data"]["components"]["ai_engine"] == {"status": "connected"}
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(counts, "ava_read", {"resource": "calls.list"})
    content = _group("call_content", "calls.read", "calls.content")
    assert (await call_tool(content, "ava_read", {"resource": "calls.latency"}))["data"]["window_hours"] == 24
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(content, "ava_read", {"resource": "agents.list"})


@pytest.mark.asyncio
async def test_api_tokens_cannot_use_catalog_routes(site):
    token = SimpleNamespace(kind="token", has=lambda name: True, is_admin=False)
    rows = (await call_tool(token, "discover", {"topic": "calls"}))["resources"]
    assert {row["needs"] for row in rows} == {"signed-in session"}
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(token, "ava_read", {"resource": "calls.latency"})


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [
    {"resource": "calls.absent"}, {"resource": "../etc"}, {"resource": "calls.latency", "params": {"hours": 0}},
    {"resource": "calls.latency", "params": {"unexpected": 1}}, {"resource": "calls.latency", "extra": 1},
])
async def test_ava_read_rejects_unknown_resources_and_bad_params(site, args):
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(ADMIN, "ava_read", args)


@pytest.mark.asyncio
async def test_viewer_caller_filters_are_refused_like_the_route(site):
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(VIEWER, "ava_read", {"resource": "calls.list", "params": {"caller_number": "0141"}})


@pytest.mark.asyncio
async def test_pages_return_a_cursor_and_oversized_data_is_truncated(site, monkeypatch):
    first = await call_tool(ADMIN, "ava_read", {"resource": "calls.list", "params": {"page_size": 2}})
    assert first["next_cursor"] == "2" and len(first["data"]["calls"]) == 2
    second = await call_tool(ADMIN, "ava_read", {"resource": "calls.list",
                                                "params": {"page_size": 2, "cursor": first["next_cursor"]}})
    assert second["next_cursor"] is None and second["data"]["page"] == 2
    from assistant.tools import catalog as tools
    monkeypatch.setattr(tools, "_DATA_BYTES", 900)
    small = await call_tool(ADMIN, "ava_read", {"resource": "calls.list"})
    assert small["truncated"] is True and len(small["data"]["calls"]) < 4


def test_agent_tools_stay_off_the_ask_schema_until_requested():
    offered = {schema["function"]["name"] for schema in tool_schemas(ADMIN)}
    assert AGENT_TOOLS.isdisjoint(offered)
    assert AGENT_TOOLS <= {schema["function"]["name"] for schema in tool_schemas(ADMIN, agent_tools=True)}


def test_mcp_counts_and_phone_exposure_is_explicit():
    from api.mcp_server import READ_TOOLS
    from services.chat_authority import COUNT_TOOLS
    from src.core.phone_tools import PHONE_TOOLS
    assert READ_TOOLS & AGENT_TOOLS == {"query_calls"}
    assert COUNT_TOOLS & AGENT_TOOLS == {"discover", "ava_read"}
    assert not set(PHONE_TOOLS) & AGENT_TOOLS
    counts_ok = {name for name, res in catalog.resources().items() if "counts" in res.audiences}
    assert counts_ok == {"system.health", "knowledge.summary"}


@pytest.mark.asyncio
async def test_envelope_reports_taint_only_for_taint_sources(site, monkeypatch):
    plain = await call_tool_envelope(ADMIN, "ava_read", {"resource": "calls.latency"})
    assert plain["taint_added"] is False and plain["result"]["data"]["window_hours"] == 24
    from assistant.tools import knowledge
    monkeypatch.setattr(knowledge, "_read", lambda query: {"status": "no_match", "passages": []})
    assert (await call_tool_envelope(ADMIN, "search_knowledge", {"query": "hours"}))["taint_added"] is True
