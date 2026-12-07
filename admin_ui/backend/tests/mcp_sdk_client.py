"""Independent official client used only by the loopback interoperability test."""
import asyncio
from importlib.metadata import version
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError


async def check():
    assert version("mcp") == "2.3.0"
    endpoint, token = json.load(sys.stdin)
    async with httpx.AsyncClient(headers={"Authorization":"Bearer "+token},trust_env=False) as http:
        async with streamable_http_client(endpoint,http_client=http) as (read,write):
            async with ClientSession(read,write) as session:
                assert (await session.initialize()).protocol_version == "2025-11-25"
                assert "get_agent" in {tool.name for tool in (await session.list_tools()).tools}
                permitted=await session.call_tool("get_agent",{"slug":"nonexistent"})
                assert not permitted.is_error and json.loads(permitted.content[0].text)["found"] is False
                try:
                    await session.call_tool("get_call", {"call_id":"unavailable"})
                except MCPError as exc:
                    assert exc.error.code == -32602
                else:
                    raise AssertionError("out-of-scope tool was admitted")


asyncio.run(check())
