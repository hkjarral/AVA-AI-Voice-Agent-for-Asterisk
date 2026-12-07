"""Versioned operator-selected backups; never inferred by a model."""

import json
from contextlib import closing

from services import account_audit, chat_links
from services.chat_action_settings import Stale


def create_tables(db):
    from services.chat_engine_health import create_tables as create_health_tables

    create_health_tables(db)
    db.execute("""CREATE TABLE IF NOT EXISTS chat_engine_backups(
        id INTEGER PRIMARY KEY CHECK(id=1), document TEXT NOT NULL, version INTEGER NOT NULL)""")
    db.execute(
        "INSERT OR IGNORE INTO chat_engine_backups VALUES(1,?,1)",
        (json.dumps({"default": None, "overrides": {}}),),
    )


def read_in(db):
    row = db.execute("SELECT document,version FROM chat_engine_backups WHERE id=1").fetchone()
    return {**json.loads(row[0]), "version": row[1]}


def read():
    import sqlite3
    from services.admin_state import validate_admin_state

    root = validate_admin_state()
    if root is None:
        raise ValueError("Backup engine settings unavailable")
    # Prechecks may run inside the accounts write transaction. Do not construct
    # AccountStore (which initializes schemas) from that boundary.
    with closing(sqlite3.connect((root / "accounts.db").as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        return read_in(db)


def view():
    from services.chat_engine_switch import _config, _engines, _rows
    from services.revisions import RevisionStore

    cfg = _config()
    rows = _rows()
    recent = {}
    history = RevisionStore()
    for slug in rows:
        row = history.last_committed("agent:" + slug)
        if row and row.summary == "Engine switch from chat":
            recent[row.group_id] = row.rev
    return {
        **read(),
        "engines": sorted(_engines(cfg)),
        "agents": sorted(rows),
        "switch_revisions": sorted(recent.values(), reverse=True)[:10],
    }


def configure(default, overrides, *, expected, actor):
    from services.chat_engine_switch import _config, _engines, _rows
    from services.revisions import Actor

    known = _engines(_config())
    rows = _rows()
    if (default is not None and default not in known) or any(
        slug not in rows or engine not in known for slug, engine in overrides.items()
    ):
        raise ValueError("Choose current agents and configured engines.")
    store = chat_links._store()
    with store.transaction() as db:
        old = read_in(db)
        if old["version"] != expected:
            raise Stale()
        new = {"default": default, "overrides": overrides}
        if new != {key: old[key] for key in new}:
            db.execute(
                "UPDATE chat_engine_backups SET document=?,version=version+1 WHERE id=1",
                (json.dumps(new, sort_keys=True),),
            )
            account_audit.enqueue(
                db,
                actor=Actor(actor.name, "user", actor.id),
                target="ava_bot",
                summary="Configured chat backup engines",
                changes=[
                    {
                        "path": "chat_actions.backup_engines",
                        "before": {key: old[key] for key in new},
                        "after": new,
                    }
                ],
            )
    account_audit.deliver_after_write(store)
    return view()
