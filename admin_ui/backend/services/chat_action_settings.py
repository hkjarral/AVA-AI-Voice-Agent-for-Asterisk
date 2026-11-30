"""The Core-owned installation switch, action switches and Operations view."""

from contextlib import closing
import logging
import sqlite3
import time
import uuid

from services import account_audit, chat_approval_settings, chat_links
from services.admin_state import AdminStateError, configured_state_dir
from services.revisions import Actor

Stale = chat_approval_settings.Stale


class Unavailable(Exception):
    """This installation does not expose that independent switch."""


def create_tables(db):
    from services.chat_engine_settings import create_tables as create_backup_tables
    create_backup_tables(db)
    db.execute("""CREATE TABLE IF NOT EXISTS chat_action_master(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN(0,1)),
        version INTEGER NOT NULL)""")
    db.execute("INSERT OR IGNORE INTO chat_action_master VALUES(1,1,1)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_action_switches(
        name TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK(enabled IN(0,1)), version INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_action_master_notifications(
        event_id TEXT PRIMARY KEY, enabled INTEGER NOT NULL, occurred REAL NOT NULL)""")


def _master(db):
    row = db.execute("SELECT enabled,version FROM chat_action_master WHERE id=1").fetchone()
    if row is None or row[0] not in (0, 1):
        raise AdminStateError("Chat action policy is unavailable.")
    return {"enabled": row[0] == 1, "version": row[1]}


def master_enabled(db=None):
    try:
        if db is not None:
            return _master(db)["enabled"]
        with closing(chat_links._store()._connect()) as conn:
            return _master(conn)["enabled"]
    except (AdminStateError, OSError, sqlite3.Error):
        return False


def _switch(db, action):
    if action.name == "proposal.apply":
        return chat_approval_settings._view(db)
    if action.name == "proposal.undo":
        return {"enabled": True, "version": 1}
    row = db.execute(
        "SELECT enabled,version FROM chat_action_switches WHERE name=?", (action.name,)
    ).fetchone()
    if row is None:
        return {"enabled": action.default_enabled, "version": 1}
    return {"enabled": row[0] == 1, "version": row[1]}


def policy_in(db, name):
    """Check effective policy inside the caller's dispatch or visibility transaction."""
    from services.chat_actions import ACTIONS

    action = ACTIONS.get(name)
    if action is None:
        return False, None
    try:
        return master_enabled(db) and _switch(db, action)["enabled"], action.daily_ceiling
    except (AdminStateError, OSError, sqlite3.Error):
        return False, action.daily_ceiling


_FAMILIES = {
    "services.chat_actions": "proposal",
    "services.chat_service_restart": "service",
    "services.chat_engine_switch": "engine",
    "services.chat_agent_operations": "agent",
    "services.chat_call_action": "call",
    "services.chat_pbx_operations": "pbx",
    "services.chat_pbx_member_actions": "pbx_member",
}


def _family(action):
    """The page group for an action: the module that defines it."""
    return _FAMILIES.get(action.execute.__module__)


def _view(db):
    from services.chat_action_dispatch import usage_in
    from services.chat_actions import ACTIONS

    return {
        "master": _master(db),
        "actions": [
            {
                "name": action.name,
                "title": action.title,
                "risk": action.risk,
                "family": _family(action),
                "approve_capability": action.approve_capability,
                "daily_ceiling": action.daily_ceiling,
                "used_today": usage_in(db, action.name),
                "editable": action.name != "proposal.undo",
                **_switch(db, action),
            }
            for action in ACTIONS.values()
        ],
    }


def read():
    with closing(chat_links._store()._connect()) as db:
        db.execute("BEGIN")
        return _view(db)


def _audit(db, actor, *, path, title, before, after):
    account_audit.enqueue(
        db,
        actor=Actor(actor.name, "user", actor.id),
        target="ava_bot",
        summary=title,
        changes=[{"path": path, "before": before, "after": after}],
    )


def configure_master(enabled, *, expected, actor):
    store = chat_links._store()
    with store.transaction() as db:
        old = _master(db)
        if expected != old["version"]:
            raise Stale()
        if old["enabled"] != enabled:
            db.execute("UPDATE chat_action_master SET enabled=?,version=version+1 WHERE id=1", (enabled,))
            _audit(
                db,
                actor,
                path="chat_actions.master",
                title="Changed the chat actions master switch",
                before=old["enabled"],
                after=enabled,
            )
            db.execute(
                "INSERT INTO chat_action_master_notifications VALUES(?,?,?)",
                (uuid.uuid4().hex, enabled, time.time()),
            )
        result = _view(db)
    account_audit.deliver_after_write(store)
    flush_home()
    return result


def configure_action(name, enabled, *, expected, actor):
    from services.chat_actions import ACTIONS

    action = ACTIONS.get(name)
    if action is None or name == "proposal.undo":
        raise Unavailable()
    store = chat_links._store()
    with store.transaction() as db:
        if name == "proposal.apply":
            chat_approval_settings.configure_in(db, enabled, expected=expected, actor=actor)
        else:
            old = _switch(db, action)
            if expected != old["version"]:
                raise Stale()
            if old["enabled"] != enabled:
                db.execute(
                    """INSERT INTO chat_action_switches VALUES(?,?,?)
                    ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled,version=excluded.version""",
                    (name, enabled, expected + 1),
                )
                _audit(
                    db,
                    actor,
                    path="chat_actions." + name,
                    title="Changed chat action: " + action.title,
                    before=old["enabled"],
                    after=enabled,
                )
        result = _view(db)
    account_audit.deliver_after_write(store)
    return result


def flush_home():
    """Deliver each master flip even if Core exited after committing the switch."""
    from services import alerts

    try:
        root = configured_state_dir()
        if root is None or not (root / "accounts.db").is_file():
            return
        with chat_links._store().transaction() as db:
            rows = db.execute("""SELECT * FROM chat_action_master_notifications
                                  ORDER BY occurred LIMIT 128""").fetchall()
            if not rows:
                return
            with alerts._db() as dest:
                for row in rows:
                    ident = "chat-master-" + row["event_id"]
                    summary = "Chat actions resumed" if row["enabled"] else "Chat actions suspended"
                    detail = (
                        "Linked operators can use their permitted chat actions again."
                        if row["enabled"]
                        else "All chat actions, including Undo, are suspended. Undo remains available in web Change History."
                    )
                    dest.execute(
                        """INSERT OR IGNORE INTO alerts(id,kind,subject,severity,summary,detail,
                        first_seen,last_seen,state) VALUES(?,'chat_action_master',?,'warning',?,?,?,?,'open')""",
                        (ident, row["event_id"], summary, detail, row["occurred"], row["occurred"]),
                    )
            db.executemany(
                "DELETE FROM chat_action_master_notifications WHERE event_id=?",
                [(row["event_id"],) for row in rows],
            )
    except (AdminStateError, OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Chat master switch Home notification deferred")
