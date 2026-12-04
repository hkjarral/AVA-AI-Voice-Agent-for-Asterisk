# SPDX-License-Identifier: Elastic-2.0
"""`agent.db`: the event log, summaries, evicted blobs and local turn state (contract §F).

Events and summaries are append-only (update triggers abort). Rows leave only through
Core-issued revoke and purge lists and the retention sweep. Sensitive tool results are
never written here: the loop keeps them in memory for the turn and stores a receipt.
"""

import asyncio
import functools
import hashlib
import json
import secrets
import sqlite3
import threading
import time

EVENT_KINDS = frozenset({
    "request_intent",
    "user", "assistant", "tool_call", "tool_result", "tool_result_ref", "approval_requested",
    "resume", "verification", "condensation", "budget", "stuck", "error", "carryover",
})
LIVE_STATES = ("accepted", "running", "awaiting")
BLOB_TTL_S = 7 * 86400
EVENT_TTL_S = 30 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, investigation TEXT NOT NULL, turn_id TEXT,
    seq INTEGER NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL, payload_json TEXT NOT NULL,
    tokens INTEGER, sensitive INTEGER DEFAULT 0, UNIQUE(investigation, seq));
CREATE TABLE IF NOT EXISTS summaries(investigation TEXT NOT NULL, seq_upto INTEGER NOT NULL,
    body_json TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(investigation, seq_upto));
CREATE TABLE IF NOT EXISTS blobs(id TEXT PRIMARY KEY, investigation TEXT NOT NULL, turn_id TEXT,
    bytes BLOB NOT NULL, sha256 TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS turn_state(turn_id TEXT PRIMARY KEY, investigation TEXT NOT NULL,
    state TEXT NOT NULL, accepted_at REAL NOT NULL, outbox_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS blobs_investigation ON blobs(investigation);
CREATE INDEX IF NOT EXISTS events_turn ON events(turn_id);
CREATE TRIGGER IF NOT EXISTS events_append_only BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'append_only'); END;
CREATE TRIGGER IF NOT EXISTS summaries_append_only BEFORE UPDATE ON summaries
    BEGIN SELECT RAISE(ABORT, 'append_only'); END;
"""


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def digest(value):
    if isinstance(value, (bytes, bytearray)):
        return hashlib.sha256(value).hexdigest()
    return hashlib.sha256(_dumps(value).encode("utf-8")).hexdigest()


def resume_key(payload):
    return tuple(payload.get(key) for key in ('resume_id','kind','ref_id','outcome_seq')) if isinstance(payload, dict) else None


class Store:
    def __init__(self, path, *, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.executescript(SCHEMA)

    def close(self):
        with self._lock:
            self._db.close()

    def _tx(self, fn):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = fn(self._db)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return result

    # -- events -----------------------------------------------------------------------

    def _append(self, db, investigation, turn_id, kind, payload, tokens=None, sensitive=False):
        if kind not in EVENT_KINDS:
            raise ValueError("unknown_event_kind")
        row = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events WHERE investigation=?", (investigation,)).fetchone()
        seq = row[0] + 1
        body = _dumps(payload)
        db.execute(
            "INSERT INTO events(investigation, turn_id, seq, kind, at, payload_json, tokens, sensitive)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (investigation, turn_id, seq, kind, self._clock(), body,
             tokens if tokens is not None else (len(body) + 3) // 4, 1 if sensitive else 0),
        )
        return seq

    def append(self, investigation, turn_id, kind, payload, *, tokens=None, sensitive=False):
        return self._tx(lambda db: self._append(db, investigation, turn_id, kind, payload, tokens, sensitive))

    def events(self, investigation, after=0):
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, turn_id, kind, at, payload_json, tokens, sensitive FROM events"
                " WHERE investigation=? AND seq>? ORDER BY seq", (investigation, after),
            ).fetchall()
        return [
            {"seq": r["seq"], "turn_id": r["turn_id"], "kind": r["kind"], "at": r["at"],
             "payload": json.loads(r["payload_json"]), "tokens": r["tokens"], "sensitive": bool(r["sensitive"])}
            for r in rows
        ]

    def last_event_at(self, investigation):
        with self._lock:
            row = self._db.execute("SELECT MAX(at) FROM events WHERE investigation=?", (investigation,)).fetchone()
        return row[0]

    def resume_seen(self, resume_id, kind, ref_id, outcome_seq):
        """True for a repeated resume id, or an outcome not newer than one already recorded."""
        with self._lock:
            rows = self._db.execute(
                "SELECT json_extract(payload_json,'$.resume_id'), json_extract(payload_json,'$.outcome_seq')"
                " FROM events WHERE kind='resume' AND json_extract(payload_json,'$.kind')=?"
                " AND json_extract(payload_json,'$.ref_id')=?", (kind, ref_id),
            ).fetchall()
            same = self._db.execute(
                "SELECT 1 FROM events WHERE kind='resume' AND json_extract(payload_json,'$.resume_id')=?",
                (resume_id,),
            ).fetchone()
        return same is not None or any(seq is not None and seq >= outcome_seq for _, seq in rows)

    def accept_resume(self, payload):
        """Atomically deduplicate an outcome and retain the pending resume across a crash."""
        def write(db):
            turn = db.execute('SELECT investigation,state FROM turn_state WHERE turn_id=?', (payload['turn_id'],)).fetchone()
            if turn is None or turn['investigation'] != payload['investigation']:
                return 'unknown_turn'
            seen = db.execute("""SELECT 1 FROM events WHERE kind='resume' AND
                (json_extract(payload_json,'$.resume_id')=? OR
                 (json_extract(payload_json,'$.kind')=? AND json_extract(payload_json,'$.ref_id')=?
                  AND json_extract(payload_json,'$.outcome_seq')>=?)) LIMIT 1""",
                (payload['resume_id'],payload['kind'],payload['ref_id'],payload['outcome_seq'])).fetchone()
            if seen:
                return 'duplicate'
            if turn['state'] not in LIVE_STATES:
                return 'closed'
            self._append(db,payload['investigation'],payload['turn_id'],'resume',payload)
            meta = self._meta(db,payload['turn_id'])
            meta['resume'] = payload
            db.execute("UPDATE turn_state SET state='running',outbox_json=? WHERE turn_id=?", (_dumps(meta),payload['turn_id']))
            return 'accepted'
        return self._tx(write)

    # -- summaries --------------------------------------------------------------------

    def add_summary(self, investigation, turn_id, seq_upto, body):
        def write(db):
            db.execute(
                "INSERT INTO summaries(investigation, seq_upto, body_json, at) VALUES (?,?,?,?)",
                (investigation, seq_upto, _dumps(body), self._clock()),
            )
            return self._append(db, investigation, turn_id, "condensation", {"seq_upto": seq_upto})
        return self._tx(write)

    def latest_summary(self, investigation):
        with self._lock:
            row = self._db.execute(
                "SELECT seq_upto, body_json FROM summaries WHERE investigation=? ORDER BY seq_upto DESC LIMIT 1",
                (investigation,),
            ).fetchone()
        return None if row is None else {"seq_upto": row["seq_upto"], "body": json.loads(row["body_json"])}

    # -- blobs ------------------------------------------------------------------------

    def put_blob(self, investigation, turn_id, data, kind_payload):
        """Store an evicted body and its `tool_result_ref` event in one transaction."""
        blob_id = secrets.token_hex(16)
        sha = hashlib.sha256(data).hexdigest()

        def write(db):
            db.execute(
                "INSERT INTO blobs(id, investigation, turn_id, bytes, sha256, created_at) VALUES (?,?,?,?,?,?)",
                (blob_id, investigation, turn_id, data, sha, self._clock()),
            )
            payload = {**kind_payload, "blob_id": blob_id, "bytes": len(data), "sha256": sha}
            return self._append(db, investigation, turn_id, "tool_result_ref", payload)
        return blob_id, self._tx(write)

    def blob(self, blob_id):
        with self._lock:
            row = self._db.execute("SELECT bytes FROM blobs WHERE id=?", (blob_id,)).fetchone()
        return None if row is None else bytes(row[0])

    # -- deletion ---------------------------------------------------------------------

    def delete_investigations(self, ids):
        ids = sorted(set(ids))

        def delete(db):
            counts = {"events": 0, "summaries": 0, "blobs": 0}
            for inv in ids:
                counts["events"] += db.execute("DELETE FROM events WHERE investigation=?", (inv,)).rowcount
                counts["summaries"] += db.execute("DELETE FROM summaries WHERE investigation=?", (inv,)).rowcount
                counts["blobs"] += db.execute("DELETE FROM blobs WHERE investigation=?", (inv,)).rowcount
                # Turn rows go too, with any pending reply text and stored resume payload (L1.5).
                db.execute("DELETE FROM turn_state WHERE investigation=?", (inv,))
            return counts
        return self._tx(delete)

    def sweep(self):
        now = self._clock()

        def delete(db):
            return {
                "blobs": db.execute("DELETE FROM blobs WHERE created_at<?", (now - BLOB_TTL_S,)).rowcount,
                "events": db.execute("DELETE FROM events WHERE at<?", (now - EVENT_TTL_S,)).rowcount,
                "summaries": db.execute("DELETE FROM summaries WHERE at<?", (now - EVENT_TTL_S,)).rowcount,
            }
        return self._tx(delete)

    # -- turn state -------------------------------------------------------------------

    def accept_turn(self, turn_id, investigation, meta, user_payload):
        """Persist acceptance and the user event atomically. Returns False for a known turn."""

        def write(db):
            if db.execute("SELECT 1 FROM turn_state WHERE turn_id=?", (turn_id,)).fetchone():
                return False
            db.execute(
                "INSERT INTO turn_state(turn_id, investigation, state, accepted_at, outbox_json) VALUES (?,?,?,?,?)",
                (turn_id, investigation, "accepted", self._clock(), _dumps({**meta, "seq": 0, "reply_seq": 0, "pending": []})),
            )
            self._append(db, investigation, turn_id, "user", user_payload)
            return True
        return self._tx(write)

    def turn(self, turn_id):
        with self._lock:
            row = self._db.execute("SELECT * FROM turn_state WHERE turn_id=?", (turn_id,)).fetchone()
        if row is None:
            return None
        return {"turn_id": row["turn_id"], "investigation": row["investigation"], "state": row["state"],
                "accepted_at": row["accepted_at"], "meta": json.loads(row["outbox_json"])}

    def turns(self, states=LIVE_STATES):
        marks = ",".join("?" * len(states))
        with self._lock:
            rows = self._db.execute(
                f"SELECT turn_id FROM turn_state WHERE state IN ({marks}) ORDER BY accepted_at", tuple(states)
            ).fetchall()
        return [self.turn(r[0]) for r in rows]

    def turns_with_pending(self):
        with self._lock:
            rows = self._db.execute(
                "SELECT turn_id FROM turn_state WHERE json_array_length(outbox_json,'$.pending')>0 ORDER BY accepted_at"
            ).fetchall()
        return [self.turn(r[0]) for r in rows]

    def _meta(self, db, turn_id):
        row = db.execute("SELECT outbox_json FROM turn_state WHERE turn_id=?", (turn_id,)).fetchone()
        if row is None:
            raise LookupError("unknown_turn")
        return json.loads(row[0])

    def rebind_turn(self, turn_id, investigation, conversation_epoch):
        """Core re-bound the turn to a new investigation (contract L1.2)."""
        def write(db):
            meta = self._meta(db, turn_id)
            meta["conversation_epoch"] = conversation_epoch
            db.execute("UPDATE turn_state SET investigation=?, outbox_json=? WHERE turn_id=?",
                       (investigation, _dumps(meta), turn_id))
        self._tx(write)

    def set_state(self, turn_id, state):
        self._tx(lambda db: db.execute("UPDATE turn_state SET state=? WHERE turn_id=?", (state, turn_id)))

    def set_seq(self, turn_id, seq):
        def write(db):
            meta = self._meta(db, turn_id)
            meta["seq"] = max(meta.get("seq", 0), seq)
            db.execute("UPDATE turn_state SET outbox_json=? WHERE turn_id=?", (_dumps(meta), turn_id))
        self._tx(write)

    def enqueue_reply(self, turn_id, kind, text, evidence_refs, *, state=None, subject_closed=False, resume_identity=None):
        """Allocate the next reply_seq and persist the reply (and the new turn state) before delivery."""

        def write(db):
            meta = self._meta(db, turn_id)
            if state in {"awaiting", "finished"}:
                pending = resume_key(meta.get('resume'))
                if pending != resume_identity:
                    return None  # A newer outcome owns this turn; do not publish stale text/state.
                if resume_identity is not None:
                    meta['resume'] = None  # Consume exactly this outcome with its durable reply.
            meta["reply_seq"] = meta.get("reply_seq", 0) + 1
            item = {"reply_seq": meta["reply_seq"], "kind": kind, "text": text, "evidence_refs": evidence_refs}
            if subject_closed:
                item["subject_closed"] = True
            meta.setdefault("pending", []).append(item)
            db.execute("UPDATE turn_state SET outbox_json=? WHERE turn_id=?", (_dumps(meta), turn_id))
            if state is not None:
                db.execute("UPDATE turn_state SET state=? WHERE turn_id=?", (state, turn_id))
            return item
        return self._tx(write)

    def update_meta(self, turn_id, *, state=None, **values):
        def write(db):
            meta = self._meta(db, turn_id)
            meta.update(values)
            db.execute("UPDATE turn_state SET outbox_json=? WHERE turn_id=?", (_dumps(meta), turn_id))
            if state is not None:
                db.execute("UPDATE turn_state SET state=? WHERE turn_id=?", (state, turn_id))
        self._tx(write)

    def confirm_reply(self, turn_id, reply_seq):
        def write(db):
            meta = self._meta(db, turn_id)
            meta["pending"] = [p for p in meta.get("pending", []) if p["reply_seq"] != reply_seq]
            db.execute("UPDATE turn_state SET outbox_json=? WHERE turn_id=?", (_dumps(meta), turn_id))
        self._tx(write)

    def drop_pending(self, turn_id):
        def write(db):
            meta = self._meta(db, turn_id)
            meta["pending"] = []
            db.execute("UPDATE turn_state SET outbox_json=? WHERE turn_id=?", (_dumps(meta), turn_id))
        self._tx(write)


class AsyncStore:
    """Run every store call off the event loop."""

    def __init__(self, store):
        self.sync = store
        self.pending = set()

    async def settle(self):
        """Cancellation of an await cannot stop an already running SQLite thread."""
        while self.pending:
            await asyncio.wait(self.pending)
            self.pending = {task for task in self.pending if not task.done()}

    def __getattr__(self, name):
        method = getattr(self.sync, name)

        @functools.wraps(method)
        async def call(*args, **kwargs):
            task = asyncio.create_task(asyncio.to_thread(method, *args, **kwargs))
            self.pending.add(task)
            def finished(done):
                self.pending.discard(done)
                if not done.cancelled():
                    done.exception()  # Retrieve failures even if the caller was cancelled.
            task.add_done_callback(finished)
            return await asyncio.shield(task)
        return call
