# SPDX-License-Identifier: Elastic-2.0
"""Tool schemas come only from the `tools` field of Core's `/internal/agent/context` (L1.3)."""

ACTION_TOOL = "request_action"
_WRITES = ("propose_", "prepare_")
# What a read looks at, in operator words (budget-stop summaries and progress lines).
PLAIN = {
    "discover": "what AVA can read", "ava_read": "AVA's records", "query_calls": "the call records",
    "list_calls": "the call records", "get_call": "the call", "get_call_stages": "the call's stages",
    "get_call_logs": "the call's logs", "call_stats": "the call counts", "search_logs": "the logs",
    "query_metrics": "the latest measurements", "system_health": "the system's health",
    "provider_health": "the providers' health", "list_active_calls": "the live calls",
}


def plain(name):
    return PLAIN.get(name, "AVA's records")


def name(tool):
    fn = tool.get("function", tool) if isinstance(tool, dict) else None
    value = fn.get("name") if isinstance(fn, dict) else None
    return value if isinstance(value, str) else None


def writes(offered_tools):
    """The action request and other write tools from an offered list."""
    return [t for t in offered_tools if name(t) == ACTION_TOOL or name(t).startswith(_WRITES)]


def offered(context, *, verify_only=False, declared_intent=None):
    """Core's list as sent, in Core's order; verification keeps the reads only."""
    tools = context.get("tools") if isinstance(context, dict) else None
    if not isinstance(tools, list):
        return []
    out = [t for t in tools if name(t)]
    intent=declared_intent if declared_intent is not None else ((context or {}).get('turn') or {}).get('declared_intent')
    if verify_only or intent=='read':
        out = [t for t in out if name(t) != ACTION_TOOL and not name(t).startswith(_WRITES)]
    return out
