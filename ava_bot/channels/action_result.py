# SPDX-License-Identifier: Elastic-2.0
"""A read-only status card emitted by an approved Core action."""
from .base import Card


def decode(body):
    if (not isinstance(body, dict) or set(body) != {"kind", "fields", "buttons"}
            or body["kind"] != "action_result" or body["buttons"] != []
            or not isinstance(body["fields"], list) or len(body["fields"]) != 2):
        raise ValueError("invalid_action_result")
    fields = []
    for pair, label in zip(body["fields"], ("Action", "Status")):
        if (not isinstance(pair, list) or len(pair) != 2 or pair[0] != label
                or not isinstance(pair[1], str) or not 0 < len(pair[1]) <= 1024):
            raise ValueError("invalid_action_result")
        fields.append(tuple(pair))
    return Card("action_result", tuple(fields))
