# SPDX-License-Identifier: Elastic-2.0
"""D137: one renderer gives each chat app the chat style's light markup in its native form."""
import pytest

from ava_bot.channels import markup
from ava_bot.channels.base import Card
from ava_bot.channels.telegram import TelegramChannel

from ava_bot.tests.test_evolution import JID, fixture, only_loopback, until  # noqa: F401 - the in-process Evolution fixture
from ava_bot.tests.test_telegram import Api

TEXT = "**12 calls** today & <3\n* Desk: 4\n- Sales: 8\n\nSee [Calls](https://example.com/c)"


def test_telegram_gets_html_bold_and_escaped_text():
    assert markup.render_for_channel(TEXT, "telegram") == (
        "<b>12 calls</b> today &amp; &lt;3\n- Desk: 4\n- Sales: 8\n\nSee Calls (https://example.com/c)")


def test_slack_gets_mrkdwn_bold_and_bullets():
    assert markup.render_for_channel(TEXT + "\n<!channel>", "slack") == (
        "*12 calls* today &amp; &lt;3\n• Desk: 4\n• Sales: 8\n\nSee Calls (https://example.com/c)\n&lt;!channel&gt;")


def test_whatsapp_and_other_apps_get_plain_text():
    assert markup.render_for_channel(TEXT, "whatsapp") == (
        "12 calls today & <3\n- Desk: 4\n- Sales: 8\n\nSee Calls (https://example.com/c)")


def test_split_for_telegram_cuts_at_line_boundaries_in_order():
    lines = [f"line {n:04d} " + "x" * 90 for n in range(120)]
    parts = markup.split_for_telegram("\n".join(lines))
    assert len(parts) > 1 and all(markup.telegram_length(p) <= 4096 for p in parts)
    assert "\n".join(parts).split("\n") == lines  # Nothing lost, nothing reordered, no line cut.
    huge = markup.split_for_telegram("y" * 9000)
    assert [len(p) for p in huge] == [4096, 4096, 808]


def test_split_never_leaves_a_bold_span_open():
    straddle = "a" * 4090 + " *bold figure here* tail"
    parts = markup.split_for_telegram(straddle)
    assert parts[0] == "a" * 4090 + " " and parts[1] == "*bold figure here* tail"
    assert [markup.render_for_channel(p, "telegram") for p in parts][1] == "<b>bold figure here</b> tail"
    oversized = "*" + "word " * 1000 + "end*"
    parts = markup.split_for_telegram(oversized)
    assert len(parts) == 2 and all(markup.telegram_length(p) <= 4096 for p in parts)
    rendered = [markup.render_for_channel(p, "telegram") for p in parts]
    assert all(r.startswith("<b>") and r.endswith("</b>") and "*" not in r for r in rendered)
    assert "".join(markup.plain(p) for p in parts) == markup.plain(oversized)  # Nothing lost at the cut.


@pytest.mark.asyncio
async def test_telegram_sends_html_and_splits_a_long_reply_into_ordered_messages():
    api = Api()
    channel = TelegramChannel(api=api, clock=lambda: 100)
    await channel.send_text("77", "*5 calls* today")
    assert api.replies[-1] == {"chat_id": "77", "text": "<b>5 calls</b> today", "parse_mode": "HTML"}
    lines = [f"- call {n:03d} " + "z" * 60 for n in range(100)]
    api.replies.clear()
    await channel.send_text("77", "\n".join(lines))
    assert len(api.replies) == 2 and all(r["parse_mode"] == "HTML" for r in api.replies)
    assert "\n".join(r["text"] for r in api.replies).split("\n") == lines


@pytest.mark.asyncio
async def test_telegram_edit_and_card_use_the_same_renderer():
    api = Api()
    channel = TelegramChannel(api=api, clock=lambda: 100)
    sent = await channel.send_text("77", "Checking call history…")
    await channel.edit(sent, "Done: *2 failed* <today>")
    assert api.replies[-1]["text"] == "Done: <b>2 failed</b> &lt;today&gt;" and api.replies[-1]["message_id"] == 92
    await channel.send_card("77", Card("call_feed", (("Call", "Call finished"), ("Caller", "*Jo · +1 555 010 0101*"))))
    assert api.replies[-1]["text"] == "Call: Call finished\nCaller: <b>Jo · +1 555 010 0101</b>"


@pytest.mark.asyncio
async def test_whatsapp_receives_the_plain_version(fixture):
    channel = await fixture.channel(fixture.url)
    await until(lambda: len(fixture.paired) == 1)
    await channel.send_text(JID, "*5 calls* today\n- 4 answered")
    assert fixture.messages[-1]["text"] == "5 calls today\n- 4 answered"
