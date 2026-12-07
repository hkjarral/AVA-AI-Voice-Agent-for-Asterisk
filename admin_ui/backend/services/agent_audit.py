"""Append-only audit of agent tool, action and model steps, and the opt-in eval capture.

Rows hold hashes and a redacted argument copy, never a result body. The separate
evaluation capture keeps a redacted result for seven days, only while an administrator
has switched it on.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time

from services import agent_store

_now = time.time
CAPTURE_SECONDS = 7 * 86400
RETENTION_DAYS = 180
_CAPTURE_BYTES = 64 * 1024


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def record(actor, kind, name, args, decision, *, turn=None, result=None, latency_ms=None, model=None,
           prompt_version=None, extra=None):
    """The only writer. ``decision`` is an admission outcome or a step result word."""
    from assistant.redaction import redact_for
    from services.agent_turns import authority_hash
    raw_args = _canonical(args if args is not None else {})
    redacted = redact_for(actor, args if isinstance(args, dict) else {}) if actor is not None else {}
    if extra:
        redacted = {**redacted, **extra}
    body = None if result is None else _canonical(result).encode()
    stamp = datetime.fromtimestamp(_now(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with agent_store.store().transaction() as db:
        cursor = db.execute("""INSERT INTO agent_audit(at,turn_id,investigation,principal_hash,kind,name,args_hash,
            args_redacted_json,result_sha256,result_bytes,decision,latency_ms,model,prompt_version)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            stamp, getattr(turn, "turn_id", None), getattr(turn, "investigation", None),
            authority_hash(actor) if actor is not None else "", kind, name,
            hashlib.sha256(raw_args.encode()).hexdigest(), _canonical(redacted),
            None if body is None else hashlib.sha256(body).hexdigest(), None if body is None else len(body),
            decision, latency_ms, model, prompt_version))
        if body is not None and len(body) <= _CAPTURE_BYTES and db.execute(
                "SELECT eval_capture FROM agent_settings WHERE id=1").fetchone()[0]:
            redacted_result = redact_for(actor, result) if actor is not None else result
            now = _now()
            db.execute("""INSERT INTO agent_eval_capture(at,audit_id,turn_id,name,result_redacted_json,expires_at)
                VALUES(?,?,?,?,?,?)""", (now, cursor.lastrowid, getattr(turn, "turn_id", None), name,
                                          _canonical(redacted_result), now + CAPTURE_SECONDS))
        return cursor.lastrowid


def set_eval_capture(principal, enabled):
    if not (getattr(principal, "kind", None) == "user" and getattr(principal, "is_admin", False)
            and getattr(principal, "on_behalf_of", None) is None):
        raise PermissionError("administrator required")
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_settings SET eval_capture=?,eval_capture_by=?,eval_capture_at=? WHERE id=1",
                   (int(bool(enabled)), principal.id, _now()))
        if not enabled:
            db.execute("DELETE FROM agent_eval_capture")


def retain(now=None):
    """The single documented removal path: whole months older than 180 days, plus expired captures."""
    now = _now() if now is None else now
    cutoff = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=RETENTION_DAYS)).strftime("%Y-%m")
    with agent_store.store().transaction() as db:
        db.execute("DELETE FROM agent_eval_capture WHERE expires_at<=?", (now,))
        months = [r[0] for r in db.execute("SELECT DISTINCT substr(at,1,7) FROM agent_audit WHERE substr(at,1,7)<?", (cutoff,))]
        for month in months:
            # A whole month is complete once the next month starts; it ends 180 days later.
            db.execute("INSERT OR IGNORE INTO agent_audit_retention(month) VALUES(?)", (month,))
            db.execute("DELETE FROM agent_audit WHERE substr(at,1,7)=?", (month,))
            db.execute("DELETE FROM agent_audit_retention WHERE month=?", (month,))
        return months


def rows(turn_id):
    with closing(agent_store.store()._connect()) as db:
        return [dict(r) for r in db.execute("SELECT * FROM agent_audit WHERE turn_id=? ORDER BY id", (turn_id,))]
