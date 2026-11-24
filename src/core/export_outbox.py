"""Local SQLite export keys and resumable reconciliation. Never contacts a remote store."""

import json
import math
import sqlite3
import time
from datetime import datetime, timedelta, timezone


PAGE_SIZE = 200


def _create_queue(db):
    db.execute("""CREATE TABLE IF NOT EXISTS export_outbox (
        call_id TEXT NOT NULL, record_version INTEGER NOT NULL, enqueued_at REAL NOT NULL,
        PRIMARY KEY (call_id, record_version)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_export_queue_age ON export_outbox(enqueued_at)")
    # An ordinary ACK first clears pending for that exact version. Any other
    # removal of the newest undelivered key is a recoverable queue gap.
    db.execute("""CREATE TRIGGER IF NOT EXISTS export_missing_key AFTER DELETE ON export_outbox
        WHEN EXISTS (SELECT 1 FROM export_keys
                     WHERE call_id=OLD.call_id AND record_version=OLD.record_version AND pending=1 AND deferred=0)
        BEGIN
            UPDATE export_keys SET deferred=2 WHERE call_id=OLD.call_id;
            INSERT OR REPLACE INTO export_state(key,value)
            VALUES ('last_gap_at', (julianday('now')-2440587.5)*86400.0);
            INSERT INTO export_state(key,value)
                SELECT 'gap_since_ts', CAST(strftime('%s',started_at) AS INTEGER)-1 FROM export_keys
                WHERE call_id=OLD.call_id
                ON CONFLICT(key) DO UPDATE SET value=MIN(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER));
            INSERT INTO export_state(key,value)
                SELECT 'gap_until_ts', CAST(strftime('%s',started_at) AS INTEGER)+1 FROM export_keys
                WHERE call_id=OLD.call_id
                ON CONFLICT(key) DO UPDATE SET value=MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER));
        END""")


def migrate_export(db):
    db.execute("CREATE TABLE IF NOT EXISTS export_state (key TEXT PRIMARY KEY, value TEXT)")
    # Keep only keys, versions and timestamps after delivery. They identify
    # deletions made by stopped, disabled or older writers and recover lost queue entries.
    db.execute("""CREATE TABLE IF NOT EXISTS export_keys (
        call_id TEXT PRIMARY KEY, record_version INTEGER NOT NULL, started_at TEXT NOT NULL,
        deleted_at REAL, pending INTEGER NOT NULL DEFAULT 1, deferred INTEGER NOT NULL DEFAULT 0
    )""")
    _create_queue(db)
    db.execute("CREATE INDEX IF NOT EXISTS idx_export_deferred ON export_keys(call_id) WHERE pending=1 AND deferred!=0")
    db.execute("CREATE INDEX IF NOT EXISTS idx_export_range ON call_records(start_time,call_id)")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_export_erased_range ON export_keys(started_at,call_id)
                  WHERE deleted_at IS NOT NULL""")
    db.execute("""CREATE TABLE IF NOT EXISTS export_reconcile (
        job TEXT PRIMARY KEY, since_ts REAL, until_ts REAL, cursor TEXT
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS export_track_version AFTER UPDATE OF record_version ON call_records
        WHEN NEW.record_version > OLD.record_version
        BEGIN
            UPDATE export_keys SET record_version=NEW.record_version, pending=1, deferred=1
            WHERE call_id=NEW.call_id AND deleted_at IS NULL;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS export_track_deletion AFTER DELETE ON call_records
        WHEN NOT EXISTS (SELECT 1 FROM call_records WHERE call_id=OLD.call_id)
        BEGIN
            UPDATE export_keys SET record_version=MAX(record_version, OLD.record_version)+1,
                deleted_at=(julianday('now')-2440587.5)*86400.0, pending=1, deferred=1
            WHERE call_id=OLD.call_id AND deleted_at IS NULL;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS export_preserve_deletion BEFORE INSERT ON call_records
        WHEN EXISTS (SELECT 1 FROM export_keys WHERE call_id=NEW.call_id AND deleted_at IS NOT NULL)
        BEGIN SELECT RAISE(IGNORE); END""")


def write_state(db, key, value):
    db.execute("INSERT OR REPLACE INTO export_state(key,value) VALUES (?,?)", (key, json.dumps(value)))


def migrate_source_tracking(db):
    # The sequence follows commits, irrespective of start time, rowid reuse,
    # or an older writer that does not know about the outbox. Only indexed
    # rows changed during an enabled interval enter the background scan.
    if "export_source_seq" not in {row[1] for row in db.execute("PRAGMA table_info(call_records)")}:
        db.execute("ALTER TABLE call_records ADD COLUMN export_source_seq INTEGER")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_export_source_seq ON call_records(export_source_seq)
                  WHERE export_source_seq IS NOT NULL""")
    db.executemany("INSERT OR IGNORE INTO export_state(key,value) VALUES (?,'0')",
                   [("source_latest",), ("source_cursor",)])
    for name, event, condition in (
        ("insert", "INSERT", "1"),
        ("version", "UPDATE OF record_version", "NEW.record_version > OLD.record_version"),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS export_source_{name} AFTER {event} ON call_records
            WHEN {condition} AND (SELECT value FROM export_state WHERE key='source_capture')='true'
            BEGIN
                UPDATE export_state SET value=CAST(value AS INTEGER)+1 WHERE key='source_latest';
                UPDATE call_records SET export_source_seq=(SELECT CAST(value AS INTEGER) FROM export_state
                    WHERE key='source_latest') WHERE rowid=NEW.rowid;
            END""")


def configure_source_tracking(db, enabled):
    mode = db.execute("SELECT value FROM export_state WHERE key='source_capture'").fetchone()
    if mode is None or json.loads(mode[0]) != enabled:
        write_state(db, "source_capture", enabled)


def _record_source_gap(db, stamps):
    if not stamps:
        return
    previous = dict(db.execute(
        "SELECT key,value FROM export_state WHERE key IN ('gap_since_ts','gap_until_ts')"
    ))
    write_state(db, "last_gap_at", time.time())
    write_state(db, "gap_since_ts", min(min(stamps) - 1, float(previous.get("gap_since_ts", math.inf))))
    write_state(db, "gap_until_ts", max(max(stamps) + 1, float(previous.get("gap_until_ts", -math.inf))))


def _reconcile_source_page(db):
    """Compare one indexed page of committed source changes with delivery state."""
    watermarks = dict(db.execute("SELECT key,value FROM export_state WHERE key IN ('source_latest','source_cursor')"))
    cursor = int(watermarks["source_cursor"])
    latest = int(watermarks["source_latest"])
    if cursor == latest:
        return cursor
    rows = db.execute("""SELECT c.export_source_seq,c.call_id,c.record_version,c.start_time,
                                 k.record_version,k.pending,k.deleted_at,q.call_id
        FROM call_records c LEFT JOIN export_keys k ON k.call_id=c.call_id
        LEFT JOIN export_outbox q ON q.call_id=c.call_id AND q.record_version=c.record_version
        WHERE c.export_source_seq>? ORDER BY c.export_source_seq LIMIT ?""", (cursor, PAGE_SIZE)).fetchall()
    gaps = []
    for _, call_id, version, stamp, tracked_version, pending, deleted_at, queued in rows:
        if deleted_at is not None or tracked_version is not None and (
                tracked_version > version or tracked_version == version and (not pending or queued is not None)):
            continue
        db.execute("""INSERT INTO export_keys(call_id,record_version,started_at) VALUES(?,?,?)
                      ON CONFLICT(call_id) DO UPDATE SET record_version=excluded.record_version,
                      started_at=excluded.started_at WHERE export_keys.record_version<=excluded.record_version""",
                   (call_id, version, stamp))
        enqueue_export(db, call_id, version)
        observed = datetime.fromisoformat(stamp)
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=timezone.utc)
        gaps.append(observed.timestamp())
    _record_source_gap(db, gaps)
    # Superseded sequences can disappear when rows are updated or deleted.
    # Advance through those holes too, alongside the repaired keys/versions.
    cursor = rows[-1][0] if len(rows) == PAGE_SIZE else latest
    write_state(db, "source_cursor", cursor)
    return cursor


def restore_queue(db):
    _create_queue(db)
    db.execute("UPDATE export_keys SET deferred=2 WHERE pending=1 AND deferred=0")
    first, last = db.execute("""SELECT MIN(CAST(strftime('%s',started_at) AS INTEGER)),
                                       MAX(CAST(strftime('%s',started_at) AS INTEGER))
                                FROM export_keys WHERE pending=1""").fetchone()
    write_state(db, "last_gap_at", time.time())
    if first is not None:
        previous = {k: json.loads(v) for k, v in db.execute(
            "SELECT key,value FROM export_state WHERE key IN ('gap_since_ts','gap_until_ts')"
        )}
        write_state(db, "gap_since_ts", min(first - 1, previous.get("gap_since_ts", first - 1)))
        write_state(db, "gap_until_ts", max(last + 1, previous.get("gap_until_ts", last + 1)))


def track_live(db, call_id):
    db.execute("""INSERT OR IGNORE INTO export_keys(call_id, record_version, started_at)
                  SELECT call_id, record_version, start_time FROM call_records WHERE call_id=?""", (call_id,))


def enqueue_export(db: sqlite3.Connection, call_id: str, record_version: int) -> int:
    """Enqueue this key within its caller's transaction; never persist payload data."""
    track_live(db, call_id)
    sql = "INSERT OR IGNORE INTO export_outbox(call_id,record_version,enqueued_at) VALUES (?,?,?)"
    args = (call_id, record_version, time.time())
    try:
        count = db.execute(sql, args).rowcount
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: export_outbox":
            raise
        restore_queue(db)
        count = db.execute(sql, args).rowcount
    db.execute("UPDATE export_keys SET pending=1,deferred=0 WHERE call_id=? AND record_version=?",
               (call_id, record_version))
    return count


def enqueue_live(db, call_id):
    version = db.execute("SELECT MAX(record_version) FROM call_records WHERE call_id=?", (call_id,)).fetchone()[0]
    if version is not None:
        enqueue_export(db, call_id, version)


def enqueue_deleted(db, rows):
    for row in rows:
        key = db.execute("SELECT record_version FROM export_keys WHERE call_id=? AND deleted_at IS NOT NULL",
                         (row[0],)).fetchone()
        if key:
            enqueue_export(db, row[0], key[0])


def claim(db, limit):
    if limit <= 0:
        return []
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='export_outbox'").fetchone():
        restore_queue(db)
    cursor = _reconcile_source_page(db)
    # Leave later source changes for their own page so their missing queue
    # entries are reported before an ordinary deferred refill can cover them.
    missing = db.execute("""SELECT call_id,record_version FROM export_keys
        WHERE pending=1 AND deferred!=0 AND NOT EXISTS (
            SELECT 1 FROM call_records c WHERE c.call_id=export_keys.call_id AND c.export_source_seq>?
        ) ORDER BY call_id LIMIT ?""", (cursor, limit)).fetchall()
    for call_id, version in missing:
        enqueue_export(db, call_id, version)
    return [tuple(row) for row in db.execute(
        "SELECT call_id,record_version FROM export_outbox ORDER BY enqueued_at,rowid LIMIT ?", (limit,)
    )]


def ack(db, items):
    for call_id, version in items:
        db.execute("""UPDATE export_keys SET pending=0,deferred=0 WHERE call_id=? AND record_version=?
                      AND EXISTS (SELECT 1 FROM export_outbox WHERE call_id=? AND record_version=?)""",
                   (call_id, version, call_id, version))
        db.execute("DELETE FROM export_outbox WHERE call_id=? AND record_version=?", (call_id, version))


def start_range(db, since_ts, until_ts):
    if not math.isfinite(since_ts) or not math.isfinite(until_ts) or since_ts >= until_ts:
        raise ValueError("A finite, increasing time range is required")
    # Reject unrepresentable timestamps before persisting an unresumable cursor.
    try:
        datetime.fromtimestamp(since_ts, timezone.utc)
        datetime.fromtimestamp(until_ts, timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("Range exceeds supported timestamps") from exc
    job = "range:" + json.dumps([float(since_ts), float(until_ts)])
    db.execute("INSERT OR IGNORE INTO export_reconcile(job,since_ts,until_ts) VALUES (?,?,?)",
               (job, since_ts, until_ts))
    return job


def start_policy(db, transcripts, numbers):
    allowed = {"omit", "mask", "include"}
    if transcripts not in allowed or numbers not in allowed:
        raise ValueError("Unsupported privacy setting")
    value = [transcripts, numbers]
    previous = db.execute("SELECT value FROM export_state WHERE key='policy'").fetchone()
    if not previous or json.loads(previous[0]) != value:
        write_state(db, "policy", value)
        if previous:
            db.execute("INSERT OR REPLACE INTO export_reconcile(job) VALUES ('policy')")
            initial_count = db.execute("SELECT COUNT(*) FROM export_keys WHERE deleted_at IS NULL").fetchone()[0]
            write_state(db, "privacy_reexport", {"enqueued": 0, "initial_count": initial_count, "scanning": True})
    return "policy"


def reconcile_page(db, job=None):
    """Commit the cursor alongside each page so restarts resume at the next key."""
    if job is None:
        state = db.execute("SELECT * FROM export_reconcile ORDER BY (job='policy') DESC, rowid LIMIT 1").fetchone()
    else:
        state = db.execute("SELECT * FROM export_reconcile WHERE job=?", (job,)).fetchone()
    if not state:
        return 0, True
    job, since, until, cursor = state
    if job == "policy":
        rows = db.execute("""SELECT call_id FROM export_keys
            WHERE call_id > ? AND deleted_at IS NULL ORDER BY call_id LIMIT ?""", (cursor or "", PAGE_SIZE)).fetchall()
        count = 0
        for (call_id,) in rows:
            db.execute("UPDATE call_records SET record_version=record_version+1 WHERE call_id=?", (call_id,))
            enqueue_live(db, call_id)
            count += 1
    else:
        # Historical writers accepted offset-aware and naive UTC timestamps.
        # Use both ordered range indexes to page through candidate timestamps,
        # then compare full microsecond UTC values without SQLite date rounding.
        minimum = datetime.min.replace(tzinfo=timezone.utc)
        maximum = datetime.max.replace(tzinfo=timezone.utc)
        since_date = datetime.fromtimestamp(since, timezone.utc)
        until_date = datetime.fromtimestamp(until, timezone.utc)
        start = (since_date - min(timedelta(days=1), since_date - minimum)).isoformat()
        end = (until_date + min(timedelta(days=1), maximum - until_date)).isoformat()
        last_date, last_id = json.loads(cursor) if cursor else ("", "")
        rows = db.execute("""SELECT call_id,record_version,stamp FROM (
            SELECT call_id,record_version,start_time AS stamp FROM call_records
            UNION ALL
            SELECT call_id,record_version,started_at AS stamp FROM export_keys WHERE deleted_at IS NOT NULL
        ) WHERE stamp>=? AND stamp<? AND (stamp,call_id)>(?,?) ORDER BY stamp,call_id LIMIT ?""",
                          (start, end, last_date, last_id, PAGE_SIZE)).fetchall()
        count = 0
        for call_id, version, stamp in rows:
            observed = datetime.fromisoformat(stamp)
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
            if since <= observed.timestamp() < until:
                count += enqueue_export(db, call_id, version)
    done = len(rows) < PAGE_SIZE
    if job == "policy":
        previous = db.execute("SELECT value FROM export_state WHERE key='privacy_reexport'").fetchone()
        progress = json.loads(previous[0]) if previous else {"enqueued": 0, "initial_count": None}
        progress["enqueued"] += count
        progress["scanning"] = not done
        write_state(db, "privacy_reexport", progress)
    if done:
        db.execute("DELETE FROM export_reconcile WHERE job=?", (job,))
    else:
        cursor = rows[-1][0] if job == "policy" else json.dumps([rows[-1][2], rows[-1][0]])
        db.execute("UPDATE export_reconcile SET cursor=? WHERE job=?", (cursor, job))
    return count, done
