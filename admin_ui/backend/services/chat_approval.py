"""Bind chat decisions to one administrator and one delivered proposal message."""

import hashlib
import json
import re
import secrets
import time

from services import chat_authority, chat_links
from services.chat_authority import ChatPrincipal

TTL = 600
DIGEST = re.compile(r"[a-f0-9]{64}")
PROPOSAL = re.compile(r"[a-f0-9]{32}")
NATIVE = re.compile(r"[!-~]{1,200}")
_now = time.time


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_decision_turns(
        scope TEXT PRIMARY KEY, turn TEXT NOT NULL, expires INTEGER NOT NULL)""")
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_decision_cards(
        receipt TEXT PRIMARY KEY, scope TEXT NOT NULL, turn TEXT NOT NULL,
        action TEXT NOT NULL, item TEXT NOT NULL, version INTEGER NOT NULL,
        digest TEXT NOT NULL, expires INTEGER NOT NULL, native TEXT, used INTEGER NOT NULL DEFAULT 0)"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_decision_scope ON chat_decision_cards(scope,native)"
    )


def eligible(person):
    return (
        isinstance(person, ChatPrincipal)
        and person.kind == "service"
        and person.id == "gateway"
        and person.group_id is None
        and person.audience == "direct"
        and person.on_behalf_of is not None
        and person.on_behalf_of.is_admin
        and person.has("config.approve")
        and person.on_behalf_of.has("config.approve")
    )


def _scope(person, room):
    fields = [
        person.on_behalf_of.id,
        person.account_version,
        person.link_id,
        person.channel,
        person.external_id,
        person.generation,
        person.installation_binding,
        room,
    ]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _advance(db, scope):
    now = int(_now())
    turn = secrets.token_hex(16)
    db.execute("DELETE FROM chat_decision_turns WHERE expires<=?", (now,))
    db.execute(
        """INSERT INTO chat_decision_turns VALUES(?,?,?)
        ON CONFLICT(scope) DO UPDATE SET turn=excluded.turn, expires=excluded.expires""",
        (scope, turn, now + TTL),
    )
    db.execute("""DELETE FROM chat_decision_turns WHERE rowid <=
        (SELECT rowid FROM chat_decision_turns ORDER BY rowid DESC LIMIT 1 OFFSET 4096)""")
    return turn


def begin_turn(person, room):
    if not eligible(person):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        if chat_authority.current_in(db, store, person):
            return _advance(db, _scope(person, room))
    return None


def _valid(ref):
    return (
        isinstance(ref, dict)
        and set(ref) == {"action", "id", "version", "hash"}
        and ref["action"] in {"apply", "undo"}
        and isinstance(ref["id"], str)
        and PROPOSAL.fullmatch(ref["id"])
        and type(ref["version"]) is int
        and 1 <= ref["version"] < 2**63
        and isinstance(ref["hash"], str)
        and DIGEST.fullmatch(ref["hash"])
    )


def _receipt(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def stage(db, person, room, receipt, turn, ref):
    if not eligible(person) or not turn or not _valid(ref):
        raise ValueError("invalid_approval_card")
    now = int(_now())
    db.execute("DELETE FROM chat_decision_cards WHERE expires<=?", (now,))
    db.execute(
        """INSERT INTO chat_decision_cards(receipt,scope,turn,action,item,version,digest,expires)
                  VALUES(?,?,?,?,?,?,?,?)""",
        (
            _receipt(receipt),
            _scope(person, room),
            turn,
            ref["action"],
            ref["id"],
            ref["version"],
            ref["hash"],
            now + TTL,
        ),
    )
    db.execute("""DELETE FROM chat_decision_cards WHERE rowid <=
        (SELECT rowid FROM chat_decision_cards ORDER BY rowid DESC LIMIT 1 OFFSET 4096)""")


def displayed(db, person, room, receipt, native):
    if eligible(person) and isinstance(native, str) and NATIVE.fullmatch(native):
        db.execute(
            """UPDATE chat_decision_cards SET native=? WHERE receipt=? AND scope=?
            AND expires>? AND native IS NULL""",
            (native, _receipt(receipt), _scope(person, room), int(_now())),
        )


def take(db, store, person, room, *, action, native, proof):
    if not eligible(person) or not chat_authority.current_in(db, store, person):
        return None
    scope = _scope(person, room)
    now = int(_now())
    turn = db.execute(
        "SELECT turn FROM chat_decision_turns WHERE scope=? AND expires>?", (scope, now)
    ).fetchone()
    _advance(db, scope)
    if action not in {"apply", "undo"} or (proof is not None and (not native or not _valid(proof))):
        return None
    sql = """SELECT * FROM chat_decision_cards WHERE scope=? AND expires>? AND action=?
           AND used=0 AND native IS NOT NULL"""
    if native is None and turn:
        rows = db.execute(sql + " AND turn=? LIMIT 2", (scope, now, action, turn[0])).fetchall()
    elif isinstance(native, str) and NATIVE.fullmatch(native):
        rows = db.execute(sql + " AND native=? LIMIT 2", (scope, now, action, native)).fetchall()
    else:
        return None
    if len(rows) != 1:
        return None
    row = rows[0]
    bound = {
        "action": row["action"],
        "id": row["item"],
        "version": row["version"],
        "hash": row["digest"],
    }
    if proof is not None and proof != bound:
        return None
    db.execute("UPDATE chat_decision_cards SET used=1 WHERE receipt=?", (row["receipt"],))
    return bound
