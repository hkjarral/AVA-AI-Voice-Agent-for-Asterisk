"""Core-owned optional-package transaction journal; no package database access.

Callers hold the project installer flock and commit each phase separately. The
journal never infers completion from an epoch alone: every started identity field
must match the marker that the volume worker re-read from the live destination.
"""
import json
import time
import uuid

IDENTITY = ('operation_id', 'kind', 'direction', 'epoch', 'source', 'destination',
            'install_id', 'manifest_sha256')
OPEN = ('started', 'publishing')


class Conflict(ValueError):
    pass


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS optional_migrations(
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, direction TEXT NOT NULL
        CHECK(direction IN ('forward','back')), epoch INTEGER NOT NULL UNIQUE,
        source TEXT NOT NULL, destination TEXT NOT NULL, install_id TEXT NOT NULL,
        authoritative TEXT NOT NULL, manifest_sha256 TEXT, intent_json TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('started','publishing','completed','failed')),
        started_at REAL NOT NULL, completed_at REAL, displaced_path TEXT)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS optional_migrations_one_open
        ON optional_migrations((1)) WHERE state IN ('started','publishing')""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS optional_migrations_identity_immutable
        BEFORE UPDATE ON optional_migrations WHEN OLD.id IS NOT NEW.id OR OLD.kind IS NOT NEW.kind
        OR OLD.direction IS NOT NEW.direction OR OLD.epoch IS NOT NEW.epoch OR OLD.source IS NOT NEW.source
        OR OLD.destination IS NOT NEW.destination OR OLD.install_id IS NOT NEW.install_id
        BEGIN SELECT RAISE(ABORT,'optional operation identity is immutable'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS optional_migrations_hash_immutable
        BEFORE UPDATE ON optional_migrations WHEN
        (OLD.manifest_sha256 IS NOT NULL AND OLD.manifest_sha256 IS NOT NEW.manifest_sha256)
        OR (NEW.kind='initialize' AND NEW.manifest_sha256 IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'optional manifest binding is immutable'); END""")
    columns = {row[1] for row in db.execute('PRAGMA table_info(agent_install)')}
    if 'draining' not in columns:
        db.execute('ALTER TABLE agent_install ADD COLUMN draining INTEGER NOT NULL DEFAULT 0')
    if 'draining_operation_id' not in columns:
        db.execute('ALTER TABLE agent_install ADD COLUMN draining_operation_id TEXT')
    journal_columns={row[1] for row in db.execute('PRAGMA table_info(optional_migrations)')}
    for name in ('removal_phase','erase_receipt_json'):
        if name not in journal_columns:db.execute(f'ALTER TABLE optional_migrations ADD COLUMN {name} TEXT')


def _row(cursor):
    row = cursor.fetchone()
    return dict(zip((column[0] for column in cursor.description), row)) if row is not None else None


def get(db, operation_id):
    row = _row(db.execute('SELECT * FROM optional_migrations WHERE id=?', (operation_id,)))
    if row is None:
        raise Conflict('unknown optional operation')
    return row


def latest(db, *, completed=False):
    where = "WHERE state='completed'" if completed else ''
    return _row(db.execute(f'SELECT * FROM optional_migrations {where} ORDER BY epoch DESC LIMIT 1'))


def begin(db, *, kind, direction, source, destination, install_id, authoritative,
          manifest_sha256, intent):
    if manifest_sha256 is not None:
        raise Conflict('optional operation must start before binding its content manifest')
    if direction not in ('forward', 'back') or kind not in ('migrate', 'initialize', 'remove_keep', 'remove_erase'):
        raise Conflict('unsupported optional operation')
    if not all(isinstance(value, str) and value for value in (source, destination, install_id, authoritative)):
        raise Conflict('missing optional identity')
    if (kind == 'initialize' and (direction != 'forward' or manifest_sha256 is not None)):
        raise Conflict('invalid initialization')
    if db.execute("SELECT 1 FROM optional_migrations WHERE state IN ('started','publishing')").fetchone():
        raise Conflict('optional operation already open')
    epoch = db.execute('SELECT coalesce(max(epoch),0)+1 FROM optional_migrations').fetchone()[0]
    operation_id = uuid.uuid4().hex
    if kind.startswith('remove_') and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_installations'").fetchone():
        intent={**intent,'removal_bindings':[r[0] for r in db.execute('SELECT binding FROM chat_installations')]}
    db.execute('''INSERT INTO optional_migrations(id,kind,direction,epoch,source,destination,
        install_id,authoritative,manifest_sha256,intent_json,state,started_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,'started',?)''',
               (operation_id, kind, direction, epoch, source, destination, install_id, authoritative,
                manifest_sha256, json.dumps(intent, sort_keys=True, allow_nan=False), time.time()))
    if kind.startswith('remove_'):
        db.execute("UPDATE optional_migrations SET removal_phase='started' WHERE id=?",(operation_id,))
    return get(db, operation_id)


def marker(operation):
    return {field: operation['id'] if field == 'operation_id' else operation[field] for field in IDENTITY}


def matches(operation, value):
    expected = marker(operation)
    return isinstance(value, dict) and all(field in value and type(value[field]) is type(wanted)
                                          and value[field] == wanted for field, wanted in expected.items())


def publishing(db, operation_id, displaced_path):
    operation = get(db, operation_id)
    if operation['state'] not in OPEN:
        raise Conflict('optional operation is terminal')
    db.execute("UPDATE optional_migrations SET state='publishing',displaced_path=? WHERE id=?",
               (displaced_path, operation_id))
    return get(db, operation_id)


def complete(db, operation_id, live_marker):
    operation = get(db, operation_id)
    if operation['kind'].startswith('remove_'):
        raise Conflict('removal requires stopped-service completion')
    if (operation['state'] == 'failed' or not matches(operation, live_marker)
            or (operation['kind']=='migrate' and operation['manifest_sha256'] is None)):
        raise Conflict('live marker does not match started optional operation')
    if operation['state'] == 'completed':
        return operation
    authority = 'harness' if operation['direction'] == 'forward' else operation['destination']
    db.execute("UPDATE optional_migrations SET state='completed',authoritative=?,completed_at=? WHERE id=?",
               (authority, time.time(), operation_id))
    return get(db, operation_id)


def removed(db, operation_id):
    operation = get(db, operation_id)
    if operation['kind'] not in ('remove_keep', 'remove_erase') or operation['state'] == 'failed':
        raise Conflict('not an active removal')
    if operation['state'] == 'completed':
        return operation
    authority = 'removed:erased' if operation['kind'] == 'remove_erase' else 'removed:kept'
    expected='deleted' if operation['kind']=='remove_erase' else 'stopped'
    if operation['removal_phase']!=expected:raise Conflict('removal phase is incomplete')
    db.execute("UPDATE optional_migrations SET state='completed',removal_phase='completed',authoritative=?,completed_at=? WHERE id=?",
               (authority, time.time(), operation_id))
    return get(db, operation_id)


def removal_phase(db,operation_id,phase,receipt=None):
    operation=get(db,operation_id)
    phases=('started','notified','stopped','deleted','completed')
    if not operation['kind'].startswith('remove_') or phase not in phases[1:-1]:raise Conflict('invalid removal phase')
    current=operation['removal_phase']
    if current not in phases or phases.index(phase)>phases.index(current)+1:raise Conflict('removal phase skipped')
    if phases.index(phase)<=phases.index(current):return operation
    if phase=='deleted':
        if operation['kind']!='remove_erase' or not isinstance(receipt,dict) or receipt.get('operation_id')!=operation_id or not isinstance(receipt.get('deleted'),list) or not isinstance(receipt.get('verified_at'),(int,float)):
            raise Conflict('verified erase receipt required')
        db.execute('UPDATE optional_migrations SET erase_receipt_json=? WHERE id=?',(json.dumps(receipt,allow_nan=False),operation_id))
    db.execute('UPDATE optional_migrations SET removal_phase=? WHERE id=?',(phase,operation_id))
    return get(db,operation_id)


def fail(db, operation_id):
    operation = get(db, operation_id)
    if operation['state'] == 'completed':
        raise Conflict('completed optional operation cannot be rewritten')
    db.execute("UPDATE optional_migrations SET state='failed',completed_at=? WHERE id=?", (time.time(), operation_id))
    return get(db, operation_id)


def set_draining(db, operation_id):
    operation = get(db, operation_id)
    if operation['state'] not in OPEN:
        raise Conflict('only an open optional operation can drain')
    owner = db.execute('SELECT draining_operation_id FROM agent_install WHERE id=1').fetchone()[0]
    if owner not in (None, operation_id):
        raise Conflict('another optional operation owns drain')
    db.execute('UPDATE agent_install SET draining=1,draining_operation_id=? WHERE id=1', (operation_id,))
    # Journal-only callers need no assistant tables; AccountStore's normal
    # additive migration installs these before runtime admission can be used.
    if operation['kind'].startswith('remove_') and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_removal_fences'").fetchone():
        from services.bot_removal import capture_turns_in
        capture_turns_in(db, operation)


def clear_draining(db, operation_id):
    owner = db.execute('SELECT draining_operation_id FROM agent_install WHERE id=1').fetchone()[0]
    if owner not in (None, operation_id):
        raise Conflict('another optional operation owns drain')
    db.execute('UPDATE agent_install SET draining=0,draining_operation_id=NULL WHERE id=1')


def recover_draining(db):
    # Unknown or open ownership stays blocked, including across a Core restart.
    owner = db.execute('SELECT draining_operation_id FROM agent_install WHERE id=1').fetchone()[0]
    if owner is not None:
        operation = _row(db.execute('SELECT state FROM optional_migrations WHERE id=?', (owner,)))
        if operation is not None and operation['state'] in ('completed', 'failed'):
            clear_draining(db, owner)


def bind_manifest(db, operation_id, digest):
    import re
    if not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest):
        raise Conflict('invalid content manifest hash')
    changed = db.execute("""UPDATE optional_migrations SET manifest_sha256=?
        WHERE id=? AND kind='migrate' AND state='started' AND manifest_sha256 IS NULL""",
                         (digest, operation_id)).rowcount
    if changed != 1:
        raise Conflict('content manifest may only be bound once before publication')
    return get(db, operation_id)


def snapshot(db):
    from services import assistant_models
    bot = _row(db.execute('SELECT install_id,first_connected_at,last_seen_at,enabled FROM bot_install WHERE id=1'))
    agent = _row(db.execute('SELECT * FROM agent_install WHERE id=1'))
    return {'bot': bot, 'agent': agent, 'tools_enabled': assistant_models.agent_enabled(),
            'latest': latest(db), 'completed': latest(db, completed=True),
            'active': db.execute("SELECT count(*) FROM agent_turns WHERE state IN ('admitted','running','awaiting')").fetchone()[0]
                      + db.execute('SELECT count(*) FROM agent_queue').fetchone()[0]}


def main():
    import sys
    from services.accounts import AccountStore
    request = json.loads(sys.stdin.read(1024 * 1024))
    action = request.pop('action')
    store = AccountStore()
    with store.transaction() as db:
        if action == 'snapshot':
            result = snapshot(db)
        elif action == 'begin':
            result = begin(db, **request)
        elif action == 'intent':
            operation = get(db,request['id'])
            if operation['state'] != 'completed' or operation['direction'] != 'forward':raise Conflict('intent requires committed harness')
            db.execute('UPDATE optional_migrations SET intent_json=? WHERE id=?',(json.dumps(request['intent'],sort_keys=True),request['id']))
            result = get(db,request['id'])
        elif action == 'bind':
            result = bind_manifest(db, request['id'], request['digest'])
        elif action == 'publishing':
            result = publishing(db, request['id'], request.get('displaced_path'))
        elif action == 'complete':
            result = complete(db, request['id'], request['marker'])
        elif action=='removal-phase':
            result=removal_phase(db,request['id'],request['phase'],request.get('receipt'))
        elif action in ('removal-prepare', 'removal-purge', 'removal-erased', 'removed', 'returned'):
            from services import bot_removal
            operation = get(db, request['id'])
            if action == 'removal-prepare':
                bot_removal.prepare(db, erase=operation['kind'] == 'remove_erase', operation_id=operation['id'])
            elif action == 'removal-purge':
                # Network work runs outside the transaction below.
                pass
            elif action == 'removal-erased':
                bot_removal.settle_erased(db,operation)
                bot_removal.erase_core(db, operation['id'])
            elif action == 'removed':
                bot_removal.finish(db, operation)
                removed(db, operation['id'])
            else:
                bot_removal.returned(db, operation)
            result = get(db, operation['id'])
        elif action == 'fail':
            result = fail(db, request['id'])
        elif action == 'drain':
            set_draining(db, request['id'])
            result = get(db, request['id'])
        elif action == 'clear-drain':
            clear_draining(db, request['id'])
            result = get(db, request['id'])
        elif action == 'recover-drain':
            recover_draining(db)
            result = snapshot(db)
        elif action == 'readiness':
            from services.agent_readiness import package_state, retry_action
            facts = snapshot(db)
            if request.get('retry'):
                result = {'action': retry_action(request['intent'], channels_seen=facts['bot']['last_seen_at'], agent=facts['agent'])}
            else:
                result = {'state': package_state(request['intent'], channels_seen=facts['bot']['last_seen_at'],
                            agent=facts['agent'], after_generation=request['after_generation'], started_at=request['started_at'])}
        else:
            raise Conflict('unknown optional journal command')
    if action == 'removal-purge':
        import asyncio
        from services import bot_removal
        asyncio.run(bot_removal.purge(store,request['id']))
    print(json.dumps(result, allow_nan=False))


if __name__ == '__main__':
    main()
