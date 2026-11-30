"""The deployment brief: a short, deterministic description of this installation (AG1 §6).

Built from the same permission-checked reads the assistant already has, plus the AVA
version, the assistant model choice, chat channels and the licence state. It carries no
authority: switches, actions and grants are sent fresh in the context's authority block.
Bounded to about 2,000 tokens and cached for 60 seconds per authority.
"""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from assistant.redaction import redact_for

CACHE_SECONDS = 60
MAX_CHARS = 8000  # about 2,000 tokens
_now = time.time
_monotonic = time.monotonic
_cache = {}


def _version():
    import settings
    from api.system import _detect_project_version
    return _detect_project_version(settings.PROJECT_ROOT).get("version") or "unknown"


def _calls(actor):
    """History range and 30-day counts from a bounded read-only scan (ordinary calls only)."""
    from src.core.call_history import ordinary_call_predicate
    if not actor.has("calls.read"):
        return {"available": False, "reason": "needs calls.read"}
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    if not path.exists():
        return {"available": False}
    deadline = _monotonic() + 1
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
        db.set_progress_handler(lambda: int(_monotonic() >= deadline), 1000)
        ordinary = ordinary_call_predicate(db)
        first, last = db.execute(f"SELECT min(start_time),max(start_time) FROM call_records WHERE {ordinary}").fetchone()
        rows = db.execute(f"SELECT outcome,count(*) FROM call_records WHERE {ordinary} AND start_time>=? GROUP BY outcome "
                          "ORDER BY outcome", (since,)).fetchall()
    return {"available": True, "first": first, "last": last,
            "last_30_days": {str(outcome or "unknown"): count for outcome, count in rows}}


def _entitlement():
    from services import bot_control
    status = bot_control.public()
    state = bot_control._LICENSE.get(status.get("license_state"), "awaiting")
    days = status.get("days_remaining")
    return {"state": state, "days_left": days, "expiring": bool(state in {"trial", "grace"} and days is not None and days <= 7)}


def entitlement():
    """Core computes the licence; the agent only displays it. Never affects voice."""
    try:
        return _entitlement()
    except Exception:
        return {"state": "unknown", "days_left": None, "expiring": False}


async def _read(actor, name, args=None):
    from assistant.dispatcher import ToolError, call_tool
    try:
        return await call_tool(actor, name, args or {})
    except (ToolError, OSError, sqlite3.Error, TimeoutError):
        return None


async def _build(actor):
    from assistant.settings import settings
    from services import bot_control

    async def guarded(function, *args):
        try:
            return await asyncio.to_thread(function, *args)
        except Exception:
            return None

    version, model, bot, calls = await asyncio.gather(
        guarded(_version), guarded(lambda: settings(include_model=True)), guarded(bot_control.public), guarded(_calls, actor))
    health = await _read(actor, "system_health")
    agents = await _read(actor, "list_agents")
    brief = {
        "version": version or "unknown",
        "health": None if health is None else {"state": health.get("state"),
                                               "components": [[c.get("name"), c.get("state")] for c in health.get("components", [])]},
        "channels": None if bot is None else sorted(
            [name, (view or {}).get("channel_state")] for name, view in {"telegram": bot, **(bot.get("channels") or {})}.items()),
        "agents": None if agents is None else [
            [a.get("slug"), a.get("display_name"), a.get("provider"), bool(a.get("is_default"))] for a in agents.get("agents", [])],
        "calls": calls,
        "assistant": None if model is None else {"enabled": model.get("enabled"), "provider": model.get("provider"),
                                                 "model": model.get("model")},
        "licence": entitlement(),
    }
    brief = redact_for(actor, brief)
    text = json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    while len(text) > MAX_CHARS and brief.get("agents"):
        brief["agents"] = brief["agents"][: len(brief["agents"]) // 2]
        brief["agents_truncated"] = True
        text = json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"untrusted_deployment_brief": brief}


async def build(actor):
    from services.agent_turns import authority_hash
    key = authority_hash(actor)
    hit = _cache.get(key)
    if hit and hit[0] > _monotonic():
        return hit[1]
    value = await _build(actor)
    if len(_cache) > 64:
        _cache.clear()
    _cache[key] = (_monotonic() + CACHE_SECONDS, value)
    return value
