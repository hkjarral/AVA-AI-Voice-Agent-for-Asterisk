"""Installation-wide chat approval policy and durable revision notifications."""

from contextlib import closing
import logging
import re
import sqlite3
import time

from services import account_audit, chat_links
from services.admin_state import AdminStateError, configured_state_dir
from services.revisions import Actor
from services.viewer_projection import display_id

FIRST_USE = "Changes can be applied from chat. To turn this off, open AVA Bot → Overview → Chat approval."
_CHANNEL_NAMES = {"telegram": "Telegram", "slack": "Slack", "whatsapp": "WhatsApp"}


class Stale(Exception):
    pass


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_approval_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
        version INTEGER NOT NULL DEFAULT 1, first_revision INTEGER)""")
    db.execute("INSERT OR IGNORE INTO chat_approval_settings(id) VALUES(1)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_home_outbox(
        revision INTEGER PRIMARY KEY, channel TEXT NOT NULL, actor TEXT NOT NULL,
        action TEXT NOT NULL, occurred REAL NOT NULL)""")


def _view(db):
    row = db.execute("SELECT enabled,version FROM chat_approval_settings WHERE id=1").fetchone()
    if not row:
        raise AdminStateError("Chat approval settings are unavailable.")
    return {"enabled": row[0] == 1, "version": row[1]}


def read():
    with closing(chat_links._store()._connect()) as db:
        return _view(db)


def enabled(db=None):
    try:
        return (_view(db) if db is not None else read())["enabled"]
    except (sqlite3.Error, OSError, AdminStateError):
        return False


def configure_in(db, value, *, expected, actor):
    previous = _view(db)
    if previous["version"] != expected:
        raise Stale()
    if previous["enabled"] != value:
        db.execute("UPDATE chat_approval_settings SET enabled=?,version=version+1 WHERE id=1", (value,))
        account_audit.enqueue(
            db,
            actor=Actor(actor.name, "user", actor.id),
            target="ava_bot",
            summary="Changed chat approval setting",
            changes=[{"path": "chat_approval", "before": previous["enabled"], "after": value}],
        )
    return _view(db)


def configure(value, *, expected, actor):
    store = chat_links._store()
    with store.transaction() as db:
        result = configure_in(db, value, expected=expected, actor=actor)
    account_audit.deliver_after_write(store)
    return result


def record_home(db, *, account, channel, revision, action, limit_reached=False):
    """Called inside the committed decision's Core activity/receipt transaction."""
    if (
        channel not in _CHANNEL_NAMES
        or action not in {"apply", "undo"}
        or type(revision) is not int
        or revision <= 0
    ):
        raise ValueError("Invalid chat revision")
    db.execute(
        "UPDATE chat_approval_settings SET first_revision=? WHERE id=1 AND first_revision IS NULL",
        (revision,),
    )
    row = db.execute("SELECT username FROM accounts WHERE id=?", (account,)).fetchone()
    reference = f"account-{account}" if re.fullmatch(r"[0-9a-f]{32}", account) else "Administrator"
    actor = display_id(row[0] if row else None, reference)
    db.execute(
        """INSERT OR IGNORE INTO chat_home_outbox(revision,channel,actor,action,occurred,limit_reached)
               VALUES(?,?,?,?,?,?)""",
        (revision, channel, actor, action, time.time(), action == "apply" and limit_reached),
    )
    return (
        db.execute("SELECT first_revision FROM chat_approval_settings WHERE id=1").fetchone()[0] == revision
    )


def flush_home():
    """Replay committed decisions after a process exit or temporary Home-store outage."""
    from services import alerts

    try:
        root = configured_state_dir()
        if root is None or not (root / "accounts.db").is_file():
            return
        with chat_links._store().transaction() as db:
            rows = db.execute("""SELECT o.*,o.revision=s.first_revision AS first_use
                FROM chat_home_outbox o CROSS JOIN chat_approval_settings s
                WHERE s.id=1 ORDER BY o.revision LIMIT 128""").fetchall()
            if not rows:
                return
            with alerts._db() as dest:
                for row in rows:
                    revision = row["revision"]
                    channel = _CHANNEL_NAMES[row["channel"]]
                    verb = "applied" if row["action"] == "apply" else "undid"
                    detail = f"{row['actor']} {verb} revision {revision} via {channel}."
                    if row["first_use"]:
                        detail += " " + FIRST_USE
                    if row["limit_reached"]:
                        detail += " The daily limit of five chat approvals has been reached. Chat approvals resume at 00:00 UTC."
                    dest.execute(
                        """INSERT OR IGNORE INTO alerts(id,kind,subject,severity,summary,detail,
                        first_seen,last_seen,state) VALUES(?,'chat_change',?,'warning',?,?,?,?,'open')""",
                        (
                            f"chat-change-{revision}",
                            str(revision),
                            "Configuration changed from chat",
                            detail,
                            row["occurred"],
                            row["occurred"],
                        ),
                    )
            db.executemany(
                "DELETE FROM chat_home_outbox WHERE revision=?", [(r["revision"],) for r in rows]
            )
    except (AdminStateError, OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Chat revision Home notification deferred")
