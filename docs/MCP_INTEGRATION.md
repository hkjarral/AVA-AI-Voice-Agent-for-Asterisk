# MCP Tool Integration
**Status**: Shipped (v4.5.2+)  
**Scope**: `ai_engine` (`src/`) tool calling + provider adapters + config + Admin UI

For setup, credential ownership and a first read-only test, see [Connect an MCP tool server](tool-integration-setup.md#connect-an-mcp-tool-server).

This document describes how AVA integrates Model Context Protocol (MCP) tools into the existing unified tool calling system. It is written to match the repo’s current architecture (ToolRegistry, per-Agent tool lists, provider adapters, SessionStore) and to support safe testing on a development server without impacting production baselines.

## Goals

- Add MCP tools as first-class tools in the existing `ToolRegistry`, so providers can call them the same way they call `transfer`, `hangup_call`, etc.
- Respect the selected Agent's per-call tool allowlist: only MCP tools enabled on that Agent may be exposed or executed.
- Keep tool names provider-safe (OpenAI/Deepgram/Google/ElevenLabs schema constraints) while still routing to `(mcp_server, mcp_tool)` internally.
- Preserve voice UX: provide a consistent spoken “result message” even when MCP returns structured JSON.
- Run safely in production-like environments: process lifecycle management for stdio servers, timeouts, metrics, logging, and secure secret handling.

## Non-goals

- Replacing existing tool calling or provider adapters.
- Automatically discovering arbitrary MCP servers over the network without explicit config.
- Pre-call or post-call MCP execution. MCP tools always run **in-call only**: their
  definitions are hard-coded to the `IN_CALL` phase (`ToolPhase.IN_CALL` default in
  `src/tools/base.py`; `MCPTool.definition` in `src/tools/mcp_tool.py` does not override
  it). They are invoked by the provider during the conversation, not as pre-call
  enrichment or post-call webhooks. Use a native HTTP tool (`pre_call` / `post_call`
  phase) for those lifecycle stages.

## Admin UI

MCP servers can be configured via **Admin UI → Core Configuration → MCP** page (`/mcp`). This provides:
- Server list with status indicators
- Add/edit/remove stdio MCP server configurations
- MCP connection changes require an AI Engine restart; Streamable HTTP is YAML-only

## Streamable HTTP backend

The AI Engine can connect to an explicitly configured Streamable HTTP MCP endpoint.
This is a backend/YAML integration. The Admin UI's MCP editor does not yet create
or edit HTTP entries; that work remains [#703](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/703).
Configure the engine YAML directly, then restart the AI Engine in a controlled window.

[#696](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/696)
records live in-call allowed/denied acceptance on `090ddfe0`: one authorized
invocation and no invocation for the denied Agent, with caller-heard results and
clean teardown. Its final loader-only fixes have additional automated coverage.
This is scoped feature evidence, not an exact-v7.6.3 full-provider sweep. MCP tools
remain in-call only; no live pre/post-call MCP execution is claimed.

~~~yaml
mcp:
  enabled: true
  servers:
    remote_tools:
      transport: streamable_http
      url: https://mcp.example.org/mcp
      headers:
        Authorization: "Bearer ${MCP_REMOTE_TOKEN}"
      defaults:
        timeout_ms: 10000
      tools:
        - name: lookup
          expose_as: mcp_remote_tools_lookup
~~~

Set the named environment variable in the AI Engine's runtime environment; do
not put a token in YAML. The YAML loader preserves header references, and the
HTTP client resolves them from its process environment immediately before
connecting. Direct client use also requires a reference.
URL userinfo, query strings and fragments are rejected. The server URL and
resolved headers are omitted from the MCP status response.

The official Python MCP SDK negotiates the current protocol or a supported
legacy version, supplies protocol/session headers, and handles JSON or
request-scoped SSE responses. Tool listings are paginated with a bounded limit.
A call uses one negotiated session and one tools/call request. Setup or
discovery failures before a tools/call POST attempt report that the tool was not
invoked. After that POST is attempted, a timeout, disconnect, expired session or
mismatched response has an unknown outcome because the request may have reached
the server; AVA does not automatically re-execute it. A later, separate operation
establishes a new session. The server must provide its own idempotency or
reconciliation contract before a caller retries an effectful tool.

Environment expansion may make a flow-style YAML value valid when the raw
file cannot be parsed. The engine still loads that expanded configuration.
If raw MCP header references cannot be recovered, headered HTTP servers fail
closed before connecting; unrelated servers and the engine remain available.
Keep header values quoted and flow-style environment references quoted so the
raw YAML remains parseable.

A stdio server receives its configured `env` map and the process environment needed
to launch the executable (path, home, locale and temporary directories). Supply
any required upstream credential explicitly in that server's `env`, for example
`UPSTREAM_TOKEN: "${UPSTREAM_TOKEN}"`. Other engine credentials stay in the parent
process. The test
endpoint in the Admin UI can perform discovery only; it does not prove a tool's
side effects, a caller-heard response, or live-call readiness.

## How This Fits the Current Tool Architecture

AVA already has:

- A unified `Tool` abstraction (`src/tools/base.py`) with provider-agnostic schemas.
- A global tool registry (`src/tools/registry.py`) that providers use to advertise tools and the engine uses to execute tools.
- Per-Agent tool lists stored in `agents.db`, used to filter exposed schemas for every provider.
- Provider adapters that translate tool schemas/events (OpenAI Realtime / Deepgram / Google Live / ElevenLabs).

The MCP integration should:

1. Register MCP tools into `ToolRegistry` as wrapper tools (`Tool` subclasses).
2. Filter *exposed schemas* per call using the selected Agent's tool list for all providers.
3. Enforce an *execution allowlist* in the engine so a provider can’t call tools that weren’t exposed for that call.

## Naming & Namespacing (Provider-Safe)

Many providers have constraints on tool/function names (e.g., OpenAI tool names don’t accept dots `.` and have tight charset/length rules). Because of this:

- Do **not** expose tools as `aviation-atis.get_atis`.
- Instead, expose a sanitized tool name such as: `mcp_aviation_atis_get_atis`.

Internally, the tool wrapper maintains the mapping:

- `exposed_name` (provider-safe) → `(server_id, tool_name)` (MCP routing)

### Recommended mapping rules

- `server_id`: lower snake case, e.g. `aviation_atis` (normalize from config key)
- `tool_name`: as reported by MCP server, normalized to snake case if needed
- `exposed_name`: `mcp_{server_id}_{tool_name}` with:
  - only `[a-z0-9_]+`
  - length capped (recommend <= 64)

If a tool name collides, require an explicit override (see config).

## Voice UX for Structured Tool Results

MCP tools typically return structured JSON. To keep the voice agent predictable, each MCP tool wrapper should produce:

- `data`: the raw MCP result (for logging/debugging/follow-up reasoning)
- `message`: a short string intended to be spoken

Recommended configuration knobs:

- `speech_field`: pick a single field from the MCP response JSON to speak (e.g. `atis_text`)
- `speech_template`: format a spoken message using simple `{placeholders}` from the JSON

If neither is provided, the wrapper should fall back to:

- `message = "<short summary>"` (e.g., “I’ve fetched the result.”)
- Keep the raw JSON in `data` for the LLM to reason about in a follow-up turn.

## Tool Errors

When a tool result has `isError: true`, its `message` defaults to "The tool reported an error."
A server whose error text is written for the conversation (for example "Not saved: ask the caller for their
name first.") can set `share_error_text: true` to append that text to `message`. The appended text has
whitespace collapsed and is trimmed to 300 characters. Python SDK servers can return deliberate error text
with `raise ToolError("...")`. Changing the server's command, working directory or environment in the Admin UI
clears this setting, together with `speak_field` and `send_call_context`, so set it again for the new program.

This setting controls only `message`; it is not an error-redaction or privacy boundary. The raw MCP response
remains in the nested `result`, which provider adapters can send to the model even when `share_error_text`
is `false`. The 300-character limit applies only to the text appended to `message`, not the nested result.
Servers must keep secrets and other details unsuitable for the model or caller out of their tool responses.

```yaml
mcp:
  servers:
    house:
      transport: streamable_http
      url: http://192.0.2.10:8097/mcp
      share_error_text: true
```

## Speaking a Tool's Own Words

After a tool call, a modular pipeline normally asks the LLM for a follow-up reply that uses the result. For a
tool whose server already writes the caller-facing sentence ("Thanks, that code is accepted."), that extra
model round trip only adds delay, and a small local model may reword or drop the sentence. A server can opt in
with `speak_field`: when a successful result has that field (a dotted path, looked up in the result's
`structuredContent` or in JSON returned as a text block) and it is a non-empty string, the pipeline says it
word for word, records it as the assistant's reply, and skips the follow-up LLM request.

Results without the field, error results, and terminal tools (transfer, hangup) behave as before, so the server
decides per result. Full-agent providers (OpenAI Realtime, Deepgram, Google Live and others) ignore the field.
The text goes to the caller as written, apart from collapsing whitespace, dropping control characters and a
300-character cap: only enable this for servers that write conversation-ready text.

`speak_field` is not `speech_field`. `speech_field` picks the field that becomes the tool result the LLM reads,
and the LLM still writes the reply. `speak_field` marks text the caller hears word for word, without that LLM
reply.

```yaml
mcp:
  servers:
    bookings:
      transport: streamable_http
      url: http://127.0.0.1:8097/mcp
      speak_field: speak
```

A matching tool result:

```json
{"ok": true, "speak": "You're booked in for 3 pm on Tuesday."}
```

### Tools Called From a Follow-up Reply

The follow-up request after a tool result uses the call's own Agent prompt and tool list, not the pipeline or
global LLM defaults. If that reply calls another tool, the tool must be on the same Agent tool list (others are
recorded as `blocked` and not run), and its result is handled like the first one: a successful `speak` is said
word for word, otherwise the result goes back to the model, which may call one more tool. Transfers and hangups
from a follow-up keep their usual handling, and a follow-up `hangup_call` gets the same end-of-call intent check
(hangup guardrail) as one from the caller's turn.

When a follow-up requests several tools together, the engine runs them in order and sends their results
back together before asking the model for another action. A successful direct reply is spoken once and
kept in the transcript. Its raw payload stays out of later requests. A terminal action ends the turn.
Within the turn, a repeated tool-call ID does not run again. Distinct IDs represent separate requests.
This check does not deduplicate business operations across turns or restarts.

Each tool from the caller's turn allows at most three follow-up tool runs. At the limit, the model
receives the completed results with tools disabled. Further requests are recorded as `blocked`.
The engine withholds any reply that announces a blocked or repeated action. If the model returns
only disallowed calls or a hangup without the required caller intent, the engine asks once for a
text answer with tools disabled. A further tool request cannot execute or trigger another attempt.

If a follow-up raises an exception, the engine reports the outcome as unknown. It skips the remaining
calls in that batch, returns earlier results and the uncertainty to the model with tools disabled,
and never retries the action. The caller may need to check whether a write took effect.

New caller speech, a change of session or cleanup stops further dispatch and playback. The engine
keeps completed outcomes in the original call's tool history. A follow-up waits for the previous
audio stream to drain before using a fresh playback queue. If a tool finishes while the engine is
preparing a waiting message, it skips that announcement.

## Slow Response Announcements

Some MCP tools may take seconds. For good caller UX, support a “please wait” announcement:

- `slow_response_threshold_ms`: after this delay, play/speak a short waiting message
- `slow_response_message`: what to say

Important implementation constraint:

- For **pipeline** mode (`local_hybrid`), the engine can synthesize filler speech safely.
- For **monolithic providers** (OpenAI Realtime / Deepgram Agent / Google Live / ElevenLabs Agent), the provider owns the audio stream; engine-injected speech can overlap or desync unless explicitly coordinated with `ConversationCoordinator`/gating.

Recommendation:

- Phase 1: implement slow-response announcements for pipeline mode first.
- Phase 2: add provider-specific support (or disable for monolithic providers by default).

## Google Live tool schemas

Raw MCP `inputSchema` definitions are sent as `parametersJsonSchema` in Google
Live function declarations. Google's typed `parameters` field rejects JSON Schema
keywords such as `$schema` and `additionalProperties` with WebSocket close code
1007 during setup. The JSON Schema field preserves these keywords, including
nested constraints. Both adapter entry points copy the schema so provider
formatting leaves the MCP execution schema intact. Built-in tools continue to
use the typed `parameters` field.

See Google's [function declaration reference](https://ai.google.dev/api/generate-content#Tool).

## Google Live: 1011 Internal Errors (Practical Mitigation)

In some cases Google Live can close the WebSocket with `1011 Internal error` shortly after receiving `toolResponse` payloads. This appears to be a provider-side issue, but it is often correlated with tool responses that are large or deeply nested.

Mitigation implemented in this branch:

- Tool responses sent to Google Live are **sanitized and size-capped**, prioritizing `status`, `message`, and a few small control flags.
- Raw MCP payloads (e.g., `data`) are **not** forwarded to Google Live by default.

## Configuration (Proposed YAML)

This is the proposed config shape for `config/ai-agent.yaml`. It’s designed to avoid conflicting with existing `tools:` configuration.

```yaml
mcp:
  enabled: true
  servers:
    aviation_atis:
      transport: stdio
      # Built-in deterministic server (`ai_engine` container): src/mcp_servers/aviation_atis_server.py
      # Configure per-aerodrome extras (name/runway/frequency/advisory) via a separate YAML passed as an arg.
      command:
        - "python3"
        - "-m"
        - "src.mcp_servers.aviation_atis_server"
        - "--config"
        - "/app/config/aviation_atis.yaml"
      env:
        # met.no requires an identifying User-Agent; pass one via config file or env.
        METNO_USER_AGENT: "Asterisk-AI-Voice-Agent (+https://github.com/...)"
        # Optional override (defaults to 300)
        # METNO_CACHE_TTL_SECONDS: "300"
      restart:
        enabled: true
        max_restarts: 5
        backoff_ms: 1000
      defaults:
        timeout_ms: 10000
        slow_response_threshold_ms: 2000
        slow_response_message: "Let me look that up for you, one moment..."
      tools:
        - name: get_atis
          expose_as: mcp_aviation_atis_get_atis
          description: "Get current ATIS for an airport"
          speech_field: atis_text
          # speech_template: "The current ATIS for {icao} is: {atis_text}"
```

### Aviation ATIS server config (per-aerodrome)

The deterministic ATIS server uses `met.no` (tafmetar feed) for METAR fetch and supports a 5-minute cache + background refresh to reduce caller-visible lag.

- Example config: `config/aviation_atis.example.yaml`
- Copy to: `config/aviation_atis.yaml` (or any path) and pass via `--config`
- Optional: `defaults.explicit_not_available: true` to speak explicit “not available” lines when runway/frequency/advisories are not configured.
- The ATIS MCP server re-reads its `--config` file when it changes (no engine restart required for those per-aerodrome tweaks).

### Agent scoping

Enable MCP tools only on the Agents that need them through **Admin UI → Agents →
Tool Access**. The YAML below is one-time migration input only; `contexts:` is
not a live v7.4 Agent configuration surface:

```yaml
contexts:
  aviation_support:
    provider: openai_realtime
    tools:
      - transfer
      - hangup_call
      - mcp_aviation_atis_get_atis
```

Rule:

- The selected Agent's tool list must contain the **exposed tool names** (the provider-safe names).

## Call Context for MCP Servers (opt-in)

Tool arguments are written by the LLM, so a server can't rely on them for anything that depends on *which*
call it is (per-call state, caller ID checks, "did the caller actually say this name?"). Set
`send_call_context: true` on a server you trust with call data and the engine sends its own view of the call
with every `tools/call`, as MCP request metadata (`params._meta`), never as arguments:

```yaml
mcp:
  servers:
    frontdesk:
      transport: streamable_http
      url: http://127.0.0.1:8097/mcp
      headers:
        Authorization: "Bearer ${MCP_FRONTDESK_TOKEN}"
      send_call_context: true
```

```json
"_meta": {"ava/call": {"call_id": "1700000000.42", "caller_number": "+15555550123", "caller_name": "",
                       "called_number": "200", "agent": "receptionist",
                       "heard": ["Is Jordan there?", "My name is Casey Morgan."]}}
```

- `call_id`, `caller_number`, `caller_name`, `called_number`: from the Asterisk channel, as in the template
  variables below. `agent`: the selected Agent slug.
- `heard`: the caller's own final transcripts on this call (not the agent's replies), oldest first, at most 30.
- Off by default; servers without it receive exactly what they did before. Works for stdio and Streamable HTTP.
  Python SDK servers read it from `ctx.request_context.meta`.
- The metadata is personal data (caller ID and what the caller said). Enable it only for servers you operate
  or trust with it, over stdio or an authenticated, private Streamable HTTP endpoint. The engine logs a
  startup warning when it is on for a plain `http://` URL whose host is not a loopback address.

## Template Variables for Prompts

Context prompts and greetings support template variable substitution for call-specific data. This is essential for MCP tools that need caller information (e.g., customer lookup by phone number).

### Available Variables

| Variable | Description | Default | Source |
|----------|-------------|---------|--------|
| `{caller_name}` | Caller ID name | `"there"` | `CALLERID(name)` from Asterisk |
| `{caller_number}` | Caller phone number (ANI) | `"unknown"` | `CALLERID(num)` from Asterisk |
| `{call_id}` | Unique call identifier | (always set) | Internal call ID |
| `{context_name}` | Resolved Agent slug | `""` | `Set(AI_AGENT=...)` |
| `{call_direction}` | Call direction | `"inbound"` | `"inbound"` or `"outbound"` |
| `{campaign_id}` | Outbound campaign ID | `""` | Outbound dialer only |
| `{lead_id}` | Outbound lead/contact ID | `""` | Outbound dialer only |

### Example: Auto-Lookup Customer by Caller ID

```yaml
contexts:
  customer_support:
    provider: openai_realtime
    greeting: "Hi {caller_name}, thanks for calling support!"
    prompt: |
      You are a customer support agent.
      
      ## Caller Information
      - Phone: {caller_number}
      - Name: {caller_name}
      - Call ID: {call_id}
      
      ## Instructions
      1. Use the lookup_customer tool with phone number {caller_number} to find their account
      2. If no account found, ask for their account number or service address
      3. Be helpful and professional
    tools:
      - mcp_uisp_server_lookup_customer
      - transfer
      - hangup_call
```

### How It Works

1. When a call arrives, Asterisk passes `CALLERID(name)` and `CALLERID(num)` to the AI engine
2. The engine substitutes `{caller_number}` and other variables in your prompt **before** sending to the LLM
3. The LLM sees the actual phone number and can pass it to your MCP tool
4. Your MCP tool receives the real data, not template placeholders

### For MCP Tool Builders

Your MCP tool will receive **actual substituted values**, not template placeholders:

```python
# ✅ Correct - tool receives actual data:
{'phone': '15551234567'}

# ❌ Wrong - means substitution didn't happen (check prompt syntax):
{'phone': '{caller_number}'}
```

### Safe Fallback Behavior

- **Unknown placeholders** are left unchanged (e.g., `{unknown_var}` stays as-is)
- **Missing data** uses defaults (e.g., no caller name → `"there"`)
- **Invalid syntax** doesn't break prompts (graceful fallback to original text)

### Defaults Configuration

Default values are defined in `src/engine.py` method `_apply_prompt_template_substitution()`. To customize defaults, modify this method or use conditional logic in your prompts.

## Execution & Security Model

### Allowlisting (required)

Two layers:

1. **Schema filtering**: only publish tool schemas enabled on the selected Agent.
2. **Execution allowlist**: the engine must reject tool calls not in the call’s allowed tool list, even if the provider attempts them.

This is important because the current engine execution path can execute any registered tool if called by name.

### Secrets

- Pass stdio secrets through the configured environment. For HTTP authentication headers, reference runtime environment variables with the form shown above; never store raw tokens in YAML.
- Do not log env var values.
- Prefer running stdio MCP servers inside the same container only when required; otherwise connect to an external MCP server via a controlled interface.

## MCP Server Lifecycle

For stdio servers:

- Start on engine startup (or lazily on first use).
- Capture stdout/stderr to logs (rate-limited).
- Restart on crash with backoff, with a max restart limit.
- Stop gracefully on engine shutdown.

For connection configuration changes, plan an AI Engine restart in an idle window. Editing an Agent's existing tool access affects new calls; it does not reinitialize an MCP connection.

## Observability

Recommended metrics (Prometheus):

- `ai_agent_mcp_tool_calls_total{server,tool,status}`
- `ai_agent_mcp_tool_latency_seconds{server,tool}`
- `ai_agent_mcp_server_restarts_total{server}`
- `ai_agent_mcp_server_up{server}` (gauge)

Also add structured logs that include:

- `call_id`, `context_name`, `provider_name`
- `server`, `tool`, `exposed_name`
- timing + timeout vs success

For Streamable HTTP, keep diagnostics at the operation/type boundary. The MCP
SDK and HTTP transport may include session headers, endpoint URLs, payloads,
or server-provided error text in their INFO/DEBUG traces. AVA suppresses raw
transport traces even when application DEBUG logging is enabled. A failed tool
call after dispatch remains **outcome unknown** and must be reconciled at the MCP
server; a sanitized error log does not make retry safe.

## Testing on a Development Server

### Suggested approach

1. Configure a single MCP server with a single simple tool (fast, deterministic).
2. Enable it only in a dedicated context (`AI_CONTEXT=...`) so production contexts remain unaffected.
3. Validate:
   - Tool schema appears only in that context
   - Tool calls outside the context are rejected
   - Tool result is spoken via `message`
4. Add a slow tool variant to validate timeout and (pipeline-only initially) slow-response announcements.

### Admin UI support

- Admin UI exposes an MCP page for editing YAML `mcp:` config and testing servers.
- Server “Test” and discovery run in the **ai_engine container context** via:
  - `GET /mcp/status` (ai_engine health server)
  - `POST /mcp/test/{server_id}`

### Minimal smoke config

- Add a dedicated context (e.g. `demo_mcp`) and list only one MCP tool plus `hangup_call`.
- Route a dev extension to `Set(AI_AGENT=demo_mcp)`.

## Implementation reference

MCP integration is shipped. Source-of-truth files:

- `src/tools/` — MCP tool wrappers implement `Tool.execute()` by calling MCP, with `speech_field` / `speech_template` and the standard return shape (`status`, `message`, `data`).
- `src/tools/registry.py` — registers dynamically discovered/configured MCP tools at startup; generates filtered schemas per call/tool list.
- `src/providers/` — OpenAI Realtime, Deepgram, and Google Live adapters all accept a filtered tool list at session-start.
- `src/engine.py` — `_execute_provider_tool()` enforces per-call allowlisting.
- `src/config.py` — models the `mcp:` config block and validates server/tool naming.
- `docs/TOOL_CALLING_GUIDE.md` — references MCP integration; see its "MCP-backed tools" section.
