"""Per-account Admin UI display choices in the Admin account database; never configuration."""
from contextlib import closing
from datetime import datetime, timezone
import json

from services.accounts import AccountStore

MAX_BYTES = 8192


class PreferencesTooLarge(ValueError):
    pass


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ui_preferences(account_id TEXT PRIMARY KEY,
        prefs TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS ui_preferences_delete_account AFTER DELETE ON accounts BEGIN
        DELETE FROM ui_preferences WHERE account_id=OLD.id; END""")


def owner(principal):
    # Every host recovery login shares the 'recovery' account ID.
    return "recovery:" + principal.name if principal.id == "recovery" else principal.id


def _load(db, account_id):
    row = db.execute("SELECT prefs FROM ui_preferences WHERE account_id=?", (account_id,)).fetchone()
    try:
        value = json.loads(row[0]) if row else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def read(account_id):
    with closing(AccountStore()._connect()) as db:
        return _load(db, account_id)


def mutate(account_id, change):
    """Apply change(prefs) -> prefs in one write transaction under the size cap."""
    with AccountStore().transaction() as db:
        value = change(_load(db, account_id))
        encoded = json.dumps(value, separators=(",", ":"))
        if len(encoded.encode()) > MAX_BYTES:
            raise PreferencesTooLarge("Preferences exceed 8 KB")
        db.execute("""INSERT INTO ui_preferences(account_id,prefs,updated_at) VALUES(?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET prefs=excluded.prefs,updated_at=excluded.updated_at""",
                   (account_id, encoded, datetime.now(timezone.utc).isoformat()))
        return value


def update(account_id, patch):
    """Shallow merge per top-level key; a null value removes that key."""
    if not isinstance(patch, dict):
        raise TypeError("Preferences must be an object")
    return mutate(account_id, lambda current: {key: value for key, value in {**current, **patch}.items()
                                               if value is not None})
