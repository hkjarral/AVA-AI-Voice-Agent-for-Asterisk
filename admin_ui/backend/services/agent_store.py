"""Core-owned state for the optional assistant container (schema v44, additive).

Core is the source of truth for turns, investigations, taint, epoch and authority; the
container's own database holds only its event log. Tables named by the AG1 contract:
``agent_investigations``, ``agent_turns``, ``agent_resumes``, ``agent_install``,
``agent_audit`` and ``agent_eval_capture``. Core-internal helpers beside them:
``agent_replies`` (reply outbox for asynchronous delivery), ``agent_action_refs``
(card → turn), ``agent_revocations`` (revoke outbox), ``agent_queue`` (per-conversation
FIFO) and ``agent_settings`` (the evaluation-capture switch).
"""
from contextlib import closing

NOW = "CAST(strftime('%s','now') AS REAL)"
LIVE_TURN = ("admitted", "running", "awaiting")


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agent_investigations(
        id TEXT PRIMARY KEY, conversation TEXT NOT NULL, conversation_epoch INTEGER NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('active','awaiting_approval','awaiting_dispatch','closed','revoked')),
        taint INTEGER NOT NULL DEFAULT 0, verify_only INTEGER NOT NULL DEFAULT 0,
        opened_at REAL NOT NULL, last_turn_at REAL, closed_at REAL, purge_after REAL)""")
    # Core-internal additions: why and by which turn an investigation closed, and the
    # deterministic command a turn was admitted for.
    _columns(db, "agent_investigations", {"close_reason": "TEXT", "closed_by_turn": "TEXT"})
    db.execute("CREATE INDEX IF NOT EXISTS agent_investigations_conversation ON agent_investigations(conversation,state)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_turns(
        turn_id TEXT PRIMARY KEY, investigation TEXT NOT NULL, conversation TEXT NOT NULL, sender_link_id TEXT NOT NULL,
        audience TEXT NOT NULL, capabilities_hash TEXT NOT NULL, conversation_epoch INTEGER NOT NULL, state TEXT NOT NULL
        CHECK(state IN ('admitted','running','awaiting','finished','failed','revoked')), request_id TEXT UNIQUE,
        admitted_at REAL NOT NULL, finished_at REAL, reply_seq INTEGER NOT NULL DEFAULT 0,
        rounds INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0)""")
    # question: the message text, kept only until its answer is recorded in chat memory (survives an Admin restart).
    # late_card: a confirmation card prepared after the message request stopped waiting; the next message shows it.
    _columns(db, "agent_turns", {"user_command": "TEXT", "question": "TEXT", "late_card": "TEXT", "declared_intent": "TEXT", "intent_status": "TEXT", "intent_claim": "TEXT", "privacy_notice_text": "TEXT", "wrap_up": "INTEGER NOT NULL DEFAULT 0"})
    # Verification after an executed resume has its own allowance (contract L1.5).
    db.execute("""CREATE TABLE IF NOT EXISTS agent_verification(
        resume_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, investigation TEXT NOT NULL,
        rounds INTEGER NOT NULL DEFAULT 0, tool_calls INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS agent_turns_conversation ON agent_turns(conversation,state)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_resumes(
        resume_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('action','proposal')),
        ref_id TEXT NOT NULL, outcome TEXT NOT NULL, outcome_seq INTEGER NOT NULL, delivered_at REAL, acked_at REAL,
        UNIQUE(kind, ref_id, outcome_seq))""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_install(
        id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, first_bootstrapped_at REAL,
        last_seen_at REAL, health TEXT, api_version INTEGER, install_failure TEXT, generation INTEGER NOT NULL DEFAULT 0)""")
    db.execute("INSERT OR IGNORE INTO agent_install(id) VALUES(1)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_audit(
        id INTEGER PRIMARY KEY, at TEXT NOT NULL, turn_id TEXT, investigation TEXT, principal_hash TEXT NOT NULL,
        kind TEXT NOT NULL, name TEXT NOT NULL, args_hash TEXT NOT NULL, args_redacted_json TEXT NOT NULL,
        result_sha256 TEXT, result_bytes INTEGER, decision TEXT NOT NULL, latency_ms INTEGER, model TEXT, prompt_version TEXT)""")
    # SQLite has no grants. The integrity boundary is this: rows are written by one
    # function, and a row can be removed only by the retention path, which names a whole
    # month older than 180 days in agent_audit_retention inside the same transaction.
    db.execute("CREATE TABLE IF NOT EXISTS agent_audit_retention(month TEXT PRIMARY KEY)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS agent_audit_no_update BEFORE UPDATE ON agent_audit
        BEGIN SELECT RAISE(ABORT, 'agent_audit is append-only'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS agent_audit_no_delete BEFORE DELETE ON agent_audit
        WHEN NOT EXISTS (SELECT 1 FROM agent_audit_retention WHERE month=substr(OLD.at,1,7))
        BEGIN SELECT RAISE(ABORT, 'agent_audit is append-only'); END""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_eval_capture(
        id INTEGER PRIMARY KEY, at REAL NOT NULL, audit_id INTEGER, turn_id TEXT, name TEXT NOT NULL,
        result_redacted_json TEXT NOT NULL, expires_at REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS agent_eval_capture_expiry ON agent_eval_capture(expires_at)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), eval_capture INTEGER NOT NULL DEFAULT 0, eval_capture_by TEXT,
        eval_capture_at REAL)""")
    _columns(db, "agent_settings", {"proposal_cursor": "TEXT NOT NULL DEFAULT ''"})
    db.execute("INSERT OR IGNORE INTO agent_settings(id) VALUES(1)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_replies(
        turn_id TEXT NOT NULL, reply_seq INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('interim','final','notice')),
        text TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '[]', created REAL NOT NULL,
        delivery TEXT CHECK(delivery IN ('sync','due','claimed','attempted','sent','held','uncertain','withheld')),
        handle TEXT UNIQUE, receipt TEXT UNIQUE, lease INTEGER, PRIMARY KEY(turn_id, reply_seq))""")
    _columns(db, "agent_replies", {"privacy_notice": "INTEGER NOT NULL DEFAULT 0"})
    db.execute("CREATE INDEX IF NOT EXISTS agent_replies_due ON agent_replies(delivery,lease)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_action_refs(
        ref_id TEXT PRIMARY KEY, turn_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('action','proposal')),
        name TEXT NOT NULL, inputs_json TEXT NOT NULL, created REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_revocations(
        investigation TEXT PRIMARY KEY, revoked_at REAL NOT NULL, sent_at REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_queue(
        id INTEGER PRIMARY KEY, conversation TEXT NOT NULL, request_json TEXT NOT NULL, queued_at REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS agent_queue_conversation ON agent_queue(conversation,id)")
    # A retired memory room (relink, unlink, access or group change, forget, idle expiry)
    # revokes every investigation bound to it: the epoch moves, live turns end and the
    # container is told to delete what it retained.
    # Recreated so an existing install gets the current body: a revoked turn keeps no question text or card.
    db.execute("DROP TRIGGER IF EXISTS agent_room_retire")
    db.execute(f"""CREATE TRIGGER agent_room_retire AFTER DELETE ON chat_memory_rooms BEGIN
        INSERT OR IGNORE INTO agent_revocations(investigation, revoked_at)
            SELECT id, {NOW} FROM agent_investigations WHERE conversation=OLD.epoch AND state!='revoked';
        UPDATE agent_turns SET state='revoked', finished_at=coalesce(finished_at, {NOW}), question=NULL, late_card=NULL
            WHERE conversation=OLD.epoch AND state IN ('admitted','running','awaiting');
        UPDATE agent_investigations SET state='revoked', conversation_epoch=conversation_epoch+1,
            closed_at=coalesce(closed_at, {NOW}) WHERE conversation=OLD.epoch AND state!='revoked';
        DELETE FROM agent_queue WHERE conversation=OLD.epoch; END""")
    from services import agent_cancellation
    agent_cancellation.migrate(db)
    # The dispatch state machine is authoritative; one resume per (ref, monotonic outcome).
    db.execute("DROP TRIGGER IF EXISTS agent_action_outcome")
    db.execute("DROP TRIGGER IF EXISTS agent_action_lapsed")
    db.execute("""CREATE TRIGGER IF NOT EXISTS agent_action_outcome AFTER UPDATE OF state ON chat_action_intents
        WHEN OLD.state != NEW.state AND NEW.state IN ('done','refused','expired','unknown','deferred')
         AND EXISTS (SELECT 1 FROM agent_action_refs WHERE ref_id=NEW.id AND kind='action') BEGIN
        INSERT OR IGNORE INTO agent_resumes(resume_id, turn_id, kind, ref_id, outcome, outcome_seq)
            SELECT lower(hex(randomblob(16))), r.turn_id, 'action', NEW.id,
                   CASE NEW.state WHEN 'done' THEN 'executed' WHEN 'refused' THEN 'denied'
                        WHEN 'expired' THEN 'expired' WHEN 'deferred' THEN 'deferred' ELSE 'unknown' END,
                   CASE NEW.state WHEN 'deferred' THEN 1 ELSE 2 END
            FROM agent_action_refs r WHERE r.ref_id=NEW.id; END""")
    # A card nobody answered is pruned as a lapsed draft, not moved to 'expired': tell the agent it expired.
    db.execute("""CREATE TRIGGER IF NOT EXISTS agent_action_lapsed AFTER DELETE ON chat_action_intents
        WHEN OLD.state='draft' AND EXISTS (SELECT 1 FROM agent_action_refs WHERE ref_id=OLD.id AND kind='action') BEGIN
        INSERT OR IGNORE INTO agent_resumes(resume_id, turn_id, kind, ref_id, outcome, outcome_seq)
            SELECT lower(hex(randomblob(16))), r.turn_id, 'action', OLD.id, 'expired',
                   2
            FROM agent_action_refs r WHERE r.ref_id=OLD.id; END""")
    db.execute("""UPDATE agent_resumes SET outcome='unknown' WHERE kind='action' AND outcome='failed'
        AND delivered_at IS NULL AND ref_id IN (SELECT id FROM chat_action_intents WHERE state='unknown')""")


def _columns(db, table, columns):
    present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, kind in columns.items():
        if name not in present:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def store():
    from services import chat_links
    return chat_links._store()


def read(sql, args=()):
    with closing(store()._connect()) as db:
        return db.execute(sql, args).fetchall()
