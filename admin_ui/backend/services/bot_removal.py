"""Core half of locked package removal. Never deletes execution or audit truth."""
import time
import json
from contextlib import closing


EXPIRED = 'That card is for another chat or has expired. Repeat your request to get a new one.'


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS bot_removal_notices(
        id TEXT PRIMARY KEY, title TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS bot_removal_purges(
        investigation TEXT PRIMARY KEY, acknowledged INTEGER NOT NULL DEFAULT 0)""")
    db.execute('CREATE TABLE IF NOT EXISTS bot_removal_erased(operation_id TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS bot_removal_settlements(operation_id TEXT NOT NULL,investigation TEXT NOT NULL,reason TEXT NOT NULL,PRIMARY KEY(operation_id,investigation))')
    db.execute('CREATE TABLE IF NOT EXISTS bot_removal_fences(operation_id TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS bot_removal_turns(operation_id TEXT NOT NULL,turn_id TEXT NOT NULL,binding TEXT NOT NULL,PRIMARY KEY(operation_id,turn_id,binding))')
    db.execute('CREATE TABLE IF NOT EXISTS bot_removal_scope(operation_id TEXT NOT NULL,investigation TEXT NOT NULL,PRIMARY KEY(operation_id,investigation))')


def prepare(db, *, erase, operation_id=None):
    migrate(db)
    # Called once when drain starts and again after both package writers stop.
    # The second pass catches cards minted by already-admitted turns.
    row=db.execute('SELECT intent_json FROM optional_migrations WHERE id=?',(operation_id,)).fetchone() if operation_id else None
    bindings=json.loads(row[0]).get('removal_bindings',[]) if row else [r[0] for r in db.execute('SELECT binding FROM chat_installations')]
    from services.agent_card_recovery import settle_drafts_in
    settle_drafts_in(db, bindings=bindings, now=time.time())
    for binding in bindings:
        db.execute('DELETE FROM agent_queue WHERE conversation IN (SELECT epoch FROM chat_memory_rooms WHERE binding=?)',(binding,))
    install = db.execute('SELECT install_id FROM bot_install WHERE id=1').fetchone()[0]
    db.execute("INSERT OR IGNORE INTO bot_removal_notices VALUES(?,?,?,?)",
               ('removed:'+(operation_id or install), 'AVA Bot removed', 'Pending cards have expired. '+EXPIRED, time.time()))
    if erase:
        # Existing DELETE triggers retire rooms and revoke their investigations.
        # Capture the same binding scope first, including closed turns whose room
        # already retired; older, unrelated installation bindings stay untouched.
        for binding in bindings:
            ids=[r[0] for r in db.execute("""SELECT DISTINCT i.id FROM agent_investigations i WHERE
                i.conversation IN (SELECT epoch FROM chat_memory_rooms WHERE binding=?) OR
                i.id IN (SELECT t.investigation FROM agent_turns t JOIN chat_links l ON l.id=t.sender_link_id
                    WHERE l.installation_binding=?)""",(binding,binding))]
            db.executemany('INSERT OR IGNORE INTO bot_removal_purges(investigation) VALUES(?)',[(i,) for i in ids])
            if operation_id:db.executemany('INSERT OR IGNORE INTO bot_removal_scope VALUES(?,?)',[(operation_id,i) for i in ids])
            for table in ('chat_links','chat_groups','chat_link_codes'):
                db.execute(f'DELETE FROM {table} WHERE installation_binding=?',(binding,))
            db.execute('DELETE FROM chat_memory_rooms WHERE binding=?',(binding,))


def capture_turns_in(db, operation):
    """Freeze the population under the same write lock that blocks new admission."""
    if db.execute('SELECT 1 FROM bot_removal_fences WHERE operation_id=?',(operation['id'],)).fetchone():
        return
    bindings=json.loads(operation['intent_json']).get('removal_bindings',[])
    for binding in bindings:
        db.execute("""INSERT OR IGNORE INTO bot_removal_turns
            SELECT ?,t.turn_id,? FROM agent_turns t JOIN chat_memory_rooms m ON m.epoch=t.conversation
            WHERE m.binding=?""",(operation['id'],binding,binding))
        # A schema47 erase may already have retired every room/link. Its durable
        # purge scope still proves turn ownership. Here binding is an allowed
        # captured removal binding, not a reconstructed exact original source;
        # late-draft cleanup additionally matches the actual intent binding.
        if operation['kind']=='remove_erase':
            db.execute("""INSERT OR IGNORE INTO bot_removal_turns
                SELECT ?,t.turn_id,? FROM agent_turns t JOIN bot_removal_scope s ON s.investigation=t.investigation
                WHERE s.operation_id=?""",(operation['id'],binding,operation['id']))
    db.execute('INSERT INTO bot_removal_fences VALUES(?)',(operation['id'],))


def card_fenced_in(db, turn_id):
    """A removal owns the captured turn, even after its rooms are erased/reinstalled."""
    return db.execute("""SELECT 1 FROM bot_removal_turns t JOIN optional_migrations m ON m.id=t.operation_id
        WHERE t.turn_id=? AND m.state!='failed' AND m.kind IN ('remove_keep','remove_erase') LIMIT 1""",
        (turn_id,)).fetchone() is not None


def lapse_late_card_in(db, turn_id, ref):
    """Reject an accepted handler's late draft; never revise dispatched effects."""
    row=db.execute("""SELECT a.* FROM chat_action_intents a JOIN bot_removal_turns t ON t.binding=a.binding
        JOIN optional_migrations m ON m.id=t.operation_id WHERE t.turn_id=? AND a.id=?
        AND a.state='draft' AND m.state!='failed' LIMIT 1""",(turn_id,ref)).fetchone()
    if row is None:
        return
    prior=db.execute("SELECT 1 FROM agent_resumes WHERE turn_id=?",(turn_id,)).fetchone()
    other=db.execute("""SELECT 1 FROM agent_action_refs r LEFT JOIN chat_action_intents a ON a.id=r.ref_id
        WHERE r.turn_id=? AND (r.kind!='action' OR a.state IS NULL OR a.state!='draft' OR a.binding!=?) LIMIT 1""",(turn_id,row['binding'])).fetchone()
    db.execute("INSERT OR IGNORE INTO agent_action_refs VALUES(?,?,'action',?,?,?)",
               (ref,turn_id,row['name'],'{}',time.time()))
    refs=[ref]
    if prior is None and other is None:
        refs=[r[0] for r in db.execute("SELECT ref_id FROM agent_action_refs WHERE turn_id=? AND kind='action'",(turn_id,))]
    for ident in refs:
        db.execute("UPDATE chat_decision_cards SET used=1 WHERE item=? AND action='confirm'",(ident,))
        db.execute("DELETE FROM chat_action_intents WHERE id=? AND state='draft' AND binding=?",(ident,row['binding']))
    if prior is None and other is None:
        now=time.time()
        db.execute("""UPDATE agent_turns SET state='failed',finished_at=coalesce(finished_at,?),question=NULL,late_card=NULL
            WHERE turn_id=? AND state IN ('admitted','running','awaiting')""",(now,turn_id))
        db.execute("""UPDATE agent_investigations SET state='closed',closed_at=coalesce(closed_at,?),close_reason='abandoned_card'
            WHERE id=(SELECT investigation FROM agent_turns WHERE turn_id=?) AND state IN ('active','awaiting_approval')""",(now,turn_id))


async def purge(store,operation_id=None):
    from services import agent_client
    while True:
        with closing(store._connect()) as db:
            ids = [r[0] for r in db.execute('SELECT investigation FROM bot_removal_purges WHERE acknowledged=0'+
                (' AND investigation IN (SELECT investigation FROM bot_removal_scope WHERE operation_id=?)' if operation_id else '')+' LIMIT 256',
                (operation_id,) if operation_id else ())]
        if not ids:
            return
        try:
            status, result = await agent_client.revoke(ids, ids)
        except agent_client.AgentUnavailable:
            raise RuntimeError('Agent purge has not been acknowledged. Retry removal when AVA Bot is available.') from None
        if status != 200 or not isinstance(result, dict) or not isinstance(result.get('deleted'), dict):
            raise RuntimeError('Agent purge has not been acknowledged. Retry removal when AVA Bot is available.')
        with store.transaction() as db:
            db.executemany('UPDATE bot_removal_purges SET acknowledged=1 WHERE investigation=?', [(i,) for i in ids])


def settle_erased(db,operation):
    import json
    if operation['removal_phase']!='deleted':raise RuntimeError('physical erase has not been verified')
    receipt=json.loads(operation['erase_receipt_json'] or 'null')
    if not receipt or receipt.get('operation_id')!=operation['id']:raise RuntimeError('erase receipt mismatch')
    ids=[r[0] for r in db.execute('SELECT investigation FROM bot_removal_scope WHERE operation_id=?',(operation['id'],))]
    reason='erased:'+operation['id']
    for ident in ids:
        db.execute('UPDATE bot_removal_purges SET acknowledged=1 WHERE investigation=?',(ident,))
        db.execute('UPDATE agent_revocations SET sent_at=coalesce(sent_at,?) WHERE investigation=?',(time.time(),ident))
        db.execute('UPDATE agent_investigations SET purge_after=-1 WHERE id=?',(ident,))
        db.execute('INSERT OR IGNORE INTO bot_removal_settlements VALUES(?,?,?)',(operation['id'],ident,reason))


def erase_core(db, operation_id='synthetic'):
    if db.execute('SELECT 1 FROM bot_removal_erased WHERE operation_id=?',(operation_id,)).fetchone():
        return
    if db.execute('SELECT 1 FROM bot_removal_purges WHERE acknowledged=0 AND (investigation IN (SELECT investigation FROM bot_removal_scope WHERE operation_id=?) OR NOT EXISTS (SELECT 1 FROM bot_removal_scope))',(operation_id,)).fetchone():
        raise RuntimeError('Agent purge must be acknowledged before erasure.')
    # first_connected_at and bot_clock are entitlement evidence and survive.
    # The new identity cannot validate a key signed for the erased identity.
    db.execute("""UPDATE bot_install SET install_id=lower(hex(randomblob(16))),generation=generation+1,
        enabled=0,telegram_token=NULL,telegram_username=NULL,license_key=NULL,api_version=NULL,
        last_seen_at=NULL,health=NULL WHERE id=1""")
    db.execute("UPDATE chat_channel_settings SET enabled=0,generation=generation+1,settings='{}',health=NULL,last_seen_at=NULL,proactive=0,template_verified=0")
    db.execute('DELETE FROM chat_installations')
    db.execute('DELETE FROM chat_memory_notes')
    db.execute('DELETE FROM chat_memory_pending')
    db.execute("""UPDATE bot_setup_state SET last_step=NULL,completed_at=NULL,install_error=NULL,
        install_failure=NULL,telegram_name_sync=NULL,telegram_name_sync_error=NULL,
        telegram_name_sync_not_before=NULL,telegram_name_synced=NULL,groups_paused=0 WHERE id=1""")
    db.execute('UPDATE agent_install SET first_bootstrapped_at=NULL,last_seen_at=NULL,health=NULL,api_version=NULL,install_failure=NULL WHERE id=1')
    db.execute('INSERT INTO bot_removal_erased VALUES(?)',(operation_id,))


def state(db):
    row = db.execute('SELECT kind,state,authoritative FROM optional_migrations ORDER BY epoch DESC LIMIT 1').fetchone()
    if row and row['kind'].startswith('remove_') and row['state'] != 'failed':
        return ('kept' if row['kind']=='remove_keep' else 'erased') if row['state']=='completed' else 'removing'
    if row and row['authoritative'].startswith('removed:'):
        return row['authoritative'].split(':',1)[1]
    return None


def finish(db, operation):
    from services import account_audit
    # Transactional terminal marker makes audit enqueue idempotent.
    if operation['state'] == 'completed':
        return
    account_audit.enqueue(db, actor='installer', target='ava_bot',
        summary='Removed and erased AVA Bot' if operation['kind']=='remove_erase' else 'Removed AVA Bot, kept data',
        changes=[{'path':'optional_service','before':'installed','after':operation['destination']}])


def returned(db, operation):
    import json
    migrate(db)
    identity = json.loads(operation['intent_json']).get('reinstall_from', operation['id'])
    db.execute("INSERT OR IGNORE INTO bot_removal_notices VALUES(?,?,?,?)",
               ('returned:'+identity, 'AVA is back', 'AVA Bot resumed the retained installation.', time.time()))


def notices(principal):
    if not principal.is_admin:
        return []
    from services.chat_links import _store
    from datetime import datetime, timezone
    with closing(_store()._connect()) as db:
        rows = db.execute('SELECT * FROM bot_removal_notices ORDER BY created DESC LIMIT 20').fetchall()
    return [dict(id='bot_lifecycle:'+r['id'], kind='bot_lifecycle', title=r['title'], detail=r['detail'],
                 href='/ava-bot', severity='info', created_at=datetime.fromtimestamp(r['created'],timezone.utc).isoformat()) for r in rows]
