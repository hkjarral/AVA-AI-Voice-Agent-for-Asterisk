"""Upgrade stored configuration fingerprints and bind list undo to its saved contents."""
import json
import os
import re
from pathlib import Path

from services.config_diff import _Index, _path, get_path, parse_path
from src.core.revision_privacy import private_digest


def _bind_existing_fields(store, target, encoded):
    try:
        flat = json.loads(encoded)
    except (ValueError, TypeError):
        return '{}'
    if not isinstance(flat, dict):
        return '{}'
    for path, entry in flat.items():
        if isinstance(entry, dict) and set(entry) == {'secret_hmac'} and isinstance(entry['secret_hmac'], str):
            entry['secret_hmac'] = private_digest(store.privacy_key, 'field', target, path, entry['secret_hmac'])
    return json.dumps(flat, allow_nan=False)


def upgrade(store, db):
    if not db.execute('SELECT 1 FROM schema_migrations WHERE version=4').fetchone():
        from src.core.agent_revision_marker import scrub_legacy_receipts
        agents = Path(os.getenv('AGENTS_DB_PATH') or store.path.with_name('agents.db'))
        if agents.parent.resolve() == store.path.parent.resolve():
            scrub_legacy_receipts(agents)
        db.execute('PRAGMA secure_delete=ON')
        touched = False
        for row in db.execute('SELECT rev,base_hash,new_hash FROM config_revisions'):
            db.execute('UPDATE config_revisions SET base_hash=?,new_hash=? WHERE rev=?',
                       (store.document_digest(row['base_hash']), store.document_digest(row['new_hash']), row['rev']))
            touched = True
        for row in db.execute('SELECT target,hash,flat FROM config_state'):
            target = row['target']
            db.execute('UPDATE config_state SET hash=?,flat=? WHERE target=?',
                       (store.document_digest(row['hash']), _bind_existing_fields(store,target,row['flat']), target))
            touched = True
        for row in db.execute('SELECT c.rev,c.flat,r.target FROM revision_checkpoints c JOIN config_revisions r USING(rev)'):
            db.execute('UPDATE revision_checkpoints SET flat=? WHERE rev=?',
                       (_bind_existing_fields(store,row['target'],row['flat']),row['rev']))
            touched = True
        db.execute('INSERT INTO schema_migrations VALUES (4,?)',(store._now(),))
        if touched:
            db.execute('INSERT OR IGNORE INTO revision_privacy_cleanup VALUES (4)')
    db.execute('''CREATE TABLE IF NOT EXISTS revision_list_guards(
        rev INTEGER NOT NULL REFERENCES config_revisions(rev) ON DELETE CASCADE,
        path TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(rev,path))''')
    db.execute('INSERT OR IGNORE INTO schema_migrations VALUES (5,?)',(store._now(),))


def outer_list_paths(changes):
    ancestors = set()
    for change in changes:
        parts = parse_path(change['path'])
        for index, part in enumerate(parts):
            if isinstance(part, _Index):
                ancestors.add(_path(parts[:index]))
                break
    return sorted(ancestors)


def list_digest(store, target, document, path):
    value = get_path(document, path)
    encoded = json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return private_digest(store.privacy_key, 'list', target, path, encoded)


def validate_list_guards(guards, changes):
    if guards and (set(guards) != set(outer_list_paths(changes)) or
                   not all(isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest)
                           for digest in guards.values())):
        raise ValueError('Invalid revision list fingerprint')
