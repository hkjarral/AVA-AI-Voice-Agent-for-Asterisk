# SPDX-License-Identifier: Elastic-2.0
"""Model-facing tool definitions offered on `/complete`. Core admits every call (§H)."""

ACTION_TOOL = "request_action"
_OBJECT = {"type": "object", "properties": {}, "additionalProperties": True}


def _tool(name, description, parameters=None):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters or _OBJECT}}


READ_TOOLS = [
    _tool("discover", "List AVA resources you can read, by topic or text. Shows the access a resource needs.", {
        "type": "object",
        "properties": {"topic": {"type": "string"}, "query": {"type": "string"}},
        "additionalProperties": False,
    }),
    _tool("ava_read", "Read one AVA resource named by discover.", {
        "type": "object",
        "properties": {"resource": {"type": "string"}, "params": {"type": "object"}},
        "required": ["resource"],
        "additionalProperties": False,
    }),
    _tool("query_calls", "Count, filter and summarise calls. Reports coverage; partial results are never totals."),
    _tool("search_logs", "Search container logs by level, time, call id or text.", {
        "type": "object",
        "properties": {
            "container": {"type": "string"},
            "projection": {"type": "string", "enum": ["diagnostic", "full"]},
            "levels": {"type": "array", "items": {"type": "string"}},
            "q": {"type": "string"},
            "since": {"type": "string"},
            "until": {"type": "string"},
            "call_id": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        "required": ["container"],
        "additionalProperties": False,
    }),
    _tool("query_metrics", "Current values and recent changes of named engine metrics.", {
        "type": "object",
        "properties": {"names": {"type": "array", "items": {"type": "string"}}, "window_s": {"type": "integer"}},
        "required": ["names"],
        "additionalProperties": False,
    }),
    # Existing reads that registered post-conditions use (contract §K).
    _tool("system_health", "Health of AVA's services and components."),
    _tool("pbx_curated_read", "Run one curated read-only phone system command."),
    _tool("pbx_extension_status", "Registration and qualify state of extensions."),
    _tool("pbx_live_calls", "Channels the phone system holds now."),
    _tool("effective_settings", "The settings AVA is running with now."),
    _tool("get_agent", "One AVA agent's configuration."),
    _tool("get_change", "One configuration change and its revision state."),
    _tool("list_active_calls", "Calls in progress."),
    _tool("list_calls", "Recent calls."),
]
ACTION = _tool(ACTION_TOOL, "Ask for an approval card for one available action. Nothing changes until it is approved.", {
    "type": "object",
    "properties": {"name": {"type": "string"}, "inputs": {"type": "object"}},
    "required": ["name"],
    "additionalProperties": False,
})
READ_NAMES = frozenset(t["function"]["name"] for t in READ_TOOLS)


def offered(*, verify_only=False):
    return list(READ_TOOLS) if verify_only else [*READ_TOOLS, ACTION]
