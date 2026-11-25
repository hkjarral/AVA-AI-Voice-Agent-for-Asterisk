"""Read persisted after-call and alert observations for Core-authorized deliveries."""

import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import time

import httpx

from assistant.redaction import redact_for
from services import accounts, alerts
from services.viewer_projection import display_id
from src.core.call_history import CALL_END_SECOND, ordinary_call_predicate

_FAILED = ("failed", "error", "abandoned")
_OUTCOMES = ("completed", "transferred", "failed", "other")
_MAX_NOTABLE = 3


@contextmanager
def _reader(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        db.row_factory = sqlite3.Row
        deadline = time.monotonic() + 0.3
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        yield db


def _history_path():
    return Path(os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db"))


def _history_enabled():
    return os.getenv("CALL_HISTORY_ENABLED", "true").lower() in {"true", "1", "yes"}


def _has_content(actor):
    return actor.audience in ("direct", "call_content") and actor.has("calls.content")


def _conditions(db, spec, after, until):
    where = [ordinary_call_predicate(db), f"{CALL_END_SECOND} > ?", f"{CALL_END_SECOND} <= ?"]
    params = [after, until]
    if spec.get("agent") is not None:
        agent = spec["agent"]
        if display_id(agent, None) is None:
            return "0", []
        where.append("context_name = ?")
        params.append(agent)
    outcome = spec.get("outcome", "all")
    if outcome == "failed":
        where.append("outcome IN ('failed','error','abandoned')")
    elif outcome == "transferred":
        where.append("outcome = 'transferred'")
    elif outcome != "all":
        return "0", []
    return " AND ".join(where), params


def _label(outcome):
    if outcome in _FAILED:
        return "failed"
    return outcome if outcome in _OUTCOMES else "other"


def _excerpt(db, ident, actor):
    # Do not load unbounded upstream blobs or quote a transcript if its
    # corresponding identity and credential redaction sources exceed the bound.
    sources = (
        "conversation_history",
        "call_metadata",
        "call_metadata_updates",
        "external_metadata",
        "tool_calls",
        "pre_call_tool_calls",
        "post_call_tool_calls",
        "diagnostics_snapshot",
        "caller_name",
        "caller_number",
        "called_number",
        "error_message",
    )
    available = {r[1] for r in db.execute("PRAGMA table_info(call_records)")}
    sources = [c for c in sources if c in available]
    if "conversation_history" not in sources:
        return None
    size = "+".join(f"coalesce(length(CAST({col} AS BLOB)),0)" for col in sources)
    row = db.execute(
        f"SELECT {','.join(sources)} FROM call_records WHERE id=? AND {size}<=65536", (ident,)
    ).fetchone()
    if not row:
        return None
    source = dict(row)
    for key, value in list(source.items()):
        if isinstance(value, str) and value.lstrip().startswith(("[", "{")):
            try:
                source[key] = json.loads(value)
            except (ValueError, RecursionError):
                return None
    turns = source["conversation_history"]
    if not isinstance(turns, list):
        return None
    for turn in reversed(turns):
        if (
            isinstance(turn, dict)
            and turn.get("role") in ("user", "assistant")
            and isinstance(turn.get("content"), str)
            and turn["content"].strip()
        ):
            text = redact_for(actor, turn["content"], source=source)
            # Only quoted, single-line plain text enters native messages.
            text = " ".join(text.split()).replace("@", "＠").replace("<", "‹").replace(">", "›")
            return text[:239] + "…" if len(text) > 240 else text
    return None


def _calls(actor, spec, after, until, *, project):
    if not actor.has("calls.read") or not _history_enabled():
        return None
    with _reader(_history_path()) as db:
        if db is None:
            return None
        where, params = _conditions(db, spec, after, until)
        if not project:
            return db.execute(
                f"SELECT max({CALL_END_SECOND}) FROM call_records WHERE {where}", params
            ).fetchone()[0]
        db.execute("BEGIN")
        sample = "min(id)" if _has_content(actor) else "NULL"
        rows = db.execute(
            f"""SELECT CASE WHEN outcome IN ('failed','error','abandoned') THEN 'failed'
            WHEN outcome IN ('completed','transferred') THEN outcome ELSE 'other' END AS status,
            count(*) AS total, {sample} AS sample FROM call_records WHERE {where} GROUP BY status""",
            params,
        ).fetchall()
        if not rows:
            return None
        counts = {r["status"]: r["total"] for r in rows}
        total = sum(counts.values())
        detail = ", ".join(f"{counts[k]} {k}" for k in _OUTCOMES if k in counts)
        text = f"{total} {'call' if total == 1 else 'calls'} finished. {detail}."
        if total == 1 and _has_content(actor):
            excerpt = _excerpt(db, rows[0]["sample"], actor)
            if excerpt:
                text += f" Recorded excerpt: “{excerpt}”"
        return text


def _alert_rows(actor, after, until, now):
    with _reader(alerts._path()) as db:
        if (
            db is None
            or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alerts'").fetchone()
        ):
            return []
        allowed = [k for k in alerts._RULES if k != "chat_change" and (k != "agent_failing" or actor.has("calls.read"))]
        slots = ",".join("?" for _ in allowed)
        from services.chat_operator_notices import LABELS, recipient
        journal = db.execute("SELECT 1 FROM sqlite_schema WHERE name='chat_alert_transitions'").fetchone()
        # The new direct-admin stream owns only journaled opening notices.
        # Preserve historical M3/adopted alerts and existing recipients who
        # cannot receive that stream; Home still sees the same episode rows.
        owned_kinds = tuple(LABELS) if journal and recipient(actor) else ()
        owned_slots = ','.join('?' for _ in owned_kinds)
        owned = (f"AND NOT EXISTS (SELECT 1 FROM chat_alert_transitions t "
                 f"WHERE t.alert_id=alerts.id AND t.phase='opened' AND alerts.kind IN ({owned_slots}))"
                 if owned_kinds else "")
        return db.execute(
            f"""SELECT kind, count(*), CAST(max(first_seen) AS INTEGER)
             FROM alerts WHERE state='open' AND first_seen>=? AND first_seen<?
             AND kind IN ({slots}) AND (kind!='service_restarted' OR first_seen>?) {owned}
             GROUP BY kind""",
            (after + 1, until + 1, *allowed, now - alerts._EVENT_TTL, *owned_kinds),
        ).fetchall()


def _activity(db, actor, after, until):
    owner = actor.on_behalf_of
    if not db or not owner or not owner.is_admin or actor.group_id is not None:
        return []
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='assistant_actions'"
    ).fetchone():
        return []
    return db.execute(
        """SELECT revision, CAST(strftime('%s',at) AS INTEGER) AS stamp
            FROM assistant_actions WHERE kind='approval' AND result='approved' AND revision>0
            AND account_id!=? AND stamp>? AND stamp<=? ORDER BY stamp DESC,id DESC LIMIT 3""",
        (owner.id, after, until),
    ).fetchall()


def _alerts(db, actor, after, until, *, project):
    if actor.audience != "direct" or actor.group_id is not None or not actor.has("config.read"):
        return None
    rows = _alert_rows(actor, after, until, alerts._now() if project else until)
    actions = _activity(db, actor, after, until)
    if not project:
        return max([r[2] for r in rows] + [r[1] for r in actions], default=None)
    lines = [f"{alerts._RULES[k][1]} ({count})." for k, count, _ in rows]
    lines += [f"Another administrator approved change #{rev}." for rev, _ in actions]
    return " ".join(lines) if lines else None


def latest_event(db, actor, spec, *, after, now):
    """Return the newest matching closed second. Future arrivals in this second stay eligible."""
    try:
        if spec["kind"] == "after_call":
            return _calls(actor, spec, after, now - 1, project=False)
        if spec["kind"] == "alert":
            return _alerts(db, actor, after, now - 1, project=False)
    except (sqlite3.Error, OSError):
        return None


async def project_event(actor, spec, *, after, occurrence):
    def project():
        try:
            if spec["kind"] == "after_call":
                return _calls(actor, spec, after, occurrence, project=True)
            if spec["kind"] == "alert":
                with _reader(accounts.account_db_path()) as db:
                    return _alerts(db, actor, after, occurrence, project=True)
        except (sqlite3.Error, OSError, RecursionError):
            return None

    return await asyncio.to_thread(project)


def _notable(start, end):
    def utc(value):
        if isinstance(value, datetime):
            if value.utcoffset() is None:
                raise ValueError("Aware timestamp required")
            return value.astimezone(timezone.utc)
        return datetime.fromtimestamp(value, timezone.utc)

    with _reader(_history_path()) as db:
        if db is None:
            return []
        # Same inclusive start-time interval as call_stats. The coarse local-date
        # fences use the existing index even for older timestamps with UTC offsets.
        from src.core.call_history import _utc_stamp

        begin, finish = utc(start), utc(end)
        db.create_function("call_utc", 1, _utc_stamp, deterministic=True)
        rows = db.execute(
            f"""SELECT outcome,duration_seconds FROM call_records
            WHERE {ordinary_call_predicate(db)} AND start_time>=? AND start_time<?
            AND call_utc(start_time) BETWEEN ? AND ? AND outcome IN ('failed','error','abandoned','transferred')
            ORDER BY call_utc(start_time) DESC,id LIMIT ?""",
            (
                (begin - timedelta(days=1)).date().isoformat(),
                (finish + timedelta(days=2)).date().isoformat(),
                begin.isoformat(timespec="microseconds"),
                finish.isoformat(timespec="microseconds"),
                _MAX_NOTABLE,
            ),
        ).fetchall()
        lines = []
        for outcome, duration in rows:
            detail = f"A call {_label(outcome)}"
            if isinstance(duration, (float, int)) and math.isfinite(duration) and 0 <= duration <= 604800:
                detail += f" after {round(duration)} seconds"
            lines.append(detail + ".")
        return lines


async def report_narrative(actor, start, end):
    """Let the configured assistant select one supported observation from at most three calls."""
    from assistant import runtime

    if not actor.has("calls.read") or not _has_content(actor) or not _history_enabled():
        return None
    slot = None
    try:
        settings = await asyncio.to_thread(runtime.settings)
        if not settings.get("enabled"):
            return None
        lines = await asyncio.to_thread(_notable, start, end)
        if not lines:
            return None
        limits = runtime.AskLimits()
        # acquire is short and bounded. If cancelled, let the thread finish before releasing.
        acquire = asyncio.create_task(asyncio.to_thread(limits.acquire, actor.on_behalf_of.id))
        try:
            slot = await asyncio.shield(acquire)
        except asyncio.CancelledError:
            slot = await acquire
            raise
        body = {
            "provider": settings["provider"],
            "max_tokens": 16,
            "tools": [],
            "messages": [
                {
                    "role": "system",
                    "content": "Choose one notable call observation for a short operator report. Return its number only.",
                },
                {"role": "user", "content": "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))},
            ],
        }
        async with asyncio.timeout(6):
            response = runtime._Completion.model_validate(await runtime._complete(body))
        pick = (response.message.content or "").strip()
        if (
            response.provider == settings["provider"]
            and not response.message.tool_calls
            and pick in {str(i) for i in range(1, len(lines) + 1)}
        ):
            return lines[int(pick) - 1]
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        runtime.Limited,
        runtime.CompletionUnavailable,
        runtime.AdminStateError,
        httpx.HTTPError,
        TimeoutError,
    ):
        return None
    finally:
        if slot is not None:
            await runtime._release(limits, slot)
