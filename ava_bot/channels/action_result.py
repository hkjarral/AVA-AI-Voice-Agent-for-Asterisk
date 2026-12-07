# SPDX-License-Identifier: Elastic-2.0
"""A read-only status card emitted by an approved Core action."""
from .base import Card


_CALL_FIELDS = frozenset({
    "Recorded outcome", "Privacy", "Details", "Destination", "Approved update", "Recipient",
    "Answered", "Message spoken", "PBX status", "PBX cause", "AI summary", "AVA after greeting",
    "Duration", "Last recipient response", "Tools actually used", "Call details",
    "Answer evidence", "Call record outcome",
})


def decode(body):
    if (not isinstance(body, dict) or set(body) != {"kind", "fields", "buttons"}
            or body["kind"] != "action_result" or body["buttons"] != []
            or not isinstance(body["fields"], list) or not 2 <= len(body["fields"]) <= 16):
        raise ValueError("invalid_action_result")
    fields = body["fields"]
    if any(not isinstance(pair, list) or len(pair) != 2
           or not all(isinstance(part, str) for part in pair)
           or not 0 < len(pair[0]) <= 80 or not 0 < len(pair[1]) <= 1024
           for pair in fields):
        raise ValueError("invalid_action_result")
    labels = [pair[0] for pair in fields]
    ordinary = labels == ["Action", "Status"]
    private_call = (
        labels[0] == "Recorded outcome" and len(set(labels)) == len(labels)
        and set(labels) <= _CALL_FIELDS
        and (labels in (["Recorded outcome", "Privacy"], ["Recorded outcome", "Details"])
             or {"Answered", "Message spoken", "Destination", "Approved update"} <= set(labels))
    )
    if not (ordinary or private_call) or len("\n".join(f"{a}: {b}" for a, b in fields).encode("utf-16-le")) // 2 > 3600:
        raise ValueError("invalid_action_result")
    if private_call and "Message spoken" in labels and dict(fields)["Message spoken"] != "Not verified":
        raise ValueError("invalid_action_result")
    return Card("action_result", tuple(tuple(pair) for pair in fields))
