"""Core-admitted agent turns: who asked, in which conversation, under which authority.

A conversation is the chat memory room (its ``epoch`` key): retiring the room for a
relink, unlink, access or group change revokes the investigations bound to it. A turn
records the sender's link, audience and an authority hash at admission. Every agent call
re-resolves the sender from Core's own records and is refused as ``stale_turn`` when the
turn is no longer live, the epoch moved, or the authority hash differs.
"""
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import secrets
import time

from services import agent_store

_now = time.time
QUEUE_LIMIT = 3
QUEUE_SECONDS = 600
IDLE_SECONDS = 6 * 3600  # Investigations waiting on a card or a dispatch.
IDLE_CLOSE_MINUTES = 30
NEAR_SHARE = 0.15  # Under this share of the round or tool-call ceiling left, the next message starts fresh.
CARRYOVER_CHARS = 600
CARRY_REASONS = ("idle", "budget")
TURN_ROUNDS = 6
TURN_TOOL_CALLS = 12
VERIFY_ROUNDS = 3
VERIFY_TOOL_CALLS = 6
NEW_TOPIC = "new topic"
OPEN = ("active", "awaiting_approval", "awaiting_dispatch")
DEFAULT_BUDGET = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800}
LIVE = agent_store.LIVE_TURN


class Stale(Exception):
    pass


class Locked(Exception):
    """The investigation is verifying or awaiting a card; it cannot be replaced."""


class ReasonRefused(Exception):
    """Core's own records do not support the stated reason for a new investigation."""


class Exhausted(Exception):
    def __init__(self, which):
        self.which = which
        super().__init__(which)


@dataclass(frozen=True)
class Turn:
    turn_id: str
    investigation: str
    conversation: str
    conversation_epoch: int
    sender_link_id: str
    audience: str
    capabilities_hash: str
    state: str
    verify_only: bool = False
    taint: bool = False
    room: str = ""


@dataclass(frozen=True)
class Admitted:
    turn: Turn


@dataclass(frozen=True)
class Queued:
    position: int


@dataclass(frozen=True)
class Full:
    pass


def authority_hash(principal):
    """Everything that decides what this sender may see or do, never the message itself."""
    person = getattr(principal, "on_behalf_of", None)
    document = {
        "kind": principal.kind, "id": principal.id, "caps": sorted(principal.capabilities),
        "admin": bool(principal.is_admin), "audience": getattr(principal, "audience", ""),
        "group": getattr(principal, "group_id", None), "link": getattr(principal, "link_id", ""),
        "account_version": getattr(principal, "account_version", 0), "generation": getattr(principal, "generation", 0),
        "binding": getattr(principal, "installation_binding", ""), "access": getattr(principal, "access_version", ""),
        "person": None if person is None else [person.kind, person.id, sorted(person.capabilities), bool(person.is_admin)],
    }
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _turn(row, investigation, room=""):
    return Turn(row["turn_id"], row["investigation"], row["conversation"], row["conversation_epoch"],
                row["sender_link_id"], row["audience"], row["capabilities_hash"], row["state"],
                bool(investigation["verify_only"]), bool(investigation["taint"]), room)


def _near_ceiling(db, investigation, budget):
    used = _used(db, investigation)
    return (any(budget[key] - used[key] < NEAR_SHARE * budget[key] for key in ("rounds", "tool_calls"))
            or any(used[key] >= budget[key] for key in ("prompt_tokens", "model_wall_s")))


def _close_reason(db, row, now, budget):
    """Why an open investigation should not take the next message, or None to keep it."""
    idle = (row["last_turn_at"] or row["opened_at"])
    if row["state"] != "active" or row["verify_only"]:
        # Waiting on a card or a dispatch, or verifying: only the long idle limit applies.
        return "idle" if idle + IDLE_SECONDS <= now else None
    if idle + 60 * budget.get("idle_close_minutes", IDLE_CLOSE_MINUTES) <= now:
        return "idle"
    return "budget" if _near_ceiling(db, row["id"], {**DEFAULT_BUDGET, **budget}) else None


def _open_investigation(db, conversation, now, budget=None):
    row = db.execute("""SELECT * FROM agent_investigations WHERE conversation=? AND state IN (?,?,?)
        ORDER BY opened_at DESC LIMIT 1""", (conversation, *OPEN)).fetchone()
    reason = _close_reason(db, row, now, budget or {}) if row is not None else None
    if row is not None and reason is None:
        return row
    if row is not None:
        db.execute("UPDATE agent_investigations SET state='closed',closed_at=?,close_reason=? WHERE id=?",
                   (now, reason, row["id"]))
    epoch = db.execute("SELECT coalesce(max(conversation_epoch),0) FROM agent_investigations WHERE conversation=?",
                       (conversation,)).fetchone()[0] or 1
    ident = secrets.token_hex(16)
    # What carries over carries its taint with it.
    taint = row["taint"] if row is not None and reason in CARRY_REASONS else 0
    db.execute("""INSERT INTO agent_investigations(id,conversation,conversation_epoch,state,taint,opened_at,last_turn_at)
        VALUES(?,?,?,'active',?,?,?)""", (ident, conversation, epoch, taint, now, now))
    return db.execute("SELECT * FROM agent_investigations WHERE id=?", (ident,)).fetchone()


def carryover(turn):
    """The last answer of the investigation this one replaced after an idle or budget close (≤ 600 chars)."""
    with closing(agent_store.store()._connect()) as db:
        opened = db.execute("SELECT opened_at FROM agent_investigations WHERE id=?", (turn.investigation,)).fetchone()
        if opened is None:
            return None
        previous = db.execute("""SELECT id,close_reason FROM agent_investigations WHERE conversation=? AND id!=?
            AND closed_at IS NOT NULL AND closed_at<=? ORDER BY closed_at DESC LIMIT 1""",
                              (turn.conversation, turn.investigation, opened["opened_at"])).fetchone()
        if previous is None or previous["close_reason"] not in CARRY_REASONS:
            return None
        row = db.execute("""SELECT r.text FROM agent_replies r JOIN agent_turns t ON t.turn_id=r.turn_id
            WHERE t.investigation=? AND r.kind='final' ORDER BY r.created DESC, r.reply_seq DESC LIMIT 1""",
                         (previous["id"],)).fetchone()
    return row["text"][:CARRYOVER_CHARS] if row and row["text"] else None


def admit_turn(principal, conversation, request_id, request=None, *, budget=None, external_admission=False):
    """Admit a turn, or queue the message behind the conversation's live turn (FIFO, cap 3).

    The conversation's open investigation takes the turn unless it has been idle past
    ``idle_close_minutes`` or is near its ceilings; then a new one opens (``budget`` is
    ``operator_assistant.agent.budget``).
    """
    from services import chat_authority
    now = _now()
    store = agent_store.store()
    with store.transaction() as db:
        # Only route() opts in. Queue maintenance and already-admitted work keep
        # settling while the installer drains. Serialize with the drain writer.
        if external_admission and db.execute('SELECT draining FROM agent_install WHERE id=1').fetchone()[0]:
            raise Stale()
        # Removal discards this installation's FIFO, including a request already
        # popped by maintenance. Migration drain still permits queued settlement.
        removal = db.execute("""SELECT m.intent_json FROM agent_install i JOIN optional_migrations m ON m.id=i.draining_operation_id
            WHERE i.id=1 AND i.draining=1 AND m.kind IN ('remove_keep','remove_erase') AND m.state!='failed'""").fetchone()
        if removal and principal.installation_binding in json.loads(removal[0]).get("removal_bindings", []):
            raise Stale()
        if not chat_authority.current_in(db, store, principal):
            raise Stale()
        room = db.execute("SELECT room FROM chat_memory_rooms WHERE epoch=?", (conversation,)).fetchone()
        if room is None:
            raise Stale()
        db.execute("DELETE FROM agent_queue WHERE queued_at<=?", (now - QUEUE_SECONDS,))
        live = db.execute(f"SELECT state,sender_link_id FROM agent_turns WHERE conversation=? AND state IN ({','.join('?' * len(LIVE))})",
                          (conversation, *LIVE)).fetchall()
        owner_waiting = bool(live) and all(r["state"] == "awaiting" and r["sender_link_id"] == principal.link_id for r in live)
        if live and not owner_waiting:
            waiting = db.execute("SELECT count(*) FROM agent_queue WHERE conversation=?", (conversation,)).fetchone()[0]
            if waiting >= QUEUE_LIMIT:
                return Full()
            db.execute("INSERT INTO agent_queue(conversation,request_json,queued_at) VALUES(?,?,?)",
                       (conversation, json.dumps(request or {}, separators=(",", ":")), now))
            return Queued(waiting + 1)
        if owner_waiting:
            # A follow-up has its own read-safe request; it cannot inherit the awaiting request's intent.
            ident=secrets.token_hex(16)
            epoch=db.execute("SELECT coalesce(max(conversation_epoch),1) FROM agent_investigations WHERE conversation=?",(conversation,)).fetchone()[0]
            db.execute("INSERT INTO agent_investigations(id,conversation,conversation_epoch,state,opened_at,last_turn_at) VALUES(?,?,?,'active',?,?)",(ident,conversation,epoch,now,now))
            investigation=db.execute('SELECT * FROM agent_investigations WHERE id=?',(ident,)).fetchone()
        else:
            investigation = _open_investigation(db, conversation, now, budget)
        turn_id = secrets.token_hex(16)
        text = " ".join(str((request or {}).get("text", "")).casefold().split()).rstrip(" ?.!")
        db.execute("""INSERT INTO agent_turns(turn_id,investigation,conversation,sender_link_id,audience,capabilities_hash,
            conversation_epoch,state,request_id,admitted_at,user_command) VALUES(?,?,?,?,?,?,?,'admitted',?,?,?)""",
                   (turn_id, investigation["id"], conversation, principal.link_id, principal.audience,
                    authority_hash(principal), investigation["conversation_epoch"], request_id, now,
                    "new_topic" if text == NEW_TOPIC else None))
        if owner_waiting:
            db.execute("UPDATE agent_turns SET declared_intent='read' WHERE turn_id=?",(turn_id,))
        db.execute("UPDATE agent_investigations SET last_turn_at=? WHERE id=?", (now, investigation["id"]))
        row = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
        return Admitted(_turn(row, investigation, room["room"]))


def _actor_in(db, store, turn_row, room_row):
    from services import chat_authority, chat_links
    link = db.execute("SELECT channel,external_id,installation_binding FROM chat_links WHERE id=?",
                      (turn_row["sender_link_id"],)).fetchone()
    if link is None or link["channel"] != room_row["channel"] or link["installation_binding"] != room_row["binding"]:
        return None
    install = chat_links.active(db, link["channel"], installation_binding=link["installation_binding"])
    if install is None:
        return None
    return chat_authority._resolve(db, store, link["channel"], link["external_id"], room_row["group_id"] or None,
                                   install["generation"], link["installation_binding"])


def resolve(turn_id, investigation, epoch):
    """Validate an agent envelope against Core's records; return (Turn, fresh actor) or raise Stale."""
    if not (isinstance(turn_id, str) and isinstance(investigation, str) and type(epoch) is int):
        raise Stale()
    store = agent_store.store()
    with closing(store._connect()) as db:
        row = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
        if row is None or row["investigation"] != investigation or row["state"] not in LIVE:
            raise Stale()
        found = db.execute("SELECT * FROM agent_investigations WHERE id=?", (investigation,)).fetchone()
        if (found is None or found["state"] not in OPEN or found["conversation_epoch"] != epoch
                or row["conversation_epoch"] != epoch or found["conversation"] != row["conversation"]):
            raise Stale()
        room = db.execute("SELECT * FROM chat_memory_rooms WHERE epoch=?", (row["conversation"],)).fetchone()
        if room is None:
            raise Stale()
        actor = _actor_in(db, store, row, room)
        if actor is None or authority_hash(actor) != row["capabilities_hash"] or actor.audience != row["audience"]:
            raise Stale()
        return _turn(row, found, room["room"]), actor


def recheck(turn):
    """The same validation at a later call site; returns the fresh turn state."""
    return resolve(turn.turn_id, turn.investigation, turn.conversation_epoch)[0]


def set_state(turn_id, state, *, from_states=LIVE):
    with agent_store.store().transaction() as db:
        marks = ",".join("?" * len(from_states))
        finished = _now() if state in {"finished", "failed", "revoked"} else None
        # A finished turn keeps no question text (its answer was recorded or never came) and no late card.
        changed = db.execute(f"""UPDATE agent_turns SET state=?,finished_at=coalesce(?,finished_at),
            question=CASE WHEN ? IS NULL THEN question END,late_card=CASE WHEN ? IS NULL THEN late_card END
            WHERE turn_id=? AND state IN ({marks})""", (state, finished, finished, finished, turn_id, *from_states)).rowcount
        return bool(changed)


def set_investigation(investigation, **fields):
    allowed = {"state", "taint", "verify_only", "closed_at", "purge_after", "close_reason"}
    if not fields or set(fields) - allowed:
        raise ValueError("unknown investigation field")
    with agent_store.store().transaction() as db:
        assignments = ",".join(f"{name}=?" for name in fields)
        # Revoked is terminal: nothing reopens or clears it.
        db.execute(f"UPDATE agent_investigations SET {assignments} WHERE id=? AND state!='revoked'",
                   (*fields.values(), investigation))


def _verification(db, investigation):
    """The latest executed resume of this investigation, while it is verifying."""
    return db.execute("""SELECT r.resume_id, r.turn_id FROM agent_resumes r JOIN agent_turns t ON t.turn_id=r.turn_id
        WHERE t.investigation=? AND r.outcome='executed' ORDER BY r.rowid DESC LIMIT 1""", (investigation,)).fetchone()


def charge(turn, *, rounds=0, tool_calls=0, budget=None):
    """Count one model round or tool execution against the turn and investigation ceilings.

    While verifying an executed action, the turn's own 6/12 caps give way to a separate
    allowance of 3 read-only rounds and 6 read-only executions (contract L1.5).
    """
    budget = budget or {}
    with agent_store.store().transaction() as db:
        row = db.execute("SELECT rounds,tool_calls FROM agent_turns WHERE turn_id=?", (turn.turn_id,)).fetchone()
        if row is None:
            raise Stale()
        verifying = _verification(db, turn.investigation) if turn.verify_only else None
        if verifying is not None:
            db.execute("INSERT OR IGNORE INTO agent_verification(resume_id,turn_id,investigation) VALUES(?,?,?)",
                       (verifying["resume_id"], turn.turn_id, turn.investigation))
            row = db.execute("SELECT rounds,tool_calls FROM agent_verification WHERE resume_id=?",
                             (verifying["resume_id"],)).fetchone()
            limits = (VERIFY_ROUNDS, VERIFY_TOOL_CALLS)
        else:
            limits = (TURN_ROUNDS, TURN_TOOL_CALLS)
        if rounds and row["rounds"] + rounds > limits[0]:
            raise Exhausted("rounds")
        if tool_calls and row["tool_calls"] + tool_calls > limits[1]:
            raise Exhausted("tool_calls")
        used = _used(db, turn.investigation)
        if rounds and used["rounds"] + rounds > budget.get("rounds", 40):
            raise Exhausted("investigation_rounds")
        if tool_calls and used["tool_calls"] + tool_calls > budget.get("tool_calls", 120):
            raise Exhausted("investigation_tool_calls")
        if rounds and (used["prompt_tokens"] >= budget.get("prompt_tokens", 400000)
                       or used["model_wall_s"] >= budget.get("model_wall_s", 1800)):
            raise Exhausted("investigation_model")
        if verifying is not None:
            db.execute("UPDATE agent_verification SET rounds=rounds+?,tool_calls=tool_calls+? WHERE resume_id=?",
                       (rounds, tool_calls, verifying["resume_id"]))
        else:
            db.execute("UPDATE agent_turns SET rounds=rounds+?,tool_calls=tool_calls+? WHERE turn_id=?",
                       (rounds, tool_calls, turn.turn_id))


def _used(db, investigation):
    rounds, calls = db.execute("""SELECT coalesce(sum(rounds),0),coalesce(sum(tool_calls),0) FROM
        (SELECT rounds,tool_calls FROM agent_turns WHERE investigation=?
         UNION ALL SELECT rounds,tool_calls FROM agent_verification WHERE investigation=?)""",
                               (investigation, investigation)).fetchone()
    tokens, wall = db.execute("""SELECT coalesce(sum(json_extract(args_redacted_json,'$.prompt_tokens')),0),
        coalesce(sum(latency_ms),0) FROM agent_audit WHERE investigation=? AND kind='complete'""", (investigation,)).fetchone()
    return {"rounds": rounds, "tool_calls": calls, "prompt_tokens": tokens, "model_wall_s": wall / 1000}


def investigation_remaining(turn, budget):
    """The investigation's own rounds and tool calls left, apart from the per-turn caps."""
    with closing(agent_store.store()._connect()) as db:
        used = _used(db, turn.investigation)
    return {key: max(0, budget[key] - used[key]) for key in ("rounds", "tool_calls")}


def remaining(turn, budget):
    with closing(agent_store.store()._connect()) as db:
        row = db.execute("SELECT rounds,tool_calls FROM agent_turns WHERE turn_id=?", (turn.turn_id,)).fetchone()
        limits = (TURN_ROUNDS, TURN_TOOL_CALLS)
        verifying = _verification(db, turn.investigation) if turn.verify_only else None
        if verifying is not None:
            limits = (VERIFY_ROUNDS, VERIFY_TOOL_CALLS)
            row = db.execute("SELECT rounds,tool_calls FROM agent_verification WHERE resume_id=?",
                             (verifying["resume_id"],)).fetchone() or {"rounds": 0, "tool_calls": 0}
        used = _used(db, turn.investigation)
    return {
        "rounds": max(0, min(limits[0] - row["rounds"], budget["rounds"] - used["rounds"])),
        "tool_calls": max(0, min(limits[1] - row["tool_calls"], budget["tool_calls"] - used["tool_calls"])),
        "prompt_tokens": max(0, budget["prompt_tokens"] - used["prompt_tokens"]),
        "model_wall_s": max(0, int(budget["model_wall_s"] - used["model_wall_s"])),
    }


def close_and_open(turn, reason, budget):
    """Replace the turn's investigation, only where Core's own records support the reason."""
    now = _now()
    with agent_store.store().transaction() as db:
        found = db.execute("SELECT * FROM agent_investigations WHERE id=?", (turn.investigation,)).fetchone()
        if found is None or found["state"] not in OPEN:
            raise Stale()
        if found["verify_only"] or found["state"] in {"awaiting_approval", "awaiting_dispatch"}:
            raise Locked()
        if reason == "budget":
            used = _used(db, turn.investigation)
            if not any(used[key] >= 0.8 * budget[key] for key in ("rounds", "tool_calls", "prompt_tokens", "model_wall_s")):
                raise ReasonRefused()
        elif reason == "new_subject":
            if db.execute("""SELECT 1 FROM agent_investigations WHERE closed_by_turn=? AND close_reason='new_subject'""",
                          (turn.turn_id,)).fetchone():
                raise ReasonRefused()
        elif reason == "user":
            command = db.execute("SELECT user_command FROM agent_turns WHERE turn_id=?", (turn.turn_id,)).fetchone()
            if command is None or command[0] != "new_topic":
                raise ReasonRefused()
        else:
            raise ReasonRefused()
        db.execute("""UPDATE agent_investigations SET state='closed',closed_at=?,close_reason=?,closed_by_turn=?
            WHERE id=?""", (now, reason, turn.turn_id, turn.investigation))
        ident = secrets.token_hex(16)
        # Taint follows the conversation's evidence into the new investigation.
        db.execute("""INSERT INTO agent_investigations(id,conversation,conversation_epoch,state,taint,opened_at,last_turn_at)
            VALUES(?,?,?,'active',?,?,?)""", (ident, turn.conversation, turn.conversation_epoch, found["taint"], now, now))
        db.execute("UPDATE agent_turns SET investigation=? WHERE turn_id=?", (ident, turn.turn_id))
        return ident


def next_queued(conversation):
    """Pop the oldest queued message once the conversation has no live turn."""
    now = _now()
    with agent_store.store().transaction() as db:
        dropped = db.execute("SELECT id,request_json FROM agent_queue WHERE conversation=? AND queued_at<=?",
                             (conversation, now - QUEUE_SECONDS)).fetchall()
        db.execute("DELETE FROM agent_queue WHERE conversation=? AND queued_at<=?", (conversation, now - QUEUE_SECONDS))
        live = db.execute(f"SELECT state,sender_link_id FROM agent_turns WHERE conversation=? AND state IN ({','.join('?' * len(LIVE))})",
                          (conversation, *LIVE)).fetchone()
        row = None if live else db.execute("SELECT id,request_json FROM agent_queue WHERE conversation=? ORDER BY id LIMIT 1",
                                           (conversation,)).fetchone()
        if row is not None:
            db.execute("DELETE FROM agent_queue WHERE id=?", (row["id"],))
        return (json.loads(row["request_json"]) if row else None), [json.loads(r["request_json"]) for r in dropped]


def as_dict(turn):
    return asdict(turn)


def with_flags(turn, **flags):
    return replace(turn, **flags)
