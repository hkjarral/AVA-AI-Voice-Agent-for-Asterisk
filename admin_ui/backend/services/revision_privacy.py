"""Upgrade stored configuration fingerprints and bind list undo to its saved contents."""
import json
import os
import re
import stat
from pathlib import Path

from services.config_diff import _Index, _path, get_path, parse_path
from src.core.revision_privacy import private_digest

# Readers may expose journal data only after this privacy upgrade finishes.
PUBLIC_SCHEMA_VERSION = 6


def scrub_legacy_receipts(db_path, get_key):
    """Retire pre-HMAC checksums in place without replacing an active append file."""
    try:
        fd = os.open(str(db_path) + ".engine-migrations.jsonl", os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    with os.fdopen(fd, "rb", buffering=0) as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return
        regex = re.compile(rb'"checksum"\s*:\s*"([a-f0-9]{64})"')
        offset = 0
        key = None
        for line in stream:
            match = regex.search(line)
            if match:
                key = key or get_key()
                fixed = "v0:" + private_digest(key, "retired-engine-receipt", match[1].decode())[:61]
                os.pwrite(fd, fixed.encode(), offset + match.start(1))
            offset += len(line)
        if key is not None:
            os.fsync(fd)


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
        from services.admin_state_migration import journal_path
        import agents_store
        # Use the configured shared marker only for the installed journal.
        # Explicit fixture/alternate stores must never touch live Agent state.
        if store.path.absolute() == journal_path().absolute():
            agents = Path(os.getenv('AGENTS_DB_PATH') or agents_store.DB_DEFAULT)
            scrub_legacy_receipts(agents, lambda: store.privacy_key)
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
    if not db.execute('SELECT 1 FROM schema_migrations WHERE version=?', (PUBLIC_SCHEMA_VERSION,)).fetchone():
        # Old journals predate the shared connection/Agent URL classifier.
        # Only deployments with historical env rows need custom alias discovery.
        has_env = db.execute("""SELECT EXISTS(SELECT 1 FROM config_revisions WHERE target='env')
                                 OR EXISTS(SELECT 1 FROM config_state WHERE target='env')""").fetchone()[0]
        env_names = ()
        if has_env:
            from api.config import _credential_env_references
            try:
                env_names = _credential_env_references()
            except Exception:
                # Without the operator's alias map, an ordinary-looking env key
                # can contain a credential. Protect all older env values.
                env_names = None
        scrub_history(store, db, env_names=env_names)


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


def scrub_history(store, db, *, env_names=()):
    """Remove old secret values from both directions and every persisted flat snapshot."""
    from services.apply_advice import public_steps
    from services.config_diff import MISSING, SECRET, _read_wire, has_secret_change, private_ancestor, redact
    from services.config_state import secret_at_path
    from src.core.agent_json import JSON_COLUMNS

    def historical_private_path(target, path, values):
        parts = parse_path(path)
        if target.startswith('agent:') and parts[0] in JSON_COLUMNS:
            # Pre-v6 decoding discarded duplicate keys, invalid JSON shapes and
            # the source bytes. These paths cannot prove what the editor could
            # safely display. SQL NULL and a missing column are unambiguous.
            if len(parts) > 1 or any(value is not None and value != MISSING for value in values):
                return parts[0]
        return private_ancestor(parts, target)

    def safe_changes(target, direction):
        names = env_names or ()
        if target == 'env' and env_names is None:
            names = {parse_path(change['path'])[0] for change in direction}
        safe = {}
        for change in direction:
            path = change['path']
            ancestor = historical_private_path(target, path, [change['before'], change['after']])
            if ancestor is not None:
                safe[ancestor] = {'path':ancestor, 'before':SECRET, 'after':SECRET}
            elif path not in safe:
                safe[path], = redact([change], target=target, secret_names=names)
        return list(safe.values())

    def scrub_flat(target, encoded):
        try:
            flat = json.loads(encoded)
            if not isinstance(flat, dict):
                return '{}'
            # Older flattened rows can contain a private mapping's child names
            # in the path itself. Keep only a keyed fingerprint of that subtree.
            branches = {}
            for path in list(flat):
                ancestor = historical_private_path(target, path, [flat[path]])
                if ancestor is not None:
                    branches.setdefault(ancestor, {})[path] = flat.pop(path)
            for ancestor, entries in branches.items():
                flat[ancestor] = {'secret_hmac': secret_at_path(store, target, ancestor, entries)}
            for path, value in flat.items():
                if (isinstance(value, dict) and set(value) == {'secret_hmac'}
                        and isinstance(value['secret_hmac'], str) and re.fullmatch(r'[0-9a-f]{64}', value['secret_hmac'])):
                    continue
                [change] = safe_changes(target, [{'path':path, 'before': MISSING, 'after':value}])
                if change['after'] == SECRET:
                    flat[path] = {'secret_hmac': secret_at_path(store, target, path, _read_wire(value))}
            return json.dumps(flat, allow_nan=False)
        except (KeyError, ValueError, TypeError, RecursionError):
            # A corrupt baseline cannot establish the previous values safely.
            return '{}'

    db.execute('PRAGMA secure_delete=ON')
    for row in db.execute('SELECT rev,target,changes,inverse,has_secret_change,apply_plan FROM config_revisions'):
        try:
            directions = [safe_changes(row['target'], json.loads(row[column]))
                          for column in ('changes', 'inverse')]
            flagged = bool(row['has_secret_change']) or any(has_secret_change(direction) for direction in directions)
        except (KeyError, ValueError, TypeError, RecursionError):
            # Keep the audit header and permanently disable undo for a malformed record.
            directions, flagged = ([], []), True
        if flagged:
            # Secret-bearing revisions cannot be undone. An old indexed guard's
            # path might also contain a private mapping key.
            db.execute('DELETE FROM revision_list_guards WHERE rev=?', (row['rev'],))
        plan = row['apply_plan']
        if plan is not None:
            try:
                plan = json.dumps({"steps": public_steps(json.loads(plan))})
            except (TypeError, ValueError, RecursionError):
                plan = None
        db.execute('UPDATE config_revisions SET changes=?,inverse=?,has_secret_change=?,apply_plan=? WHERE rev=?',
                   (json.dumps(directions[0]), json.dumps(directions[1]), flagged, plan, row['rev']))
    for row in db.execute('SELECT target,flat FROM config_state'):
        db.execute('UPDATE config_state SET flat=? WHERE target=?', (scrub_flat(row['target'],row['flat']),row['target']))
    for row in db.execute('SELECT c.rev,c.flat,r.target FROM revision_checkpoints c JOIN config_revisions r USING(rev)'):
        db.execute('UPDATE revision_checkpoints SET flat=? WHERE rev=?', (scrub_flat(row['target'],row['flat']),row['rev']))
    db.execute('INSERT INTO schema_migrations VALUES (?,?)',(PUBLIC_SCHEMA_VERSION, store._now()))
    # Cleared/deleted older rows can survive only on free pages or old WAL
    # frames, even when none of the currently visible rows required changes.
    db.execute('INSERT OR IGNORE INTO revision_privacy_cleanup VALUES (?)', (PUBLIC_SCHEMA_VERSION,))
