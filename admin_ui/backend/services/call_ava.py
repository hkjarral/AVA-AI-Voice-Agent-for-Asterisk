"""Call AVA settings and its installation-specific PIN, held only by Admin."""
import json
import secrets
import re

from services.account_audit import deliver_after_write, enqueue
from services.accounts import AccountStore
from services.admin_state import AdminStateError, validate_admin_state


class StaleSettings(Exception):
    pass


def valid_pin(pin):
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{6}", pin) or len(set(pin)) == 1:
        return False
    steps = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:])}
    return steps not in ({1}, {9})


def _new_pin(previous=None):
    while True:
        candidate = f"{secrets.randbelow(1_000_000):06}"
        if valid_pin(candidate) and candidate != previous:
            return candidate


def initialize():
    if validate_admin_state() is None:
        raise AdminStateError("Call AVA requires a private Admin state volume.")
    return AccountStore()


def read(*, reveal):
    store = initialize()
    with store.transaction() as db:
        row = db.execute("SELECT * FROM call_ava_settings WHERE id=1").fetchone()
        pin = row["pin"]
        if pin is None:
            pin = _new_pin()
            db.execute("UPDATE call_ava_settings SET pin=? WHERE id=1", (pin,))
        result = {"enabled": bool(row["enabled"]), "allowlist": json.loads(row["allowlist"]),
                  "engine": json.loads(row["engine"]), "extension": None,
                  "version": row["version"], "pin_set": True}
        result["locked_out"] = db.execute(
            "SELECT 1 FROM call_ava_lockouts WHERE caller IS NULL AND cleared IS NULL").fetchone() is not None
        if reveal:
            from services.call_ava_gate import active_locks
            result["extension_locks"] = active_locks(db)
            result["pin"] = pin
        return result


def update(*, expected, actor, settings=None):
    store = initialize()
    with store.transaction() as db:
        row = db.execute("SELECT * FROM call_ava_settings WHERE id=1").fetchone()
        if row["version"] != expected:
            raise StaleSettings()
        if settings is None:
            db.execute("UPDATE call_ava_settings SET pin=?,version=version+1 WHERE id=1", (_new_pin(row["pin"]),))
            summary = "Call AVA PIN regenerated"
            changes = [{"path": "pin", "before": {"secret": True}, "after": {"secret": True}}]
        else:
            enabled, allowlist, engine = settings
            previous = (bool(row["enabled"]), json.loads(row["allowlist"]), json.loads(row["engine"]))
            changes = []
            for name, before, after in zip(("enabled", "allowlist", "engine"), previous, settings):
                if before != after:
                    changes.append({"path": name, "before": before if name == "enabled" else "previous",
                                    "after": after if name == "enabled" else "updated"})
            if changes:
                if enabled and not previous[0]:
                    from services import call_ava_gate
                    call_ava_gate.reenable(db, call_ava_gate._now())
                db.execute("""UPDATE call_ava_settings SET enabled=?,allowlist=?,engine=?,version=version+1
                              WHERE id=1""", (int(enabled), json.dumps(allowlist), json.dumps(engine)))
            summary = "Call AVA settings changed"
        enqueue(db, actor=actor, target="call_ava", summary=summary, changes=changes)
        version = row["version"] + int(bool(changes))
    deliver_after_write(store)
    if settings and settings[0]:
        from services.call_ava_gate import sync_alerts
        sync_alerts()
    return {"version": version}
