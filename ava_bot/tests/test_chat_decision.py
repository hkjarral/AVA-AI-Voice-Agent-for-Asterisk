# SPDX-License-Identifier: Elastic-2.0
import pytest
from ava_bot.channels.base import ButtonPress, Message
from ava_bot.runtime import Runtime, MESSAGE
from ava_bot.tests.test_runtime import Core, Channel

ID = "e" * 32
HASH = "f" * 64
DECIDE = "/internal/chat/proposal-decision"


async def test_exact_confirmed_card_button_and_only_first_subsequent_bare_apply():
    core = Core()
    core.enabled = True
    baseline = core.post
    decisions = []

    async def post(path, payload):
        if path == DECIDE:
            decisions.append(payload)
            return {"kind": "text", "text": "This change is unavailable. Open AVA to review it."}
        result = await baseline(path, payload)
        if path == MESSAGE and payload.get("text") == "show":
            return {
                "kind": "card",
                "card": {
                    "kind": "proposal_review",
                    "fields": [["Change", "Example"]],
                    "buttons": [
                        {
                            "label": "Apply",
                            "action": "apply",
                            "item_id": ID,
                            "version": 2,
                            "hash": HASH,
                        }
                    ],
                },
                "receipt": "a" * 32,
            }
        return result

    core.post = post
    r = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await r.refresh()
    try:
        c = r.channel

        async def send(text, ref=None):
            await c.handler(Message("11", "11", None, text, reply_to=ref))

        await send("show")
        assert core.calls[-1][1]["native_ref"] == "1"
        await send("apply")
        assert decisions[-1]["implicit"] and decisions[-1]["native"] == "1"
        assert decisions[-1]["proof"] == {"id": ID, "action": "apply", "version": 2, "hash": HASH}
        await send("apply")
        assert len(decisions) == 1
        await send("show")
        await send("intervening message")
        await send("apply")
        assert len(decisions) == 1
        await send("apply", "4")
        assert decisions[-1]["native"] == "4" and not decisions[-1].get("implicit")
        await c.handler(ButtonPress("11", "11", ID, 2, HASH, action="apply", reply_to="4"))
        assert decisions[-1]["proof"]["id"] == ID and decisions[-1]["native"] == "4"
        count = len(decisions)
        await c.handler(ButtonPress("11", "11", ID, 2, HASH, action="apply"))
        assert len(decisions) == count
    finally:
        await r.close()


async def test_generic_card_receipt_and_native_confirmation():
    from ava_bot.runtime import _card

    core = Core()
    core.enabled = True
    baseline = core.post
    decisions = []
    card = {"kind": "action_review", "fields": [["Action", "Test operation"]],
            "buttons": [{"label": "Confirm", "action": "confirm", "item_id": ID, "version": 1, "hash": HASH}]}

    async def post(path, payload):
        if path == DECIDE:
            decisions.append(payload)
            return {"kind": "text", "text": "Action unavailable"}
        result = await baseline(path, payload)
        if path == MESSAGE and payload.get("text") == "show":
            return {"kind": "card", "card": card, "receipt": "a"*32}
        return result

    core.post = post
    runtime = Runtime(core, make_channel=Channel, clock=lambda: 100)
    await runtime.refresh()
    try:
        c = runtime.channel
        await c.handler(Message("11", "11", None, "show"))
        assert core.calls[-1][1]["native_ref"] == "1"
        await c.handler(ButtonPress("11", "11", ID, 1, HASH, action="confirm", reply_to="1"))
        assert decisions[-1]["proof"] == {"id": ID, "action": "confirm", "version": 1, "hash": HASH}
        await c.handler(Message("11", "11", None, "confirm", reply_to="1"))
        assert decisions[-1]["action"] == "confirm" and decisions[-1]["native"] == "1"
        assert len(decisions) == 2
        with pytest.raises(ValueError):
            _card({**card, "buttons": [{**card["buttons"][0], "action": "apply"}]})
    finally:
        await runtime.close()
