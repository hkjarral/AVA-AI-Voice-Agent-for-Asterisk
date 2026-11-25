"""Compact only the model's copy of an already authorized and redacted tool result."""
import json

from assistant.bounds import fit_turn

# Fits the measured default 20-call list and typical last-30-message window.
# The engine separately bounds the complete exchange, including schemas, at 128 KiB.
DEFAULT_BYTES = 16 * 1024
_LISTS = {
    "list_calls": ("calls", ("call_id", "start_time", "context_name", "provider_name", "outcome", "duration_seconds")),
    "list_active_calls": ("sessions", ("call_id", "provider", "context", "status")),
    "list_agents": ("agents", ("slug", "provider", "is_active", "is_default")),
    "list_changes": ("revisions", ("rev", "ts", "target", "state", "has_secret_change")),
}


def _wire(result):
    return json.dumps({"untrusted_tool_result": result}, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _fit_prefix(length, fits):
    low, high = 0, length
    while low < high:
        count = (low + high + 1) // 2
        if fits(count):
            low = count
        else:
            high = count-1
    return low


def model_result(name, value, arguments, *, max_bytes=DEFAULT_BYTES):
    """Keep published HTTP DTOs intact. Signal omissions and retain valid cursors."""
    budget = min(DEFAULT_BYTES, max_bytes)
    result = dict(value)
    if name == "pbx_curated_read" and isinstance(value.get("data"), dict):
        data = value["data"]
        if isinstance(data.get("output"), str) and data.get("detail") == data["output"]:
            result["data"] = {**data, "detail": None}  # One inert copy, same requested evidence.

    shape = _LISTS.get(name)
    if shape and isinstance(value.get(shape[0]), list):
        key, fields = shape
        result[key] = [{field: row[field] for field in fields if row.get(field) is not None}
                       for row in value[key]]
    def fits(item):
        return len(_wire(item).encode("utf-8")) <= budget
    if fits(result):
        return _wire(result)

    if name == "pbx_curated_read" and isinstance(result.get("data"), dict) and isinstance(result["data"].get("output"), str):
        data = result["data"]
        lines = data["output"].splitlines()
        def display_window(count):
            return {**result, "data": {**data, "output": "\n".join(lines[:count]), "detail": None,
                "truncated": True, "measurement": "output_lines", "value": count}}
        count = _fit_prefix(len(lines), lambda n: fits(display_window(n)))
        if fits(display_window(count)):
            return _wire(display_window(count))

    if name == "get_change":
        from assistant.dispatcher import ToolError, _bounded
        try:
            bounded = _bounded(result, max_bytes=budget-len(_wire({}).encode())+2)
        except ToolError:
            pass
        else:
            return _wire(bounded)

    if name == "get_call" and isinstance(result.get("call"), dict):
        record = result["call"]
        turns = record.get("conversation_history") or []
        if turns:
            start = record["turns_from"]
            def window(count):
                return {**result, "call": {**record, "conversation_history": turns[:count],
                                           "next_turn": start+count}, "model_window_shortened": True}
            count = _fit_prefix(len(turns), lambda n: fits(window(n)))
            if count:
                return _wire(window(count))
            message = turns[0]
            original_length = message.get("original_length") or len(message["content"])
            message = {**message, "content_truncated": True, "content_characters": original_length}
            shortened = window(1)
            if start+1 >= record["turns_total"]:
                shortened["call"]["next_turn"] = None

            def fits_turn(sample):
                shortened["call"]["conversation_history"] = [sample]
                return fits(shortened)

            sample = fit_turn(message, fits_turn, budget)
            if sample is not None:
                shortened["call"]["conversation_history"] = [sample]
                return _wire(shortened)

    if shape and isinstance(result.get(shape[0]), list):
        key = shape[0]
        rows = result[key]
        def page(n):
            selected = rows[:n]
            partial = {**result,key:selected,"model_rows_omitted":len(rows)-n}
            if n and name == "list_agents":
                partial["next_after"] = selected[-1]["slug"]
            elif n and name == "list_changes":
                partial["next_before"] = selected[-1]["rev"]
            return partial
        count = _fit_prefix(len(rows), lambda n: fits(page(n)))
        if count:
            return _wire(page(count))
    hint = {"get_call": "Request one turn using turns_from and turns_limit.",
            "get_call_logs": "Request fewer log events with limit.",
            "get_change": "Use list_changes to read the revision summary."}.get(name, "Request a narrower diagnostic.")
    return _wire({"error":"result_too_large", "hint":hint})
