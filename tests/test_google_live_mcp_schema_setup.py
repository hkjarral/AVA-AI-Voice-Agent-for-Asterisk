"""MCP JSON Schema must survive the real Google Live setup/send boundary."""

from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import GoogleProviderConfig
from src.providers.google_live import GoogleLiveProvider
from src.tools.adapters.google import GoogleToolAdapter
from src.tools.mcp_tool import MCPTool, MCPToolBehavior
from src.tools.registry import ToolRegistry
from src.tools.telephony.check_extension_status import CheckExtensionStatusTool


@pytest.fixture
def mcp_tools():
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "properties": {
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "additionalProperties": {"type": "string"},
                        "query": {"type": "string"},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["filters"],
        "additionalProperties": False,
    }
    tool = MCPTool(
        exposed_name="mcp_zammad_search", server_id="zammad",
        mcp_tool_name="search", description="Search tickets", input_schema=schema,
        manager=None, behavior=MCPToolBehavior(),
    )
    registry = ToolRegistry.isolated()
    registry.register_instance(tool)
    registry.register_instance(CheckExtensionStatusTool())
    return registry, tool, schema


@pytest.mark.asyncio
@pytest.mark.parametrize("model,use_vertex", [
    ("gemini-3.8-live", False),
    ("gemini-4-live", False),
    ("gemini-live-1", False),
    ("gemini-3.8-live", True),
    ("gemini-2.5-flash-native-audio-latest", False),
    ("gemini-live-2.5-flash-native-audio", True),
])
async def test_setup_sends_raw_mcp_json_schema_and_filters_tools(mcp_tools, model, use_vertex):
    registry, tool, schema = mcp_tools
    original = deepcopy(schema)
    provider = GoogleLiveProvider(
        config=GoogleProviderConfig(
            llm_model=model, use_vertex_ai=use_vertex, vertex_project="test-project",
        ),
        on_event=AsyncMock(),
    )
    provider._tool_adapter = GoogleToolAdapter(registry)
    provider.websocket = SimpleNamespace(open=True, send=AsyncMock())

    await provider._send_setup({"tools": [tool.definition.name]})

    provider.websocket.send.assert_awaited_once()
    payload = json.loads(provider.websocket.send.await_args.args[0])
    declaration, = payload["setup"]["tools"][0]["functionDeclarations"]
    assert declaration["name"] == tool.definition.name
    assert declaration["parametersJsonSchema"] == original
    assert "parameters" not in declaration
    assert tool.definition.input_schema == original
    if model in {"gemini-3.8-live", "gemini-4-live", "gemini-live-1"}:
        assert declaration["behavior"] == "BLOCKING"


@pytest.mark.parametrize("method", ["get_tools_config", "format_tools"])
@pytest.mark.parametrize("has_type", [False, True])
def test_both_adapter_paths_preserve_schema_and_builtin_parameters(mcp_tools, method, has_type):
    registry, tool, schema = mcp_tools
    if not has_type:
        schema.pop("type")
    original = deepcopy(schema)
    adapter = GoogleToolAdapter(registry)
    names = [tool.definition.name, "check_extension_status"]
    tools = adapter.get_tools_config() if method == "get_tools_config" else adapter.format_tools(names)
    mcp, builtin = tools[0]["functionDeclarations"]
    assert mcp["parametersJsonSchema"] == {**original, "type": "object"}
    assert "parameters" not in mcp
    assert builtin["parameters"]["type"] == "object"
    assert "parametersJsonSchema" not in builtin
    # Provider formatting owns a deep copy, including nested properties.
    mcp["parametersJsonSchema"]["properties"]["filters"]["items"]["required"].append("other")
    assert tool.definition.input_schema == original
