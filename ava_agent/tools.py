# SPDX-License-Identifier: Elastic-2.0
"""Tool schemas come only from the `tools` field of Core's `/internal/agent/context` (L1.3)."""

ACTION_TOOL = "request_action"
_WRITES = ("propose_", "prepare_")


def name(tool):
    fn = tool.get("function", tool) if isinstance(tool, dict) else None
    value = fn.get("name") if isinstance(fn, dict) else None
    return value if isinstance(value, str) else None


def offered(context, *, verify_only=False):
    """Core's list as sent, in Core's order; verification keeps the reads only."""
    tools = context.get("tools") if isinstance(context, dict) else None
    if not isinstance(tools, list):
        return []
    out = [t for t in tools if name(t)]
    if verify_only:
        out = [t for t in out if name(t) != ACTION_TOOL and not name(t).startswith(_WRITES)]
    return out
