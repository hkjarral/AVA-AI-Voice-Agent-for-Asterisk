"""Caller-confirmed note payloads and atomic final-History insertion.

No outbound operation, inference or Admin imports. Pending payloads are volatile
until the normal parent call record and shared note commit together.
"""

from datetime import datetime, timezone
import hashlib, re
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    reason: str = Field(min_length=1, max_length=1000)
    caller_name: str | None = Field(default=None, max_length=100)
    callback_number: str | None = Field(default=None, max_length=16)
    due_at: str | None = Field(default=None, max_length=40)

    @field_validator("reason", "caller_name")
    @classmethod
    def text(cls, value):
        if value is None:
            return None
        value = value.strip()
        if not value or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
            raise ValueError("Use caller-confirmed text")
        return value

    @field_validator("callback_number")
    @classmethod
    def number(cls, value):
        if value is not None and not re.fullmatch(r"\+[1-9][0-9]{1,14}", value):
            raise ValueError("Use an international number or omit it")
        return value

    @field_validator("due_at")
    @classmethod
    def due(cls, value):
        if value is None:
            return None
        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
            value,
        ):
            raise ValueError("Use an explicit date and time zone or omit it")
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            raise ValueError("A time zone is required")
        return date.astimezone(timezone.utc).isoformat()


PENDING = {
    "status": "pending",
    "durable": False,
    "message": "The callback request is pending and is not saved yet. It can only be saved when this call ends normally and History commits. Do not say it is saved or promise a callback; a restart before saving may lose it.",
}
ERROR = {
    "status": "error",
    "durable": False,
    "message": "AVA cannot record this callback request now. Do not confirm it is saved; use another contact method or ask the operator to check Call History.",
}


def migrate(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS agent_callback_requests(
        call_id TEXT PRIMARY KEY,record_id TEXT NOT NULL,note_id TEXT NOT NULL,created_at TEXT NOT NULL)"""
    )
    # Marker deliberately survives deletion of the note, preventing recreation.
    # Delete it with the last parent even when an older writer disables FKs.
    db.execute(
        "CREATE TABLE IF NOT EXISTS agent_callback_erased_records(record_id TEXT PRIMARY KEY)"
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS erase_agent_callback_record AFTER DELETE ON call_records
        BEGIN INSERT OR IGNORE INTO agent_callback_erased_records VALUES(OLD.id); END"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS prune_agent_callback_requests AFTER DELETE ON call_records
        WHEN NOT EXISTS (SELECT 1 FROM call_records WHERE call_id=OLD.call_id)
        BEGIN DELETE FROM agent_callback_requests WHERE call_id=OLD.call_id; END"""
    )


def erased(db, record_id):
    return (
        db.execute(
            "SELECT 1 FROM agent_callback_erased_records WHERE record_id=?",
            (record_id,),
        ).fetchone()
        is not None
    )


def queued(session, request, *, now=None):
    value = Request.model_validate(request).model_dump(mode="json")
    return {
        **value,
        "_call_id": session.call_id,
        "_record_id": session.history_record_id,
        "_note_id": uuid4().hex,
        "_created_at": now or datetime.now(timezone.utc).isoformat(),
        "_author_id": (
            "agent:" + session.context_name
            if isinstance(session.context_name, str)
            and re.fullmatch(r"[a-z0-9_]{1,64}", session.context_name)
            else "agent"
        ),
    }


def insert(db, record_id, call_id, pending):
    """Caller holds the parent transaction. Never overwrite or recreate a note."""
    if (
        pending.get("_call_id") != call_id
        or pending.get("_record_id") != record_id
        or erased(db, record_id)
    ):
        return False
    row = db.execute(
        "SELECT record_id FROM agent_callback_requests WHERE call_id=?", (call_id,)
    ).fetchone()
    if row:
        return row[0] == record_id
    parent = db.execute(
        "SELECT 1 FROM call_records WHERE id=? AND call_id=? AND routing_method IS NOT 'system_phone'",
        (record_id, call_id),
    ).fetchone()
    if not parent:
        return False
    if (
        db.execute(
            "SELECT count(*) FROM call_notes WHERE record_id=?", (record_id,)
        ).fetchone()[0]
        >= 100
    ):
        return False
    value = Request.model_validate(
        {key: pending.get(key) for key in Request.model_fields}
    )
    note_id = pending["_note_id"]
    created = pending["_created_at"]
    author = pending["_author_id"]
    if not isinstance(note_id, str) or not re.fullmatch("[a-f0-9]{32}", note_id):
        return False
    if not isinstance(author, str) or not re.fullmatch(
        r"agent(?::[a-z0-9_]{1,64})?", author
    ):
        return False
    date = datetime.fromisoformat(created)
    if date.tzinfo is None:
        return False
    text = (
        (("Caller: " + value.caller_name + "\n") if value.caller_name else "")
        + "Callback requested: "
        + value.reason
    )
    key = hashlib.sha256(
        ("agent-callback\0" + call_id + "\0" + record_id).encode()
    ).hexdigest()
    db.execute(
        """INSERT INTO call_notes(id,record_id,author_id,author_name,text,follow_up,done,created_at,updated_at,version,request_key,kind,origin,callback_number,due_at)
        VALUES(?,?,?,'AVA agent',?,1,0,?,?,1,?,'call_back','agent',?,?)""",
        (
            note_id,
            record_id,
            author,
            text,
            created,
            created,
            key,
            value.callback_number,
            value.due_at,
        ),
    )
    db.execute(
        "INSERT INTO agent_callback_requests VALUES(?,?,?,?)",
        (call_id, record_id, note_id, created),
    )
    return True
