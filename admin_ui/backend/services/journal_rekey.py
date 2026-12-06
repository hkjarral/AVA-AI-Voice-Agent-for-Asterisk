"""Recover a lost private revision key without comparing data from different key epochs."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import stat

from src.core.revision_privacy import installation_key


REKEY_UNDO_REASON = "This revision predates the recovery of the journal key (digests re-keyed)."


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Invalid private journal state file")
    return True


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _pending(db):
    return _has_table(db, "journal_key_recovery") and db.execute(
        "SELECT 1 FROM journal_key_recovery WHERE id=1 AND pending=1").fetchone() is not None


def _contains_private_state(db):
    if not _has_table(db, "config_revisions"):
        return False
    if db.execute("SELECT 1 FROM config_revisions WHERE base_hash LIKE 'h1:%' OR new_hash LIKE 'h1:%' LIMIT 1").fetchone():
        return True
    return _has_table(db, "config_state") and bool(db.execute(
        "SELECT 1 FROM config_state WHERE hash LIKE 'h1:%' LIMIT 1").fetchone())


def contains_private_state(path):
    with closing(sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True)) as db:
        return _pending(db) or _contains_private_state(db)


def recover_journal_key(journal_path):
    path = Path(journal_path)
    if not _regular(path):
        return
    key_path = path.with_name("revision-state.key")
    uri = path.absolute().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        if _regular(key_path) and not _pending(db):
            return
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not _pending(db):
                if _regular(key_path) or not _has_table(db, "config_revisions"):
                    return
                # A fresh database or a pre-HMAC journal has no old private
                # digests to invalidate. Its normal schema upgrade creates the key.
                if not _contains_private_state(db):
                    return
                db.execute("""CREATE TABLE IF NOT EXISTS journal_key_recovery(
                    id INTEGER PRIMARY KEY CHECK(id=1), pending INTEGER NOT NULL, floor INTEGER NOT NULL)""")
                db.execute("INSERT OR REPLACE INTO journal_key_recovery VALUES (1,1,0)")
        # The intent is durable before publishing the replacement key. A second
        # process/restart can complete this operation after either phase.
        installation_key(path)
        # A previous process may have died between linking the key and syncing
        # its directory. Make that publication durable before clearing the intent.
        from services.admin_state_migration import _sync
        _sync(path.parent)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not _pending(db):
                return
            for table in ("config_state", "revision_checkpoints", "revision_list_guards"):
                if _has_table(db, table):
                    db.execute("DELETE FROM " + table)
            if _has_table(db, "observation_flags"):
                db.execute("DELETE FROM observation_flags WHERE name='agents'")
            db.execute("UPDATE config_revisions SET state='failed', fail_reason=? WHERE state='pending'",
                       ("unknown file state after journal digests were re-keyed",))
            row = db.execute("""INSERT INTO config_revisions(ts,actor_id,actor_type,target,summary,
                changes,inverse,base_hash,new_hash,has_secret_change,state)
                VALUES(?,'system','system','history','Digests re-keyed','[]','[]','','',0,'committed')""",
                (datetime.now(timezone.utc).isoformat(),))
            db.execute("UPDATE journal_key_recovery SET pending=0,floor=? WHERE id=1", (row.lastrowid,))


def historical_undo_blocked(store, rows):
    with store._connect() as db:
        if not _has_table(db, "journal_key_recovery"):
            return False
        state = db.execute("SELECT pending,floor FROM journal_key_recovery WHERE id=1").fetchone()
        return bool(state and (state[0] or any(row.rev < state[1] for row in rows)))
