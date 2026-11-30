"""Telegram Bot API calls made by Admin: a token check and the bot's display name.

Telegram puts the token in the URL path. No URL, request or exception text from
these calls is logged or returned; callers see only a fixed outcome word.
"""
import asyncio
from contextlib import closing
import logging
import re

import httpx

from services import business_profile, chat_links

API = "https://api.telegram.org"
TIMEOUT = 10
RETRIES = 3
_log = logging.getLogger(__name__)
_TOKEN_PATH = re.compile(r"/bot[0-9]{5,16}:[A-Za-z0-9_-]+")


class _RedactTokens(logging.Filter):
    """httpx logs each request URL at INFO; a Telegram URL carries the bot token."""

    def filter(self, record):
        message = record.getMessage()
        if _TOKEN_PATH.search(message):
            record.msg, record.args = _TOKEN_PATH.sub("/bot[redacted]", message), None
        return True


logging.getLogger("httpx").addFilter(_RedactTokens())
_tasks = set()
_sleep = asyncio.sleep


def _client():
    return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False)


async def _call(client, token, method, body=None):
    """Returns the decoded result or raises PermissionError (rejected) or ConnectionError (unreachable)."""
    try:
        response = await client.post(f"{API}/bot{token}/{method}", json=body or {})
    except httpx.HTTPError:
        # The exception text contains the URL, which contains the token.
        raise ConnectionError("unreachable") from None
    if response.status_code in (401, 403, 404):
        raise PermissionError("rejected")
    try:
        data = response.json()
    except ValueError:
        raise ConnectionError("unreachable") from None
    if response.status_code != 200 or not isinstance(data, dict) or data.get("ok") is not True:
        raise ConnectionError("unreachable")
    return data.get("result")


async def check(token):
    """getMe for a typed token. Nothing is stored."""
    try:
        async with asyncio.timeout(TIMEOUT), _client() as client:
            me = await _call(client, token, "getMe")
    except PermissionError:
        return {"ok": False, "error": "rejected"}
    except (ConnectionError, TimeoutError):
        return {"ok": False, "error": "unreachable"}
    if not isinstance(me, dict) or me.get("is_bot") is not True or not isinstance(me.get("username"), str):
        return {"ok": False, "error": "rejected"}
    name = me.get("first_name") if isinstance(me.get("first_name"), str) else None
    return {"ok": True, "name": name, "username": me["username"]}


def _stored_token():
    with closing(chat_links._store()._connect()) as db:
        row = db.execute("SELECT enabled,telegram_token FROM bot_install WHERE id=1").fetchone()
    return row["telegram_token"] if row and row["enabled"] else None


def _names():
    profile = business_profile.for_assistant()
    name = profile.bot_name or "AVA"
    business = profile.business_name or name
    return name, f"{business} assistant. Ask about calls, lines and agents."


async def sync_names():
    """Set the bot's display name and description. Each read and write is its own short transaction."""
    token = await asyncio.to_thread(_stored_token)
    if not token:
        return None
    name, description = await asyncio.to_thread(_names)
    outcome = "failed"
    for attempt in range(RETRIES):
        try:
            async with _client() as client:
                await _call(client, token, "setMyName", {"name": name})
                await _call(client, token, "setMyDescription", {"description": description})
            outcome = "ok"
            break
        except (PermissionError, ConnectionError):
            if attempt + 1 < RETRIES:
                await _sleep(2 ** attempt)
    if outcome == "failed":
        _log.warning("Could not rename the Telegram bot.")
    await asyncio.to_thread(chat_links.set_setup_state, telegram_name_sync=outcome)
    return outcome


async def sync_quietly():
    """A failure never blocks a save or a connection, and its text is never logged."""
    try:
        await sync_names()
    except Exception:
        _log.warning("Could not rename the Telegram bot.")


def schedule_sync():
    task = asyncio.get_running_loop().create_task(sync_quietly())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
