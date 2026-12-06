"""The public tool vocabulary of the built-in operator phone agent."""
PHONE_TOOLS = {
    "system_health": "Report overall system health.",
    "list_active_calls": "Count current calls.",
    "call_stats": "Count completed, transferred and failed calls in a time window.",
    "recent_failures_by_stage": "Count recorded stage failures in a time window.",
}
WINDOW_TOOLS = {"call_stats", "recent_failures_by_stage"}


def phone_tool_schemas():
    result = []
    for name, description in PHONE_TOOLS.items():
        properties = {}
        if name in WINDOW_TOOLS:
            properties["hours"] = {"type": "integer", "minimum": 1, "maximum": 168, "default": 24}
        parameters = {"type": "object", "properties": properties, "additionalProperties": False}
        result.append({"type": "function", "function": {"name": name, "description": description, "parameters": parameters}})
    return result
