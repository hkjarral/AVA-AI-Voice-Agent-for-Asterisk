"""Telegram Bot API calls made by Admin: a token check and the bot's display name.

Telegram puts the token in the URL path. No URL, request or exception text from
these calls is logged or returned; callers see only a fixed outcome word.
"""
import asyncio
from contextlib import closing
import hashlib
import logging
import re
import time

import httpx

from services import business_profile, chat_links

API = "https://api.telegram.org"
TIMEOUT = 10
RETRIES = 3
NAME_LIMIT, DESCRIPTION_LIMIT = 64, 512
RATE_WAIT_LIMIT = 60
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
_now = time.time


def _client():
    return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, trust_env=False)


class RateLimited(ConnectionError):
    def __init__(self, reason, retry_after):
        super().__init__(reason)
        self.retry_after = retry_after


def _reason(method, data, status):
    """Telegram's own error code and description, never the URL or token."""
    data = data if isinstance(data, dict) else {}
    code = data.get("error_code") if type(data.get("error_code")) is int else status
    description = data.get("description") if isinstance(data.get("description"), str) else "no description"
    description = _TOKEN_PATH.sub("/bot[redacted]", re.sub(r"[0-9]{5,16}:[A-Za-z0-9_-]{20,}", "[redacted]", description))
    return "".join(c for c in f"{method}: {code} {description}" if c.isprintable())[:300]


async def _call(client, token, method, body=None):
    """Returns the decoded result or raises PermissionError (rejected) or ConnectionError (unreachable).

    The body is JSON (name=, description=); only the token and method are in the path.
    """
    try:
        response = await client.post(f"{API}/bot{token}/{method}", json=body or {})
    except httpx.HTTPError as exc:
        # The exception text contains the URL, which contains the token.
        raise ConnectionError(f"{method}: {type(exc).__name__}") from None
    try:
        data = response.json()
    except ValueError:
        data = None
    if response.status_code in (401, 403, 404):
        raise PermissionError(_reason(method, data, response.status_code))
    if response.status_code == 429 or (isinstance(data, dict) and data.get("error_code") == 429):
        after = (data or {}).get("parameters", {}).get("retry_after") if isinstance(data, dict) else None
        raise RateLimited(_reason(method, data, 429), after if type(after) is int and after > 0 else 1)
    if response.status_code != 200 or not isinstance(data, dict) or data.get("ok") is not True:
        raise ConnectionError(_reason(method, data, response.status_code))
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


def _sync_state():
    """The last outcome, the name marker it synced and Telegram's retry deadline, from the setup state."""
    with closing(chat_links._store()._connect()) as db:
        row = chat_links.setup_state(db)
    try:
        not_before = float(row["telegram_name_sync_not_before"] or 0)
    except ValueError:
        not_before = 0.0
    return row["telegram_name_sync"], row["telegram_name_synced"], not_before


def _marker(token, name, description):
    """Which bot was given which name: a digest, so the token is never stored twice."""
    return hashlib.sha256(f"{token}\n{name}\n{description}".encode()).hexdigest()


def _names():
    profile = business_profile.for_assistant()
    name = profile.bot_name or "AVA"
    business = profile.business_name or name
    # Telegram refuses a name over 64 characters and a description over 512.
    return name[:NAME_LIMIT], f"{business} assistant. Ask about calls, lines and agents."[:DESCRIPTION_LIMIT]


async def sync_names():
    """Set the bot's display name and description. Each read and write is its own short transaction."""
    token = await asyncio.to_thread(_stored_token)
    if not token:
        return None
    name, description = await asyncio.to_thread(_names)
    last, synced, not_before = await asyncio.to_thread(_sync_state)
    if not_before > _now():
        # Telegram asked us to wait (setMyName allows few renames a day); one line, no request.
        _log.info("Telegram bot rename waits for Telegram's rate limit (%d s left).", int(not_before - _now()))
        return "deferred"
    marker = _marker(token, name, description)
    if last == "ok" and synced == marker:
        return "ok"
    outcome, reason, not_before = "failed", None, None
    for attempt in range(RETRIES):
        try:
            async with _client() as client:
                await _call(client, token, "setMyName", {"name": name})
                await _call(client, token, "setMyDescription", {"description": description})
            outcome, reason = "ok", None
            break
        except RateLimited as limited:
            # setMyName is rate limited: wait as Telegram asks, up to a minute, then try again.
            reason = limited.args[0]
            if attempt + 1 < RETRIES and limited.retry_after <= RATE_WAIT_LIMIT:
                await _sleep(limited.retry_after)
            elif attempt + 1 < RETRIES:
                reason += f" (retry after {limited.retry_after} s)"
                not_before = _now() + limited.retry_after
                break
        except (PermissionError, ConnectionError) as failure:
            reason = failure.args[0] if failure.args else type(failure).__name__
            if isinstance(failure, PermissionError):
                break
            if attempt + 1 < RETRIES:
                await _sleep(2 ** attempt)
    if outcome == "failed":
        _log.warning("Could not rename the Telegram bot: %s", reason)
    await asyncio.to_thread(chat_links.set_setup_state, telegram_name_sync=outcome, telegram_name_sync_error=reason,
                            telegram_name_sync_not_before=str(not_before) if not_before else None,
                            telegram_name_synced=marker if outcome == "ok" else None)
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
