"""Idempotent, non-identifying work items for recorded unanswered attempts.

Only the History writer and bounded scheduled reconciliation may create these.
A retained association is a tombstone if its note is deleted: retries never
recreate an operator-deleted task. Reading alerts never writes History.
"""

from datetime import datetime, timezone
import json
import re
from uuid import uuid4


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS transfer_followups(
        record_id TEXT NOT NULL REFERENCES call_records(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, attempt INTEGER NOT NULL, note_id TEXT NOT NULL UNIQUE,
        PRIMARY KEY(record_id,kind,attempt))""")
    db.execute(
        "CREATE TABLE IF NOT EXISTS transfer_followup_erased_records(record_id TEXT PRIMARY KEY)"
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS prune_transfer_followups AFTER DELETE ON call_records
        BEGIN INSERT OR IGNORE INTO transfer_followup_erased_records VALUES(OLD.id); DELETE FROM transfer_followups WHERE record_id=OLD.id; END"""
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS transfer_followup_cursor(singleton INTEGER PRIMARY KEY CHECK(singleton=1),position INTEGER NOT NULL)"
    )


def outcomes(value):
    if not isinstance(value, dict):
        return {}
    rows = value.get("observations", [value])
    if not isinstance(rows, list) or len(rows) > 400:
        return {}
    requested = set()
    terminal = {}
    contradictory = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, attempt = row.get("kind"), row.get("attempt")
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kind):
            continue
        if type(attempt) is not int or not 1 <= attempt <= 100:
            continue
        identity = kind, attempt
        if row.get("state") == "requested":
            requested.add(identity)
            continue
        elif row.get("state") == "answered" and row.get("source") == "asterisk":
            outcome = "answered"
        elif (
            kind == "attended_transfer"
            and identity in requested
            and row.get("state") == "failed"
            and row.get("outcome") == "unanswered"
            and row.get("source") in ("engine", "asterisk")
        ):
            outcome = "unanswered"
        else:
            continue
        if terminal.setdefault(identity, outcome) != outcome:
            contradictory.add(identity)
    # Contradictory terminal observations are unknown, never completion proof.
    return {identity: outcome for identity, outcome in terminal.items() if identity not in contradictory}


def capture(db, record_id):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='transfer_followups'"
    ).fetchone():
        return
    if db.execute(
        "SELECT 1 FROM transfer_followup_erased_records WHERE record_id=?", (record_id,)
    ).fetchone():
        return
    row = db.execute(
        """SELECT call_id,routing_method,start_time,end_time,
        CASE WHEN length(CAST(diagnostics_snapshot AS BLOB))<=65536 THEN diagnostics_snapshot END
        FROM call_records WHERE id=?""",
        (record_id,),
    ).fetchone()
    if (
        row
        and db.execute(
            "SELECT 1 FROM call_records WHERE call_id=? AND id!=? LIMIT 1",
            (row[0], record_id),
        ).fetchone()
    ):
        return
    if (
        not row
        or row[1] != "ai_agent"
        or not isinstance(row[0], str)
        or not 1 <= len(row[0]) <= 256
    ):
        return
    try:
        start, end = (
            datetime.fromisoformat(v.replace("Z", "+00:00")) for v in row[2:4]
        )
        if start.tzinfo is None or end.tzinfo is None or start > end:
            return
        raw = json.loads(row[4] or "{}")
        stages = raw.get("stage_events")
        if not isinstance(stages, dict) or stages.get("v") != 1:
            return
        items = outcomes(stages.get("transfer"))
    except (ValueError, TypeError, AttributeError, RecursionError):
        return
    stamp = datetime.now(timezone.utc).isoformat()
    for (kind, attempt), outcome in items.items():
        if outcome != "unanswered":
            continue
        note = uuid4().hex
        inserted = db.execute(
            "INSERT OR IGNORE INTO transfer_followups VALUES(?,?,?,?)",
            (record_id, kind, attempt, note),
        ).rowcount
        if inserted:
            db.execute(
                """INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,kind,origin)
                VALUES(?,?,'ava-transfer','AVA',?,1,0,?,?,1,'follow_up','agent')""",
                (
                    note,
                    record_id,
                    f"Review recorded unanswered transfer attempt {attempt}.",
                    stamp,
                    stamp,
                ),
            )


def reconcile(db, limit=100):
    """Advance a bounded legacy scan; caller owns the History write transaction."""
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='transfer_followup_cursor'"
    ).fetchone():
        return
    cursor = db.execute(
        "SELECT position FROM transfer_followup_cursor WHERE singleton=1"
    ).fetchone()
    position = cursor[0] if cursor else 0
    rows = db.execute(
        "SELECT rowid,id FROM call_records WHERE rowid>? ORDER BY rowid LIMIT ?",
        (position, min(100, max(1, limit))),
    ).fetchall()
    for _, record_id in rows:
        capture(db, record_id)
    if not rows:
        db.execute(
            "INSERT INTO transfer_followup_cursor VALUES(1,0) ON CONFLICT(singleton) DO UPDATE SET position=0"
        )
    if rows:
        db.execute(
            "INSERT INTO transfer_followup_cursor VALUES(1,?) ON CONFLICT(singleton) DO UPDATE SET position=excluded.position",
            (rows[-1][0],),
        )
