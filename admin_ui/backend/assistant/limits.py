"""Sliding-window ask quotas and short-lived slots shared by all Admin workers."""
import os
import sqlite3
import time
from contextlib import closing
from uuid import uuid4


USAGE_DB = "assistant-usage.db"
CREATE_ASKS = """CREATE TABLE IF NOT EXISTS asks (
    slot TEXT PRIMARY KEY, account TEXT NOT NULL, started REAL NOT NULL, active INTEGER NOT NULL)"""


CREATE_CHECKS = """CREATE TABLE IF NOT EXISTS model_checks (
    slot TEXT PRIMARY KEY, account TEXT NOT NULL, started REAL NOT NULL, heartbeat REAL NOT NULL, active INTEGER NOT NULL)"""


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

    def acquire(self, user, *, evaluation=False):
        now, slot = self.clock(), uuid4().hex
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(CREATE_ASKS)
            db.execute(CREATE_CHECKS)
            db.execute("UPDATE model_checks SET active=0 WHERE heartbeat<=?", (now-300,))
            db.execute("DELETE FROM model_checks WHERE active=0 AND started<=?", (now-600,))
            db.execute("DELETE FROM asks WHERE started<=?", (now-600,))
            db.execute("UPDATE asks SET active=0 WHERE active=1 AND started<=?", (now-300,))
            recent, active = db.execute("SELECT COUNT(*),COALESCE(SUM(active),0) FROM asks WHERE account=?", (user,)).fetchone()
            total = db.execute("SELECT COUNT(*) FROM asks WHERE active=1").fetchone()[0]
            all_checks, user_checks = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(account=?),0) FROM model_checks WHERE active=1", (user,)).fetchone()
            if total + all_checks >= self.in_flight or active + user_checks >= self.user_in_flight:
                raise Limited
            if evaluation:
                prior = db.execute("SELECT 1 FROM model_checks WHERE account=? AND started>? LIMIT 1",
                                   (user, now-600)).fetchone()
                if all_checks or prior:
                    raise Limited
                db.execute("INSERT INTO model_checks VALUES(?,?,?,?,1)", (slot, user, now, now))
                return slot
            if recent >= self.per_user:
                raise Limited
            db.execute("INSERT INTO asks VALUES(?,?,?,1)", (slot, user, now))
        return slot

    def refresh_check(self, slot):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            renewed = db.execute("UPDATE model_checks SET heartbeat=? WHERE slot=? AND active=1 AND heartbeat>?",
                                 (self.clock(), slot, self.clock()-300))
            if renewed.rowcount != 1:
                raise Limited

    def release(self, slot):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("UPDATE asks SET active=0 WHERE slot=?", (slot,))
            db.execute("UPDATE model_checks SET active=0 WHERE slot=?", (slot,))
