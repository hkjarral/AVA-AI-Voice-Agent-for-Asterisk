"""Transactional P2 memory and transition journal in the existing M3 alert store."""
import asyncio
from dataclasses import asdict,replace
import json,secrets,time,math
from services import alerts, chat_alert_facts
from services import chat_alert_conditions as rules
from services import chat_alert_sources as sources

MAX_SUBJECTS=2000
MAX_TRANSITIONS=20000
RETENTION=7*86400


def _tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_alert_rule_memory(kind TEXT,subject TEXT,driver TEXT,memory TEXT,updated REAL,PRIMARY KEY(kind,subject))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_alert_transitions(seq INTEGER PRIMARY KEY AUTOINCREMENT,alert_id TEXT,phase TEXT,at REAL,UNIQUE(alert_id,phase))"
    )
    if "seq" not in {
        r[1] for r in db.execute("PRAGMA table_info(chat_alert_transitions)")
    }:
        db.execute(
            "ALTER TABLE chat_alert_transitions RENAME TO chat_alert_transitions_legacy"
        )
        db.execute(
            "CREATE TABLE chat_alert_transitions(seq INTEGER PRIMARY KEY AUTOINCREMENT,alert_id TEXT,phase TEXT,at REAL,UNIQUE(alert_id,phase))"
        )
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) SELECT alert_id,phase,at FROM chat_alert_transitions_legacy ORDER BY rowid"
        )
        db.execute("DROP TABLE chat_alert_transitions_legacy")
    if "facts" not in {col[1] for col in db.execute("PRAGMA table_info(chat_alert_transitions)")}:
        db.execute("ALTER TABLE chat_alert_transitions ADD COLUMN facts TEXT")
    if "record_ref" not in {col[1] for col in db.execute("PRAGMA table_info(chat_alert_transitions)")}:
        db.execute("ALTER TABLE chat_alert_transitions ADD COLUMN record_ref TEXT")
    if "followup_ref" not in {col[1] for col in db.execute("PRAGMA table_info(chat_alert_transitions)")}:
        db.execute("ALTER TABLE chat_alert_transitions ADD COLUMN followup_ref TEXT")
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_alert_meta(name TEXT PRIMARY KEY,value BLOB)"
    )
    row = db.execute(
        "SELECT value FROM chat_alert_meta WHERE name='private_key'"
    ).fetchone()
    if row is None:
        if db.execute("SELECT 1 FROM chat_alert_rule_memory LIMIT 1").fetchone():
            raise ValueError("Private alert identity state unavailable")
        db.execute(
            "INSERT INTO chat_alert_meta VALUES('private_key',?)",
            (secrets.token_bytes(32),),
        )
    elif not isinstance(row[0], bytes) or len(row[0]) != 32:
        raise ValueError("Private alert identity state unavailable")


def initialize():
    with alerts._db() as db:
        _tables(db)
        # This is an explicit single-owner handoff only for the background P2
        # evaluator; standalone public M3 evaluate() retains legacy behavior.
        db.execute("INSERT OR IGNORE INTO chat_alert_meta VALUES('owns_agent_failing',1)")


def owns_agent(db,subject):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='chat_alert_meta'").fetchone():return False
    if db.execute("SELECT 1 FROM chat_alert_meta WHERE name='owns_agent_failing'").fetchone():return True
    return db.execute("SELECT 1 FROM chat_alert_rule_memory WHERE kind='agent_failing' AND subject=?",(subject,)).fetchone() is not None


def _key():
    with alerts._db() as db:
        _tables(db)
        return db.execute("SELECT value FROM chat_alert_meta WHERE name='private_key'").fetchone()[0]


def _save(db,memory,driver,now):
    db.execute('INSERT INTO chat_alert_rule_memory VALUES(?,?,?,?,?) ON CONFLICT(kind,subject) DO UPDATE SET driver=excluded.driver,memory=excluded.memory,updated=excluded.updated',
               (memory.kind,memory.subject,driver,json.dumps(asdict(memory),sort_keys=True),now))


def _apply_one(db,observation,now,thresholds):
    evidence=observation.evidence;kind=rules._KINDS[type(evidence)];subject=evidence.subject
    if db.execute('SELECT count(*) FROM chat_alert_transitions').fetchone()[0]>=MAX_TRANSITIONS:return
    prior=db.execute('SELECT memory FROM chat_alert_rule_memory WHERE kind=? AND subject=?',(kind,subject)).fetchone()
    if prior is None and db.execute('SELECT count(*) FROM chat_alert_rule_memory').fetchone()[0]>=MAX_SUBJECTS:return
    previous=rules.Memory(**json.loads(prior[0])) if prior else None
    old=db.execute("SELECT * FROM alerts WHERE kind=? AND subject=? AND state!='resolved'",(kind,subject)).fetchone()
    if previous is None and old:
        # Adopt the existing M3 row; never emit a duplicate opening notice.
        previous=rules.Memory(kind=kind,subject=subject,active=True,active_since=old['first_seen'])
    if kind in {"unanswered_transfer", "callback_requested"} and db.execute(
        "SELECT 1 FROM alerts WHERE kind=? AND subject=? AND state='resolved' LIMIT 1", (kind,subject)
    ).fetchone():
        # A historical attempt/request has one opening and one completion receipt.
        # Reopening its work item belongs in History/digest, not another event.
        return
    result=rules.evaluate(evidence,now=now,previous=previous,thresholds=thresholds)
    _save(db,result.memory,observation.driver,now)
    if (observation.driver == "pjsip_registration" and isinstance(evidence,rules.Line)
            and evidence.known and evidence.state == "good" and result.memory.unknown_since is None
            and result.memory.last_sample == evidence.observed_at):
        # A separate bounded receipt survives observation gaps without changing
        # old Memory JSON or the storm-prevention was_online rule.
        db.execute("INSERT INTO chat_alert_meta VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                   ("line_seen:"+subject,evidence.observed_at))
    if result.condition.active is None:return
    alerts._episode(db,kind,subject,result.condition.active,now,reason='followup_completed' if kind in {'unanswered_transfer','callback_requested'} else 'verified_recovery')
    new=db.execute('SELECT * FROM alerts WHERE kind=? AND subject=? ORDER BY first_seen DESC,rowid DESC LIMIT 1',(kind,subject)).fetchone()
    if new is None:return
    if old is None and new['state']!='resolved':phase='opened'
    elif old is not None and new['id']==old['id'] and new['state']=='resolved':phase='resolved'
    else:return
    # The episode and unique transition commit in the same SQLite transaction.
    facts = chat_alert_facts.capture(observation, result, phase, thresholds or rules.Thresholds(), now)
    from services.chat_alert_history_details import record_reference, note_reference
    pointer = record_reference(observation, phase)
    db.execute(
        'INSERT OR IGNORE INTO chat_alert_transitions(alert_id,phase,at,facts,record_ref,followup_ref) VALUES(?,?,?,?,?,?)',
        (new['id'],phase,now,facts,pointer,note_reference(observation)),
    )
    if kind in {"unanswered_transfer", "callback_requested"}:
        label = "Transfer" if kind == "unanswered_transfer" else "Callback"
        db.execute("UPDATE alerts SET severity='info',summary=?,detail=? WHERE id=?", (
            label + (" follow-up completed" if phase == "resolved" else " follow-up pending"),
            "Follow-up completion was recorded. Open Call History to review the work item." if phase == "resolved" else
            "A historical call event has a follow-up in Call History. Acknowledging this notice does not complete the work item.", new["id"]))
    if observation.driver == "history_saved_volume":
        from statistics import median
        db.execute("UPDATE alerts SET detail=? WHERE id=?", (
            f"AVA saved {evidence.saved_count} ordinary call records in the last closed hour. "
            f"The median at this local hour across {len(evidence.baseline)} comparable days was "
            f"{median(evidence.baseline):g}.", new["id"],
        ))
    if observation.driver == "history_repeat" and phase == "opened":
        count = json.loads(facts)["count"]
        db.execute("UPDATE alerts SET detail=? WHERE id=?", (
            f"One caller number appears in at least {count} distinct saved calls in the selected window. "
            "Open Call History to review.", new["id"],
        ))
    if observation.driver == "pjsip_registration":
        detail = (
            "The previously passing outgoing phone-line check is now failing. "
            "Check its registration in Asterisk. AVA cannot count calls that never reached it."
            if phase == "opened" else
            "Asterisk reports that the outgoing phone-line check is passing again. "
            "Incoming calls and missed calls were not measured by this check."
        )
        db.execute("UPDATE alerts SET detail=? WHERE id=?", (detail, new["id"]))
    if observation.driver == "ava_owned_wait":
        reason = getattr(evidence, "reason", "")
        duration = result.condition.duration_seconds
        if phase == "resolved":
            detail = "The observed transfer wait or destination condition ended. This does not show that a person is available."
        elif reason == "no_destination_configured":
            detail = "A caller requested a live agent, but no default live-agent destination is configured in this call's allowed tool scope. Configure the destination; AVA has not measured whether people are available."
        elif reason == "destination_busy":
            detail = "A caller asked for a person and the selected phone reports busy or in use. This does not show that all people or other routes are unavailable."
        elif reason == "destination_offline":
            detail = "A caller asked for a person and the selected extension's phone is offline. This checks the phone's reachability; it does not show that all people are unavailable."
        else:
            seconds = int(duration) if duration is not None else 0
            detail = f"A transfer has been continuously observed {('ringing' if reason=='ringing' else 'awaiting handoff' if reason=='awaiting_handoff' else 'awaiting acceptance')} for {seconds} seconds. Check the active transfer. Caller identity is not included."
        db.execute("UPDATE alerts SET detail=? WHERE id=?", (detail, new["id"]))
    if kind=='agent_failing':
        db.execute('UPDATE alerts SET detail=? WHERE id=?',(f'Distinct failed calls at one recorded stage met the configured threshold ({(thresholds or rules.Thresholds()).failure_count} in {(thresholds or rules.Thresholds()).failure_window} seconds). Check Call History. Recovery requires a new positive stage observation.',new['id']))


def apply(batch,*,now,thresholds=None,policy=None):
    started=time.monotonic()
    if type(now) not in (int,float) or not math.isfinite(now) or now<0:raise ValueError('Invalid alert clock')
    if len(batch.observations)>MAX_SUBJECTS:raise ValueError('Alert evidence exceeds bounded capacity')
    if policy is not None:
        from services import chat_alert_settings
        batch=replace(batch,observations=tuple(o for o in batch.observations if policy["enabled"].get(rules._KINDS[type(o.evidence)],False)))
    batch=replace(batch,observations=tuple(o for o in batch.observations if not isinstance(o.evidence,rules.Daily)))
    pairs=[(rules._KINDS[type(o.evidence)],o.evidence.subject) for o in batch.observations]
    if len(pairs)!=len(set(pairs)):raise ValueError('Duplicate subject evidence')
    with alerts._db() as db:
        _tables(db)
        if policy is not None and chat_alert_settings.read()!=policy:return
        # Historical journal entries contain only opaque subjects and fixed
        # guidance. Retain transition receipts for seven days, never caller data.
        db.execute('DELETE FROM chat_alert_transitions WHERE at<?',(now-RETENTION,))
        db.execute("DELETE FROM chat_alert_rule_memory WHERE json_extract(memory,'$.last_sample')<? AND json_extract(memory,'$.active')=0",(now-RETENTION,))
        seen=set(pairs)
        for observation in batch.observations:_apply_one(db,observation,now,thresholds)
        for row in db.execute('SELECT * FROM chat_alert_rule_memory').fetchall():
            pair=(row['kind'],row['subject'])
            if pair in seen:continue
            previous=rules.Memory(**json.loads(row['memory']))
            if (policy is None or policy['enabled'].get(row['kind'],False)) and row['driver']=='p1_queue' and batch.queues_known and batch.queue_observed_at is not None and now-15<=batch.queue_observed_at<=now:
                ended=rules.Waiter(known=True,observed_at=float(batch.queue_observed_at),subject=row['subject'],reason='ended')
                _apply_one(db,sources.Observation(ended,'p1_queue'),now,thresholds)
            else:
                # Missing history/configuration/subjects are unknown, not a
                # recovery. Erasure/deletion is never evidence of completion.
                memory=replace(previous,pending=None,pending_since=None,was_online=False,bad_since=None,unknown_since=previous.unknown_since if previous.unknown_since is not None else now)
                _save(db,memory,row['driver'],now)
        from services import chat_daily_health
        chat_daily_health.emit(db,batch.daily,now=now+max(0,time.monotonic()-started),policy=policy)


def transitions(limit=100):
    with alerts._db() as db:
        _tables(db)
        return [dict(row) for row in db.execute('SELECT alert_id,phase,at FROM chat_alert_transitions ORDER BY seq LIMIT ?',(min(100,max(1,limit)),))]

async def evaluate(*,now=None):
    stamp=float(time.time() if now is None else now)
    from services import chat_alert_settings
    policy=await asyncio.to_thread(chat_alert_settings.read)
    key=await asyncio.to_thread(_key)
    await asyncio.to_thread(reconcile_history)
    batch=await sources.collect(now=stamp,key=key,policy=policy,clock=time.time if now is None else None)
    await asyncio.to_thread(apply,batch,now=float(time.time() if now is None else now),
                            policy=policy,thresholds=rules.Thresholds(**policy["thresholds"]))

def reconcile_history():
    """Scheduled writer boundary: bounded legacy reconciliation, never a read side effect."""
    import os, sqlite3
    from pathlib import Path
    from contextlib import closing
    from src.core import transfer_followups

    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() not in {"true", "yes", "1"}:
        return
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    if path.is_symlink() or not path.is_file():
        return
    try:
        with closing(
            sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=1)
        ) as db, db:
            db.execute("BEGIN IMMEDIATE")
            deadline = time.monotonic() + 2
            db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            transfer_followups.reconcile(db)
    except (sqlite3.Error, OSError, ValueError):
        return


async def periodic():
    while True:
        started=time.monotonic()
        try:await evaluate()
        except Exception:
            import logging
            logging.getLogger(__name__).warning('PBX alert evidence is unavailable')
        await asyncio.sleep(max(1,10-(time.monotonic()-started)))
