"""The AVA Bot's first message: one short introduction in the chat style, no card and no list."""
import asyncio
from datetime import datetime, timezone
import re
import sqlite3

from assistant import dispatcher
from assistant.dispatcher import ToolError
from assistant.limits import Limited
from services import business_profile, chat_call_feed
from services.admin_state import AdminStateError
from services.chat_conversation import memory_notice

_FEED_LINES = {
    "every_call": "I’ll send you a short note when a call ends.",
    "missed_failed": "I’ll send you a note about missed and failed calls.",
    "digest_only": "I’ll send you a daily digest.",
}
CLOSING = "What would you like to know first? Calls, trunks, settings, anything in your own words."


def feed_command(channel):
    """Slack takes the bare word; the other chat apps take the slash command."""
    return "feed" if channel == "slack" else "/feed"


def commands(principal):
    """The chat's fixed commands this person can use here, for the agent to name instead of a tool call."""
    from services import call_feed_actions

    found = []
    if chat_call_feed.settings(principal) is not None:
        found.append({"command": feed_command(principal.channel),
                      "does": "choose which call cards you get (every call, only missed and failed, or a daily digest) "
                              "and set quiet hours"})
    found.append({"command": "privacy", "does": "show what AVA keeps about this chat"})
    if principal.group_id is None:
        found += [{"command": "/remember <text>", "does": "save a personal note"},
                  {"command": "list notes", "does": "list your saved notes"},
                  {"command": "forget note <n>", "does": "delete saved note number n"}]
    found.append({"command": "forget this conversation", "does": "clear this chat's recent messages"})
    if principal.audience == "direct" and principal.has("calls.content"):
        found.append({"command": f"{call_feed_actions.command_hint(principal)} open <id>",
                      "does": "open a call card again by the id shown on it"})
    return found


# A bare-word command ("feed" on Slack, "privacy") is named only as a command: quoted, at the start of a line
# (or a dash item), or after "Say". Prose that uses the word ("your feed settings") names nothing.
_AS_COMMAND = r"(?:^[ \t]*(?:- )?|[\"“'‘`]|\bsay[ \t]+)"


def named_command(principal, text):
    """The one fixed command a reply names, or None when it names none or several."""
    named = []
    for item in commands(principal):
        stem = item["command"].split(" <", 1)[0]
        lead = r"(?<![\w/])" if stem.startswith("/") else _AS_COMMAND
        if re.search(lead + re.escape(stem) + r"(?!\w)", text, re.IGNORECASE | re.MULTILINE):
            named.append(item["command"])
    return named[0] if len(named) == 1 else None


def today_line(total, outcomes):
    if total == 0:
        return "No calls yet today, I’m listening."
    text = (f"Today so far: *{total} {'call' if total == 1 else 'calls'}*, {outcomes['handled']} answered, "
            f"{outcomes['missed']} missed")
    if outcomes["failed"] > 0:
        text += f", {outcomes['failed']} failed"
    return text + "."


def feed_line(level, channel, agent=False):
    hint = f"Say {feed_command(channel)} to change that, or privacy to see what I keep."
    keeps = "I keep a working log of each topic for 30 days" if agent else "I keep this conversation for a day"
    return f"{_FEED_LINES[level]} {hint}" if level in _FEED_LINES else f"{keeps}; say privacy for details."


def privacy(principal):
    """The disclosed privacy command: what AVA keeps on this chat's path, and how to change what it sends."""
    from services import agent_routing

    notice = memory_notice(agent=agent_routing.available(principal))
    return f"{notice}\nSay {feed_command(principal.channel)} to change what I send."


def compose(profile, person, channel, today, level, agent=False):
    lines = [business_profile.welcome_greeting(profile, person, channel)]
    if today:
        lines.append(today)
    lines += [feed_line(level, channel, agent), CLOSING]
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
    from services import agent_routing
    agent = await asyncio.to_thread(agent_routing.available, principal)
    return compose(profile, principal.on_behalf_of.name, principal.channel, today,
                   settings.level if settings else None, agent)


async def preview(principal):
    """The browser preview of what a new direct link receives (no channel, so no native-name rewriting)."""
    profile = await asyncio.to_thread(business_profile.for_assistant)
    # A new link starts on every call for administrators; other accounts start without a feed.
    level = "every_call" if principal.is_admin and principal.has("calls.read") else None
    today = await _today(principal)
    from services.assistant_models import agent_enabled
    # With the agent switch on, the preview shows what the assistant service keeps.
    return compose(profile, principal.name, None, today, level, await asyncio.to_thread(agent_enabled))
