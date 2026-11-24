"""Sliding-window ask quotas and short-lived slots shared by all Admin workers."""
import os
import sqlite3
import time
from contextlib import closing
from uuid import uuid4


USAGE_DB = "assistant-usage.db"
CREATE_ASKS = """CREATE TABLE IF NOT EXISTS asks (
    slot TEXT PRIMARY KEY, account TEXT NOT NULL, started REAL NOT NULL, active INTEGER NOT NULL)"""


class Limited(Exception):
    pass


class AskLimits:
    def __init__(self, path=None, *, clock=time.time, per_user=20, in_flight=4, user_in_flight=2):
        from services.accounts import account_db_path
        self.path = path or account_db_path().with_name(USAGE_DB)
        self.clock = clock
        self.per_user = per_user
        self.in_flight = in_flight
        self.user_in_flight = user_in_flight

    def acquire(self, user):
        now, slot = self.clock(), uuid4().hex
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(CREATE_ASKS)
            db.execute("DELETE FROM asks WHERE started<=?", (now-600,))
            db.execute("UPDATE asks SET active=0 WHERE active=1 AND started<=?", (now-300,))
            recent, active = db.execute("SELECT COUNT(*),COALESCE(SUM(active),0) FROM asks WHERE account=?", (user,)).fetchone()
            total = db.execute("SELECT COUNT(*) FROM asks WHERE active=1").fetchone()[0]
            if recent >= self.per_user or total >= self.in_flight or active >= self.user_in_flight:
                raise Limited
            db.execute("INSERT INTO asks VALUES(?,?,?,1)", (slot, user, now))
        return slot

    def release(self, slot):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("UPDATE asks SET active=0 WHERE slot=?", (slot,))
