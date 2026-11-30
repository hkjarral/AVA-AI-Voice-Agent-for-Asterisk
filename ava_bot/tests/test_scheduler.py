# SPDX-License-Identifier: Elastic-2.0
"""The offline delivery worker uses only current signed authority and the attempted projection."""

import asyncio

import pytest

from ava_bot.channels.base import Capabilities, SentRef
from ava_bot.scheduler import DeliveryScheduler, DeliveryHeld

HANDLE = "a" * 32
RECEIPT = "A" * 43
AUTH = {"channel": "telegram", "generation": 4, "installation_binding": "e" * 32}
WINDOW = 60


class Core:
    def __init__(self):
        self.ops = []
        self.state = "due"
        self.now = 0
        self.records = {}
        self.claim = {
            "receipt": RECEIPT,
            "destination_kind": "direct",
            "destination": "9876",
            "mode": "text",
            "text": "obsolete",
        }
        self.attempt = dict(self.claim, destination="8765", text="fresh counts")
        self.fail = None

    def recover(self):
        if self.state in {"leased", "attempted"} and self.now - self.lease >= WINDOW:
            self.state = "due" if self.state == "leased" else "uncertain"

    async def post(self, path, body):
        assert path == "/internal/chat/deliveries"
        assert {"channel", "generation", "installation_binding"} <= body.keys()
        op = body["op"]
        self.ops.append(dict(body))
        self.recover()
        if op == "list":
            return (
                {"items": [{"handle": HANDLE, "state": self.state}]}
                if self.state in {"due", "held"}
                else {"items": []}
            )
        if op == "claim":
            assert self.state == "due" and body["handle"] == HANDLE
            self.state = "leased"
            self.lease = self.now
            return dict(self.claim)
        assert body["receipt"] == RECEIPT
        if op == "attempt":
            assert self.state == "leased"
            self.state = "attempted"
            if self.fail == "attempt":
                raise ConnectionError()
            return dict(self.attempt)
        assert op == "finish"
        if self.fail == "finish":
            raise ConnectionError()
        self.state = body["outcome"]
        return {"state": self.state}


class Channel:
    def __init__(self, name="telegram"):
        self.name = name
        self.capabilities = Capabilities(True, True, name != "whatsapp", True)
        self.mode = "WHATSAPP-BUSINESS"
        self.calls = []
        self.native_error = None
        self.hook = lambda: None

    async def open_direct(self, user):
        self.calls.append(("open", user))
        self.hook()
        return "D1234"

    async def send_text(self, room, text):
        self.calls.append(("text", room, text))
        if self.native_error:
            raise self.native_error
        return SentRef(room, "42")

    async def send_template(self, room, *, name, language):
        self.calls.append(("template", room, name, language))
        if self.native_error:
            raise self.native_error
        return SentRef(room, "42")


async def poll(core, channel, **kw):
    await DeliveryScheduler(core).poll(
        channel,
        {**AUTH, "channel": channel.name},
        current=kw.get("current", lambda: True),
        licensed=kw.get("licensed", lambda: True),
    )


async def test_only_the_second_authorized_projection_is_sent_and_outcome_is_value_free():
    core, channel = Core(), Channel()
    await poll(core, channel)
    assert channel.calls == [("text", "8765", "fresh counts")]
    assert [b["op"] for b in core.ops] == ["list", "claim", "attempt", "finish"]
    assert core.ops[-1] == {**AUTH, "op": "finish", "receipt": RECEIPT, "outcome": "sent"}
    assert all("destination" not in b and "text" not in b for b in core.ops)
    await poll(core, channel)
    assert len(channel.calls) == 1


@pytest.mark.parametrize("channel_name", ["telegram", "slack", "whatsapp"])
async def test_lapsed_or_definite_missing_capability_is_held_before_attempt(channel_name):
    for licensed in (True, False):
        core, channel = Core(), Channel(channel_name)
        if licensed:
            channel.capabilities = Capabilities(False, False, False, False)
        await poll(core, channel, licensed=lambda: licensed)
        assert [b["op"] for b in core.ops] == ["list", "claim", "finish"]
        assert core.state == "held" and not channel.calls


@pytest.mark.parametrize(
    "defect",
    [
        "extra_template_text",
        "untrusted_mode",
        "bad_lang",
        "injected_components",
        "group",
        "linked_device",
    ],
)
async def test_refuse_unknown_or_mixed_template_payloads_without_sending_content(defect):
    core, channel = Core(), Channel("whatsapp")
    core.attempt.update(
        mode="template", text=None, template={"name": "ava_ready", "language": "en_US"}
    )
    if defect == "extra_template_text":
        core.attempt["text"] = "customer content"
    if defect == "untrusted_mode":
        core.attempt["mode"] = "custom"
    if defect == "bad_lang":
        core.attempt["template"]["language"] = "bad/value"
    if defect == "injected_components":
        core.attempt["template"]["components"] = [{"text": "customer content"}]
    if defect == "group":
        core.attempt["destination_kind"] = "group"
    if defect == "linked_device":
        channel.mode = "WHATSAPP-BAILEYS"
    await poll(core, channel)
    assert not channel.calls and core.state == "held"


async def test_only_approved_template_identifiers_go_to_the_native_transport():
    core, channel = Core(), Channel("whatsapp")
    core.attempt.update(
        mode="template",
        text=None,
        template={"name": "ava_ready", "language": "en_US"},
        destination="8765@s.whatsapp.net",
    )
    await poll(core, channel)
    assert core.state == "sent"
    assert channel.calls == [("template", "8765@s.whatsapp.net", "ava_ready", "en_US")]


@pytest.mark.parametrize(
    "reason", ["cloud_explicit_rejection", "network_timeout", "ambiguous_acceptance"]
)
async def test_definite_refusal_vs_uncertain_transport_outcomes(reason):
    core, channel = Core(), Channel("whatsapp")
    core.attempt.update(
        mode="template",
        text=None,
        template={"name": "ava_ready", "language": "en_US"},
        destination="8765@s.whatsapp.net",
    )
    channel.native_error = (
        DeliveryHeld() if reason == "cloud_explicit_rejection" else TimeoutError()
    )
    await poll(core, channel)
    assert len(channel.calls) == 1
    assert core.state == ("held" if reason == "cloud_explicit_rejection" else "uncertain")
    if core.state == "uncertain":
        core.now += 86400
        await poll(core, channel)
        assert len(channel.calls) == 1


async def test_restart_after_attempt_or_lost_finish_never_resends():
    for failure, expected_calls in [("attempt", 0), ("finish", 1)]:
        core, channel = Core(), Channel()
        core.fail = failure
        await poll(core, channel)
        core.now += 86400
        core.fail = None
        await poll(core, channel)
        assert core.state == "uncertain" and len(channel.calls) == expected_calls


async def test_slack_uses_current_user_and_room_and_aborts_if_binding_replaced_during_dm_open():
    for revoked in (False, True):
        core, channel = Core(), Channel("slack")
        current = [True]
        channel.hook = lambda: current.__setitem__(0, not revoked)
        core.attempt.update(destination="U98765")
        await poll(core, channel, current=lambda: current[0])
        assert channel.calls == (
            [("open", "U98765")]
            if revoked
            else [("open", "U98765"), ("text", "D1234", "fresh counts")]
        )
    core, channel = Core(), Channel("slack")
    core.attempt.update(destination_kind="group", destination="C8765")
    await poll(core, channel)
    assert channel.calls == [("text", "C8765", "fresh counts")]


async def test_attempt_held_and_receipt_mismatch_fail_closed():
    for attempt in ({"state": "held"}, {"receipt": "z" * 43}):
        core, channel = Core(), Channel()
        if "state" in attempt:
            core.attempt = attempt
        else:
            core.attempt.update(attempt)
        await poll(core, channel)
        assert not channel.calls


async def test_parallel_ticks_do_not_send_the_same_authorized_occurrence_twice():
    core, channel = Core(), Channel()
    raw = core.post
    pending = asyncio.Event()
    resume = asyncio.Event()

    async def barrier(path, body):
        if body["op"] == "list":
            pending.set()
            await resume.wait()
        return await raw(path, body)

    core.post = barrier
    scheduler = DeliveryScheduler(core)
    opts = {"current": lambda: True, "licensed": lambda: True}
    task = asyncio.create_task(scheduler.poll(channel, AUTH, **opts))
    await pending.wait()
    await asyncio.wait_for(scheduler.poll(channel, AUTH, **opts), 1)
    resume.set()
    await task
    assert len(channel.calls) == 1


def test_pairing_signs_only_the_reviewed_paths_and_refuses_subpaths(tmp_path):
    from ava_bot.pairing import BotPairing, PATHS, PairingError

    assert PATHS == {
        "/internal/chat/control",
        "/internal/chat/redeem",
        "/internal/chat/message",
        "/internal/chat/deliveries",
        "/internal/chat/proposal-decision",
        "/internal/chat/live-calls",
    }
    (tmp_path / "state").mkdir(mode=0o700)
    (tmp_path / "public").mkdir(mode=0o755)
    p = BotPairing(state=tmp_path / "state", public=tmp_path / "public")
    p.ensure()
    raw, headers = p.signed_json("POST", "/internal/chat/deliveries", {**AUTH, "op": "list"})
    assert raw and headers["X-AVA-Signature"]
    with pytest.raises((PairingError, ValueError)):
        p.signed_json("POST", "/internal/chat/deliveries/other", {**AUTH, "op": "list"})


async def test_a_slow_attempt_reply_cannot_authorize_sending_after_its_lease():
    core, channel = Core(), Channel()
    now = [100.0]
    original = core.post

    async def delayed(path, body):
        result = await original(path, body)
        if body["op"] == "attempt":
            now[0] += 61
        return result

    core.post = delayed
    await DeliveryScheduler(core, clock=lambda: now[0]).poll(
        channel, AUTH, current=lambda: True, licensed=lambda: True
    )
    assert not channel.calls


async def test_crash_before_attempt_expires_to_due_and_restart_sends_latest_once():
    core, channel = Core(), Channel()
    original = core.post

    async def crash(path, body):
        result = await original(path, body)
        if body["op"] == "claim":
            raise asyncio.CancelledError()
        return result

    core.post = crash
    with pytest.raises(asyncio.CancelledError):
        await poll(core, channel)
    core.now += 86400
    core.post = original
    core.attempt["text"] = "latest occurrence"
    await poll(core, channel)
    await poll(core, channel)
    assert channel.calls == [("text", "8765", "latest occurrence")]


async def test_only_attempted_card_reaches_current_direct_destination():
    core, channel = Core(), Channel("slack")

    async def send_card(room, card):
        channel.calls.append(("card", room, card.kind, card.fields))
        return SentRef(room, "42")

    channel.send_card = send_card
    core.claim = {**core.claim, "destination": "U1234"}
    core.attempt = {
        "receipt": RECEIPT,
        "destination_kind": "direct",
        "destination": "U5678",
        "mode": "text",
        "card": {"kind": "call_feed", "fields": [["Outcome", "Handled"]], "buttons": []},
    }
    await poll(core, channel)
    assert channel.calls == [
        ("open", "U5678"), ("card", "D1234", "call_feed", (("Outcome", "Handled"),)),
    ]
    assert core.state == "sent"


@pytest.mark.parametrize("change", ["group", "template", "both", "action"])
async def test_call_feed_card_definitively_held_for_inapplicable_or_invalid_delivery(change):
    core, channel = Core(), Channel("whatsapp" if change == "template" else "telegram")
    core.attempt.pop("text")
    card = {"kind": "call_feed", "fields": [["Outcome", "Handled"]], "buttons": []}
    core.attempt["card"] = card
    if change == "group":
        core.attempt.update(destination_kind="group", destination="-1234")
    if change == "template":
        core.attempt.update(mode="template", template={"name": "ava_updates", "language": "en_US"})
    if change == "both":
        core.attempt["text"] = "Should not send either body"
    if change == "action":
        card["buttons"].append({"action": "apply"})
    await poll(core, channel)
    assert core.state == "held"
    assert not channel.calls


async def test_call_feed_card_renders_as_text_in_whatsapp_without_buttons():
    core, channel = Core(), Channel("whatsapp")
    channel.capabilities = Capabilities(False, True, False, False)
    core.attempt.pop("text")
    core.attempt["card"] = {"kind": "call_feed", "fields": [["Outcome", "Handled"]], "buttons": []}
    await poll(core, channel)
    assert channel.calls == [("text", "8765@s.whatsapp.net", "Outcome: Handled")]
    assert core.state == "sent"


async def test_slack_card_memory_uses_verified_native_dm_only_when_core_requests_it():
    core, channel = Core(), Channel("slack")
    core.claim["destination"] = "U1234"
    core.attempt.update(destination="U1234", confirm_room=True)
    await poll(core, channel)
    assert core.ops[-1]["outcome"] == "sent"
    assert core.ops[-1]["delivery_room"] == "D1234"
    assert "text" not in core.ops[-1]


@pytest.mark.parametrize("defect", [None, "room", "thread", "button"])
async def test_deferred_action_result_delivers_only_to_original_slack_room_and_thread(defect):
    core, channel = Core(), Channel("slack")
    async def send_card(room, card, *, thread_ts):
        channel.calls.append(("result", room, thread_ts, card.kind))
        return SentRef(room, "42")
    channel.send_card = send_card
    core.claim.update(destination="U1234")
    core.attempt = {"receipt":RECEIPT, "destination_kind":"direct", "destination":"U1234", "mode":"text",
                    "approved_room":"D1234", "thread_ts":"123.000456",
                    "card":{"kind":"action_result", "fields":[["Action","Inspect sample"],["Status","Done."]], "buttons":[]}}
    if defect == "room":
        core.attempt["approved_room"] = "D5678"
    if defect == "thread":
        core.attempt["thread_ts"] = "unvalidated"
    if defect == "button":
        core.attempt["card"]["buttons"] = [{}]
    await poll(core, channel)
    if defect is None:
        assert core.state == "sent" and channel.calls[-1] == ("result", "D1234", "123.000456", "action_result")
    else:
        assert core.state == "held" and all(call[0] != "result" for call in channel.calls)

@pytest.mark.asyncio
async def test_operator_button_capability_is_only_on_attempt_and_optional():
    for supported in ((), ("wait_details",)):
        core, channel = Core(), Channel()
        await DeliveryScheduler(core).poll(
            channel,
            AUTH,
            current=lambda: True,
            licensed=lambda: True,
            operator_buttons=supported,
        )
        attempts = [body for body in core.ops if body["op"] == "attempt"]
        assert attempts and ("operator_buttons" in attempts[0]) == bool(supported)
        assert all(
            "operator_buttons" not in body
            for body in core.ops
            if body["op"] != "attempt"
        )
