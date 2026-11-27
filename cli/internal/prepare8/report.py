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
                 'accounts_need_review': ('attention', ('review_accounts',)),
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
    'accounts': ('accounts', 'disabled_accounts', 'password_change_required'),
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
    if name == 'accounts' and value['reason'] == 'accounts_readable':
        total, disabled, change = (selected.get(key) for key in COUNT_FIELDS['accounts'])
        if total is None or disabled is None or not 0 <= disabled < total or change != 0:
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
import base64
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


def _observation(reason, stamp, counts=None, *, item='config_agents'):
    value = {'state': REASONS[item][reason][0], 'reason': reason,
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


def _collect_observation(mode, name, path, checked_at):
    stamp = _timestamp(checked_at) if checked_at is not None else datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    unavailable = 'accounts_unavailable' if name == 'accounts' else 'config_unavailable'
    if stamp is None:
        return _observation(unavailable, None, item=name)
    try:
        raw = _collect_process([sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                                mode, os.fspath(path), '--checked-at', stamp])
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {'schema_version', 'observation'} or value['schema_version'] != 1:
            raise _UnavailableInput
        selected = _item(name, value['observation'])
        selected.pop('id')
        return selected
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, _UnavailableInput):
        return _observation(unavailable, stamp, item=name)


def observe_agents(path, *, checked_at=None):
    """Safe serving-process entry point. The actual reader is always isolated."""
    return _collect_observation('--agents', 'config_agents', path, checked_at)


def _legacy_password_format(value):
    """Recognize current7.x PBKDF2-SHA256 metadata, without verifying a password."""
    if not isinstance(value,str) or len(value) > 1500:
        return False
    parts = value.split('$')
    if len(parts) != 5 or parts[:2] != ['', 'pbkdf2-sha256']:
        return False
    rounds, salt, checksum = parts[2:]
    try:
        if len(rounds) > 32 or rounds.startswith('0') and rounds != '0' or not 1 <= int(rounds) <= 0xffffffff:
            return False
        decoded = []
        for encoded in (salt,checksum):
            if not re.fullmatch(r'[A-Za-z0-9./+]*={0,2}',encoded):
                return False
            decoded.append(base64.b64decode(encoded.replace('.','+') + '=' * (-len(encoded) % 4),validate=True))
        return len(decoded[0]) <= 1024 and len(decoded[1]) == 32
    except (ValueError,OverflowError):
        return False


def assess_accounts(source, *, checked_at):
    """Existing7.x JSON metadata only; no hash verification or account conversion."""
    if not isinstance(source, dict):
        return _observation('accounts_unavailable', checked_at, item='accounts')
    if len(source) > MAX_COUNT:
        return _unchecked('input_too_large')
    counts = {'accounts': len(source), 'disabled_accounts': 0, 'password_change_required': 0}
    for name, value in source.items():
        if (not isinstance(name, str) or not 1 <= len(name) <= 256 or not isinstance(value, dict)
                or value.get('username') != name or value.get('disabled') not in (None, False, True)
                or type(value.get('disabled')) not in (bool, type(None))
                or type(value.get('must_change_password')) not in (bool, type(None))
                or not _legacy_password_format(value.get('hashed_password'))):
            return _observation('accounts_need_review', checked_at, item='accounts')
        counts['disabled_accounts'] += value.get('disabled') is True
        counts['password_change_required'] += value.get('must_change_password') is True
    reason = ('accounts_need_review' if not source or counts['disabled_accounts'] == len(source)
              or counts['password_change_required'] else 'accounts_readable')
    return _observation(reason, checked_at, counts, item='accounts')


def _observe_accounts(path, checked_at):
    fd = None
    result = _observation('accounts_unavailable', checked_at, item='accounts')
    before = None
    try:
        metadata = os.lstat(path)
        if not stat.S_ISREG(metadata.st_mode):
            raise _UnavailableInput
        if metadata.st_size > 256 * 1024:
            raise _OversizedInput
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        before = os.fstat(fd)
        if _identity(before) != _identity(metadata):
            raise _ChangedInput
        chunks = []
        length = 0
        deadline = time.monotonic() + COLLECTION_SECONDS
        while length <= 256 * 1024:
            if time.monotonic() >= deadline:
                raise _UnavailableInput
            chunk = os.read(fd, min(65536, 256 * 1024 + 1 - length))
            if not chunk:
                break
            chunks.append(chunk)
            length += len(chunk)
        raw = b''.join(chunks)
        if len(raw) > 256 * 1024:
            raise _OversizedInput
        if len(raw) != before.st_size:
            raise _ChangedInput
        result = assess_accounts(json.loads(raw), checked_at=checked_at)
    except _OversizedInput:
        result = _unchecked('input_too_large')
    except _ChangedInput:
        result = _unchecked('input_changed')
    except (OSError, ValueError, TypeError, _UnavailableInput):
        pass
    finally:
        if fd is not None and before is not None:
            try:
                if _identity(before) != _identity(os.fstat(fd)) or _identity(before) != _identity(os.lstat(path)):
                    result = _unchecked('input_changed')
            except OSError:
                result = _unchecked('input_changed')
        if fd is not None:
            os.close(fd)
    return result


def observe_accounts(path, *, checked_at=None):
    return _collect_observation('--accounts', 'accounts', path, checked_at)


_CREDENTIAL_ENV = {
    'deepgram':'DEEPGRAM_API_KEY', 'openai':'OPENAI_API_KEY',
    'openai_realtime':'OPENAI_API_KEY', 'google':'GOOGLE_API_KEY',
    'google_live':'GOOGLE_API_KEY', 'grok':'XAI_API_KEY',
    'elevenlabs':'ELEVENLABS_API_KEY', 'elevenlabs_agent':'ELEVENLABS_API_KEY',
    'minimax':'MINIMAX_API_KEY', 'telnyx':'TELNYX_API_KEY',
    'telenyx':'TELNYX_API_KEY', 'fishaudio':'FISH_AUDIO_API_KEY',
    'groq':'GROQ_API_KEY', 'azure':'AZURE_SPEECH_KEY', 'cambai':'CAMB_API_KEY',
}


def credential_presence(kind, fields, environment):
    """Presence only, from whitelisted metadata; never authenticate a provider.

    File/environment/literal precedence and ADC uncertainty are evaluated once
    here, shared by Web and CLI. Unsupported adapters stay unknown.
    """
    if kind in ('local', 'ollama'):
        return 'not_required'
    if not isinstance(kind, str) or kind not in _CREDENTIAL_ENV or not isinstance(fields, dict) or not isinstance(environment, dict):
        return 'unknown'

    def env(name):
        value = environment.get(name)
        return value if type(value) is bool else None

    def file_state(field):
        value = fields.get(field)
        if value is None:
            return False
        if not isinstance(value, dict) or set(value) != {'file_state'}:
            return None
        state = value['file_state']
        return {'present':True, 'missing':False, 'unknown':None}.get(state) if isinstance(state, str) else None

    def present(field, default):
        file_value = file_state(field + '_file')
        if file_value is True:
            return True
        selected = fields.get(field + '_env')
        if selected is not None:
            if not isinstance(selected, dict) or set(selected) != {'value'} or not isinstance(selected['value'], str):
                return None
            value = env(selected['value'])
            return None if value is False and file_value is None else value
        source = fields.get(field)
        if source is not None:
            if not isinstance(source, dict):
                return None
            if set(source) == {'environment', 'default_present'}:
                if not isinstance(source['environment'], str) or type(source['default_present']) is not bool:
                    return None
                value = env(source['environment'])
                if value is True or source['default_present']:
                    return True
                return None if file_value is None else value
            if set(source) != {'literal_present'} or type(source['literal_present']) is not bool:
                return None
            if source['literal_present']:
                return True
        value = env(default)
        return None if value is False and file_value is None else value

    api = present('api_key', _CREDENTIAL_ENV[kind])
    if kind in ('google', 'google_live'):
        credentials = file_state('credentials_path')
        if api is True or credentials is True:
            return 'present'
        vertex = fields.get('use_vertex_ai')
        if vertex is not None and (not isinstance(vertex, dict) or set(vertex) != {'value'} or type(vertex['value']) is not bool):
            return 'unknown'
        if api is None or credentials is None or vertex == {'value':True} and fields.get('credentials_path') is None:
            return 'unknown'
        return 'missing'
    if kind == 'elevenlabs_agent':
        agent = present('agent_id', 'ELEVENLABS_AGENT_ID')
        if api is False or agent is False:
            return 'missing'
        return 'present' if api is True and agent is True else 'unknown'
    return 'present' if api is True else 'missing' if api is False else 'unknown'


_CONFIG_METADATA_FIELDS = {
    'providers': {
        'type':'identifier', 'enabled':'boolean', 'use_vertex_ai':'boolean',
        'api_key':'credential', 'agent_id':'credential', 'api_key_env':'environment',
        'agent_id_env':'environment', 'api_key_file':'file', 'agent_id_file':'file',
        'credentials_path':'file', 'capabilities':'capabilities',
        'base_url':'endpoint', 'ws_url':'endpoint'},
    'pipelines': {'provider':'identifier', 'provider_shorthand':'identifier',
                  'enabled':'boolean', 'stt':'identifier', 'llm':'identifier',
                  'tts':'identifier', 'options':'options'},
    'contexts': {'provider':'identifier', 'pipeline':'identifier'},
}


def _valid_metadata_token(value, kind):
    if value is None or value == {'typing':'ambiguous'}:
        return True
    if kind == 'capabilities':
        return isinstance(value,list) and len(value) <= 16 and all(_valid_metadata_token(child,'identifier') for child in value)
    if not isinstance(value,dict):
        return False
    if kind == 'options':
        fields = {name:rule for name,rule in _CONFIG_METADATA_FIELDS['providers'].items()
                  if name in ('api_key','api_key_env','api_key_file','credentials_path','base_url','ws_url')}
        return (all(name in ('stt','llm','tts') for name in value)
                and all(slot is None or isinstance(slot,dict) and all(name in fields and _valid_metadata_token(token,fields[name]) for name,token in slot.items()) for slot in value.values()))
    if kind == 'credential':
        if set(value) == {'literal_present'}:
            return type(value['literal_present']) is bool
        return (set(value) == {'environment','default_present'}
                and isinstance(value['environment'],str)
                and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value['environment']) is not None
                and type(value['default_present']) is bool)
    if kind == 'file':
        return set(value) == {'file_state'} and value['file_state'] in ('present','missing','unknown')
    if kind == 'endpoint':
        return set(value) == {'endpoint_configured'} and type(value['endpoint_configured']) is bool
    if set(value) != {'value'}:
        return False
    if kind == 'boolean':
        return type(value['value']) is bool
    pattern = r'[A-Za-z_][A-Za-z0-9_]{0,127}' if kind == 'environment' else r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}'
    return isinstance(value['value'],str) and re.fullmatch(pattern,value['value']) is not None


def _config_metadata_model(source):
    if not isinstance(source,dict) or type(source.get('schema_version')) is not int or source['schema_version'] != 1:
        raise _UnavailableInput
    allowed = {'schema_version','source_state','document_null','default_provider','active_pipeline', *_CONFIG_METADATA_FIELDS}
    if set(source) - allowed or source.get('source_state') != 'observed':
        raise _UnavailableInput
    if 'document_null' in source:
        if source['document_null'] is not True or set(source) != {'schema_version','source_state','document_null'}:
            raise _UnavailableInput
        return {}
    model = {}
    for field in ('default_provider','active_pipeline'):
        if field in source:
            if not _valid_metadata_token(source[field],'identifier'):
                raise _UnavailableInput
            model[field] = source[field]
    for section, fields in _CONFIG_METADATA_FIELDS.items():
        if section not in source:
            continue
        entries = source[section]
        if entries is None or entries == {'typing':'ambiguous'}:
            model[section] = entries
            continue
        if not isinstance(entries,list) or len(entries) > 1000:
            raise _UnavailableInput
        selected = {}
        for entry in entries:
            if not isinstance(entry,dict) or set(entry) != {'name','fields'} or not isinstance(entry['name'],dict) or set(entry['name']) != {'value'}:
                raise _UnavailableInput
            name = entry['name']['value']
            pattern = r'[\w -]{1,256}' if section == 'contexts' else r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}'
            if not isinstance(name,str) or not re.fullmatch(pattern,name) or name in selected:
                raise _UnavailableInput
            values = entry['fields']
            if values is not None and (not isinstance(values,dict) or any(key not in fields or not _valid_metadata_token(token,fields[key]) for key,token in values.items())):
                raise _UnavailableInput
            selected[name] = values
        model[section] = selected
    return model


def _merge_config_metadata(base, override):
    # Wrapped scalars replace whole wrapped scalars. An explicit true must
    # discard an earlier ambiguity marker, rather than merge it into the value.
    wrapped = (isinstance(base,dict) and
               (base == {'typing':'ambiguous'} or
                set(base) == {'value'} and type(base['value']) in (str,bool) or
                set(base) in ({'literal_present'},{'endpoint_configured'}) and type(next(iter(base.values()))) is bool or
                set(base) == {'file_state'} and isinstance(base['file_state'],str) or
                set(base) == {'environment','default_present'} and isinstance(base['environment'],str)))
    if not isinstance(base,dict) or not isinstance(override,dict) or wrapped:
        return override
    merged = dict(base)
    for key,value in override.items():
        if value is None:
            merged.pop(key,None)
        elif key in merged:
            merged[key] = _merge_config_metadata(merged[key],value)
        else:
            merged[key] = value
    return merged


def combine_config_metadata(main, local):
    """Canonical main/local precedence on redacted metadata, never a Pass fact."""
    try:
        for source in (main,local):
            if not isinstance(source,dict) or type(source.get('schema_version')) is not int or source['schema_version'] != 1:
                raise _UnavailableInput
            if len(json.dumps(source,allow_nan=False).encode()) > 256 * 1024:
                raise _OversizedInput
            state = source.get('source_state')
            if state in ('changed','too_large','invalid'):
                return {'source_state':state}
        base = _config_metadata_model(main)
        if local == {'schema_version':1,'source_state':'missing'}:
            return {'source_state':'observed','model':base}
        override = _config_metadata_model(local)
        merged = _merge_config_metadata(base,override)
        for section in _CONFIG_METADATA_FIELDS:
            if base.get(section) == {'typing':'ambiguous'} and section in override and override[section] is not None:
                merged[section] = {'typing':'ambiguous'}
        return {'source_state':'observed','model':merged}
    except _OversizedInput:
        return {'source_state':'too_large'}
    except (TypeError,ValueError,RecursionError,_UnavailableInput):
        return {'source_state':'unavailable'}


def _main():
    # A fixed internal protocol, not a shell command or a source-data exporter.
    readers = {'--agents': _observe_agents, '--accounts': _observe_accounts}
    if len(sys.argv) != 5 or sys.argv[1] not in readers or sys.argv[3] != '--checked-at' or _timestamp(sys.argv[4]) is None:
        return 2
    result = readers[sys.argv[1]](sys.argv[2], sys.argv[4])
    encoded = json.dumps({'schema_version': 1, 'observation': result}, allow_nan=False, separators=(',', ':'))
    if len(encoded.encode()) > MAX_OUTPUT_BYTES:
        return 2
    print(encoded)
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())
