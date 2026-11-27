"""Shared preparation projection and isolated, bounded SQLite observation.

Collectors own observation; request bodies must never supply these results.
Report construction is pure. The census opens databases only in its own child;
it does not contact services, migrate a store, or certify a prep record.
Reading the databases may leave empty WAL/SHM files beside them; AVA creates the
same files on its next start.
"""
import datetime
import re


ITEM_IDS = ('server', 'ownership', 'accounts', 'config_agents',
            'active_calls', 'backup', 'target')
MAX_COUNT = 10000
# Fixed states/actions keep exceptions, credentials and arbitrary input text out
# of both the Web and CLI projections. No source value becomes operator prose.
REASONS = {
    'server': {'server_available': ('pass', ()),
               'server_unavailable': ('not_observed', ('check_server',)),
               'disk_low': ('attention', ('review_storage',))},
    'ownership': {'ownership_matches': ('pass', ()),
                  'ownership_mismatch': ('attention', ('review_ownership',)),
                  'ownership_unavailable': ('not_observed', ('check_again',))},
    'accounts': {'accounts_readable': ('pass', ()),
                 'accounts_unavailable': ('not_observed', ('review_accounts',))},
    'config_agents': {'agents_readable': ('pass', ()),
                      'agents_missing': ('attention', ('review_agents',)),
                      'agents_older_schema': ('attention', ('review_agents',)),
                      'legacy_import_pending': ('attention', ('review_agents',)),
                      'agent_slug_collisions': ('attention', ('review_agents',)),
                      'config_unavailable': ('not_observed', ('review_settings',)),
                      'config_invalid': ('fail', ('review_settings',))},
    'active_calls': {'calls_idle': ('pass', ()),
                     'calls_active': ('attention', ('wait_for_calls',)),
                     'calls_unavailable': ('not_observed', ('check_calls',))},
    'backup': {'backup_verified': ('pass', ()),
               'backup_unavailable': ('not_observed', ('review_backup',))},
    'target': {'target_resolved': ('pass', ()),
               'target_unavailable': ('not_observed', ('check_release',))},
}
COUNT_FIELDS = {
    'config_agents': ('agents', 'active_agents', 'default_agents',
                      'legacy_contexts', 'slug_collisions'),
    'active_calls': ('active_calls',),
}


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
        return None
    try:
        datetime.datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return None
    return value


def _unavailable(name, stamp=None):
    return {'id': name, 'state': 'not_observed',
            'reason': 'invalid_observation', 'actions': ['check_again'],
            'checked_at': stamp}


def _item(name, value):
    if not isinstance(value, dict):
        return _unavailable(name)
    if value.get('state') == 'not_checked' and value.get('reason') in (
            'input_changed', 'input_too_large'):
        return {'id': name, 'state': 'not_checked', 'reason': value['reason'],
                'actions': ['check_again'], 'checked_at': None}
    stamp = _timestamp(value.get('checked_at'))
    rule = REASONS[name].get(value.get('reason')) if isinstance(value.get('reason'), str) else None
    if not rule or value.get('state') != rule[0] or stamp is None:
        return _unavailable(name, stamp)
    counts = value.get('counts', {})
    if not isinstance(counts, dict):
        return _unavailable(name, stamp)
    selected = {}
    for key in COUNT_FIELDS.get(name, ()):
        if key in counts:
            number = counts[key]
            if type(number) is not int or not 0 <= number <= MAX_COUNT:
                return _unavailable(name, stamp)
            selected[key] = number
    if name == 'active_calls' and rule[0] != 'not_observed':
        number = selected.get('active_calls')
        if value.get('reachable') is not True or number is None:
            return _unavailable(name, stamp)
        if (value['reason'] == 'calls_idle') != (number == 0):
            return _unavailable(name, stamp)
    if name == 'config_agents' and value['reason'] == 'agents_readable':
        total, active, default = (selected.get(key) for key in
                                  ('agents', 'active_agents', 'default_agents'))
        if total is None or active is None or default != 1 or not 1 <= active <= total:
            return _unavailable(name, stamp)
    result = {'id': name, 'state': rule[0], 'reason': value['reason'],
              'actions': list(rule[1]), 'checked_at': stamp}
    if selected and rule[0] != 'not_observed':
        result['counts'] = selected
    return result


def build_report(observations=None):
    """Project only fixed public fields; missing facts remain visibly unchecked."""
    if observations is None:
        observations = {}
    invalid = (not isinstance(observations, dict) or len(observations) > len(ITEM_IDS)
               or any(key not in ITEM_IDS for key in observations))
    items = []
    for name in ITEM_IDS:
        if invalid:
            items.append(_unavailable(name))
        elif name in observations:
            items.append(_item(name, observations[name]))
        else:
            items.append({'id': name, 'state': 'not_checked', 'reason': 'not_checked',
                          'actions': ['run_checks'], 'checked_at': None})
    # Observations alone cannot certify a bound record or authorize an upgrade.
    # T5 owns the independently verified backup and current-input binding.
    return {'schema_version': 1, 'items': items,
            'can_record': False, 'can_upgrade': False}


# Collectors execute in a dedicated process: closing an extra SQLite-family FD
# in the serving process can release that process's other POSIX SQLite locks.
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import stat
import subprocess
import sys
import time

MAX_MAIN_BYTES = 16 * 1024 * 1024
MAX_WAL_BYTES = 8 * 1024 * 1024
MAX_SCHEMA_COLUMNS = 128
MAX_OUTPUT_BYTES = 16384
QUERY_SECONDS = 0.25
COLLECTION_SECONDS = 1.0
PROCESS_SECONDS = 2.0
REQUIRED_AGENT_COLUMNS = frozenset((
    'id','slug','display_name','extension','role_label','provider','voice','greeting',
    'prompt','tools_json','tool_configs_json','hangup_policy_json','mcp_json',
    'audio_profile','extra_json','is_operator_managed','is_active','is_default',
    'source_file','created_at','updated_at','notes','email_recipient','email_from',
    'email_enabled','avatar_preset','avatar_image'))


class _ChangedInput(Exception):
    pass


class _OversizedInput(Exception):
    pass


class _UnavailableInput(Exception):
    pass


def _observation(reason, stamp, counts=None):
    value = {'state': REASONS['config_agents'][reason][0], 'reason': reason,
             'checked_at': stamp}
    if counts is not None:
        value['counts'] = counts
    return value


def _unchecked(reason):
    return {'state': 'not_checked', 'reason': reason, 'checked_at': None}


def _identity(metadata, *, scratch=False):
    fields = (metadata.st_dev, metadata.st_ino, metadata.st_mode,
              metadata.st_uid, metadata.st_gid, metadata.st_size)
    # SQLite may change SHM reader marks. Business files must remain stable.
    return fields if scratch else fields + (metadata.st_mtime_ns, metadata.st_ctime_ns)


def _family_witness(path, handles):
    result = {}
    for suffix, limit in (('', MAX_MAIN_BYTES), ('-wal', MAX_WAL_BYTES),
                          ('-shm', 128 * 1024), ('-journal', MAX_WAL_BYTES)):
        target = str(path) + suffix
        try:
            metadata = os.lstat(target)
        except FileNotFoundError:
            if suffix == '':
                raise _UnavailableInput from None
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise _UnavailableInput
        if metadata.st_size > limit:
            raise _OversizedInput
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        handles.append(fd)
        opened = os.fstat(fd)
        if _identity(opened) != _identity(metadata) or not stat.S_ISREG(opened.st_mode):
            raise _ChangedInput
        result[suffix] = (fd, opened)
    return result


def _check_family(path, before, handles):
    after = _family_witness(path, handles)
    for suffix, (fd, metadata) in before.items():
        current = after.get(suffix)
        if current is None or _identity(os.fstat(fd), scratch=suffix == '-shm') != _identity(metadata, scratch=suffix == '-shm'):
            raise _ChangedInput
        if _identity(current[1], scratch=suffix == '-shm') != _identity(metadata, scratch=suffix == '-shm'):
            raise _ChangedInput
    # An RO WAL open may leave empty housekeeping files. A new nonempty WAL or
    # journal is concurrent business activity, not a current stable observation.
    for suffix in after.keys() - before.keys():
        if suffix not in ('-wal', '-shm') or (suffix == '-wal' and after[suffix][1].st_size != 0):
            raise _ChangedInput


def _agent_rows(connection, total_deadline):
    deadline = [0.0]
    def expired():
        return time.monotonic() >= deadline[0]
    connection.set_progress_handler(expired, 1000)
    def query(sql, limit):
        deadline[0] = min(total_deadline, time.monotonic() + QUERY_SECONDS)
        if expired():
            raise _UnavailableInput
        rows = connection.execute(sql).fetchmany(limit + 1)
        if expired():
            raise _UnavailableInput
        if len(rows) > limit:
            raise _OversizedInput
        return rows
    query('PRAGMA query_only=ON', 0)
    query('BEGIN', 0)
    tables = query("SELECT type FROM sqlite_schema WHERE name='agents' LIMIT 2", 1)
    if tables != [('table',)]:
        return 'agents_older_schema', None
    columns = query("SELECT name FROM pragma_table_info('agents')", MAX_SCHEMA_COLUMNS)
    if any(not isinstance(row[0], str) or len(row[0]) > 256 for row in columns):
        raise _OversizedInput
    if not REQUIRED_AGENT_COLUMNS.issubset({row[0] for row in columns}):
        return 'agents_older_schema', None
    # Only bounded routing metadata enters Python. Never select prompts, names,
    # provider configuration, secrets, JSON payloads, or arbitrary schema text.
    rows = query("SELECT CASE WHEN typeof(slug)='text' AND length(slug)<=64 THEN slug END, "
                 "CASE WHEN typeof(is_active)='integer' AND is_active IN(0,1) THEN is_active END, "
                 "CASE WHEN typeof(is_default)='integer' AND is_default IN(0,1) THEN is_default END "
                 "FROM agents LIMIT " + str(MAX_COUNT + 1), MAX_COUNT)
    if any(not isinstance(slug, str) or not re.fullmatch(r'[a-z0-9_]{1,64}', slug)
           or active is None or default is None for slug, active, default in rows):
        return 'config_invalid', None
    counts = {'agents': len(rows), 'active_agents': sum(row[1] for row in rows),
              'default_agents': sum(row[2] for row in rows),
              'slug_collisions': len(rows) - len({row[0] for row in rows})}
    if counts['slug_collisions']:
        return 'agent_slug_collisions', counts
    if not rows:
        return 'agents_missing', counts
    if counts['default_agents'] != 1 or not any(active and default for _, active, default in rows):
        return 'config_invalid', counts
    return 'agents_readable', counts


def _observe_agents(path, checked_at):
    """Worker-only census; never call in a process serving other SQLite users."""
    handles = []
    before = None
    connection = None
    result = _observation('config_unavailable', checked_at)
    try:
        deadline = time.monotonic() + COLLECTION_SECONDS
        before = _family_witness(path, handles)
        connection = sqlite3.connect(Path(path).absolute().as_uri() + '?mode=ro',
                                     uri=True, timeout=0.25, isolation_level=None)
        reason, counts = _agent_rows(connection, deadline)
        result = _observation(reason, checked_at, counts)
    except _OversizedInput:
        result = _unchecked('input_too_large')
    except _ChangedInput:
        result = _unchecked('input_changed')
    except (sqlite3.Error, OSError, ValueError, TypeError, _UnavailableInput):
        pass
    finally:
        if connection is not None:
            connection.close()
        if before is not None:
            try:
                _check_family(path, before, handles)
            except _OversizedInput:
                result = _unchecked('input_too_large')
            except (_ChangedInput, _UnavailableInput, OSError):
                result = _unchecked('input_changed')
        for fd in handles:
            os.close(fd)
    return result


def _collect_process(argv):
    """One bounded child, no inherited credentials/FDs, no stderr projection."""
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
        env={'PATH': os.defpath, 'LC_ALL': 'C'})
    selector = None
    output = bytearray()
    deadline = time.monotonic() + PROCESS_SECONDS
    completed = False
    try:
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _UnavailableInput
            if not selector.select(remaining):
                raise _UnavailableInput
            data = os.read(process.stdout.fileno(), min(4096, MAX_OUTPUT_BYTES + 1 - len(output)))
            output.extend(data)
            if len(output) > MAX_OUTPUT_BYTES:
                raise _UnavailableInput
            if not data:
                selector.unregister(process.stdout)
        if process.wait(timeout=max(0.001, deadline - time.monotonic())) != 0:
            raise _UnavailableInput
        completed = True
        return bytes(output)
    finally:
        if selector is not None:
            selector.close()
        # A signal/timeout must reap the owned child; no background census remains.
        if not completed:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        process.stdout.close()


def observe_agents(path, *, checked_at=None):
    """Safe serving-process entry point. The actual reader is always isolated."""
    stamp = _timestamp(checked_at) if checked_at is not None else datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    if stamp is None:
        return _observation('config_unavailable', None)
    try:
        raw = _collect_process([sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                                '--agents', os.fspath(path), '--checked-at', stamp])
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {'schema_version', 'observation'} or value['schema_version'] != 1:
            raise _UnavailableInput
        selected = _item('config_agents', value['observation'])
        selected.pop('id')
        return selected
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, _UnavailableInput):
        return _observation('config_unavailable', stamp)


def _main():
    # A fixed internal protocol, not a shell command or a source-data exporter.
    if len(sys.argv) != 5 or sys.argv[1] != '--agents' or sys.argv[3] != '--checked-at' or _timestamp(sys.argv[4]) is None:
        return 2
    result = _observe_agents(sys.argv[2], sys.argv[4])
    encoded = json.dumps({'schema_version': 1, 'observation': result}, allow_nan=False, separators=(',', ':'))
    if len(encoded.encode()) > MAX_OUTPUT_BYTES:
        return 2
    print(encoded)
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
