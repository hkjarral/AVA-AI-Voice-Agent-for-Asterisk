"""Bind chat decisions to one administrator and one delivered proposal message."""

from contextlib import closing
from contextvars import ContextVar
import hashlib
import json
import re
import secrets
import sqlite3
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


def upgrade_tables(db):
    # Old card rows lack evidence that the underlying diff belonged in this conversation.
    columns={r[1] for r in db.execute("PRAGMA table_info(chat_decision_turns)")}
    if "link_id" not in columns:
        db.execute("ALTER TABLE chat_decision_turns ADD COLUMN link_id TEXT")
        db.execute("DELETE FROM chat_decision_cards")
    if "threaded" not in columns:
        db.execute("ALTER TABLE chat_decision_turns ADD COLUMN threaded INTEGER NOT NULL DEFAULT 0")
    receipts = {r[1] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}
    if "privacy_notice" not in receipts:
        db.execute("ALTER TABLE bot_exchange_receipts ADD COLUMN privacy_notice INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_privacy_notices(
       link_id TEXT NOT NULL REFERENCES chat_links(id) ON DELETE CASCADE,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,PRIMARY KEY(link_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_apply_usage(day INTEGER PRIMARY KEY, count INTEGER NOT NULL)""")
    db.execute("""INSERT OR IGNORE INTO chat_apply_usage SELECT CAST(strftime('%s',at) AS INTEGER)/86400,COUNT(DISTINCT revision)
        FROM assistant_actions WHERE kind='approval' AND result='approved' AND revision IS NOT NULL
        GROUP BY CAST(strftime('%s',at) AS INTEGER)/86400""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_review_grants(
       item TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,link_id TEXT NOT NULL,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,scope TEXT NOT NULL,
       expires INTEGER NOT NULL,PRIMARY KEY(item,version,digest,link_id,scope))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_approval_results(
       item TEXT NOT NULL,action TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
       revision INTEGER NOT NULL,account TEXT NOT NULL,channel TEXT NOT NULL,
       day INTEGER NOT NULL,PRIMARY KEY(item,action,version,digest))""")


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


def take(db, store, person, room, *, action, native, proof, implicit=False):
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
    if implicit:
        if not turn or not native or not proof:
            return None
        rows = db.execute(sql + " AND turn=? LIMIT 2", (scope, now, action, turn[0])).fetchall()
        if len(rows) != 1 or rows[0]["native"] != native:
            return None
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


_decision = ContextVar("bound_chat_decision", default=None)


def approved_person(principal, item, version, digest):
    admitted = _decision.get()
    if (
        not eligible(principal)
        or not admitted
        or admitted[0] is not principal
        or admitted[1] != {"action": "apply", "id": item, "version": version, "hash": digest}
    ):
        return None
    return principal.on_behalf_of


def _outbox(journal):
    with journal._connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS chat_decision_outbox(
            item TEXT NOT NULL, action TEXT NOT NULL, version INTEGER NOT NULL,
            account TEXT NOT NULL, channel TEXT NOT NULL, actor_name TEXT NOT NULL,
            PRIMARY KEY(item,action,version))""")


def _revision(journal, intent):
    with journal._connect() as db:
        if intent["action"] == "apply":
            condition, value = "group_id", intent["item"]
        else:
            condition, value = "undo_of", intent["version"]
        return db.execute(
            f"""SELECT rev FROM config_revisions WHERE {condition}=? AND
            actor_principal_id=? AND actor_id=? AND state='committed' ORDER BY rev DESC LIMIT 1""",
            (value, intent["account"], intent["actor_name"]),
        ).fetchone()


def _record(db, account, channel, revision, action):
    from services.assistant_actions import MAX_ACTIONS

    result = "approved" if action == "apply" else "undone"
    if not db.execute(
        """SELECT 1 FROM assistant_actions WHERE kind='approval' AND result=?
        AND revision=? AND account_id=? AND channel=?""",
        (result, revision, account, channel),
    ).fetchone():
        db.execute(
            """INSERT INTO assistant_actions(at,account_id,channel,kind,result,revision)
            VALUES(strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,'approval',?,?)""",
            (account, channel, result, revision),
        )
        db.execute(
            """DELETE FROM assistant_actions WHERE id <=
            (SELECT id FROM assistant_actions ORDER BY id DESC LIMIT 1 OFFSET ?)""",
            (MAX_ACTIONS,),
        )


def recover():
    """Reconcile written revisions only. An interrupted chat request never initiates a configuration change."""
    from services.config_writers import writer_lock
    from services.revisions import RevisionStore
    from services.admin_state_migration import journal_path
    from api.proposals import _settle
    from fastapi import HTTPException
    from assistant import proposals

    path = journal_path()
    if path.is_symlink() or not path.is_file():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as probe:
        if not probe.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_decision_outbox'"
        ).fetchone():
            return
        if not probe.execute("SELECT 1 FROM chat_decision_outbox LIMIT 1").fetchone():
            return

    journal = RevisionStore()
    with writer_lock(journal):
        with journal._connect() as db:
            pending = db.execute("SELECT * FROM chat_decision_outbox LIMIT 64").fetchall()
        for intent in pending:
            if intent["action"] == "apply":
                try:
                    _settle(journal, intent["item"])
                except HTTPException as exc:
                    if exc.status_code == 503:
                        continue
                    raise
            else:
                item = proposals.get(intent["item"])
                if item:
                    proposals.current_revision(item["target"])
                with journal._connect() as check:
                    if check.execute(
                        "SELECT 1 FROM config_revisions WHERE undo_of=? AND state='pending'",
                        (intent["version"],),
                    ).fetchone():
                        continue
            written = _revision(journal, intent)
            if written:
                with chat_links._store().transaction() as db:
                    _record(
                        db, intent["account"], intent["channel"], written["rev"], intent["action"]
                    )
            with journal._connect() as db:
                db.execute(
                    "DELETE FROM chat_decision_outbox WHERE item=? AND action=? AND version=?",
                    (intent["item"], intent["action"], intent["version"]),
                )


def decide(person, room, *, action, native, proof, implicit=False):
    from api.proposals import Proof, _fresh, approve_proof
    from assistant import proposals
    from fastapi import HTTPException
    from services.config_undo import undo_revision
    from services.config_writers import writer_lock
    from services.revisions import Actor, RevisionStore

    if not eligible(person):
        return None
    journal = RevisionStore()
    with writer_lock(journal):
        recover()
        accounts = chat_links._store()
        result = None
        with accounts.transaction() as db:
            bound = take(
                db,
                accounts,
                person,
                room,
                action=action,
                native=native,
                proof=proof,
                implicit=implicit,
            )
            if bound is None:
                return None
            item = proposals.get(bound["id"])
            if not item or item["content_hash"] != bound["hash"]:
                return None
            actor = person.on_behalf_of
            name = f"{actor.name} via {person.channel}"
            if action == "apply":
                view = Proof(version=bound["version"], content_hash=bound["hash"])
                try:
                    if _fresh(item["id"], view, journal)["state"] != "pending":
                        return None
                except HTTPException:
                    return None
            elif (
                item["state"] != "approved"
                or not item["applied_revs"]
                or bound["version"] != item["applied_revs"][-1]
            ):
                return None
            _outbox(journal)
            with journal._connect() as work:
                reservation = work.execute(
                    "INSERT OR IGNORE INTO chat_decision_outbox VALUES(?,?,?,?,?,?)",
                    (item["id"], action, bound["version"], actor.id, person.channel, name),
                )
                if reservation.rowcount != 1:
                    return None
            if action == "apply":
                token = _decision.set((person, bound))
                try:
                    receipt = approve_proof(item["id"], view, person)
                    rev = receipt["applied_revs"][-1]
                except HTTPException:
                    return None
                finally:
                    _decision.reset(token)
            else:
                undone = undo_revision(bound["version"], Actor(name, "user", actor.id))
                if not undone.ok:
                    return None
                rev = undone.new_rev
            _record(db, actor.id, person.channel, rev, action)
            from services.apply_advice import public_steps

            steps = public_steps(journal.get(rev).apply_plan)
            result = {
                "steps": steps,
                "turn": db.execute(
                    "SELECT turn FROM chat_decision_turns WHERE scope=?", (_scope(person, room),)
                ).fetchone()[0],
                "revision": rev,
                "id": bound["id"],
                "hash": bound["hash"],
                "action": action,
            }
        with journal._connect() as work:
            work.execute(
                "DELETE FROM chat_decision_outbox WHERE item=? AND action=? AND version=?",
                (bound["id"], action, bound["version"]),
            )
        return result


def review_card(person, refs):
    """Only genuine tool-returned pending proposals receive an actionable exact diff."""
    from assistant import proposals

    if not eligible(person) or len(refs) != 1:
        return None
    ref = refs[0]
    item = proposals.get(ref.id)
    if (
        not item
        or item["state"] != "pending"
        or item["version"] != ref.version
        or item["content_hash"] != ref.content_hash
        or item["requested_by"] != person.on_behalf_of.id
        or item["requested_via"] != person.channel
    ):
        return None
    return _render(item)


def review_exact(person, item_id):
    from assistant import proposals

    if not eligible(person) or not PROPOSAL.fullmatch(item_id):
        return None
    item = proposals.get(item_id)
    if item and item["state"] == "pending":
        return _render(item)
    return None


def _render(item):
    fields = [
        ["Change", item["summary"]],
        ["Target", item["target"]],
        ["Version", str(item["version"])],
    ]
    for change in item["changes"]:
        path = change["path"]
        before = json.dumps(change["before"], ensure_ascii=False)
        after = json.dumps(change["after"], ensure_ascii=False)
        fields.append([path, f"{before} → {after}"])
        if item["reasons"].get(path):
            fields.append(["Reason", item["reasons"][path]])
    if len(fields) > 24 or sum(len(k) + len(v) + 4 for k, v in fields) > 3000:
        return None
    bound = {
        "action": "apply",
        "id": item["id"],
        "version": item["version"],
        "hash": item["content_hash"],
    }
    return make_card("proposal_review", fields, bound), bound


def make_card(kind, fields, bound):
    button = {
        "label": "Apply" if bound["action"] == "apply" else "Undo",
        "action": bound["action"],
        "item_id": bound["id"],
        "version": bound["version"],
        "hash": bound["hash"],
    }
    return {"kind": "card", "card": {"kind": kind, "fields": fields, "buttons": [button]}}
