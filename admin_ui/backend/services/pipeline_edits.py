"""When each pipeline was last saved through the Admin API (UTC). Configuration files carry no edit time."""
from contextlib import closing
from datetime import datetime, timezone

from services.accounts import AccountStore


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS pipeline_edits(name TEXT PRIMARY KEY, updated_at TEXT NOT NULL)")


def _now():
    return datetime.now(timezone.utc)


def record(before, after):
    """Stamp pipelines that are new or changed in ``after``; forget pipelines that were removed."""
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    changed = [name for name, value in after.items() if name not in before or before[name] != value]
    removed = [name for name in before if name not in after]
    if not changed and not removed:
        return
    stamp = _now().astimezone(timezone.utc).isoformat()
    with AccountStore().transaction() as db:
        db.executemany("INSERT INTO pipeline_edits(name,updated_at) VALUES(?,?) "
                       "ON CONFLICT(name) DO UPDATE SET updated_at=excluded.updated_at",
                       [(str(name), stamp) for name in changed])
        db.executemany("DELETE FROM pipeline_edits WHERE name=?", [(str(name),) for name in removed])


def read():
    with closing(AccountStore()._connect()) as db:
        return dict(db.execute("SELECT name, updated_at FROM pipeline_edits").fetchall())
