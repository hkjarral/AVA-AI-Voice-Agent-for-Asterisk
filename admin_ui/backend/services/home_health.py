"""Read the last five stage outcomes for each active, publicly identifiable agent."""
from contextlib import closing
from datetime import timedelta
import os
from pathlib import Path
import sqlite3

from services.agent_writes import _agent_reader
from services.viewer_projection import display_id
from src.core.call_history import ordinary_call_predicate
from src.core.call_stages import compute_stages

# Five indexed seeks per agent are unnecessary: one bounded subquery returns
# all five IDs. A batch uses one SQL statement, even for many agent rows.
_FIELDS = ("call_id", "start_time", "provider_name", "context_name", "outcome", "diagnostics_snapshot")


def _outcome(row):
    record = dict(row)
    stages = compute_stages(record)
    if any(s.status == "failed" for s in stages) or record.get("outcome") in {"error", "failed", "abandoned", "no_input_timeout"}:
        return "failed"
    if record.get("outcome") in {"completed", "transferred"}:
        return "ok"
    return "unknown"


def agent_health(*, after="", limit=None, require_observed_sources=False):
    with _agent_reader() as db:
        if db is None:
            if require_observed_sources:
                raise FileNotFoundError("Agent roster unavailable")
            return {}
        db.create_function("public_slug", 1, lambda value: display_id(value,None), deterministic=True)
        query = "SELECT slug FROM agents WHERE is_active=1 AND slug>? AND public_slug(slug) IS NOT NULL ORDER BY slug"
        rows = db.execute(query,(after,)) if limit is None else db.execute(query+" LIMIT ?",(after,limit))
        slugs = [r[0] for r in rows]
    result = {slug: {"calls": 0, "failed": 0, "unknown": 0, "outcomes": []} for slug in slugs}
    if not result:
        return result
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    try:
        path.stat()
    except FileNotFoundError:
        if require_observed_sources:
            raise
        return result
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        columns = {r[1] for r in db.execute("PRAGMA table_info(call_records)")}
        if not {"id", "context_name", "start_time", "outcome"} <= columns:
            raise sqlite3.DatabaseError("Call history schema unavailable")
        fields = ", ".join(f"c.{f}" if f in columns else f"NULL AS {f}" for f in _FIELDS)
        for offset in range(0, len(slugs), 128):
            batch = slugs[offset:offset+128]
            values = ",".join("(?)" for _ in batch)
            cursor = db.execute(f"""WITH agents(slug) AS (VALUES {values})
                SELECT {fields} FROM agents CROSS JOIN call_records c
                WHERE c.id IN (SELECT h.id FROM call_records h WHERE h.context_name=agents.slug
                      ORDER BY julianday(h.start_time) DESC, h.id DESC LIMIT 5)
                ORDER BY c.context_name, julianday(c.start_time) DESC, c.id DESC""", batch)
            for row in cursor:
                group = result[row["context_name"]]
                outcome = _outcome(row)
                group["calls"] += 1
                group["outcomes"].append(outcome)
                if outcome in ("failed", "unknown"):
                    group[outcome] += 1
    return result

def trends(end):
    """Six four-hour buckets over a half-open UTC day, with bounded indexed candidates for offset timestamps."""
    start = end - timedelta(hours=24)
    buckets = [{"calls":0,"successful":0} for _ in range(6)]
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    try:
        path.stat()
    except FileNotFoundError:
        return buckets
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        rows = db.execute(f"""SELECT (unixepoch(start_time)-?)/14400 AS slot, count(*),
                 sum(CASE WHEN outcome IN ('completed','transferred') THEN 1 ELSE 0 END)
                 FROM call_records WHERE {ordinary_call_predicate(db)} AND start_time>=? AND start_time<?
                 AND julianday(start_time)>=julianday(?) AND julianday(start_time)<julianday(?)
                 GROUP BY slot""", (int(start.timestamp()),(start-timedelta(days=1)).date().isoformat(),
                                    (end+timedelta(days=2)).date().isoformat(),start.isoformat(),end.isoformat()))
        for slot,total,successful in rows:
            buckets[min(5,max(0,slot))]={"calls":total,"successful":successful}
    return buckets
