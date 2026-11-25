"""Human-authored call notes. Digest consumers receive record references only."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import os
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
        """SELECT id,author_id,author_name,text,follow_up,done,created_at,updated_at,version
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


def add_note(principal, record_id, text, *, follow_up=False):
    if isinstance(principal, chat_authority.ChatPrincipal):
        raise Forbidden
    return _add(principal, record_id, text, follow_up=follow_up, request_id=None)


def add_chat_note(principal, record_id, text, *, follow_up=False, request_id):
    """A signed action gets only a receipt, including on redelivery."""
    if (
        not isinstance(principal, chat_authority.ChatPrincipal)
        or principal.group_id is not None
    ):
        raise Forbidden
    return _add(principal, record_id, text, follow_up=follow_up, request_id=request_id)


def _add(principal, record_id, text, *, follow_up, request_id):
    value = _text(text)
    if type(follow_up) is not bool:
        raise Invalid
    key = None
    if isinstance(principal, chat_authority.ChatPrincipal):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 200:
            raise Invalid
        key = hashlib.sha256(
            (principal.link_id + "\x00" + request_id).encode()
        ).hexdigest()
    elif request_id is not None:
        raise Invalid
    with _authorized(principal, write=True) as actor, _history(write=True) as db:
        _record(db, record_id)
        if key:
            replay = db.execute(
                "SELECT record_id FROM call_notes WHERE request_key=?", (key,)
            ).fetchone()
            if replay:
                if replay["record_id"] != record_id:
                    raise Conflict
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
            created_at,updated_at,version,request_key) VALUES(?,?,?,?,?,?,0,?,?,1,?)""",
            (
                uuid4().hex,
                record_id,
                actor.id,
                display_id(actor.username, "Operator"),
                value,
                follow_up,
                now,
                now,
                key,
            ),
        )
        return {"saved": True} if key else _rows(db, actor, record_id)


def edit_note(principal, record_id, note_id, expected_version, changes):
    if isinstance(principal, chat_authority.ChatPrincipal):
        raise Forbidden
    if (
        not changes
        or not changes.keys() <= {"text", "follow_up", "done"}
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
        follow = changes.get("follow_up", bool(row["follow_up"]))
        if changes.get("done") and not follow:
            raise Invalid
        done = follow and changes.get("done", bool(row["done"]))
        db.execute(
            """UPDATE call_notes SET text=?,follow_up=?,done=?,updated_at=?,version=version+1 WHERE id=?""",
            (
                changes.get("text", row["text"]),
                follow,
                done,
                datetime.now(timezone.utc).isoformat(),
                note_id,
            ),
        )
        return _rows(db, actor, record_id)


def open_followups(principal, *, limit=20):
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
        return {"total": total, "record_ids": [r[0] for r in ids]}
