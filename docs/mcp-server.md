# Connect an MCP client to AVA

An administrator can enable **MCP server** on the **Users & Roles** API tokens card. Issue a token with the `mcp` scope and the read scopes the client needs. The client acts as that token. Disable the switch to close the endpoint, or revoke a token to end its access.

Copy the full client URL from the API tokens card. Set the transport to **Streamable HTTP**, the URL to your Admin HTTPS origin followed by `/api/v1/mcp`, and the Authorization header to `Bearer` followed by the issued token. Here is an example for clients that support environment-variable headers:

```toml
[mcp_servers.ava]
url = "https://ava.example.org/api/v1/mcp"
bearer_token_env_var = "AVA_MCP_TOKEN"
```

AVA supports MCP protocol **2025-11-25** using stateless JSON responses. Sessions, SSE streaming, resources, prompts and server-initiated requests are unsupported. Clients send the negotiated `MCP-Protocol-Version` header on subsequent POST requests. Browser-origin requests are refused.

`initialize`, `notifications/initialized`, `tools/list` and `tools/call` complete the supported exchange. Each request is limited to 256 KiB. Initialization, tool discovery and tool calls share the v1 read budget. Failed credentials have a bounded audit that stores only the failure class. Limits return HTTP 429 with `Retry-After` in seconds when exhausted.

## Read tools by required scope

| Scope | Tools |
| --- | --- |
| `calls.content` | `get_call_logs` |
| `calls.read` | `call_stats`, `compare_calls`, `get_call`, `get_call_stages`, `latency_by_stack`, `list_active_calls`, `list_calls`, `query_calls` |
| `config.read` | `effective_settings`, `get_agent`, `get_change`, `list_agents`, `list_changes`, `provider_health`, `system_health` |

Call detail includes a transcript only when the token also has `calls.content`. Caller-number filtering requires that grant. Proposals and mutations are unavailable.
