"""Private phone access checks. Callers receive only a short-lived, call-bound grant."""
from contextlib import closing
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
import uuid

from services import call_ava
from services.admin_state import AdminStateError, configured_state_dir

_now = time.time


def _result(reason):
    return {"granted": False, "grant": None, "reason": reason, "engine": None}


def _new_incident(db, caller, now, until):
    db.execute("INSERT INTO call_ava_lockouts(id,caller,started,expires) VALUES(?,?,?,?)",
               (uuid.uuid4().hex, caller, now, until))


def _fail(db, reason, caller, now):
    db.execute("INSERT INTO call_ava_failures(caller,at) VALUES(?,?)", (caller, now))
    if db.execute("SELECT COUNT(*) FROM call_ava_failures").fetchone()[0] >= 20:
        db.execute("UPDATE call_ava_settings SET enabled=0,version=version+1 WHERE id=1")
        _new_incident(db, None, now, None)
        return "disabled"
    if reason == "invalid_pin":
        failures = db.execute("SELECT COUNT(*) FROM call_ava_failures WHERE caller=? AND at>?",
                              (caller, now - 900)).fetchone()[0]
        if failures >= 5:
            _new_incident(db, caller, now, now + 900)
            return "locked_out"
    return reason


def verify(call_id, caller_extension, digits):
    if (not isinstance(call_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", call_id)
            or not isinstance(caller_extension, str) or not re.fullmatch(r"[!-~]{0,64}", caller_extension)
            or not isinstance(digits, str) or not re.fullmatch(r"[0-9]{0,6}", digits)):
        return _result("invalid_input")
    if not digits:
        return _result("invalid_pin")
    store = call_ava.initialize()
    now = _now()
    with store.transaction() as db:
        db.execute("DELETE FROM call_ava_failures WHERE at<=?", (now - 3600,))
        db.execute("DELETE FROM call_ava_grants WHERE expires<=?", (now,))
        settings = db.execute("SELECT * FROM call_ava_settings WHERE id=1").fetchone()
        if not settings["enabled"]:
            return _result("disabled")
        allowlist = json.loads(settings["allowlist"])
        if allowlist and caller_extension not in allowlist:
            reason = "caller_not_allowed"
        elif db.execute("SELECT 1 FROM call_ava_lockouts WHERE caller=? AND expires>? AND cleared IS NULL",
                        (caller_extension, now)).fetchone():
            reason = "locked_out"
        elif settings["pin"] is None or not hmac.compare_digest(settings["pin"], digits):
            reason = "invalid_pin"
        else:
            token = secrets.token_urlsafe(32)
            db.execute("""INSERT OR REPLACE INTO call_ava_grants(call_id,caller,digest,expires,version)
                          VALUES(?,?,?,?,?)""", (call_id, caller_extension, _digest(token), now + 600,
                                                settings["version"]))
            return {"granted": True, "grant": token, "reason": "granted", "engine": json.loads(settings["engine"])}
        reason = _fail(db, reason, caller_extension, now)
    sync_alerts()
    return _result(reason)


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def authorize(call_id, grant):
    if not isinstance(grant, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", grant):
        return None
    store = call_ava.initialize()
    with closing(store._connect()) as db:
        row = db.execute("""SELECT g.caller,g.digest FROM call_ava_grants g JOIN call_ava_settings s
                            ON s.id=1 AND s.enabled AND s.version=g.version
                            WHERE g.call_id=? AND g.expires>?""", (call_id, _now())).fetchone()
    if row is None or not hmac.compare_digest(row["digest"], _digest(grant)):
        return None
    return row["caller"]


def revoke(call_id, grant):
    store = call_ava.initialize()
    with store.transaction() as db:
        db.execute("DELETE FROM call_ava_grants WHERE call_id=? AND digest=?", (call_id, _digest(grant)))
    return {"ok": True}


def active_locks(db):
    rows = db.execute("""SELECT id, caller, expires FROM call_ava_lockouts
                         WHERE caller IS NOT NULL AND cleared IS NULL AND expires>?
                         ORDER BY expires,id LIMIT 20""", (_now(),))
    return [{"id": row["id"], "extension": _display_extension(row["caller"]), "expires_at": row["expires"]}
            for row in rows]


def _display_extension(caller):
    return caller if re.fullmatch(r"[0-9]{1,32}", caller) else "Unknown extension"


def describe_lock_alerts(alerts):
    ids = [a["id"] for a in alerts if a["kind"] == "call_ava_caller_lockout"]
    if not ids:
        return
    try:
        directory = configured_state_dir()
        if directory is None:
            return
        uri = (directory / "accounts.db").absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.5)) as db:
            marks = ",".join("?" for _ in ids)
            extensions = dict(db.execute(f"SELECT id,caller FROM call_ava_lockouts WHERE id IN ({marks})", ids))
        for alert in alerts:
            if alert["id"] in extensions:
                alert["detail"] += " Extension: " + _display_extension(extensions[alert["id"]]) + "."
    except (sqlite3.Error, OSError, AdminStateError):
        return


def clear_lock(lock_id, actor):
    from services.account_audit import deliver_after_write, enqueue
    store = call_ava.initialize()
    now = _now()
    with store.transaction() as db:
        row = db.execute("""SELECT caller FROM call_ava_lockouts
                            WHERE id=? AND caller IS NOT NULL AND cleared IS NULL AND expires>?""",
                         (lock_id, now)).fetchone()
        if row is None:
            return {"cleared": True}
        db.execute("UPDATE call_ava_lockouts SET cleared=? WHERE id=?", (now, lock_id))
        # Keep the hourly global failure count. NUL is excluded by caller validation,
        # so these past attempts no longer count against this extension's fresh window.
        db.execute("UPDATE call_ava_failures SET caller=char(0) WHERE caller=?", (row["caller"],))
        enqueue(db, actor=actor, target="call_ava", summary="Call AVA extension lock cleared",
                changes=[{"path": "extension_lock", "before": "locked", "after": "cleared"}])
    deliver_after_write(store)
    sync_alerts()
    return {"cleared": True}


def reenable(db, now):
    db.execute("UPDATE call_ava_lockouts SET cleared=? WHERE cleared IS NULL", (now,))
    db.execute("DELETE FROM call_ava_failures")


def sync_alerts():
    """Replay committed lockout episodes into Home, including after an Admin restart."""
    from services import alerts
    try:
        directory = configured_state_dir()
        if directory is None or not (directory / "accounts.db").is_file():
            return
        store = call_ava.initialize()
        now = _now()
        with store.transaction() as db:
            rows = db.execute("""SELECT * FROM call_ava_lockouts WHERE reported=0 OR
                                 cleared IS NOT NULL OR expires<=?""", (now,)).fetchall()
            if not rows:
                return
            with alerts._db() as dest:
                for row in rows:
                    kind = "call_ava_global_lockout" if row["caller"] is None else "call_ava_caller_lockout"
                    severity, summary, detail, _ = alerts._RULES[kind]
                    dest.execute("""INSERT OR IGNORE INTO alerts(id,kind,subject,severity,summary,detail,
                                    first_seen,last_seen,state) VALUES(?,?,?,?,?,?,?,?,'open')""",
                                 (row["id"], kind, row["id"], severity, summary, detail, row["started"], row["started"]))
                    ended = row["cleared"] or row["expires"]
                    if ended is not None and ended <= now:
                        dest.execute("""UPDATE alerts SET state='resolved',last_seen=?,resolution_reason=?
                                        WHERE id=?""", (ended, "reenabled" if row["cleared"] else "expired", row["id"]))
                        db.execute("DELETE FROM call_ava_lockouts WHERE id=?", (row["id"],))
                    else:
                        db.execute("UPDATE call_ava_lockouts SET reported=1 WHERE id=?", (row["id"],))
    except (OSError, sqlite3.Error, AdminStateError):
        logging.getLogger(__name__).warning("Call AVA lockout alert delivery deferred")
