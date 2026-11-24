"""Private installation switch for the inbound read-only MCP transport."""
from contextlib import closing
import sqlite3

from services.account_audit import deliver_after_write, enqueue
from services.accounts import AccountStore, account_db_path
from services.admin_state import AdminStateError


class SettingChanged(Exception):
    pass


def current():
    path = account_db_path()
    if not path.is_file():
        return False
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mcp_access'").fetchone():
            return False
        row = db.execute("SELECT enabled FROM mcp_access WHERE id=1").fetchone()
    return row is not None and row[0] == 1


def is_enabled():
    try:
        return current()
    except (sqlite3.Error, OSError, AdminStateError):
        return False


def set_enabled(enabled, *, expected, actor):
    store = AccountStore()
    with store.transaction() as db:
        row = db.execute("SELECT enabled FROM mcp_access WHERE id=1").fetchone()
        before = row is not None and row[0] == 1
        if before != expected:
            raise SettingChanged()
        if before != enabled:
            db.execute("INSERT INTO mcp_access(id,enabled) VALUES(1,?) "
                       "ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled", (int(enabled),))
            enqueue(db, actor=actor, target="mcp_server", summary="MCP server access changed",
                    changes=[{"path":"enabled", "before":before, "after":enabled}])
    deliver_after_write(store)
    return enabled
