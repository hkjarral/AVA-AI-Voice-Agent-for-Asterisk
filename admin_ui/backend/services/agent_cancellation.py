"""Owner-bound card cancellation. A durable tombstone fences every later approval."""
import time
import sqlite3
import logging

from services import agent_store, chat_approval, chat_authority, chat_links

_now=time.time

CANCELLED = 'This request was cancelled. Nothing was changed.'
EXPIRED = 'The approval card expired, so nothing changed. Ask again and I\'ll prepare a new one.'


def migrate(db):
    db.execute('''CREATE TABLE IF NOT EXISTS agent_card_cancellations(
        ref_id TEXT NOT NULL,scope TEXT NOT NULL,link_id TEXT NOT NULL,kind TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,at REAL NOT NULL,settled INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(ref_id,scope))''')
    db.execute('''CREATE TABLE IF NOT EXISTS agent_cancel_outbox(
        turn_id TEXT PRIMARY KEY,created REAL NOT NULL,delivered REAL)''')


def schema():
    return {"type":"function","function":{"name":"cancel_pending",
        "description":"Decline one pending confirmation card owned by this sender. Nothing executes; cancellation needs no approval.",
        "parameters":{"type":"object","additionalProperties":False,"required":["card"],
                      "properties":{"card":{"type":"string","pattern":"^[0-9a-f]{32}$"}}}}}


def pending(person, conversation):
    """Only the card owner can discover a pending card, including from a new turn."""
    return [dict(r) for r in agent_store.read('''SELECT a.ref_id,a.kind,t.state FROM agent_action_refs a
        JOIN agent_turns t ON t.turn_id=a.turn_id WHERE t.conversation=? AND t.sender_link_id=?
        AND t.state='awaiting' ORDER BY a.created DESC LIMIT 16''', (conversation,person.link_id))]


def _cancelled_in(db, ref, scope):
    return db.execute('SELECT 1 FROM agent_card_cancellations WHERE ref_id=? AND scope=?',(ref,scope)).fetchone() is not None


def proposal_cancelled(ref):
    # Web approval already authenticated against accounts. It must not depend on
    # optional chat installation/readiness or the chat-only private-directory gate.
    from contextlib import closing
    from services.accounts import AccountStore
    with closing(AccountStore()._connect()) as db:
        return db.execute("SELECT 1 FROM agent_card_cancellations WHERE ref_id=? AND kind='proposal' LIMIT 1",(ref,)).fetchone() is not None


def _settle_proposal(ref):
    from services.revisions import RevisionStore
    # Caller holds the same writer lock as proposal approval. No pending effect may be replayed.
    journal=RevisionStore()
    with journal._connect() as db:
        db.execute("UPDATE proposals SET state='rejected',decided_at=?,fail_reason='cancelled' WHERE id=? AND state='pending'",
                   (journal._now(),ref))
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_card_cancellations SET settled=1 WHERE ref_id=?',(ref,))


def _finish_turn_in(db, ref, now):
    row=db.execute('SELECT t.* FROM agent_action_refs a JOIN agent_turns t ON t.turn_id=a.turn_id WHERE a.ref_id=?',(ref,)).fetchone()
    if row is None:
        return
    if row['state'] in ('admitted','running','awaiting'):
        db.execute("UPDATE agent_turns SET state='finished',finished_at=?,question=NULL,late_card=NULL WHERE turn_id=?",(now,row['turn_id']))
        db.execute("UPDATE agent_investigations SET state='closed',closed_at=?,close_reason='cancelled' WHERE id=? AND state!='revoked'",(now,row['investigation']))
        db.execute("UPDATE agent_replies SET delivery='withheld',receipt=NULL WHERE turn_id=? AND delivery IN ('due','claimed')",(row['turn_id'],))
        db.execute('INSERT OR IGNORE INTO agent_cancel_outbox(turn_id,created) VALUES(?,?)',(row['turn_id'],now))
    # A settled request must never resume the model, including an outcome queued before Cancel won the lock.
    db.execute('UPDATE agent_resumes SET delivered_at=coalesce(delivered_at,-1),acked_at=coalesce(acked_at,?) WHERE turn_id=?',(now,row['turn_id']))


def _cancel_call_job(intent):
    """The job database owns its draft CAS. Never interrupt an approved/executing call."""
    from services import chat_actions,chat_action_dispatch
    from src.core import oneshot_jobs as jobs
    action=chat_actions.ACTIONS['call.place']
    bound=chat_action_dispatch._stored_inputs(action,intent['payload'])
    try:
        job=jobs.get(bound.job_id)
    except (ValueError,OSError,sqlite3.Error):
        return {'state':'unavailable','text':'AVA could not verify the call draft. Nothing was changed.'}
    if (job is None or job['account_id']!=intent['account_id'] or job['binding']!=bound.binding
            or job['version']!=bound.version or job['content_hash']!=bound.content_hash):
        return {'state':'unavailable','text':'The call draft or your access changed. Request the call again to review it.'}
    if job['state']=='cancelled':
        return None
    if job['state']!='draft':
        return {'state':job['state'],'text':'The call is already approved or finished. Cancellation did not change it.'}
    try:
        jobs.cancel(bound.job_id,intent['account_id'],bound.binding,bound.version,bound.content_hash)
    except ValueError:
        job=jobs.get(bound.job_id)
        if job is None or job['state']!='cancelled':
            return {'state':job['state'] if job else 'unavailable','text':'The call is already approved or finished. Cancellation did not change it.'}
    return None


def _record_cancel_in(db,intent,now):
    ref=intent['id']
    db.execute('INSERT OR IGNORE INTO agent_card_cancellations(ref_id,scope,link_id,kind,version,digest,at,settled) VALUES(?,?,?,?,?,?,?,1)',
               (ref,intent['scope'],intent['link_id'],'action',intent['version'],intent['digest'],now))
    db.execute('UPDATE chat_decision_cards SET used=1 WHERE item=? AND scope=?',(ref,intent['scope']))
    db.execute("UPDATE chat_action_intents SET state='cancelled',result=?,updated=? WHERE id=? AND state='draft'",(CANCELLED,int(now),ref))
    _finish_turn_in(db,ref,now)


def _cancel_in(db, store, person, room, ref, *, proof=None, native=None, from_turn=None):
    from services import chat_actions
    if not chat_actions.direct(person) or not chat_authority.current_in(db,store,person):
        return None
    scope=chat_approval._scope(person,room)
    tomb=db.execute('SELECT * FROM agent_card_cancellations WHERE ref_id=? AND scope=? AND link_id=?',(ref,scope,person.link_id)).fetchone()
    if tomb:
        return {'state':'cancelled','text':CANCELLED}
    if from_turn is not None:
        owner=db.execute('''SELECT t.sender_link_id,t.conversation,t.state FROM agent_action_refs a JOIN agent_turns t ON t.turn_id=a.turn_id
            WHERE a.ref_id=?''',(ref,)).fetchone()
        if owner is None or owner['sender_link_id']!=person.link_id or owner['conversation']!=from_turn.conversation:
            return None
    intent=db.execute('SELECT * FROM chat_action_intents WHERE id=? AND scope=? AND link_id=?',(ref,scope,person.link_id)).fetchone()
    cards=db.execute('SELECT * FROM chat_decision_cards WHERE item=? AND scope=? ORDER BY expires DESC LIMIT 8',(ref,scope)).fetchall()
    card=next((r for r in cards if (native is None or r['native']==native) and (proof is None or
        (proof.get('id')==r['item'] and proof.get('version')==r['version'] and proof.get('hash')==r['digest']))),None)
    if from_turn is None and card is None:
        return None
    now=_now()
    if intent is not None:
        if intent['state']!='draft':
            return {'state':intent['state'],'text':intent['result'] or 'Approval received.'}
        if intent['deadline']<=int(now):
            return {'state':'expired','text':EXPIRED}
        if intent['name']=='call.place':
            outcome=_cancel_call_job(intent)
            if outcome is not None:
                return outcome
        kind,version,digest='action',intent['version'],intent['digest']
    else:
        if card is not None and card['expires']<=int(now):
            return {'state':'expired','text':EXPIRED}
        from assistant import proposals
        proposal=proposals.get(ref)
        if proposal is None:
            return None
        if proposal['state']!='pending':
            return {'state':proposal['state'],'text':EXPIRED if proposal['state']=='expired' else 'This change is no longer pending.'}
        from services.revisions import RevisionStore
        with RevisionStore(read_only=True)._connect() as journal:
            decided = journal.execute('SELECT 1 FROM proposal_decisions WHERE id=?', (ref,)).fetchone()
            written = journal.execute('SELECT 1 FROM config_revisions WHERE group_id=?', (ref,)).fetchone()
        if decided or written:
            return {'state':'unknown','text':'This change already has an approval decision. AVA cannot cancel it safely; check the current state.'}
        if card is None:
            return None
        kind,version,digest='proposal',card['version'],card['digest']
    db.execute('INSERT OR IGNORE INTO agent_card_cancellations(ref_id,scope,link_id,kind,version,digest,at,settled) VALUES(?,?,?,?,?,?,?,?)',(ref,scope,person.link_id,kind,version,digest,now,int(kind=='action')))
    db.execute('UPDATE chat_decision_cards SET used=1 WHERE item=? AND scope=?',(ref,scope))
    db.execute('DELETE FROM chat_review_grants WHERE item=? AND scope=?',(ref,scope))
    if kind=='action':
        db.execute("UPDATE chat_action_intents SET state='cancelled',result=?,updated=? WHERE id=? AND state='draft'",(CANCELLED,int(now),ref))
    _finish_turn_in(db,ref,now)
    return {'state':'cancelled','text':CANCELLED,'_proposal':ref if kind=='proposal' else None}


def cancel_pending(turn,person,ref):
    from services.config_writers import writer_lock
    from services.revisions import RevisionStore
    with writer_lock(RevisionStore()):
        with agent_store.store().transaction() as db:
            result=_cancel_in(db,agent_store.store(),person,turn.room,ref,from_turn=turn)
        if result and result.pop('_proposal',None):
            _settle_proposal(ref)
    return result


def native_decision(person,room,*,action,native,proof):
    """Authenticate the original delivery proof; Cancel never borrows an approval grant."""
    if proof is not None and proof.get('action') != action:
        return None
    if action not in ('cancel','confirm','apply','undo') or not isinstance(native,str) or not chat_approval.NATIVE.fullmatch(native):
        return None
    from services.config_writers import writer_lock
    from services.revisions import RevisionStore
    store=agent_store.store()
    with writer_lock(RevisionStore()):
        with store.transaction() as db:
            if not chat_authority.current_in(db,store,person):
                return None
            scope=chat_approval._scope(person,room)
            rows=db.execute('SELECT * FROM chat_decision_cards WHERE scope=? AND native=? LIMIT 2',(scope,native)).fetchall()
            if len(rows)!=1:
                return None
            row=rows[0]
            if proof is not None and (proof.get('id')!=row['item'] or proof.get('version')!=row['version'] or proof.get('hash')!=row['digest']):
                return None
            if _cancelled_in(db,row['item'],scope):
                return {'state':'cancelled','text':CANCELLED}
            if action!='cancel':
                return None
            result=_cancel_in(db,store,person,room,row['item'],proof=proof,native=native)
        if result and result.pop('_proposal',None):
            _settle_proposal(row['item'])
    return result


async def deliver_cancels():
    import asyncio
    from services import agent_client
    # Complete journal settlement after a crash between the two private databases.
    def recover_proposals():
        rows=agent_store.read("SELECT ref_id FROM agent_card_cancellations WHERE kind='proposal' AND settled=0 ORDER BY at LIMIT 32")
        if not rows:
            return
        from services.config_writers import writer_lock
        from services.revisions import RevisionStore
        with writer_lock(RevisionStore()):
            for row in rows:
                _settle_proposal(row['ref_id'])
    try:
        await asyncio.to_thread(recover_proposals)
    except (OSError,ValueError,sqlite3.Error):
        logging.getLogger(__name__).warning('Pending proposal cancellation settlement will retry.')
    def recover_call_cancellations():
        from services import chat_actions,chat_action_dispatch
        from src.core import oneshot_jobs as jobs
        with agent_store.store().transaction() as db:
            rows=db.execute("SELECT * FROM chat_action_intents WHERE name='call.place' AND state='draft' ORDER BY created LIMIT 64").fetchall()
            for intent in rows:
                bound=chat_action_dispatch._stored_inputs(chat_actions.ACTIONS['call.place'],intent['payload'])
                try:
                    job=jobs.get(bound.job_id)
                except (ValueError,OSError,sqlite3.Error):
                    continue
                if (job and job['state']=='cancelled' and job['account_id']==intent['account_id']
                    and job['binding']==bound.binding and job['version']==bound.version and job['content_hash']==bound.content_hash):
                    _record_cancel_in(db,intent,_now())
    try:
        await asyncio.to_thread(recover_call_cancellations)
    except (OSError,ValueError,sqlite3.Error):
        logging.getLogger(__name__).warning('Pending call cancellation settlement will retry.')
    for row in await asyncio.to_thread(agent_store.read,'SELECT turn_id FROM agent_cancel_outbox WHERE delivered IS NULL LIMIT 32'):
        try:
            status,_=await agent_client.cancel(row['turn_id'],'cancelled')
        except agent_client.AgentUnavailable:
            continue
        if status==200:
            with agent_store.store().transaction() as db:
                db.execute('UPDATE agent_cancel_outbox SET delivered=? WHERE turn_id=?',(_now(),row['turn_id']))
