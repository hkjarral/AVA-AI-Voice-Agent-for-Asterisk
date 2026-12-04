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

DAILY_APPLIES = 5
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
    columns = {r[1] for r in db.execute("PRAGMA table_info(chat_decision_turns)")}
    if "link_id" not in columns:
        db.execute("ALTER TABLE chat_decision_turns ADD COLUMN link_id TEXT")
        db.execute("DELETE FROM chat_decision_cards")
    if "threaded" not in columns:
        db.execute("ALTER TABLE chat_decision_turns ADD COLUMN threaded INTEGER NOT NULL DEFAULT 0")
    receipts = {r[1] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}
    if "privacy_notice" not in receipts:
        db.execute(
            "ALTER TABLE bot_exchange_receipts ADD COLUMN privacy_notice INTEGER NOT NULL DEFAULT 0"
        )
    db.execute("""CREATE TABLE IF NOT EXISTS chat_privacy_notices(
       link_id TEXT NOT NULL REFERENCES chat_links(id) ON DELETE CASCADE,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,PRIMARY KEY(link_id))""")
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_apply_usage(day INTEGER PRIMARY KEY, count INTEGER NOT NULL)"""
    )
    db.execute(
        """INSERT OR IGNORE INTO chat_apply_usage SELECT CAST(strftime('%s',at) AS INTEGER)/86400,COUNT(DISTINCT revision)
        FROM assistant_actions WHERE kind='approval' AND result='approved' AND revision IS NOT NULL
        GROUP BY CAST(strftime('%s',at) AS INTEGER)/86400"""
    )
    db.execute("""CREATE TABLE IF NOT EXISTS chat_review_grants(
       item TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,link_id TEXT NOT NULL,
       account_version INTEGER NOT NULL,generation INTEGER NOT NULL,scope TEXT NOT NULL,
       expires INTEGER NOT NULL,PRIMARY KEY(item,version,digest,link_id,scope))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_approval_results(
       item TEXT NOT NULL,action TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
       revision INTEGER NOT NULL,account TEXT NOT NULL,channel TEXT NOT NULL,
       day INTEGER NOT NULL,PRIMARY KEY(item,action,version,digest))""")


def install_grant_revocation(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='chat_review_account_change'"
    ).fetchone():
        # Older grants carry no evidence of intervening role changes.
        db.execute("DELETE FROM chat_review_grants")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_review_account_change AFTER UPDATE OF
        role, extra_capabilities, disabled, token_version ON accounts
        WHEN OLD.role IS NOT NEW.role OR OLD.extra_capabilities IS NOT NEW.extra_capabilities
        OR OLD.disabled IS NOT NEW.disabled OR OLD.token_version IS NOT NEW.token_version BEGIN
        DELETE FROM chat_review_grants WHERE link_id IN (SELECT id FROM chat_links WHERE account_id=OLD.id);
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_review_unlink AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_review_grants WHERE link_id=OLD.id;
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_review_relink AFTER UPDATE OF
        account_id,channel,external_id,installation_binding ON chat_links
        WHEN OLD.account_id IS NOT NEW.account_id OR OLD.channel IS NOT NEW.channel
        OR OLD.external_id IS NOT NEW.external_id OR OLD.installation_binding IS NOT NEW.installation_binding BEGIN
        DELETE FROM chat_review_grants WHERE link_id=OLD.id;
        END""")


def eligible(person, db=None, *, undo=False):
    from services import chat_actions
    from services.admin_state import AdminStateError

    if not chat_actions.direct(person):
        return False
    action = chat_actions.ACTIONS["proposal.undo" if undo else "proposal.apply"]
    if db is not None:
        return chat_actions.permitted_in(db, person, action, approve=True)
    try:
        with closing(chat_links._store()._connect()) as reader:
            return chat_actions.permitted_in(reader, person, action, approve=True)
    except (AdminStateError, OSError, sqlite3.Error):
        return False


def _scope(person, room):
    fields = [
        person.on_behalf_of.id,
        person.account_version,
        person.access_version,
        person.link_id,
        person.channel,
        person.external_id,
        person.generation,
        person.installation_binding,
        room,
    ]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _advance(db, scope, link_id, room):
    now = int(_now())
    turn = secrets.token_hex(16)
    db.execute("DELETE FROM chat_decision_turns WHERE expires<=?", (now,))
    db.execute(
        """INSERT INTO chat_decision_turns(scope,turn,expires,link_id,threaded) VALUES(?,?,?,?,?)
        ON CONFLICT(scope) DO UPDATE SET turn=excluded.turn, expires=excluded.expires,link_id=excluded.link_id,threaded=excluded.threaded""",
        (scope, turn, now + TTL, link_id, int("\n" in room)),
    )
    db.execute("""DELETE FROM chat_decision_turns WHERE rowid <=
        (SELECT rowid FROM chat_decision_turns ORDER BY rowid DESC LIMIT 1 OFFSET 4096)""")
    return turn


def advance_outbound(db, link_id):
    """A proactive DM has no native thread, and can interrupt only that link's direct room."""
    db.execute("DELETE FROM chat_decision_turns WHERE link_id=? AND threaded=0", (link_id,))


def begin_turn(person, room):
    from services import chat_actions
    if not chat_actions.direct(person):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        if chat_authority.current_in(db, store, person):
            return _advance(db, _scope(person, room), person.link_id, room)
    return None


def _valid(ref):
    return (
        isinstance(ref, dict)
        and set(ref) == {"action", "id", "version", "hash"}
        and isinstance(ref["action"], str)
        and ref["action"] in {"apply", "undo", "confirm"}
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
    if not turn or not _valid(ref):
        raise ValueError("invalid_approval_card")
    if ref["action"] == "confirm":
        from services import chat_action_dispatch
        admitted = chat_action_dispatch.load_in(db, person, room, ref, approve=True)
    else:
        admitted = eligible(person, db, undo=ref["action"] == "undo")
    if not admitted:
        raise ValueError("invalid_approval_card")
    now = int(_now())
    db.execute("""DELETE FROM chat_decision_cards WHERE expires<=? AND NOT EXISTS (
        SELECT 1 FROM chat_action_intents i WHERE i.id=chat_decision_cards.item AND i.name='call.place'
        AND i.state='draft' AND chat_decision_cards.used=0 AND i.created+1800>?)""", (now,now))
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
    from services.agent_card_recovery import stage_origin_in
    stage_origin_in(db,person,room,_receipt(receipt),ref)
    db.execute("""DELETE FROM chat_decision_cards WHERE rowid <=
        (SELECT rowid FROM chat_decision_cards ORDER BY rowid DESC LIMIT 1 OFFSET 4096)""")


def displayed(db, person, room, receipt, native):
    from services import chat_actions
    if not chat_actions.direct(person):
        return
    scope = _scope(person, room)
    receipt_hash = _receipt(receipt)
    if isinstance(native, str) and NATIVE.fullmatch(native):
        db.execute(
            """UPDATE chat_decision_cards SET native=? WHERE receipt=? AND scope=?
            AND expires>? AND native IS NULL""",
            (native, receipt_hash, scope, int(_now())),
        )
    # Delayed replies can arrive after a newer review. Preserve its bare-response
    # window only when this delivery is that very decision card.
    db.execute(
        """DELETE FROM chat_decision_turns WHERE scope=? AND NOT EXISTS (
        SELECT 1 FROM chat_decision_cards WHERE receipt=? AND scope=chat_decision_turns.scope
        AND turn=chat_decision_turns.turn AND native IS NOT NULL)""",
        (scope, receipt_hash),
    )


def take(db, store, person, room, *, action, native, proof, implicit=False, for_write=False):
    if action == "confirm":
        from services import chat_actions
        if not chat_actions.direct(person):
            return None
    elif action not in ("apply", "undo") or not eligible(person, db, undo=action == "undo"):
        return None
    if not chat_authority.current_in(db, store, person):
        return None
    scope = _scope(person, room)
    now = int(_now())
    turn = db.execute(
        "SELECT turn FROM chat_decision_turns WHERE scope=? AND expires>?", (scope, now)
    ).fetchone()
    _advance(db, scope, person.link_id, room)
    if proof is not None and (not native or not _valid(proof)):
        return None
    sql = """SELECT * FROM chat_decision_cards WHERE scope=? AND expires>? AND action=?
           AND native IS NOT NULL"""
    if not for_write:
        sql += " AND used=0"
    if implicit:
        if not native or not proof:
            return None
        rows = (
            db.execute(sql + " AND turn=? LIMIT 2", (scope, now, action, turn[0])).fetchall()
            if turn
            else []
        )
        if len(rows) != 1 or rows[0]["native"] != native:
            if not for_write:
                return None
            # A repeated bound implicit press can return only an already-completed result.
            rows = db.execute(
                sql + " AND native=? AND used=1 LIMIT 2", (scope, now, action, native)
            ).fetchall()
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
    if action == "confirm":
        from services import chat_action_dispatch
        if not chat_action_dispatch.load_in(db, person, room, bound, approve=True):
            return None
    if for_write:
        return bound, row["receipt"]
    db.execute("UPDATE chat_decision_cards SET used=1 WHERE receipt=?", (row["receipt"],))
    return bound


SUSPENDED_GUIDANCE = (
    "Chat actions are suspended by the administrator. "
    "Undo remains available in web Change History for eligible changes."
)


def suspension_notice(person, room, *, action, native, proof, implicit=False):
    """Explain only an authentic, still-owned card; confer no approval authority."""
    from services import chat_actions, chat_action_dispatch, chat_action_settings
    if not chat_actions.direct(person) or action not in {"confirm", "apply", "undo"}:
        return None
    if not isinstance(native, str) or not NATIVE.fullmatch(native):
        return None
    if proof is not None and (not _valid(proof) or proof["action"] != action):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        # Missing/corrupt policy fails closed without pretending an admin suspended it.
        master = db.execute("SELECT enabled FROM chat_action_master WHERE id=1").fetchone()
        if master is None or master[0] != 0 or not chat_authority.current_in(db, store, person):
            return None
        scope, now = _scope(person, room), int(_now())
        rows = db.execute("""SELECT * FROM chat_decision_cards WHERE scope=? AND action=?
            AND native=? AND expires>? LIMIT 2""", (scope, action, native, now)).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        bound = {"action":action, "id":row["item"], "version":row["version"], "hash":row["digest"]}
        if proof is not None and proof != bound:
            return None
        if implicit:
            turn = db.execute("SELECT turn FROM chat_decision_turns WHERE scope=? AND expires>?", (scope, now)).fetchone()
            if proof is None or turn is None or row["turn"] != turn[0] or row["used"]:
                return None
        if action == "confirm":
            loaded = chat_action_dispatch._bound(db, person, room, bound)
            if loaded is None:
                return None
            _, entry, _ = loaded
        else:
            entry = chat_actions.ACTIONS["proposal." + action]
        if (not chat_actions.authorized_in(db, person, entry, approve=True)
                or not chat_action_settings._switch(db, entry)["enabled"]):
            return None
        return SUSPENDED_GUIDANCE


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
            digest TEXT, PRIMARY KEY(item,action,version))""")
        if "digest" not in {r[1] for r in db.execute("PRAGMA table_info(chat_decision_outbox)")}:
            db.execute("ALTER TABLE chat_decision_outbox ADD COLUMN digest TEXT")


def _revision(journal, intent):
    with journal._connect() as db:
        if intent["action"] == "apply":
            condition, value = "group_id", intent["item"]
        else:
            condition, value = "undo_of", intent["version"]
        return db.execute(
            f"""SELECT rev, CAST(strftime('%s',ts) AS INTEGER)/86400 AS day FROM config_revisions WHERE {condition}=? AND
            actor_principal_id=? AND actor_id=? AND state='committed' ORDER BY rev DESC LIMIT 1""",
            (value, intent["account"], intent["actor_name"]),
        ).fetchone()


def _record(db, account, channel, revision, action, bound, day):
    from services import chat_approval_settings
    from services.assistant_actions import MAX_ACTIONS

    result = "approved" if action == "apply" else "undone"
    already_audited = db.execute(
        """SELECT 1 FROM assistant_actions WHERE kind='approval' AND result=?
        AND revision=? AND account_id=? AND channel=?""",
        (result, revision, account, channel),
    ).fetchone()
    if not already_audited:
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

    inserted = db.execute(
        """INSERT OR IGNORE INTO chat_approval_results VALUES(?,?,?,?,?,?,?,?)""",
        (bound["id"], action, bound["version"], bound["hash"], revision, account, channel, day),
    )
    limit_reached = False
    if inserted.rowcount and action == "apply" and not already_audited:
        current = db.execute(
            """INSERT INTO chat_apply_usage VALUES(?,1) ON CONFLICT(day) DO UPDATE SET count=count+1 RETURNING count""",
            (day,),
        ).fetchone()
        limit_reached = current[0] == DAILY_APPLIES
    return chat_approval_settings.record_home(
        db,
        account=account,
        channel=channel,
        revision=revision,
        action=action,
        limit_reached=limit_reached,
    )


def _clear_intent(journal, bound):
    with journal._connect() as db:
        db.execute(
            "DELETE FROM chat_decision_outbox WHERE item=? AND action=? AND version=?",
            (bound["id"], bound["action"], bound["version"]),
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
        _outbox(journal)
        with journal._connect() as db:
            pending = db.execute("SELECT * FROM chat_decision_outbox LIMIT 64").fetchall()
        for intent in pending:
            item = proposals.get(intent["item"])
            if intent["action"] == "apply" and item:
                try:
                    _settle(journal, intent["item"])
                except HTTPException as exc:
                    if exc.status_code == 503:
                        continue
                    raise
            else:
                if item:
                    proposals.current_revision(item["target"])
                with journal._connect() as check:
                    if check.execute(
                        """SELECT 1 FROM config_revisions WHERE state='pending' AND
                        ((?='apply' AND group_id=?) OR (?='undo' AND undo_of=?))""",
                        (intent["action"], intent["item"], intent["action"], intent["version"]),
                    ).fetchone():
                        continue
            written = _revision(journal, intent)
            if written:
                from services import chat_approval_settings

                # An older journal may have pruned the proposal before its audit
                # was recovered. Its revision still counts; no proof is minted.
                bound = {
                    "id": intent["item"],
                    "version": intent["version"],
                    "hash": intent["digest"] or (item["content_hash"] if item else ""),
                    "action": intent["action"],
                }
                with chat_links._store().transaction() as db:
                    _record(
                        db,
                        intent["account"],
                        intent["channel"],
                        written["rev"],
                        intent["action"],
                        bound,
                        written["day"],
                    )
                chat_approval_settings.flush_home()
            with journal._connect() as db:
                db.execute(
                    "DELETE FROM chat_decision_outbox WHERE item=? AND action=? AND version=?",
                    (intent["item"], intent["action"], intent["version"]),
                )


def decide(person, room, *, action, native, proof, implicit=False):
    from services import chat_actions
    if action not in ("apply", "undo"):
        return None
    return chat_actions.ACTIONS["proposal." + action].execute(
        person, proof, room=room, native=native, implicit=implicit
    )


def _decide_bound(person, room, *, action, native, proof, implicit=False):
    from api.proposals import Proof, approve_proof
    from services import chat_actions
    from assistant import proposals
    from fastapi import HTTPException
    from services.config_undo import undo_revision
    from services.config_writers import writer_lock
    from services.revisions import Actor, RevisionStore

    if not eligible(person, undo=action == "undo"):
        return None
    journal = RevisionStore()
    with writer_lock(journal):
        recover()
        accounts = chat_links._store()
        result = None
        with accounts.transaction() as db:
            claim = take(
                db,
                accounts,
                person,
                room,
                action=action,
                native=native,
                proof=proof,
                implicit=implicit,
                for_write=True,
            )
            if claim is None:
                return None
            bound, card_receipt = claim
            from services import agent_cancellation
            if db.execute("SELECT 1 FROM agent_card_cancellations WHERE ref_id=? AND kind='proposal'",(bound['id'],)).fetchone():
                return {'cancelled':True,'text':agent_cancellation.CANCELLED}
            recorded = db.execute(
                """SELECT revision FROM chat_approval_results WHERE item=? AND action=? AND version=? AND digest=?""",
                (bound["id"], action, bound["version"], bound["hash"]),
            ).fetchone()
            if recorded:
                db.execute("UPDATE chat_decision_cards SET used=1 WHERE receipt=?", (card_receipt,))
                first = db.execute(
                    "SELECT first_revision FROM chat_approval_settings WHERE id=1"
                ).fetchone()
                return {
                    "revision": recorded["revision"],
                    "replayed": True,
                    "first_use": first and first[0] == recorded["revision"],
                }
            day = int(_now()) // 86400
            usage = db.execute("SELECT count FROM chat_apply_usage WHERE day=?", (day,)).fetchone()
            if action == "apply" and usage and usage[0] >= DAILY_APPLIES:
                return None
            item = proposals.get(bound["id"])
            if not item or item["content_hash"] != bound["hash"]:
                return None
            actor = person.on_behalf_of
            name = f"{actor.name} via {person.channel}"
            registered = chat_actions.ACTIONS["proposal." + action]
            if not registered.precheck(item, bound, actor, journal):
                return None
            if action == "apply":
                view = Proof(version=bound["version"], content_hash=bound["hash"])
            _outbox(journal)
            with journal._connect() as work:
                if (
                    action == "apply"
                    and work.execute(
                        "SELECT 1 FROM chat_decision_outbox WHERE action='apply' LIMIT 1"
                    ).fetchone()
                ):
                    # Undetermined writes may still consume today's last slot.
                    return None
                reservation = work.execute(
                    """INSERT OR IGNORE INTO chat_decision_outbox
                    (item,action,version,account,channel,actor_name,digest) VALUES(?,?,?,?,?,?,?)""",
                    (
                        item["id"],
                        action,
                        bound["version"],
                        actor.id,
                        person.channel,
                        name,
                        bound["hash"],
                    ),
                )
                if reservation.rowcount != 1:
                    return None
            if action == "apply":
                token = _decision.set((person, bound))
                try:
                    receipt = approve_proof(item["id"], view, person)
                    rev = receipt["applied_revs"][-1]
                except Exception:
                    # The journal owns the outcome when the writer raised after persisting.
                    # Recover existing writes only. An unknown durable state remains fenced.
                    from api.proposals import _settle

                    with journal._connect() as work:
                        states = {
                            r[0]
                            for r in work.execute(
                                "SELECT state FROM config_revisions WHERE group_id=?",
                                (bound["id"],),
                            )
                        }
                    if "pending" in states or len(states) > 1:
                        return None
                    try:
                        _settle(journal, bound["id"])
                    except HTTPException as exc:
                        if exc.status_code == 503:
                            return None
                        raise
                    if states != {"committed"}:
                        _clear_intent(journal, bound)
                        return None
                    written = _revision(
                        journal,
                        {
                            "item": bound["id"],
                            "action": "apply",
                            "version": bound["version"],
                            "account": actor.id,
                            "actor_name": name,
                        },
                    )
                    if not written:
                        return None
                    rev = written["rev"]
                finally:
                    _decision.reset(token)
            else:
                undone = undo_revision(bound["version"], Actor(name, "user", actor.id))
                if not undone.ok:
                    _clear_intent(journal, bound)
                    return None
                rev = undone.new_rev
            first_use = _record(db, actor.id, person.channel, rev, action, bound, day)
            db.execute("UPDATE chat_decision_cards SET used=1 WHERE receipt=?", (card_receipt,))
            from services.apply_advice import public_steps

            steps = public_steps(journal.get(rev).apply_plan)
            result = {
                "first_use": first_use,
                "steps": steps,
                "turn": db.execute(
                    "SELECT turn FROM chat_decision_turns WHERE scope=?", (_scope(person, room),)
                ).fetchone()[0],
                "revision": rev,
                "id": bound["id"],
                "hash": bound["hash"],
                "action": action,
            }
        from services import chat_approval_settings

        chat_approval_settings.flush_home()
        _clear_intent(journal, bound)
        return result


def _grant(db, person, room_scope, item):
    now = int(_now())
    db.execute("DELETE FROM chat_review_grants WHERE expires<=?", (now,))
    db.execute(
        """INSERT OR REPLACE INTO chat_review_grants VALUES(?,?,?,?,?,?,?,?)""",
        (
            item["id"],
            item["version"],
            item["content_hash"],
            person.link_id,
            person.account_version,
            person.generation,
            room_scope,
            now + 86400,
        ),
    )
    db.execute("""DELETE FROM chat_review_grants WHERE rowid <=
        (SELECT rowid FROM chat_review_grants ORDER BY rowid DESC LIMIT 1 OFFSET 4096)""")


def allow_review_from_browser(actor, link_id, item_id, version, digest):
    from services.route_policy import SESSION_APPROVAL, permits
    from services.config_writers import writer_lock
    from services.admin_state_migration import journal_path
    from assistant import proposals

    if not actor or not permits(SESSION_APPROVAL, actor, ""):
        return False
    with writer_lock(journal_path()):
        item = proposals.get(item_id)
        if (
            not item
            or item["state"] != "pending"
            or (item["version"], item["content_hash"]) != (version, digest)
        ):
            return False
        store = chat_links._store()
        with store.transaction() as db:
            link = db.execute(
                """SELECT l.channel,l.external_id,i.generation,i.binding FROM chat_links l
                JOIN active_chat_installations i ON l.installation_binding=i.binding AND l.channel=i.channel
                WHERE l.id=? AND l.account_id=?""",
                (link_id, actor.id),
            ).fetchone()
            if not link:
                return False
            person = chat_authority._resolve(
                db,
                store,
                link["channel"],
                link["external_id"],
                None,
                link["generation"],
                link["binding"],
            )
            if not eligible(person, db) or person.on_behalf_of.id != actor.id:
                return False
            _grant(db, person, "browser", item)
        return True


def grant_prepared_review(person, room, refs):
    """An authoritative draft result grants review to the exact linked conversation which requested it."""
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
    store = chat_links._store()
    with store.transaction() as db:
        if not eligible(person, db) or not chat_authority.current_in(db, store, person):
            return None
        _grant(db, person, _scope(person, room), item)
    return item


def review_card(person, room, refs):
    item = grant_prepared_review(person, room, refs)
    return _offered(person, item, room) if item else None


def review_exact(person, room, item_id):
    return review_many(person, room, {item_id}).get(item_id)


def _reviewable_items(person, room, item_ids):
    from assistant import proposals

    ids = tuple(item for item in item_ids if PROPOSAL.fullmatch(item))
    if not ids:
        return (), False
    store = chat_links._store()
    with store.transaction() as db:
        if not eligible(person, db) or not chat_authority.current_in(db, store, person):
            return (), False
        slots = ",".join("?" for _ in ids)
        rows = db.execute(
            f"""SELECT item,version,digest FROM chat_review_grants WHERE
                item IN ({slots}) AND link_id=? AND account_version=? AND generation=?
                AND scope IN (?,'browser') AND expires>?""",
            (*ids, person.link_id, person.account_version, person.generation, _scope(person, room), int(_now())),
        )
        grants = {(r["item"], r["version"], r["digest"]) for r in rows}
        shown = _privacy_shown(db, person)
    return tuple(item for item in proposals.pending_many({key[0] for key in grants})
                 if (item["id"], item["version"], item["content_hash"]) in grants), shown


def reviewable_reference(person, room, item_id):
    """Validate existing grants; pending reads may expire stale proposals, never mint authority."""
    items, _ = _reviewable_items(person, room, {item_id})
    return any(item["id"] == item_id for item in items)


def review_many(person, room, item_ids):
    items, shown = _reviewable_items(person, room, item_ids)
    offers = {}
    for item in items:
        offer = _offer(person, item, shown, room)
        if offer:
            offers[item["id"]] = offer
    return offers


def _privacy_shown(db, person):
    return db.execute(
        """SELECT 1 FROM chat_privacy_notices WHERE link_id=? AND account_version=? AND generation=?""",
        (person.link_id, person.account_version, person.generation),
    ).fetchone() is not None


def _offered(person, item, room):
    with closing(chat_links._store()._connect()) as db:
        return _offer(person, item, _privacy_shown(db, person), room)


def _offer(person, item, shown, room):
    if not shown:
        company = {"telegram": "Telegram", "slack": "Slack", "whatsapp": "WhatsApp"}[person.channel]
        return {
            "kind": "text",
            "_privacy_notice": True,
            "text": f"Change text, including agent prompt and greeting wording, is sent to and stored by {company}. "
            f"To view this change here, ask again to see proposal {item['id']}.",
        }, None
    with chat_links._store().transaction() as db:
        from services.agent_card_recovery import stamp_in, Proof, MetadataFull
        try:
            origin = stamp_in(db,person,room,item['id'])
        except MetadataFull:
            return {"kind": "text", "text": "Approval metadata is full. Resolve existing approvals or review this proposal in Admin Change History."}, None
    offer = _render(item)
    if offer:
        return offer[0], Proof(offer[1], origin)
    return offer


def _render(item):
    fields = [
        [
            "Privacy",
            "The change text below, including agent prompt and greeting wording, is sent to and stored by your chat company.",
        ],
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
    from assistant.review_quotes import fields_for_chat
    fields.extend(fields_for_chat(item.get("operator_quotes", {})))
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
        "label": {"apply": "Apply", "undo": "Undo", "confirm": "Confirm"}[bound["action"]],
        "action": bound["action"],
        "item_id": bound["id"],
        "version": bound["version"],
        "hash": bound["hash"],
    }
    buttons=[button]
    if kind in {"action_review","proposal_review"}:
        buttons.append({**button,"label":"Cancel","action":"cancel"})
    return {"kind": "card", "card": {"kind": kind, "fields": fields, "buttons": buttons}}
