"""Deliver access changes recorded in the same transaction as account state."""
from datetime import datetime, timezone
import json
import logging
import uuid


def identity(actor):
    from services.revisions import Actor
    return (actor.id, actor.principal_id) if isinstance(actor, Actor) else (actor, None)


def enqueue(db, *, actor, target, summary, changes):
    if not changes:
        return
    db.execute("""INSERT INTO account_audit(event_id,ts,actor,actor_principal_id,target,summary,changes)
                  VALUES (?,?,?,?,?,?,?)""", (uuid.uuid4().hex, datetime.now(timezone.utc).isoformat(),
                *identity(actor), target, summary, json.dumps(changes, allow_nan=False)))


def flush_pending(store=None, history=None):
    from services.accounts import AccountStore, account_db_path
    from services.revisions import RevisionStore
    if store is None:
        path = account_db_path()
        if not path.is_file():
            return
        store = AccountStore(path)
    while True:
        # Serialize drainers. A process exit after the journal commit leaves
        # the event queued. The journal deduplicates its stable event ID.
        with store.transaction() as db:
            rows = db.execute("SELECT * FROM account_audit ORDER BY seq LIMIT 100").fetchall()
            if not rows:
                return
            history = history or RevisionStore()
            for row in rows:
                history.append_access_event(row)
                db.execute("DELETE FROM account_audit WHERE seq=?", (row["seq"],))


def deliver_after_write(store):
    try:
        flush_pending(store)
    except Exception:
        logging.getLogger(__name__).warning("Access revision delivery deferred")
