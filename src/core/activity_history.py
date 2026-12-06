"""Prospective ordinary SAVE-receipt counts, transactionally captured in SQLite.

This measures saved records, not arrivals, active calls or carrier traffic.
Retained historical rows are never backfilled. No caller/record identifier is
copied into the aggregate tables. Trigger/schema or dataset discontinuity earns
coverage again from the repair instant. Administrative in-place database edits
outside the supported writer/restore boundary are not a source of coverage.
"""

from contextlib import closing
from dataclasses import dataclass
import math
from pathlib import Path
import secrets
import sqlite3
import stat
import time

RETENTION = 35 * 86400
MAX_BUCKETS = 35 * 1440 + 1
CLOCK = "CAST(strftime('%s','now') AS INTEGER)"
TRIGGERS = {
    "activity_saved_insert": f"""CREATE TRIGGER activity_saved_insert AFTER INSERT ON call_records
    WHEN NEW.routing_method IS NOT 'system_phone'
    BEGIN
      UPDATE activity_saved_meta SET coverage_since=MAX(coverage_since,last_clock)
        WHERE {CLOCK}<last_clock;
      UPDATE activity_saved_meta SET last_clock=MAX(last_clock,{CLOCK});
      UPDATE call_records SET activity_saved_at={CLOCK},
        activity_saved_epoch=(SELECT dataset FROM activity_saved_meta WHERE id=1) WHERE id=NEW.id;
      INSERT INTO activity_saved_counts(minute,n,valid)
        SELECT ({CLOCK}/60)*60,1,1
        WHERE (SELECT count(*) FROM call_records WHERE call_id=NEW.call_id)=1
        ON CONFLICT(minute) DO UPDATE SET n=MIN(100001,n+1);
      DELETE FROM activity_saved_counts WHERE minute<{CLOCK}-{RETENTION};
    END""",
    "activity_saved_delete": f"""CREATE TRIGGER activity_saved_delete AFTER DELETE ON call_records
    WHEN OLD.activity_saved_epoch=(SELECT dataset FROM activity_saved_meta WHERE id=1)
      AND OLD.activity_saved_at>={CLOCK}-{RETENTION}
    BEGIN
      INSERT INTO activity_saved_counts(minute,n,valid) VALUES((OLD.activity_saved_at/60)*60,0,0)
        ON CONFLICT(minute) DO UPDATE SET valid=0;
    END""",
    "activity_saved_rewrite": f"""CREATE TRIGGER activity_saved_rewrite
    AFTER UPDATE OF call_id,routing_method ON call_records
    WHEN OLD.activity_saved_epoch=(SELECT dataset FROM activity_saved_meta WHERE id=1)
      AND (NEW.call_id IS NOT OLD.call_id OR NEW.routing_method IS NOT OLD.routing_method)
      AND OLD.activity_saved_at>={CLOCK}-{RETENTION}
    BEGIN
      INSERT INTO activity_saved_counts(minute,n,valid) VALUES((OLD.activity_saved_at/60)*60,0,0)
        ON CONFLICT(minute) DO UPDATE SET valid=0;
    END""",
}


@dataclass(frozen=True)
class Bucket:
    start: int
    count: int
    valid: bool


@dataclass(frozen=True)
class Snapshot:
    observed_at: float
    known: bool = False
    dataset: str = ""
    coverage_since: float | None = None
    buckets: tuple[Bucket, ...] = ()


def _file(path):
    path = Path(path)
    if path.is_symlink():
        raise OSError("nonregular source")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("nonregular source")
    return f"{info.st_dev}:{info.st_ino}"


def _cookie(db):
    return db.execute("PRAGMA schema_version").fetchone()[0]


def _triggers(db):
    return {
        r[0]: r[1]
        for r in db.execute(
            "SELECT CASE WHEN length(name)<=64 THEN name END,CASE WHEN length(sql)<=8192 THEN sql END FROM sqlite_schema WHERE type='trigger' AND name LIKE 'activity_saved_%' LIMIT 4"
        )
    }


def ensure(db, path):
    """Caller holds a write transaction; no backfill or commits here."""
    binding = _file(path)
    clock = db.execute("SELECT " + CLOCK).fetchone()[0]
    if type(clock) is not int or clock < 0:
        raise ValueError("invalid receipt clock")
    columns = {row[1] for row in db.execute("PRAGMA table_info(call_records)")}
    if not {"id", "call_id", "routing_method"} <= columns:
        raise ValueError("unsupported ordinary history")
    db.execute(
        """CREATE TABLE IF NOT EXISTS activity_saved_meta(
        id INTEGER PRIMARY KEY CHECK(id=1),dataset TEXT NOT NULL,binding TEXT NOT NULL,
        coverage_since INTEGER NOT NULL,last_clock INTEGER NOT NULL,cookie INTEGER NOT NULL)"""
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS activity_saved_counts(
        minute INTEGER PRIMARY KEY,n INTEGER NOT NULL CHECK(n>=0),valid INTEGER NOT NULL CHECK(valid IN (0,1)))"""
    )
    for column, definition in (
        ("activity_saved_at", "INTEGER"),
        ("activity_saved_epoch", "TEXT"),
    ):
        if column not in columns:
            db.execute(f"ALTER TABLE call_records ADD COLUMN {column} {definition}")
    prior = db.execute(
        "SELECT binding,cookie FROM activity_saved_meta WHERE id=1"
    ).fetchone()
    intact = (
        prior is not None
        and prior[0] == binding
        and prior[1] == _cookie(db)
        and _triggers(db) == TRIGGERS
    )
    if intact:
        return
    for name in TRIGGERS:
        db.execute("DROP TRIGGER IF EXISTS " + name)
    db.execute("DELETE FROM activity_saved_counts")
    db.execute("DELETE FROM activity_saved_meta")
    dataset = "".join(chr(97 + int(c, 16)) for c in secrets.token_hex(16))
    db.execute(
        "INSERT INTO activity_saved_meta VALUES(1,?,?,?,?,0)",
        (dataset, binding, clock, clock),
    )
    for sql in TRIGGERS.values():
        db.execute(sql)
    db.execute("UPDATE activity_saved_meta SET cookie=? WHERE id=1", (_cookie(db),))


def migrate(db):
    path = next(
        row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"
    )
    ensure(db, path)


def repair(db, path):
    """Optional observer failures must not prevent ordinary history writes."""
    db.execute("SAVEPOINT repair_activity")
    try:
        ensure(db, path)
    except (sqlite3.Error, OSError, ValueError):
        db.execute("ROLLBACK TO repair_activity")
        for name in TRIGGERS:
            db.execute("DROP TRIGGER IF EXISTS " + name)
    finally:
        db.execute("RELEASE repair_activity")


def read(path, *, now):
    """Bounded cached aggregate read, without schema creation or identifiers."""
    empty = Snapshot(observed_at=now)
    if not isinstance(now, (int, float)) or not math.isfinite(now) or now < 0:
        raise ValueError("invalid observation clock")
    try:
        path = Path(path)
        binding = _file(path)
        with closing(
            sqlite3.connect(
                path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.15
            )
        ) as db:
            db.execute("PRAGMA query_only=ON")
            deadline = time.monotonic() + 0.3
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            db.execute("BEGIN")
            if not db.execute(
                "SELECT 1 FROM schema_migrations WHERE version=14"
            ).fetchone():
                return empty
            row = db.execute(
                "SELECT dataset,binding,coverage_since,last_clock,cookie FROM activity_saved_meta WHERE id=1"
            ).fetchone()
            if (
                row is None
                or row[1] != binding
                or row[4] != _cookie(db)
                or _triggers(db) != TRIGGERS
                or now < row[3]
                or row[2] > now
            ):
                return empty
            if (
                not isinstance(row[0], str)
                or len(row[0]) != 32
                or any(c not in "abcdefghijklmnop" for c in row[0])
            ):
                return empty
            retained_since = math.ceil((now - RETENTION) / 60) * 60
            since = max(row[2], retained_since)
            rows = db.execute(
                "SELECT minute,n,valid FROM activity_saved_counts WHERE minute>=? ORDER BY minute LIMIT ?",
                (retained_since - 60, MAX_BUCKETS + 1),
            ).fetchall()
            if len(rows) > MAX_BUCKETS or _file(path) != binding:
                return empty
            if any(
                type(a) is not int
                or a % 60
                or type(n) is not int
                or not 0 <= n <= 100001
                or valid not in (0, 1)
                for a, n, valid in rows
            ):
                return empty
            return Snapshot(
                now,
                True,
                row[0],
                since,
                tuple(Bucket(a, n, bool(valid)) for a, n, valid in rows),
            )
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return empty


def count(snapshot, start, end):
    """Complete closed minute-aligned receipt interval, or unknown."""
    if (
        not snapshot.known
        or snapshot.coverage_since is None
        or not all(
            isinstance(x, (int, float)) and math.isfinite(x) and x >= 0
            for x in (start, end)
        )
        or start % 60
        or end % 60
        or not snapshot.coverage_since <= start < end <= snapshot.observed_at
    ):
        return None
    rows = [b for b in snapshot.buckets if start <= b.start < end]
    if any(not b.valid for b in rows):
        return None
    total = sum(b.count for b in rows)
    return total if total <= 100000 else None
