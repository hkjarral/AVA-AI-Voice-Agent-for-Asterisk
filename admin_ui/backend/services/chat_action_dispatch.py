"""Durable Core approvals for registered actions whose effects have no revision journal."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time

from services import chat_approval, chat_authority, chat_links

_now = time.time
RETRY_SECONDS = 15
WAIT_SECONDS = 300
MAX_PRECHECKS = 20
RETENTION = 86400
BATCH = 32


@dataclass(frozen=True)
class Refuse:
    text: str


@dataclass(frozen=True)
class Defer:
    text: str


@dataclass(frozen=True)
class AwaitingEvidence:
    text: str


@dataclass(frozen=True)
class Unknown:
    text: str


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_action_intents(
        id TEXT PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL,
        account_id TEXT NOT NULL, payload TEXT NOT NULL, scope TEXT NOT NULL, link_id TEXT NOT NULL, room TEXT NOT NULL,
        channel TEXT NOT NULL, generation INTEGER NOT NULL, binding TEXT NOT NULL,
        title TEXT NOT NULL, state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
        created INTEGER NOT NULL, updated INTEGER NOT NULL, deadline INTEGER NOT NULL,
        next_check INTEGER NOT NULL DEFAULT 0, checks INTEGER NOT NULL DEFAULT 0,
        was_deferred INTEGER NOT NULL DEFAULT 0, home_pending INTEGER NOT NULL DEFAULT 0,
        notice TEXT, receipt TEXT, lease INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_action_due ON chat_action_intents(state,next_check)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_action_links ON chat_action_intents(link_id,created)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_action_notices ON chat_action_intents(channel,binding,notice)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS chat_action_receipts ON chat_action_intents(receipt)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_action_usage(
        name TEXT NOT NULL, day INTEGER NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(name,day))""")


def usage_in(db, name):
    day = int(_now()) // 86400
    if name == "proposal.apply":
        row = db.execute("SELECT count FROM chat_apply_usage WHERE day=?", (day,)).fetchone()
    elif name == "proposal.undo":
        row = db.execute("SELECT count(*) FROM chat_approval_results WHERE day=? AND action='undo'", (day,)).fetchone()
    else:
        row = db.execute("SELECT count FROM chat_action_usage WHERE name=? AND day=?", (name, day)).fetchone()
    return row[0] if row else 0


def _digest(name, version, payload):
    return hashlib.sha256(json.dumps([name, version, payload], separators=(",", ":")).encode()).hexdigest()


def issue(person, room, name, inputs):
    """Public inputs can never supply a server-owned observation or revision."""
    from services import chat_actions
    action = chat_actions.ACTIONS.get(name)
    if action is None or action.prepare is not None:
        return None
    return _issue_bound(person, room, name, inputs)


def _issue_bound(person, room, name, inputs, *, operator_quotes=None, db=None):
    from services import chat_actions
    action = chat_actions.ACTIONS.get(name)
    if action is None or name in {"proposal.apply", "proposal.undo"} or not chat_actions.direct(person):
        return None
    if not isinstance(room, str):
        return None
    if person.channel == "slack":
        if not re.fullmatch(r"D[A-Z0-9]{1,31}(?:\n[0-9]{1,12}\.[0-9]{6})?", room):
            return None
    elif room != person.external_id:
        return None
    # Validate the wire-shaped representation again even if the caller supplied a model.
    try:
        model = action.bound_inputs or action.inputs
        if action.prepare is not None and type(inputs) is not model:
            return None
        values = inputs.model_dump(mode="json") if isinstance(inputs, model) else inputs
        typed = model.model_validate(values, strict=True, extra="forbid")
        document = typed.model_dump(mode="json")
        if operator_quotes:
            document = {"_review_inputs": document, "operator_quotes": operator_quotes}
        payload = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return None
    if len(payload.encode()) > (32768 if action.bound_inputs else 4096):
        return None
    now = int(_now())
    version = action.version
    if type(version) is not int or not 1 <= version < 2**63:
        return None
    digest = _digest(name, version, payload)
    ident = secrets.token_hex(16)
    with (nullcontext(db) if db is not None else chat_links._store().transaction()) as db:
        if not (chat_actions.permitted_in(db, person, action, approve=False)
                and chat_actions.permitted_in(db, person, action, approve=True)):
            return None
        # Keep old receipts for replay only while useful. Unsettled effects are never evicted.
        _prune(db, now)
        if db.execute("SELECT count(*) FROM chat_action_intents").fetchone()[0] >= 4096:
            return None
        if db.execute("""SELECT count(*) FROM chat_action_intents WHERE link_id=?
                        AND state='draft' AND deadline>?""", (person.link_id, now)).fetchone()[0] >= 32:
            return None
        db.execute("""INSERT INTO chat_action_intents(id,name,version,digest,account_id,payload,scope,link_id,room,
                   channel,generation,binding,title,state,created,updated,deadline)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?,?)""",
                   (ident, name, version, digest, person.on_behalf_of.id, payload, chat_approval._scope(person, room), person.link_id,
                    room, person.channel, person.generation, person.installation_binding, action.title,
                    now, now, now + chat_approval.TTL))
        from services.agent_card_recovery import stamp_in, Proof
        origin = stamp_in(db, person, room, ident)
    return Proof({"action":"confirm", "id":ident, "version":version, "hash":digest}, origin)


def _stored_inputs(action, payload):
    document = json.loads(payload)
    if set(document) == {"_review_inputs", "operator_quotes"}:
        payload = json.dumps(document["_review_inputs"])
    return (action.bound_inputs or action.inputs).model_validate_json(payload, strict=True)


def _bound(db, person, room, ref, *, allow_expired=False):
    from services import chat_actions
    if (not chat_actions.direct(person) or not isinstance(ref, dict) or set(ref) != {"action", "id", "version", "hash"}
        or ref["action"] != "confirm" or type(ref["version"]) is not int
        or not isinstance(ref["id"], str) or not isinstance(ref["hash"], str)):
        return None
    row = db.execute("""SELECT * FROM chat_action_intents WHERE id=? AND version=? AND digest=? AND scope=?""",
                     (ref["id"], ref["version"], ref["hash"], chat_approval._scope(person, room))).fetchone()
    if row is None or row["digest"] != _digest(row["name"], row["version"], row["payload"]):
        return None
    action = chat_actions.ACTIONS.get(row["name"])
    if action is None or action.version != row["version"] or (not allow_expired and row["state"] == "draft" and row["deadline"] <= int(_now())):
        return None
    try:
        inputs = _stored_inputs(action, row["payload"])
    except (ValueError, TypeError):
        return None
    return row, action, inputs


def load_in(db, person, room, ref, *, approve=False):
    from services import chat_actions
    bound = _bound(db, person, room, ref)
    if bound is None:
        return None
    _, action, inputs = bound
    return (action, inputs) if chat_actions.permitted_in(db, person, action, approve=approve) else None


def load(person, room, ref):
    with chat_links._store().transaction() as db:
        return load_in(db, person, room, ref)


def _card(row):
    return {"kind":"card", "card":{"kind":"action_result", "buttons":[],
            "fields":[["Action", row["title"]], ["Status", row["result"] or "Approval received."]]}}


def _text(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 800


def _finish(db, row, state, message, *, notify=False):
    db.execute("""UPDATE chat_action_intents SET state=?,result=?,updated=?,
        home_pending=?,notice=CASE WHEN was_deferred OR ? THEN 'due' ELSE NULL END WHERE id=?""",
        (state, message, int(_now()), state in {"done", "unknown"}, notify, row["id"]))
    if state in {"done", "unknown"}:
        from services.assistant_actions import MAX_ACTIONS
        entry = db.execute("""INSERT INTO assistant_actions(at,account_id,channel,kind,result)
            VALUES(strftime('%Y-%m-%dT%H:%M:%SZ','now'),(SELECT id FROM accounts WHERE id=?),?,'dispatch',?)""",
            (row["account_id"], row["channel"], "completed" if state == "done" else state))
        db.execute("DELETE FROM assistant_actions WHERE id<=?", (entry.lastrowid - MAX_ACTIONS,))
    return _card(db.execute("SELECT * FROM chat_action_intents WHERE id=?", (row["id"],)).fetchone())


def _unknown(db, row, *, notify):
    guide = ("Check Home and Docker Services for the current service status before requesting another restart."
             if row["name"] == "service.restart" else
             "Check the affected resource in AVA before making another request.")
    return _finish(db, row, "unknown", f"AVA cannot confirm whether this action happened. {guide}", notify=notify)


def _advance(db, row, person, action, inputs, *, dispatch=False):
    from services import chat_action_settings, chat_actions
    now = int(_now())
    if action.name == "call.place":
        from services.chat_call_flow import editing_in
        if editing_in(db,inputs):
            return {"kind":"text","text":"This draft is being edited. Finish the edit or cancel this request before approving."}
    if row["state"] != "draft" and (now >= row["deadline"] or row["checks"] >= MAX_PRECHECKS):
        return _finish(db, row, "expired", "Approval expired while waiting. Request a fresh review if needed.")
    if person is None or not chat_actions.permitted_in(db, person, action, approve=True):
        return _finish(db, row, "refused", "The action was turned off or your access changed. Nothing was dispatched.")
    enabled, ceiling = chat_action_settings.policy_in(db, action.name)
    if not enabled:
        return _finish(db, row, "refused", "This action was turned off. Nothing was dispatched.")
    reservations = db.execute("""SELECT count(*) FROM chat_action_intents WHERE name=? AND state='reserved'
        AND deadline>? AND id!=?""", (action.name, now, row["id"])).fetchone()[0]
    if ceiling is not None and usage_in(db, action.name) + reservations >= ceiling:
        return _finish(db, row, "refused", "Today's action limit has been reached. It resets at 00:00 UTC.")
    try:
        checked = action.precheck(person, inputs)
    except Exception:
        return _finish(db, row, "refused", "AVA could not verify that this action can run. Please check its status.")
    if isinstance(checked, Defer) and _text(checked.text):
        # Count and deadline begin with the first approved, unsuccessful precheck.
        message = f"{checked.text} AVA will wait up to {WAIT_SECONDS // 60} minutes and send the result here."
        db.execute("""UPDATE chat_action_intents SET state='deferred',result=?,was_deferred=1,
                   next_check=?,updated=?,checks=checks+1,deadline=? WHERE id=?""",
                   (message, now + RETRY_SECONDS, now, row["deadline"] if row["was_deferred"]
                    else now + WAIT_SECONDS, row["id"]))
        return _card(db.execute("SELECT * FROM chat_action_intents WHERE id=?", (row["id"],)).fetchone())
    if checked is not None:
        explanation = checked.text if isinstance(checked, Refuse) and _text(checked.text) else "AVA could not verify this action."
        return _finish(db, row, "refused", explanation)
    if not dispatch:
        if action.name == "call.place":
            winner = db.execute("""INSERT OR IGNORE INTO chat_call_approvals(job_id,version,intent_id,created)
                                VALUES(?,?,?,?)""",(inputs.job_id,inputs.version,row["id"],now))
            if not winner.rowcount:
                return _finish(db, row, "refused", "This version already received an approval. Check Calling for its status.")
        db.execute("""UPDATE chat_action_intents SET state='reserved',updated=?,deadline=?
            WHERE id=?""", (now, now + WAIT_SECONDS, row["id"]))
        return None
    # Committing this marker and usage is the last step before invoking the external operation.
    # Its budget is consumed even if evidence of the external outcome is later lost.
    db.execute("""INSERT INTO chat_action_usage VALUES(?,?,1)
        ON CONFLICT(name,day) DO UPDATE SET count=count+1""", (action.name, now // 86400))
    db.execute("UPDATE chat_action_intents SET state='dispatching',updated=?,deadline=? WHERE id=?", (now, now + action.observation_timeout, row["id"]))
    return None


def decide(person, room, *, action, native, proof, implicit=False):
    if action != "confirm":
        return None
    store = chat_links._store()
    with store.transaction() as db:
        claim = chat_approval.take(db, store, person, room, action=action, native=native,
                                  proof=proof, implicit=implicit, for_write=True)
        if not claim:
            return None
        ref, receipt = claim
        bound = _bound(db, person, room, ref)
        if bound is None:
            return None
        row, entry, inputs = bound
        if entry.name == "call.place" and implicit:
            return None
        if row["state"] != "draft":
            return _card(row)
        if entry.name == "call.place":
            from services.chat_call_flow import editing_in
            if editing_in(db,inputs):
                return {"kind":"text","text":"This draft is being edited. Finish the edit or cancel this request before approving."}
        db.execute("UPDATE chat_decision_cards SET used=1 WHERE receipt=?", (receipt,))
        response = _advance(db, row, person, entry, inputs)
        if response is not None:
            return response
    return _dispatch(ref["id"])


def _actor(db, store, row):
    link = db.execute("SELECT external_id FROM chat_links WHERE id=?", (row["link_id"],)).fetchone()
    if not link:
        return None
    person = chat_authority._resolve(db, store, row["channel"], link[0], None, row["generation"], row["binding"])
    if person is None or chat_approval._scope(person, row["room"]) != row["scope"]:
        return None
    return person


@contextmanager
def _execution_lock(ident):
    # Kernel releases the lock on process exit. A worker can distinguish a crashed
    # process from an active delivery, independent of external action duration.
    from services.admin_state import validate_admin_state
    directory = validate_admin_state()
    if directory is None:
        raise OSError("Chat action locks require private Admin storage.")
    fd = os.open(directory / f".chat-action-{int(ident[0], 16)}.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _record_delayed_refusal(store, ident, message):
    """The service worker can prove it stopped before sending the side effect."""
    if not _text(message):
        return
    with store.transaction() as db:
        row = db.execute("SELECT * FROM chat_action_intents WHERE id=?", (ident,)).fetchone()
        if row and row["state"] in {"dispatching", "observing"}:
            _finish(db, row, "refused", message, notify=True)


def _dispatch(ident, *, background=False):
    """Action callbacks must enforce a bounded external I/O timeout in their own client."""
    store = chat_links._store()
    with _execution_lock(ident) as acquired:
        with store.transaction() as db:
            row = db.execute("SELECT * FROM chat_action_intents WHERE id=?", (ident,)).fetchone()
            if row is None:
                return None
            if not acquired:
                # The holder may be running a different action in this lock stripe.
                # If this is our only response, guarantee eventual result delivery.
                if not background and row["state"] in {"reserved", "dispatching"}:
                    db.execute("UPDATE chat_action_intents SET was_deferred=1 WHERE id=?", (ident,))
                return _card(row)
            observing = row["state"] in {"dispatching", "observing"}
            if observing:
                from services import chat_actions
                action = chat_actions.ACTIONS.get(row["name"])
                if (action is None or not action.observe or action.version != row["version"]
                        or row["digest"] != _digest(row["name"], row["version"], row["payload"])
                        or int(_now()) >= row["deadline"]):
                    return _unknown(db, row, notify=True)
                if row["next_check"] > int(_now()) and row["state"] == "observing":
                    return _card(row)
                try:
                    inputs = _stored_inputs(action, row["payload"])
                except (ValueError, TypeError):
                    return _unknown(db, row, notify=True)
            else:
                if row["state"] not in {"reserved", "deferred"}:
                    return _card(row)
                person = _actor(db, store, row)
                ref = {"action":"confirm", "id":ident, "version":row["version"], "hash":row["digest"]}
                bound = _bound(db, person, row["room"], ref) if person else None
                if bound is None:
                    return _finish(db, row, "refused", "The action or its authorization changed. Nothing was dispatched.")
                _, action, inputs = bound
                if row["state"] == "deferred" and row["next_check"] > int(_now()) and row["deadline"] > int(_now()):
                    return _card(row)
                if background:
                    db.execute("UPDATE chat_action_intents SET was_deferred=1 WHERE id=?", (ident,))
                # Recheck safety even for a reserved intent. Calls, authorization or the UTC
                # day may have changed between initial approval and this dispatch boundary.
                response = _advance(db, row, person, action, inputs, dispatch=True)
                if response is not None:
                    return response
        if observing:
            # External inspection happens outside the account-store transaction. The
            # same process lock covers dispatch and observation; neither path resends.
            try:
                message = action.observe(inputs)
            except Exception:
                message = None
            with store.transaction() as db:
                latest = db.execute("SELECT * FROM chat_action_intents WHERE id=?", (ident,)).fetchone()
                if latest and latest["state"] == "refused":
                    return _card(latest)
                if isinstance(message, Unknown) and _text(message.text):
                    return _finish(db, row, "unknown", message.text, notify=True)
                if isinstance(message, Refuse) and _text(message.text):
                    return _finish(db, row, "refused", message.text, notify=True)
                if _text(message):
                    return _finish(db, row, "done", message, notify=True)
                return _await_evidence(db, row, "AVA is checking the result. Look on Home for its status.")
        try:
            if action.reports_delayed_refusal:
                result = action.execute(person, inputs, on_refusal=lambda text: _record_delayed_refusal(store, ident, text))
            else:
                result = action.execute(person, inputs)
        except Exception:
            result = None
        with store.transaction() as db:
            if action.reports_delayed_refusal:
                latest = db.execute("SELECT * FROM chat_action_intents WHERE id=?", (ident,)).fetchone()
                if latest and latest["state"] == "refused":
                    return _card(latest)
            if isinstance(result, AwaitingEvidence) and action.observe and _text(result.text):
                return _await_evidence(db, row, result.text)
            if isinstance(result, Refuse) and _text(result.text):
                return _finish(db, row, "refused", result.text)
            if not _text(result):
                return _unknown(db, row, notify=False)
            return _finish(db, row, "done", result)


def _await_evidence(db, row, message):
    now = int(_now())
    db.execute("""UPDATE chat_action_intents SET state='observing',result=?,updated=?,
               next_check=?,was_deferred=1 WHERE id=?""", (message, now, now + RETRY_SECONDS, row["id"]))
    return _card(db.execute("SELECT * FROM chat_action_intents WHERE id=?", (row["id"],)).fetchone())


def _prune(db, now):
    db.execute("""DELETE FROM chat_action_intents WHERE id IN (SELECT id FROM chat_action_intents
        WHERE (state='draft' AND deadline<=? AND (name!='call.place' OR created+1800<=?)) OR
        (state IN ('done','refused','expired','unknown','cancelled','replaced') AND home_pending=0 AND updated<?) LIMIT 64)""",
        (now, now, now - RETENTION))
    db.execute("DELETE FROM chat_action_usage WHERE day<?", (now // 86400 - 1,))


def recover():
    from services.admin_state import configured_state_dir
    root = configured_state_dir()
    if root is None or not (root / "accounts.db").is_file():
        return
    store = chat_links._store()
    now = int(_now())
    with store.transaction() as db:
        _prune(db, now)
        due = db.execute("""SELECT id FROM chat_action_intents WHERE state IN ('dispatching','reserved')
            OR (state IN ('deferred','observing') AND next_check<=?) ORDER BY updated,id LIMIT ?""", (now, BATCH)).fetchall()
    for row in due:
        _dispatch(row["id"], background=True)
    flush_home()


def flush_home():
    from services import alerts
    from services.admin_state import AdminStateError
    try:
        with chat_links._store().transaction() as db:
            rows = db.execute("SELECT * FROM chat_action_intents WHERE home_pending=1 LIMIT ?", (BATCH,)).fetchall()
            if not rows:
                return
            with alerts._db() as dest:
                for row in rows:
                    unknown = row["state"] == "unknown"
                    kind = "chat_action_unknown" if unknown else "chat_action_completed"
                    detail = row["result"] if unknown else f'{row["title"]} completed after chat approval.'
                    dest.execute("""INSERT OR IGNORE INTO alerts(id,kind,subject,severity,summary,detail,first_seen,last_seen,state)
                        VALUES(?,?,?,?,?,?,?,?,'open')""", ("chat-action-" + row["id"], kind, row["id"],
                        "warning" if unknown else "info", row["title"], detail, row["updated"], row["updated"]))
            db.executemany("UPDATE chat_action_intents SET home_pending=0 WHERE id=?", [(row["id"],) for row in rows])
    except (OSError, sqlite3.Error, AdminStateError):
        logging.getLogger(__name__).warning("Chat action Home notification deferred")


def notice_items(db, cmd):
    """A signed poll lists opaque handles only, scoped to its current installation."""
    now = int(_now())
    scope = (cmd.channel, cmd.generation, cmd.installation_binding)
    db.execute("""UPDATE chat_action_intents SET notice=CASE WHEN notice='attempted' THEN 'uncertain' ELSE 'due' END,
        receipt=NULL,lease=NULL WHERE channel=? AND generation=? AND binding=?
        AND notice IN ('attempted','claimed') AND lease<=?""", (*scope, now))
    rows = db.execute("""SELECT id FROM chat_action_intents WHERE channel=? AND generation=? AND binding=?
        AND notice='due' AND (lease IS NULL OR lease<=?) ORDER BY updated,id LIMIT 8""", (*scope, now))
    return [{"handle":r["id"], "state":"due"} for r in rows]


def notice_exchange(db, store, cmd):
    """One native attempt per result; uncertain sends may be read on the original card."""
    from services import chat_actions, chat_subscriptions
    scope = (cmd.channel, cmd.generation, cmd.installation_binding)
    now = int(_now())
    if cmd.op == "claim":
        row = db.execute("""SELECT * FROM chat_action_intents WHERE channel=? AND generation=? AND binding=?
            AND id=? AND notice IS NOT NULL""", (*scope, cmd.handle)).fetchone()
    else:
        row = db.execute("""SELECT * FROM chat_action_intents WHERE channel=? AND generation=? AND binding=?
            AND receipt=?""", (*scope, chat_subscriptions._digest(cmd.receipt))).fetchone()
    if row is None:
        return None
    if cmd.op == "finish":
        if row["notice"] == cmd.outcome:
            return {"state":cmd.outcome}
        if row["notice"] != "attempted" and not (row["notice"] == "claimed" and cmd.outcome == "held"):
            raise chat_subscriptions.Conflict()
        # A hold precedes a native send; retry while the stored result is retained.
        db.execute("UPDATE chat_action_intents SET notice=?,lease=? WHERE id=?",
                   ("due" if cmd.outcome == "held" else cmd.outcome, now + 60, row["id"]))
        return {"state":cmd.outcome}
    if cmd.op == "claim":
        if row["notice"] != "due" or (row["lease"] or 0) > now:
            raise chat_subscriptions.Conflict()
    elif row["notice"] != "claimed" or row["lease"] <= now:
        raise chat_subscriptions.Conflict()
    person = _actor(db, store, row)
    entry = chat_actions.ACTIONS.get(row["name"])
    if not person or not entry or not person.has(entry.approve_capability):
        db.execute("UPDATE chat_action_intents SET notice='withheld',receipt=NULL WHERE id=?", (row["id"],))
        return {"state":"held"}
    # Result messages are direct follow-ups. Never replace one with a report template.
    if chat_subscriptions._delivery_mode(db, person, now) != {"mode":"text"}:
        db.execute("UPDATE chat_action_intents SET notice='due',lease=?,receipt=NULL WHERE id=?", (now + 60, row["id"]))
        return {"state":"held"}
    if cmd.op == "claim":
        receipt = secrets.token_urlsafe(32)
        db.execute("UPDATE chat_action_intents SET notice='claimed',receipt=?,lease=? WHERE id=?",
                   (chat_subscriptions._digest(receipt), now + 60, row["id"]))
    else:
        receipt = cmd.receipt
        db.execute("UPDATE chat_action_intents SET notice='attempted',lease=? WHERE id=?", (now + 60, row["id"]))
        if "\n" not in row["room"]:
            chat_approval.advance_outbound(db, person.link_id)
        else:
            db.execute("DELETE FROM chat_decision_turns WHERE scope=?", (row["scope"],))
    result = {"receipt":receipt, "destination":person.external_id, "destination_kind":"direct", "mode":"text"}
    if cmd.op == "attempt":
        factual=None
        if row["name"] == "call.place":
            from services.chat_call_flow import result_for_intent
            factual=result_for_intent(row,person)
        result["card"] = (factual or _card(row))["card"]
        if cmd.channel == "slack":
            room, _, thread = row["room"].partition("\n")
            result["approved_room"] = room
            if thread:
                result["thread_ts"] = thread
    return result
