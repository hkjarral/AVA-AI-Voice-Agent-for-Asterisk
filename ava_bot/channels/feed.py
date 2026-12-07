# SPDX-License-Identifier: Elastic-2.0
"""The fixed actions a call-feed card may relay to Core."""

import hashlib
import re

from .base import Button, Card


_COMMANDS = {
    "wait_details": "/waitdetails",
    "pbx_alert_details": "/pbxdetails",
    "call_alert_details": "/call details",
    "alert_switch": "/alertreview switch",
    "alert_restart": "/alertreview restart",
    "call_transcript": "/call transcript",
    "call_listen": "/call listen",
    "call_note": "/call note",
    "call_share": "/call share",
    "feed_list": "/call list",
}
_SETTINGS = {
    "feed_every": "/feed every call",
    "feed_missed": "/feed only missed and failed",
    "feed_digest": "/feed digest only",
    "feed_quiet": "/feed quiet hours",
}
_ACTIONS = {
    "operator_alert": {"alert_switch", "alert_restart", "wait_details", "call_alert_details", "pbx_alert_details"},
    "call_feed": {"call_transcript", "call_listen", "call_note"},
    "feed_overflow": {"feed_list"},
    "feed_settings": set(_SETTINGS),
    "feed_disclosure": {"call_share", "wait_details", "call_alert_details", "pbx_alert_details"},
}
KINDS = frozenset(_ACTIONS)


def operator_buttons(version=1):
    """Send the exact peer-negotiated literal set; prior strict v1 accepts four."""
    actions={"alert_switch", "alert_restart", "wait_details", "call_alert_details"}
    if version >= 2:actions.add("pbx_alert_details")
    return sorted(_ACTIONS["operator_alert"] & actions)


def command_for(button):
    action, item_id, version, digest = button.action, button.item_id, button.version, button.hash
    if (
        not isinstance(action, str)
        or action not in _COMMANDS.keys() | _SETTINGS.keys()
        or not isinstance(item_id, str)
        or not re.fullmatch(r"[0-9a-f]{32}", item_id)
        or type(version) is not int
        or version != 1
        or digest != hashlib.sha256(f"{action}:{item_id}".encode("ascii")).hexdigest()
    ):
        return None
    if action in _SETTINGS:
        return _SETTINGS[action]
    return f"{_COMMANDS[action]} {item_id}"


def decode(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"kind", "fields", "buttons"}
        or not isinstance(value["kind"], str)
        or value["kind"] not in KINDS
        or not isinstance(value["fields"], list)
        or not 1 <= len(value["fields"]) <= 12
        or not isinstance(value["buttons"], list)
        or len(value["buttons"]) > 4
    ):
        raise ValueError("invalid_feed_card")
    fields = []
    for pair in value["fields"]:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not all(isinstance(part, str) for part in pair)
            or not 0 < len(pair[0]) <= 80
            or not 0 < len(pair[1]) <= 1024
        ):
            raise ValueError("invalid_feed_field")
        fields.append(tuple(pair))
    if sum(len(label) + len(content) + 3 for label, content in fields) > 3600:
        raise ValueError("feed_card_too_long")
    try:
        buttons = tuple(Button(**button) for button in value["buttons"])
    except TypeError:
        raise ValueError("invalid_feed_buttons") from None
    allowed = _ACTIONS[value["kind"]]
    if any(
        not command_for(button)
        or button.action not in allowed
        or not isinstance(button.label, str)
        or not 0 < len(button.label) <= 60
        for button in buttons
    ) or len({button.action for button in buttons}) != len(buttons):
        raise ValueError("invalid_feed_buttons")
    return Card(value["kind"], tuple(fields), buttons)
