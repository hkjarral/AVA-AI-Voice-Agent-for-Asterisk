"""Project phone reads to fixed status words and nonnegative counts."""
import asyncio
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
import time

from assistant.dispatcher import ToolError
from services import call_ava, call_ava_gate
from src.core.call_history import _utc_stamp, ordinary_call_predicate
from src.core.call_stages import STAGES, compute_stages
from src.core.phone_tools import PHONE_TOOLS, WINDOW_TOOLS


@dataclass(frozen=True)
class PhonePrincipal:
    call_id: str
    grant: str = field(repr=False)
    kind = "phone"

    def has(self, capability):
        return False


def _start(call_id, grant, name):
    from assistant import registry
    caller = call_ava_gate.authorize(call_id, grant)
    if caller is None:
        raise ToolError("forbidden")
    registry.load_tools()
    tool = name if name in PHONE_TOOLS or name in registry.REGISTRY else "unknown_tool"
    with call_ava.initialize().transaction() as db:
        return db.execute("""INSERT INTO call_ava_tool_audit(call_id,caller,tool,at,outcome)
                             VALUES(?,?,?,?,'started')""", (call_id, caller, tool, time.time())).lastrowid


def _finish(audit_id, code):
    with call_ava.initialize().transaction() as db:
        db.execute("UPDATE call_ava_tool_audit SET outcome=? WHERE id=?", (code, audit_id))


def _history(name, hours):
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=hours)
    deadline = time.monotonic() + 3
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        db.create_function("utc_stamp", 1, _utc_stamp, deterministic=True)
        limits = ((start - timedelta(days=1)).date().isoformat(), (now + timedelta(days=2)).date().isoformat(),
                  start.isoformat(timespec="microseconds"), now.isoformat(timespec="microseconds"))
        window = (f" FROM call_records WHERE {ordinary_call_predicate(db)}"
                  " AND start_time>=? AND start_time<? AND utc_stamp(start_time) BETWEEN ? AND ?")
        if name == "call_stats":
            counts = {"total": 0, "completed": 0, "failed": 0, "transferred": 0}
            for outcome, count in db.execute("SELECT outcome,COUNT(*)" + window + " GROUP BY outcome", limits):
                counts["total"] += count
                if outcome in {"completed", "transferred"}:
                    counts[outcome] += count
                elif outcome in {"failed", "abandoned", "error"}:
                    counts["failed"] += count
            return counts
        counts = dict.fromkeys(STAGES, 0)
        if not any(col[1] == "diagnostics_snapshot" for col in db.execute("PRAGMA table_info(call_records)")):
            # 7.x records without stage observations have no verified stage failure.
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='call_records'").fetchone():
                raise ToolError("unavailable")
            return {"counts": counts}
        for (snapshot,) in db.execute("SELECT diagnostics_snapshot" + window, limits):
            if time.monotonic() > deadline:
                raise ToolError("unavailable")
            for stage in compute_stages({"diagnostics_snapshot": snapshot}):
                if stage.status == "failed":
                    counts[stage.name] += 1
        return {"counts": counts}


async def _project(name, args):
    if name not in PHONE_TOOLS:
        raise ToolError("forbidden")
    if not isinstance(args, dict) or args.keys() - ({"hours"} if name in WINDOW_TOOLS else set()):
        raise ToolError("bad_args")
    if name in WINDOW_TOOLS:
        hours = args.get("hours", 24)
        if type(hours) is not int or not 1 <= hours <= 168:
            raise ToolError("bad_args")
        return await asyncio.to_thread(_history, name, hours)
    return await live_counts(name)


async def live_counts(name):
    if name not in {"list_active_calls", "system_health"}:
        raise ToolError("forbidden")
    if name == "list_active_calls":
        from api.system import _fetch_ai_engine_sessions_stats
        stats = await _fetch_ai_engine_sessions_stats()
        count = stats.get("active_calls") if isinstance(stats, dict) and not stats.get("error") else None
        available = type(count) is int and count >= 0
        return {"available": available, "active_calls": count if available else None}
    from api import live_status
    snapshot = await live_status.get_live_status()
    state = (snapshot.get("summary") or {}).get("state")
    if state == "ready":
        return {"status": "healthy"}
    if state in {"degraded", "warning", "error", "unreachable", "disabled"}:
        return {"status": "degraded"}
    return {"status": "unknown"}


async def execute(name, *, call_id, grant, arguments):
    audit = await asyncio.to_thread(_start, call_id, grant, name)
    code = "unavailable"
    try:
        result = await _project(name, arguments)
        if await asyncio.to_thread(call_ava_gate.authorize, call_id, grant) is None:
            raise ToolError("forbidden")
        code = "ok"
        return result
    except ToolError as exc:
        code = exc.code
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
        raise ToolError("unavailable") from None
    finally:
        await asyncio.to_thread(_finish, audit, code)
