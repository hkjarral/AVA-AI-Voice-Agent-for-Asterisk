# SPDX-License-Identifier: Elastic-2.0
"""Old/new presentation contracts on each fake transport; no provider I/O."""

import hashlib
import pytest
from ava_bot.runtime import Runtime, MESSAGE
from ava_bot.channels.base import Message, SentRef
from ava_bot.channels.feed import operator_buttons, command_for
from ava_bot.scheduler import DeliveryScheduler
from ava_bot.tests.test_multi_runtime import Core as RuntimeCore, Builder
from ava_bot.tests.test_scheduler import Core, Channel, AUTH


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [False, "v1", "v2"])
async def test_new_bot_negotiates_prior_strict_v1_and_v2_core_on_normal_wire(
    advertised,
):
    core = RuntimeCore()
    baseline = core.post

    async def post(path, body):
        if path == MESSAGE and not advertised:
            assert "operator_buttons" not in body
        if path == MESSAGE and advertised == "v1":
            allowed = {
                "alert_switch",
                "alert_restart",
                "wait_details",
                "call_alert_details",
            }
            assert len(body.get("operator_buttons", [])) <= 4
            assert set(body.get("operator_buttons", [])) <= allowed
        result = await baseline(path, body)
        if body.get("op") == "handshake" and advertised:
            result["features"] = [
                (
                    "operator_alert_buttons_v2"
                    if advertised == "v2"
                    else "operator_alert_buttons_v1"
                )
            ]
        return result

    core.post = post
    b = Builder()
    runtime = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        clock=lambda: 100,
    )
    await runtime.refresh()
    try:
        for native in b.adapters.values():
            await native.connect()
        for channel, user, room in [
            ("telegram", "123", "123"),
            ("slack", "U222", "D123"),
            ("whatsapp", "111@s.whatsapp.net", "111@s.whatsapp.net"),
        ]:
            await b.adapters[channel].handler(Message(user, room, None, "hello"))
        messages = [
            body for path, body in core.posts if path == MESSAGE and "text" in body
        ]
        assert {body["channel"] for body in messages} == {
            "telegram",
            "slack",
            "whatsapp",
        }
        assert all(
            ("operator_buttons" in body) == bool(advertised) for body in messages
        )
        if advertised:
            assert all(
                body["operator_buttons"]
                == operator_buttons(2 if advertised == "v2" else 1)
                for body in messages
            )
    finally:
        await runtime.close()
