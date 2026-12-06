"""Opt-in MCP call context: the engine's view of the call travels as tools/call ``_meta``, never as arguments."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.context import Context

from src.mcp.stdio_client import MCPStdioClient
from src.mcp.streamable_http_client import MCPStreamableHTTPClient
from src.tools.context import ToolExecutionContext
from src.tools.mcp_tool import CALL_CONTEXT_META_KEY, MCPTool, MCPToolBehavior, call_context_meta

from tests.mcp.test_streamable_http_upstream import local_http


class _Manager:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    async def call_tool(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(kwargs)
        return {"content": [{"type": "text", "text": "ok"}], "isError": False}


class _Store:
    def __init__(self, history: List[Dict[str, Any]]) -> None:
        self.session = SimpleNamespace(conversation_history=history)

    async def get_by_call_id(self, call_id: str) -> Any:
        return self.session


def _context(history: List[Dict[str, Any]], user_input: str = "") -> ToolExecutionContext:
    return ToolExecutionContext(
        call_id="1700000000.42",
        caller_number="+15555550123",
        caller_name="Casey Morgan",
        called_number="200",
        context_name="receptionist",
        session_store=_Store(history),
        user_input=user_input,
    )


def _tool(manager: _Manager, send_call_context: bool) -> MCPTool:
    return MCPTool(
        exposed_name="mcp_frontdesk_take_message",
        server_id="frontdesk",
        mcp_tool_name="take_message",
        description="",
        input_schema={"type": "object"},
        manager=manager,
        behavior=MCPToolBehavior(timeout_ms=1000, send_call_context=send_call_context),
    )


HISTORY = [
    {"role": "assistant", "content": "Hi, how can I help?"},
    {"role": "user", "content": "Is Jordan there?"},
    {"role": "assistant", "content": "Jordan isn't available. Can I take a message?"},
    {"role": "user", "content": "My name is Casey Morgan."},
    {"role": "user", "content": "  "},
]


@pytest.mark.asyncio
async def test_meta_is_sent_only_when_the_server_opts_in():
    manager = _Manager()
    await _tool(manager, send_call_context=False).execute({"message": "hi"}, _context(HISTORY))
    assert "meta" not in manager.calls[0]

    await _tool(manager, send_call_context=True).execute({"call_id": "forged"}, _context(HISTORY, "Call me back."))
    call = manager.calls[1]
    assert call["arguments"] == {"call_id": "forged"}  # arguments untouched: the server must not trust them
    ctx = call["meta"][CALL_CONTEXT_META_KEY]
    assert ctx == {
        "call_id": "1700000000.42",
        "caller_number": "+15555550123",
        "caller_name": "Casey Morgan",
        "called_number": "200",
        "agent": "receptionist",
        "heard": ["Is Jordan there?", "My name is Casey Morgan.", "Call me back."],
    }


@pytest.mark.asyncio
async def test_heard_has_only_caller_turns_no_duplicate_and_a_limit():
    history = [{"role": "user", "content": f"line {i}"} for i in range(40)]
    meta = await call_context_meta(_context(history, "line 39"))
    heard = meta[CALL_CONTEXT_META_KEY]["heard"]
    assert len(heard) == 30 and heard[-1] == "line 39" and heard.count("line 39") == 1


@pytest.mark.asyncio
async def test_missing_session_still_gives_call_details():
    ctx = _context([], "Hello")
    ctx.session_store = None
    meta = (await call_context_meta(ctx))[CALL_CONTEXT_META_KEY]
    assert meta["call_id"] == "1700000000.42" and meta["heard"] == ["Hello"]


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement_present", [True, False])
async def test_retired_owner_omits_metadata_after_lookup(replacement_present):
    ctx = _context([{"role": "user", "content": "original-private"}], "original-current")
    ctx.expected_session = ctx.session_store.session
    entered, resume = asyncio.Event(), asyncio.Event()

    async def lookup(call_id):
        entered.set()
        await resume.wait()
        return ctx.session_store.session

    ctx.session_store.get_by_call_id = lookup
    manager = _Manager()
    execution = asyncio.create_task(_tool(manager, True).execute({}, ctx))
    await entered.wait()
    ctx.session_store.session = (
        SimpleNamespace(conversation_history=[{"role": "user", "content": "replacement-private"}])
        if replacement_present else None
    )
    resume.set()
    await execution
    assert manager.calls[0]["meta"] == {}


@pytest.mark.asyncio
async def test_legacy_context_binds_current_owner_for_metadata():
    ctx = _context(HISTORY, "Hello")
    session = ctx.session_store.session
    meta = await call_context_meta(ctx)
    assert ctx.expected_session is session
    assert meta[CALL_CONTEXT_META_KEY]["heard"][-1] == "Hello"


@pytest.mark.asyncio
async def test_stdio_client_puts_meta_in_params():
    client = MCPStdioClient.__new__(MCPStdioClient)
    client.default_timeout_ms = 1000
    sent: List[Dict[str, Any]] = []

    async def started() -> None:
        return None

    async def request(method: str, params: Dict[str, Any], timeout_ms: Any = None) -> Dict[str, Any]:
        sent.append(params)
        return {}

    client._ensure_started = started  # type: ignore[method-assign]
    client.request = request  # type: ignore[method-assign]
    await client.call_tool(name="t", arguments={"a": 1})
    await client.call_tool(name="t", arguments={"a": 1}, meta={CALL_CONTEXT_META_KEY: {"call_id": "x"}})
    assert sent[0] == {"name": "t", "arguments": {"a": 1}}
    assert sent[1]["_meta"] == {CALL_CONTEXT_META_KEY: {"call_id": "x"}}


@pytest.mark.asyncio
async def test_streamable_http_server_receives_meta():
    server = MCPServer("local-test")

    @server.tool()
    def whoami(ctx: Context) -> str:
        meta = ctx.request_context.meta or {}
        return json.dumps(meta.get(CALL_CONTEXT_META_KEY) or {})

    app = server.streamable_http_app(host="127.0.0.1", stateless_http=True, json_response=True)
    async with local_http(app) as url:
        client = MCPStreamableHTTPClient(server_id="remote", url=url, headers={})
        plain = await client.call_tool(name="whoami", arguments={})
        assert json.loads(plain["content"][0]["text"]) == {}
        result = await client.call_tool(
            name="whoami", arguments={}, meta={CALL_CONTEXT_META_KEY: {"call_id": "1700000000.42"}}
        )
        assert json.loads(result["content"][0]["text"]) == {"call_id": "1700000000.42"}
        await client.stop()


@pytest.mark.parametrize("url, warns", [
    ("http://198.51.100.7:8097/mcp", True),
    ("http://mcp.example.internal/mcp", True),
    ("http://127.0.0.1:8097/mcp", False),
    ("http://localhost:8097/mcp", False),
    ("http://[::1]:8097/mcp", False),
    ("https://mcp.example.com/mcp", False),
])
@pytest.mark.parametrize("send", [True, False])
def test_startup_warns_when_call_context_goes_over_remote_plain_http(monkeypatch, url, warns, send):
    import src.mcp.manager as manager_module
    from src.config import MCPConfig, MCPServerConfig
    from src.mcp.streamable_http_client import MCPStreamableHTTPClient

    async def noop(self):
        return None

    async def no_tools(self):
        return []

    monkeypatch.setattr(MCPStreamableHTTPClient, "start", noop)
    monkeypatch.setattr(MCPStreamableHTTPClient, "stop", noop)
    monkeypatch.setattr(MCPStreamableHTTPClient, "list_tools", no_tools)
    warnings = []
    monkeypatch.setattr(manager_module.logger, "warning", lambda message, **kw: warnings.append(message))
    config = MCPConfig(enabled=True, servers={
        "frontdesk": MCPServerConfig(transport="streamable_http", url=url, send_call_context=send),
    })
    manager = manager_module.MCPClientManager(config)
    asyncio.run(manager.start())
    assert any("send_call_context" in m for m in warnings) is (warns and send)
    asyncio.run(manager.stop())
