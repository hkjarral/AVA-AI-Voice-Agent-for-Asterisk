# SPDX-License-Identifier: Elastic-2.0
"""Only known card actions can cross from an adapter into Core."""

import hashlib

import pytest

from ava_bot.channels.base import Button
from ava_bot.channels.feed import command_for, decode

HANDLE = "a" * 32


def button(action, handle=HANDLE):
    return {
        "action": action,
        "label": "Open",
        "item_id": handle,
        "version": 1,
        "hash": hashlib.sha256(f"{action}:{handle}".encode("ascii")).hexdigest(),
    }


@pytest.mark.parametrize("action,expected", [
    ("wait_details", f"/waitdetails {HANDLE}"),
    ("call_alert_details", f"/call details {HANDLE}"),
    ("call_transcript", f"/call transcript {HANDLE}"),
    ("call_listen", f"/call listen {HANDLE}"),
    ("call_note", f"/call note {HANDLE}"),
    ("feed_list", f"/call list {HANDLE}"),
    ("alert_restart", f"/alertreview restart {HANDLE}"),
    ("alert_switch", f"/alertreview switch {HANDLE}"),
    ("feed_digest", "/feed digest only"),
])
def test_feed_button_builds_only_fixed_command(action, expected):
    assert command_for(Button(**button(action))) == expected


def test_approval_hash_and_wrong_proof_are_never_feed_commands():
    assert command_for(Button(**button("apply"))) is None
    assert command_for(Button(**{**button("call_listen"), "hash": "0" * 64})) is None


def test_card_accepts_only_action_variant_for_declared_kind():
    card = {"kind": "call_feed", "fields": [["Outcome", "Handled"]], "buttons": [button("call_listen")]}
    assert decode(card).kind == "call_feed"
    with pytest.raises(ValueError):
        decode({**card, "buttons": [button("feed_list")]})
    with pytest.raises(ValueError):
        decode({**card, "buttons": [button("apply")]})

def test_operator_alert_admits_review_buttons_only():
    card = {"kind": "operator_alert", "fields": [["Calls failing", "Recorded"]], "buttons": [button("alert_switch")]}
    assert decode(card).kind == "operator_alert"
    for action in ("confirm", "apply", "call_listen"):
        with pytest.raises(ValueError):
            decode({**card, "buttons": [button(action)]})
