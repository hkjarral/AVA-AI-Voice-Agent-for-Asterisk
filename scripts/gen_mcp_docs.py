"""Render the shipped MCP tool list from the real read registry."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def render():
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "admin_ui/backend"))
    from api.mcp_server import READ_TOOLS, VERSION
    from assistant.registry import REGISTRY, load_tools
    load_tools()
    lines = [
        "# Connect an MCP client to AVA", "",
        "An administrator can enable **MCP server** on the **Users & Roles** API tokens card. "
        "Issue a token with the `mcp` scope and the read scopes the client needs. "
        "The client acts as that token. Disable the switch to close the endpoint, or revoke a token to end its access.", "",
        "Copy the full client URL from the API tokens card. Set the transport to **Streamable HTTP**, the URL to your Admin HTTPS origin followed by "
        "`/api/v1/mcp`, and the Authorization header to `Bearer` followed by the issued token. "
        "Here is an example for clients that support environment-variable headers:", "",
        "```toml", "[mcp_servers.ava]", 'url = "https://ava.example.org/api/v1/mcp"',
        'bearer_token_env_var = "AVA_MCP_TOKEN"', "```", "",
        f"AVA supports MCP protocol **{VERSION}** using stateless JSON responses. Sessions, SSE streaming, "
        "resources, prompts and server-initiated requests are unsupported. Clients send the negotiated "
        "`MCP-Protocol-Version` header on subsequent POST requests. Browser-origin requests are refused.", "",
        "`initialize`, `notifications/initialized`, `tools/list` and `tools/call` complete the supported "
        "exchange. Each request is limited to 256 KiB. Initialization, tool discovery and tool calls share the v1 "
        "read budget. Failed credentials have a bounded audit that stores only the failure class. Limits return HTTP 429 with "
        "`Retry-After` in seconds when exhausted.", "",
        "## Read tools by required scope", "",
        "| Scope | Tools |", "| --- | --- |",
    ]
    for scope in sorted({REGISTRY[name].capability for name in READ_TOOLS}):
        names = [name for name in sorted(READ_TOOLS) if REGISTRY[name].capability == scope]
        lines.append(f"| `{scope}` | " + ", ".join(f"`{name}`" for name in names) + " |")
    lines.extend(["", "Call detail includes a transcript only when the token also has `calls.content`. "
                  "Caller-number filtering requires that grant. Proposals and mutations are unavailable."])
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    (ROOT / "docs/mcp-server.md").write_text(render(), encoding="utf-8")
