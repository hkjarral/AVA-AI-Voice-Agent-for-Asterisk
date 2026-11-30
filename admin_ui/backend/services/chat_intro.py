"""The AVA Bot's first message: one short plain-text introduction, no card and no list."""
import asyncio
from datetime import datetime, timezone
import sqlite3

from assistant import dispatcher
from assistant.dispatcher import ToolError
from assistant.limits import Limited
from services import business_profile, chat_call_feed
from services.admin_state import AdminStateError
from services.chat_conversation import MEMORY_NOTICE

_FEED_LINES = {
    "every_call": "I’ll send you a short note when a call ends.",
    "missed_failed": "I’ll send you a note about missed and failed calls.",
    "digest_only": "I’ll send you a daily digest.",
}
CLOSING = "What would you like to know first? Calls, trunks, settings, anything in your own words."


def feed_command(channel):
    """Slack takes the bare word; the other chat apps take the slash command."""
    return "feed" if channel == "slack" else "/feed"


def today_line(total, outcomes):
    if total == 0:
        return "No calls yet today, I’m listening."
    text = (f"Today so far: {total} {'call' if total == 1 else 'calls'}, {outcomes['handled']} answered, "
            f"{outcomes['missed']} missed")
    if outcomes["failed"] > 0:
        text += f", {outcomes['failed']} failed"
    return text + "."


def feed_line(level, channel):
    hint = f"Say {feed_command(channel)} to change that, or privacy to see what I keep."
    return f"{_FEED_LINES[level]} {hint}" if level in _FEED_LINES else "I keep this conversation for a day; say privacy for details."


def privacy(principal):
    """The disclosed privacy command: what AVA keeps, and how to change what it sends."""
    return f"{MEMORY_NOTICE}\nSay {feed_command(principal.channel)} to change what I send."


def compose(profile, person, channel, today, level):
    lines = [business_profile.welcome_greeting(profile, person, channel)]
    if today:
        lines.append(today)
    lines += [feed_line(level, channel), CLOSING]
    return "\n".join(lines)


def _outcomes(start):
    """Today's ended calls by the call-card classification, in one bounded read-only query."""
    from services.chat_call_digest import _observations

    report = _observations(int(start.timestamp()), int(datetime.now(timezone.utc).timestamp()), timezone.utc)
    return report[0] if report else None


async def _today(principal):
    if not principal.has("calls.read"):
        return None
    try:
        stats = await dispatcher.call_tool(principal, "call_stats", {"period": "today"})
        total = stats.get("total")
        if type(total) is not int or total < 0:
            return None
        if total == 0:
            return today_line(0, None)
        zone, _, _ = await asyncio.to_thread(business_profile.report_zone)
        local = datetime.now(zone)
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        outcomes = await asyncio.to_thread(_outcomes, midnight)
    except (ToolError, Limited, TimeoutError, OSError, sqlite3.Error, AdminStateError, ValueError, AttributeError):
        return None
    return today_line(total, outcomes) if outcomes is not None else None


async def intro(principal):
    """The linked chat's first message, built for its current grants and feed level."""
    profile = await asyncio.to_thread(business_profile.for_assistant)
    settings = await asyncio.to_thread(chat_call_feed.settings, principal)
    today = await _today(principal)
    return compose(profile, principal.on_behalf_of.name, principal.channel, today,
                   settings.level if settings else None)


async def preview(principal):
    """The browser preview of what a new direct link receives (no channel, so no native-name rewriting)."""
    profile = await asyncio.to_thread(business_profile.for_assistant)
    # A new link starts on every call for administrators; other accounts start without a feed.
    level = "every_call" if principal.is_admin and principal.has("calls.read") else None
    today = await _today(principal)
    return compose(profile, principal.name, None, today, level)
