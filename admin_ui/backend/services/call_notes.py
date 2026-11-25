"""Human-authored call notes. Digest consumers receive record references only."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
from uuid import uuid4

from services import chat_authority
from services.accounts import AccountStore, _account
from services.viewer_projection import display_id
from src.core.call_history import ordinary_call_predicate

MAX_NOTES = 100


class Forbidden(Exception):
    pass


class Missing(Exception):
    pass


class Conflict(Exception):
    pass


class ReusedForm(Conflict):
    pass


class LimitReached(Conflict):
    pass


class Invalid(ValueError):
    pass


@contextmanager
def _authorized(principal, *, write=False):
    if not principal or not principal.has("calls.content"):
        raise Forbidden
    if principal.kind == "user" and (
        principal.id == "recovery" or principal.on_behalf_of is not None
    ):
        raise Forbidden
    if principal.kind != "user" and not isinstance(
        principal, chat_authority.ChatPrincipal
    ):
        raise Forbidden
    store = AccountStore()
    # Keep a short accounts write reservation until the history write commits. A concurrent
    # unlink, disable, or grant change then serializes on the same lock as account changes.
    with closing(store._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if isinstance(principal, chat_authority.ChatPrincipal):
            current = chat_authority._resolve(
                db,
                store,
                principal.channel,
                principal.external_id,
                principal.group_id,
                principal.generation,
                principal.installation_binding,
            )
            if (
                current is None
                or current != principal
                or (write and current.audience != "direct")
            ):
                raise Forbidden
            person = current.on_behalf_of
        else:
            person = principal
        row = store._named(db, person.id)
        if row is None:
            raise Forbidden
        account = _account(row)
        if account.disabled or "calls.content" not in account.capabilities:
            raise Forbidden
        yield account


@contextmanager
def _history(*, write=False):
    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() not in ("true", "1", "yes"):
        raise sqlite3.OperationalError("history disabled")
    path = Path(os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db"))
    # A missing mount must never create a new empty, authoritative-looking DB.
    uri = path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def _record(db, record_id):
    if not db.execute(
        f"SELECT 1 FROM call_records WHERE id=? AND ({ordinary_call_predicate(db)})",
        (record_id,),
    ).fetchone():
        raise Missing


def _rows(db, actor, record_id):
    rows = db.execute(
        """SELECT id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,kind,origin,callback_number,due_at,done_by,done_at
                         FROM call_notes WHERE record_id=? ORDER BY created_at,id""",
        (record_id,),
    )
    return {
        "notes": [
            {
                "id": r["id"],
                "author": r["author_name"],
                "text": r["text"],
                "follow_up": bool(r["follow_up"]),
                "done": bool(r["done"]),
                "done_by": r["done_by"],
                "done_at": r["done_at"],
                "kind": r["kind"],
                "origin": r["origin"],
                "callback_number": r["callback_number"],
                "due_at": r["due_at"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "can_edit": actor.role == "admin" or actor.id == r["author_id"],
                "version": r["version"],
            }
            for r in rows
        ]
    }


def _text(value):
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= 2000
        or "\x00" in value
    ):
        raise Invalid
    return value.strip()


def list_notes(principal, record_id):
    if isinstance(principal, chat_authority.ChatPrincipal):
        raise Forbidden
    with _authorized(principal) as actor, _history() as db:
        _record(db, record_id)
        return _rows(db, actor, record_id)


def _fields(changes, row=None):
    """Resolve legacy follow_up and typed input against the current version in the transaction."""
    kind = row["kind"] if row is not None else "note"
    if "follow_up" in changes:
        follow = changes["follow_up"]
        if type(follow) is not bool:
            raise Invalid
        if not follow:
            kind = "note"
        elif kind == "note":
            kind = "follow_up"
    if "kind" in changes:
        kind = changes["kind"]
        if kind not in ("note", "follow_up", "call_back"):
            raise Invalid
        if "follow_up" in changes and changes["follow_up"] != (kind != "note"):
            raise Invalid

    number = changes.get("callback_number", row["callback_number"] if row is not None and kind == "call_back" else None)
    if number is not None and (kind != "call_back" or not isinstance(number, str)
                               or not re.fullmatch(r"\+[1-9][0-9]{1,14}", number)):
        raise Invalid
    due = changes.get("due_at", row["due_at"] if row is not None and kind != "note" else None)
    if due is not None:
        if kind == "note" or not isinstance(due, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-5][0-9])", due
        ):
            raise Invalid
        try:
            due = datetime.fromisoformat(due.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError) as exc:
            raise Invalid from exc
    return kind, number, due


def add_note(principal, record_id, text, *, follow_up=None, kind=None, callback_number=None, due_at=None):
    if isinstance(principal, chat_authority.ChatPrincipal):
        raise Forbidden
    return _add(principal, record_id, text, follow_up=follow_up, kind=kind,
                callback_number=callback_number, due_at=due_at, request_id=None)


def add_chat_note(principal, record_id, text, *, request_id, follow_up=None, kind=None, callback_number=None, due_at=None):
    """A signed action gets only a receipt, including on redelivery."""
    if not isinstance(principal, chat_authority.ChatPrincipal) or principal.group_id is not None:
        raise Forbidden
    return _add(principal, record_id, text, follow_up=follow_up, kind=kind,
                callback_number=callback_number, due_at=due_at, request_id=request_id)


def _add(principal, record_id, text, *, follow_up, kind, callback_number, due_at, request_id):
    value = _text(text)
    changes = {"callback_number": callback_number, "due_at": due_at}
    if follow_up is not None:
        changes["follow_up"] = follow_up
    if kind is not None:
        changes["kind"] = kind
    kind, number, due = _fields(changes)
    key = fingerprint = None
    if isinstance(principal, chat_authority.ChatPrincipal):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 200:
            raise Invalid
        key = hashlib.sha256(
            (principal.link_id + "\x00" + request_id).encode()
        ).hexdigest()
        canonical = json.dumps([record_id, value, kind, number, due], separators=(",", ":"))
        fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    elif request_id is not None:
        raise Invalid
    with _authorized(principal, write=True) as actor, _history(write=True) as db:
        _record(db, record_id)
        if key:
            replay = db.execute(
                "SELECT request_fingerprint FROM call_notes WHERE request_key=?", (key,)
            ).fetchone()
            if replay:
                if replay["request_fingerprint"] != fingerprint:
                    raise ReusedForm
                return {"saved": True}
        if (
            db.execute(
                "SELECT count(*) FROM call_notes WHERE record_id=?", (record_id,)
            ).fetchone()[0]
            >= MAX_NOTES
        ):
            raise LimitReached
        now = datetime.now(timezone.utc).isoformat()
        db.execute(
            """INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,
            created_at,updated_at,version,request_key,kind,origin,callback_number,due_at,request_fingerprint)
            VALUES(?,?,?,?,?,?,0,?,?,1,?,?,'operator',?,?,?)""",
            (
                uuid4().hex,
                record_id,
                actor.id,
                display_id(actor.username, "Operator"),
                value,
                kind != "note",
                now,
                now,
                key, kind, number, due, fingerprint,
            ),
        )
        return {"saved": True} if key else _rows(db, actor, record_id)


def edit_note(principal, record_id, note_id, expected_version, changes):
    if isinstance(principal, chat_authority.ChatPrincipal):
        raise Forbidden
    if (
        not changes
        or not changes.keys() <= {"text", "follow_up", "done", "kind", "callback_number", "due_at"}
        or type(expected_version) is not int
        or expected_version < 1
        or any(
            type(changes[k]) is not bool for k in changes.keys() & {"done", "follow_up"}
        )
    ):
        raise Invalid
    if "text" in changes:
        changes = {**changes, "text": _text(changes["text"])}
    with _authorized(principal, write=True) as actor, _history(write=True) as db:
        _record(db, record_id)
        row = db.execute(
            "SELECT * FROM call_notes WHERE id=? AND record_id=?", (note_id, record_id)
        ).fetchone()
        if row is None:
            raise Missing
        if row["author_id"] != actor.id and actor.role != "admin":
            raise Forbidden
        if row["version"] != expected_version:
            raise Conflict
        kind, number, due = _fields(changes, row)
        follow = kind != "note"
        if changes.get("done") and not follow:
            raise Invalid
        done = follow and changes.get("done", bool(row["done"]))
        updated = datetime.now(timezone.utc).isoformat()
        completion = (None, None, None)
        if done:
            completion = ((row["done_by"], row["done_by_id"], row["done_at"]) if row["done"]
                          else (display_id(actor.username, "Operator"), actor.id, updated))
        db.execute(
            """UPDATE call_notes SET text=?,follow_up=?,done=?,kind=?,callback_number=?,due_at=?,
                      done_by=?,done_by_id=?,done_at=?,updated_at=?,version=version+1 WHERE id=?""",
            (
                changes.get("text", row["text"]),
                follow,
                done, kind, number, due,
                *completion, updated, note_id,
            ),
        )
        return _rows(db, actor, record_id)


def open_followups(principal, *, limit=20, include_types=False):
    if type(limit) is not int or not 1 <= limit <= MAX_NOTES:
        raise Invalid
    with _authorized(principal), _history() as db:
        source = f"""FROM call_records c JOIN (SELECT DISTINCT record_id FROM call_notes
                     WHERE follow_up=1 AND done=0) n ON n.record_id=c.id WHERE ({ordinary_call_predicate(db)})"""
        total = db.execute("SELECT count(*) " + source).fetchone()[0]
        ids = db.execute(
            "SELECT c.id " + source + " ORDER BY c.start_time DESC,c.id LIMIT ?",
            (limit,),
        )
        result = {"total": total, "record_ids": [r[0] for r in ids]}
        if include_types:
            counts = {"follow_up": 0, "call_back": 0}
            for kind, count in db.execute(f"""SELECT n.kind,count(*) FROM call_notes n
                JOIN call_records c ON c.id=n.record_id WHERE n.follow_up=1 AND n.done=0
                AND ({ordinary_call_predicate(db)}) GROUP BY n.kind"""):
                counts[kind] = count
            result["by_type"] = counts
        return result
