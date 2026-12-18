"""Durable journal for caller-approved memory notes; it decides what may be recalled."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from contextlib import contextmanager
from pathlib import Path
import secrets
import sqlite3

LIVE_STATES = ("save_pending", "saving", "active")
WITHDRAWN_STATES = ("withdrawn", "erased")


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class CallerMemoryStore:
    def __init__(self, db_path: str | Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        os.chmod(self.path, 0o600)
        with self.transaction() as db:
            for statement in (
                "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS proposals(id TEXT PRIMARY KEY, call_id TEXT NOT NULL, epoch INTEGER NOT NULL,"
                " owner TEXT NOT NULL, text TEXT, digest TEXT NOT NULL, after_turn INTEGER NOT NULL,"
                " state TEXT NOT NULL, note_id TEXT, expires REAL NOT NULL, replaces TEXT)",
                "CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, owner TEXT NOT NULL, digest TEXT NOT NULL, text TEXT,"
                " state TEXT NOT NULL, due REAL NOT NULL, lease REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,"
                " sent INTEGER NOT NULL DEFAULT 0, unknown_until REAL NOT NULL DEFAULT 0)",
                f"CREATE UNIQUE INDEX IF NOT EXISTS notes_live ON notes(owner, digest) WHERE state IN {LIVE_STATES}",
                "CREATE TABLE IF NOT EXISTS receipts(note_id TEXT NOT NULL, proposal_id TEXT NOT NULL UNIQUE, call_id TEXT NOT NULL,"
                " epoch INTEGER NOT NULL, owner TEXT NOT NULL, turn_id TEXT NOT NULL, digest TEXT NOT NULL, created REAL NOT NULL)",
                "CREATE TABLE IF NOT EXISTS attempts(key TEXT PRIMARY KEY, failures INTEGER NOT NULL, locked_until REAL NOT NULL)",
            ):
                db.execute(statement)
            db.execute("INSERT OR IGNORE INTO meta VALUES('owner_secret', ?)", (secrets.token_hex(32),))
            self._secret = bytes.fromhex(db.execute("SELECT value FROM meta WHERE key='owner_secret'").fetchone()[0])

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    def owner(self, tenant: str, customer_id: str) -> str:
        payload = json.dumps([tenant, customer_id], separators=(",", ":")).encode()
        return hmac.new(self._secret, payload, hashlib.sha256).hexdigest()

    def reserve_attempt(self, keys: tuple[str, ...], now: float, limit: int, lockout: float) -> bool:
        with self.transaction() as db:
            rows = {key: db.execute("SELECT * FROM attempts WHERE key=?", (key,)).fetchone() for key in keys}
            if any(row and row["locked_until"] > now for row in rows.values()):
                return False
            for key, row in rows.items():
                failures = 1 if row is None or row["locked_until"] else row["failures"] + 1
                db.execute("INSERT OR REPLACE INTO attempts VALUES(?,?,?)", (key, failures, now + lockout if failures >= limit else 0))
            return True

    def release_attempt(self, keys: tuple[str, ...], *, verified: bool) -> None:
        with self.transaction() as db:
            for key in keys:
                if verified:
                    db.execute("DELETE FROM attempts WHERE key=?", (key,))
                else:
                    db.execute("UPDATE attempts SET failures=max(0, failures-1), locked_until=0 WHERE key=?", (key,))

    def propose(self, call_id: str, epoch: int, owner: str, text: str, after_turn: int, expires: float, replaces: str | None) -> str:
        proposal_id = "proposal_" + secrets.token_hex(16)
        with self.transaction() as db:
            db.execute("UPDATE proposals SET state='superseded', text=NULL WHERE call_id=? AND state='open'", (call_id,))
            db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?,?,'open',NULL,?,?)",
                       (proposal_id, call_id, epoch, owner, text, text_digest(text), after_turn, expires, replaces))
        return proposal_id

    def proposal(self, proposal_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            return dict(row) if row else None

    def close_proposal(self, proposal_id: str, state: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE proposals SET state=?, text=NULL WHERE id=? AND state='open'", (state, proposal_id))

    def approve(self, proposal_id: str, turn_id: str, now: float) -> str | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            if row["state"] == "approved":
                return row["note_id"]
            if row["state"] != "open":
                return None
            live = db.execute(f"SELECT id FROM notes WHERE owner=? AND digest=? AND state IN {LIVE_STATES}",
                              (row["owner"], row["digest"])).fetchone()
            note_id = live["id"] if live else "note_" + secrets.token_hex(16)
            if not live:
                db.execute("INSERT INTO notes(id, owner, digest, text, state, due) VALUES(?,?,?,?,'save_pending',?)",
                           (note_id, row["owner"], row["digest"], row["text"], now))
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?,?,?)",
                       (note_id, proposal_id, row["call_id"], row["epoch"], row["owner"], turn_id, row["digest"], now))
            db.execute("UPDATE proposals SET state='approved', note_id=?, text=NULL WHERE id=?", (note_id, proposal_id))
            if row["replaces"] and row["replaces"] != note_id:
                self._withdraw(db, row["owner"], row["replaces"], now)
            return note_id

    def note(self, note_id: str) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
            return dict(row) if row else None

    def recallable(self, owner: str) -> dict[str, str]:
        with self.transaction() as db:
            return dict(db.execute("SELECT id, digest FROM notes WHERE owner=? AND state='active'", (owner,)).fetchall())

    def claim(self, note_id: str, states: tuple[str, ...], now: float, lease: float, horizon: float = 0) -> dict | None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
            if row is None or row["state"] not in states or row["due"] > now or row["lease"] > now:
                return None
            saving = row["state"] in ("save_pending", "saving")
            db.execute("UPDATE notes SET state=?, lease=?, attempts=attempts+1, sent=max(sent, ?), unknown_until=max(unknown_until, ?) WHERE id=?",
                       ("saving" if saving else row["state"], now + lease, int(saving), now + horizon if saving else 0, note_id))
            return dict(row)

    def finish_save(self, claimed: dict, outcome: str, now: float, retry_at: float, max_attempts: int) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (claimed["id"],)).fetchone()
            if outcome != "unknown":
                db.execute("UPDATE notes SET unknown_until=? WHERE id=?", (claimed["unknown_until"], claimed["id"]))
            if row["state"] != "saving":
                db.execute("UPDATE notes SET due=min(due, ?) WHERE id=? AND state='withdrawn'", (now, claimed["id"]))
            elif outcome == "saved":
                db.execute("UPDATE notes SET state='active', text=NULL, lease=0, attempts=0 WHERE id=?", (claimed["id"],))
            elif outcome == "rejected" or row["attempts"] >= max_attempts:
                db.execute("UPDATE notes SET state='withdrawn', text=NULL, lease=0, attempts=0, due=? WHERE id=?", (now, claimed["id"]))
            else:
                db.execute("UPDATE notes SET state='save_pending', lease=0, due=? WHERE id=?", (retry_at, claimed["id"]))

    def withdraw(self, owner: str, note_id: str, now: float) -> bool:
        with self.transaction() as db:
            return self._withdraw(db, owner, note_id, now)

    @staticmethod
    def _withdraw(db, owner: str, note_id: str, now: float) -> bool:
        row = db.execute("SELECT * FROM notes WHERE id=? AND owner=?", (note_id, owner)).fetchone()
        if row is None:
            return False
        if row["state"] in LIVE_STATES:
            db.execute("UPDATE notes SET state=?, text=NULL, lease=0, attempts=0, due=? WHERE id=?",
                       ("withdrawn" if row["sent"] else "erased", now, note_id))
        return True

    def finish_delete(self, note_id: str, absent: bool, now: float, retry_at: float) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
            if absent and row["unknown_until"] <= now:
                db.execute("UPDATE notes SET state='erased', lease=0 WHERE id=?", (note_id,))
            else:
                db.execute("UPDATE notes SET lease=0, due=? WHERE id=?", (max(retry_at, row["unknown_until"]) if absent else retry_at, note_id))

    def reopen_delete(self, owner: str, note_ids: list[str], now: float) -> None:
        with self.transaction() as db:
            for note_id in note_ids:
                db.execute("UPDATE notes SET state='withdrawn', lease=0, due=? WHERE id=? AND owner=? AND state='erased'", (now, note_id, owner))

    def due(self, now: float) -> list[tuple[str, str]]:
        with self.transaction() as db:
            rows = db.execute("SELECT id, state FROM notes WHERE state IN ('save_pending','saving','withdrawn') AND due<=? AND lease<=? ORDER BY due",
                              (now, now)).fetchall()
            return [(row["id"], row["state"]) for row in rows]
