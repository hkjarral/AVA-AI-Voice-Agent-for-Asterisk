"""Chat-only retirement of abandoned approvals; execution and proposals retain truth."""


LIMIT = 4096


class MetadataFull(OSError):
    """Live approval provenance cannot be evicted to admit another card."""


def _capacity_in(db, table, key_where, key_args):
    import time
    if db.execute(f'SELECT 1 FROM {table} WHERE {key_where}', key_args).fetchone():
        return
    excess = db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] - LIMIT + 1
    if excess <= 0:
        return
    now = int(time.time())
    if table == 'chat_card_receipt_origins':
        obsolete = "NOT EXISTS(SELECT 1 FROM chat_decision_cards c WHERE c.receipt=o.receipt AND c.expires>?)"
    elif table == 'agent_card_origins':
        obsolete = """NOT EXISTS(SELECT 1 FROM agent_turns t WHERE t.turn_id=o.turn_id
            AND (t.state IN ('admitted','running','awaiting') OR t.late_card IS NOT NULL))
            AND NOT EXISTS(SELECT 1 FROM chat_decision_cards c WHERE c.item=o.item AND c.scope=o.scope AND c.expires>?)
            AND NOT EXISTS(SELECT 1 FROM chat_action_intents a WHERE a.id=o.item AND a.scope=o.scope
                AND a.state IN ('draft','reserved','deferred','dispatching','observing'))"""
    else:
        obsolete = """NOT EXISTS(SELECT 1 FROM chat_decision_cards c WHERE c.item=o.item AND c.scope=o.scope AND c.expires>?)
            AND NOT EXISTS(SELECT 1 FROM chat_action_intents a WHERE a.id=o.item AND a.scope=o.scope
                AND a.state IN ('draft','reserved','deferred','dispatching','observing'))
            AND NOT EXISTS(SELECT 1 FROM agent_card_origins g JOIN agent_turns t ON t.turn_id=g.turn_id
                WHERE g.item=o.item AND g.scope=o.scope AND (t.state IN ('admitted','running','awaiting') OR t.late_card IS NOT NULL))"""
    # Terminal turns cannot regain resume authority. Skipped or lost-ACK
    # outcomes retain their rows/history, but do not pin disposable origins.
    params = (now,)
    db.execute(f'DELETE FROM {table} WHERE rowid IN (SELECT o.rowid FROM {table} o WHERE {obsolete} ORDER BY o.rowid LIMIT ?)', (*params, excess))
    if db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] >= LIMIT:
        raise MetadataFull('Live approval metadata is full; resolve existing approvals before requesting another card.')


def retire_boot_in(db, channel, generation, binding, boot_id):
    key = (channel, generation, binding, boot_id)
    if db.execute('SELECT 1 FROM chat_retired_boots WHERE channel=? AND generation=? AND binding=? AND boot_id=?', key).fetchone():
        return
    # A signed per-installation high-water is permanent. Old rejected tokens are
    # only supplementary replay metadata, so oldest noncurrent tokens can leave.
    excess = db.execute('SELECT count(*) FROM chat_retired_boots').fetchone()[0] - LIMIT + 1
    if excess > 0:
        db.execute("""DELETE FROM chat_retired_boots WHERE rowid IN (
            SELECT r.rowid FROM chat_retired_boots r WHERE NOT EXISTS(
                SELECT 1 FROM chat_call_boots b WHERE b.channel=r.channel AND b.generation=r.generation
                    AND b.binding=r.binding AND b.boot_id=r.boot_id) ORDER BY r.rowid LIMIT ?)""", (excess,))
    if db.execute('SELECT count(*) FROM chat_retired_boots').fetchone()[0] >= LIMIT:
        raise MetadataFull('Live approval metadata is full; retry after obsolete sessions are retired.')
    db.execute('INSERT INTO chat_retired_boots VALUES(?,?,?,?)', key)


class Proof(dict):
    """Internal mint evidence; dict serialization retains the existing wire schema."""
    def __init__(self, values, origin):
        super().__init__(values)
        self.origin = dict(origin) if origin else None


def migrate(db, *, legacy=False):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_card_receipt_origins(
        receipt TEXT PRIMARY KEY,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_card_receipt_origins_proof ON chat_card_receipt_origins(item,scope,channel,generation,binding,boot_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_boot_orders(
        channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
        timestamp_ns INTEGER NOT NULL,PRIMARY KEY(channel,generation,binding))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_retired_boots(
        channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT NOT NULL,
        PRIMARY KEY(channel,generation,binding,boot_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_card_origins(
        item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,
        binding TEXT NOT NULL,boot_id TEXT,PRIMARY KEY(item,scope))""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_card_origins_boot ON chat_card_origins(channel,generation,binding,boot_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_card_origins(
        turn_id TEXT NOT NULL,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,boot_id TEXT,PRIMARY KEY(turn_id,item))""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_legacy_cards(
        turn_id TEXT NOT NULL,item TEXT NOT NULL,scope TEXT NOT NULL,channel TEXT NOT NULL,
        generation INTEGER NOT NULL,binding TEXT NOT NULL,consumed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(turn_id,item))""")
    db.execute("""CREATE TABLE IF NOT EXISTS agent_legacy_native_cards(
        receipt TEXT PRIMARY KEY,item TEXT NOT NULL,scope TEXT NOT NULL,action TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,
        binding TEXT NOT NULL,consumed INTEGER NOT NULL DEFAULT 0)""")
    if legacy:
        db.execute("""INSERT OR IGNORE INTO agent_legacy_native_cards
            SELECT c.receipt,c.item,c.scope,c.action,c.version,c.digest,l.channel,i.generation,i.binding,0
            FROM chat_decision_cards c JOIN chat_decision_turns t ON t.scope=c.scope
            JOIN chat_links l ON l.id=t.link_id JOIN active_chat_installations i ON i.channel=l.channel AND i.binding=l.installation_binding
            WHERE c.used=0 AND c.expires>CAST(strftime('%s','now') AS INTEGER)""")
        from services import chat_links
        for turn in db.execute("SELECT * FROM agent_turns WHERE state='awaiting'").fetchall():
            room=db.execute('SELECT * FROM chat_memory_rooms WHERE epoch=?',(turn['conversation'],)).fetchone()
            installation=chat_links.active(db,room['channel'],installation_binding=room['binding']) if room else None
            scope=_scope_for_turn(db,turn) if installation else None
            if not scope:
                continue
            db.execute("""INSERT OR IGNORE INTO agent_legacy_cards(turn_id,item,scope,channel,generation,binding)
                SELECT ?,ref_id,?,?,?,? FROM agent_action_refs WHERE turn_id=?""",
                (turn['turn_id'],scope,room['channel'],installation['generation'],room['binding'],turn['turn_id']))


def stamp_in(db, person, room, item):
    from services.chat_approval import _scope
    row = None
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_boots'").fetchone():
        row = db.execute('SELECT boot_id FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?',
            (person.channel,person.generation,person.installation_binding)).fetchone()
    _capacity_in(db, 'chat_card_origins', 'item=? AND scope=?', (item,_scope(person,room)))
    db.execute('INSERT OR REPLACE INTO chat_card_origins VALUES(?,?,?,?,?,?)',
        (item,_scope(person,room),person.channel,person.generation,person.installation_binding,row[0] if row else None))
    return dict(db.execute('SELECT * FROM chat_card_origins WHERE item=? AND scope=?',(item,_scope(person,room))).fetchone())


def remember_in(db, turn_id, proof):
    origin=getattr(proof,'origin',None)
    if origin:
        _capacity_in(db, 'agent_card_origins', 'turn_id=? AND item=?', (turn_id,origin['item']))
        db.execute('INSERT OR IGNORE INTO agent_card_origins VALUES(?,?,?,?,?,?,?)',
            (turn_id,origin['item'],origin['scope'],origin['channel'],origin['generation'],origin['binding'],origin['boot_id']))


def stage_origin_in(db, person, room, receipt, proof):
    """Bind one native receipt to the immutable mint snapshot, never latest proposal."""
    origin=getattr(proof,'origin',None)
    if origin is None and proof['action']=='confirm':
        from services.chat_approval import _scope
        origin=db.execute('SELECT * FROM chat_card_origins WHERE item=? AND scope=?',(proof['id'],_scope(person,room))).fetchone()
    if origin is not None:
        if stale_origin_in(db,origin):
            raise ValueError('stale approval mint')
        _capacity_in(db, 'chat_card_receipt_origins', 'receipt=?', (receipt,))
        db.execute('INSERT INTO chat_card_receipt_origins VALUES(?,?,?,?,?,?,?)',
            (receipt,proof['id'],origin['scope'],origin['channel'],origin['generation'],origin['binding'],origin['boot_id']))


def _expire_origin_cards(db,item,scope,origin=None,action=None):
    if origin is not None:
        db.execute("""UPDATE chat_decision_cards SET used=1,expires=0 WHERE item=? AND scope=? AND (? IS NULL OR action=?)
            AND receipt IN (SELECT receipt FROM chat_card_receipt_origins WHERE item=? AND scope=?
                AND channel=? AND generation=? AND binding=? AND boot_id IS ?)""",
            (item,scope,action,action,item,scope,origin['channel'],origin['generation'],origin['binding'],origin['boot_id']))
    else:
        # Only exact captured pre-upgrade receipts have proven legacy identity.
        db.execute("""UPDATE chat_decision_cards SET used=1,expires=0 WHERE item=? AND scope=?
            AND receipt IN (SELECT receipt FROM agent_legacy_native_cards WHERE item=? AND scope=?)""",
            (item,scope,item,scope))


def _scope_for_turn(db, turn):
    from services import agent_turns, chat_approval
    from services.accounts import AccountStore
    room=db.execute('SELECT * FROM chat_memory_rooms WHERE epoch=?',(turn['conversation'],)).fetchone()
    actor=agent_turns._actor_in(db,AccountStore,turn,room) if room else None
    return chat_approval._scope(actor,room['room']) if actor else None


def origin_in(db, turn, ref):
    saved=db.execute('SELECT * FROM agent_card_origins WHERE turn_id=? AND item=?',(turn['turn_id'],ref)).fetchone()
    if saved:
        return saved
    # Action IDs are immutable and unique; proposal IDs are reused for fresh reviews.
    intent=db.execute('SELECT scope FROM chat_action_intents WHERE id=?',(ref,)).fetchone()
    return db.execute('SELECT * FROM chat_card_origins WHERE item=? AND scope=?',(ref,intent[0])).fetchone() if intent else None


def stale_origin_in(db, origin):
    if origin is None or origin['boot_id'] is None:
        return None
    row=db.execute('SELECT boot_id FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?',
        (origin['channel'],origin['generation'],origin['binding'])).fetchone()
    return (origin['channel'],origin['generation'],origin['binding'],origin['boot_id']) if row and row[0]!=origin['boot_id'] else None


def stale_boot_in(db, turn_id, ref):
    turn=db.execute('SELECT * FROM agent_turns WHERE turn_id=?',(turn_id,)).fetchone()
    return stale_origin_in(db,origin_in(db,turn,ref)) if turn else None


def consume_legacy_in(db, channel, generation, binding, now):
    key=(channel,generation,binding)
    rows=db.execute("SELECT * FROM agent_legacy_cards WHERE channel=? AND generation=? AND binding=? AND consumed=0",key).fetchall()
    if rows:
        cohort={(r['turn_id'],r['item']):r for r in rows}
        settle_drafts_in(db,bindings=[binding],now=now,legacy_refs=cohort)
        db.execute('UPDATE agent_legacy_cards SET consumed=1 WHERE channel=? AND generation=? AND binding=? AND consumed=0',key)
    # Standalone native cards have no agent turn. Exact receipt+proof identity
    # prevents a later review of the same pending proposal from being retired.
    for card in db.execute('SELECT * FROM agent_legacy_native_cards WHERE channel=? AND generation=? AND binding=? AND consumed=0',key).fetchall():
        current=db.execute("""SELECT 1 FROM chat_decision_cards WHERE receipt=? AND item=? AND scope=?
            AND action=? AND version=? AND digest=?""",tuple(card[k] for k in ('receipt','item','scope','action','version','digest'))).fetchone()
        if current:
            eligible=True
            if card['action']=='confirm':
                intent=db.execute('SELECT * FROM chat_action_intents WHERE id=?',(card['item'],)).fetchone()
                eligible=intent is None or (intent['state']=='draft' and intent['binding']==binding and intent['scope']==card['scope']
                    and intent['version']==card['version'] and intent['digest']==card['digest'])
                if eligible and intent:
                    db.execute("DELETE FROM chat_action_intents WHERE id=? AND state='draft'",(card['item'],))
            else:
                eligible=_proposal_waiting(db,{'name':'proposal.'+card['action'],'ref_id':card['item']})
            if eligible:
                db.execute('UPDATE chat_decision_cards SET used=1,expires=0 WHERE receipt=?',(card['receipt'],))
        db.execute('UPDATE agent_legacy_native_cards SET consumed=1 WHERE receipt=?',(card['receipt'],))


def retire_origin_cards_in(db, boot):
    """Close stamped native cards even when the optional agent lane was off."""
    for origin in db.execute('SELECT * FROM chat_card_origins WHERE channel=? AND generation=? AND binding=? AND boot_id=?',boot).fetchall():
        intent=db.execute('SELECT * FROM chat_action_intents WHERE id=? AND scope=?',(origin['item'],origin['scope'])).fetchone()
        if intent:
            if intent['state']!='draft' or intent['name']=='call.place':
                continue  # Call draft jobs are fenced together in observe_boot_in.
            db.execute("DELETE FROM chat_action_intents WHERE id=? AND state='draft'",(intent['id'],))
            _expire_origin_cards(db,origin['item'],origin['scope'],origin,'confirm')
        else:
            for action in ('apply','undo'):
                if _proposal_waiting(db,{'name':'proposal.'+action,'ref_id':origin['item']}):
                    _expire_origin_cards(db,origin['item'],origin['scope'],origin,action)


def _proposal_waiting(db, ref):
    """Read existing proposal/claim truth without taking a journal writer lock.

    Native approval holds this same accounts transaction through dispatch. A
    persisted uncertain journal claim remains authoritative after a crash.
    """
    from services.revisions import RevisionStore
    import sqlite3
    action='undo' if ref['name']=='proposal.undo' else 'apply'
    if db.execute('SELECT 1 FROM chat_approval_results WHERE item=? AND action=?',(ref['ref_id'],action)).fetchone():
        return False
    try:
        with RevisionStore(read_only=True)._connect() as journal:
            if action=='apply':
                row=journal.execute('SELECT state FROM proposals WHERE id=?',(ref['ref_id'],)).fetchone()
                if row is None or row[0]!='pending' or journal.execute('SELECT 1 FROM proposal_decisions WHERE id=?',(ref['ref_id'],)).fetchone():
                    return False
            if journal.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_decision_outbox'").fetchone():
                if journal.execute('SELECT 1 FROM chat_decision_outbox WHERE item=? AND action=?',(ref['ref_id'],action)).fetchone():
                    return False
        return True
    except (OSError,sqlite3.Error,RuntimeError):
        return False


def settle_drafts_in(db, *, bindings, now, boot=None, legacy_refs=None):
    if not bindings:
        return
    rows=db.execute("SELECT * FROM agent_turns WHERE state='awaiting'").fetchall()
    for turn in rows:
        if legacy_refs is not None and turn['turn_id'] not in {key[0] for key in legacy_refs}:
            continue
        refs=db.execute('SELECT * FROM agent_action_refs WHERE turn_id=?',(turn['turn_id'],)).fetchall()
        preserve=bool(db.execute('SELECT 1 FROM agent_resumes WHERE turn_id=?',(turn['turn_id'],)).fetchone())
        settled=False
        for ref in refs:
            intent=db.execute('SELECT * FROM chat_action_intents WHERE id=?',(ref['ref_id'],)).fetchone() if ref['kind']=='action' else None
            origin=origin_in(db,turn,ref['ref_id'])
            scope=origin['scope'] if origin else (intent['scope'] if intent else _scope_for_turn(db,turn))
            room=db.execute('SELECT binding FROM chat_memory_rooms WHERE epoch=?',(turn['conversation'],)).fetchone()
            binding=origin['binding'] if origin else (intent['binding'] if intent else (room[0] if room else None))
            eligible=binding in bindings
            if legacy_refs is not None:
                cohort=legacy_refs.get((turn['turn_id'],ref['ref_id']))
                eligible=cohort is not None and origin is None
                if cohort:
                    scope=cohort['scope']
                    binding=cohort['binding']
            if boot is not None:
                eligible=eligible and origin is not None and (origin['channel'],origin['generation'],origin['binding'],origin['boot_id'])==boot
            if not eligible or (ref['kind']=='action' and (intent is None or intent['state']!='draft')):
                preserve=True
                continue
            if ref['kind']=='proposal' and not _proposal_waiting(db,ref):
                preserve=True
                continue
            if ref['kind'] not in ('action','proposal'):
                preserve=True
                continue
            if scope:
                _expire_origin_cards(db,ref['ref_id'],scope,origin,ref['name'].split('.')[-1] if ref['kind']=='proposal' else 'confirm')
            if ref['kind']=='action':
                # Existing lapse trigger records the action's expired outcome.
                db.execute("DELETE FROM chat_action_intents WHERE id=? AND state='draft'",(ref['ref_id'],))
            # A proposal stays pending in its own revision journal. Only this chat closes.
            settled=True
        if not settled or preserve:
            continue
        db.execute("""UPDATE agent_turns SET state='failed',finished_at=coalesce(finished_at,?),
            question=NULL,late_card=NULL WHERE turn_id=? AND state='awaiting'""",(now,turn['turn_id']))
        db.execute("""UPDATE agent_investigations SET state='closed',closed_at=coalesce(closed_at,?),
            close_reason='abandoned_card' WHERE id=? AND state='awaiting_approval'""",(now,turn['investigation']))
        db.execute("""UPDATE agent_replies SET delivery='withheld',receipt=NULL,lease=NULL
            WHERE turn_id=? AND kind='interim' AND delivery IN ('due','claimed','attempted','held')""",(turn['turn_id'],))
