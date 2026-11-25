"""Durable references to finished ordinary calls, in the order they were recorded."""

from dataclasses import dataclass
import sqlite3


@dataclass(frozen=True)
class FinishedCall:
    sequence: int
    record_id: str
    ended_at: str


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_feed_events (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT NOT NULL UNIQUE
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS queue_chat_call_feed_insert
        AFTER INSERT ON call_records
        WHEN NEW.end_time IS NOT NULL AND NEW.routing_method IS NOT 'system_phone'
        BEGIN
            INSERT OR IGNORE INTO chat_call_feed_events(record_id) VALUES(NEW.id);
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS remove_chat_call_feed_record
        AFTER DELETE ON call_records
        BEGIN
            DELETE FROM chat_call_feed_events WHERE record_id=OLD.id;
        END""")


def scan(db: sqlite3.Connection, *, after: int, limit: int, ended_after: str | None = None) -> list[FinishedCall]:
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Choose a non-negative feed cursor and a page size between 1 and 100.")
    rows = db.execute("""SELECT e.sequence, e.record_id, c.end_time
        FROM chat_call_feed_events e
        JOIN call_records c ON c.id=e.record_id
        WHERE e.sequence>? AND c.end_time IS NOT NULL AND c.routing_method IS NOT 'system_phone'
          AND (? IS NULL OR julianday(c.end_time) > julianday(?))
        ORDER BY e.sequence LIMIT ?""", (after, ended_after, ended_after, limit))
    return [FinishedCall(*row) for row in rows]
