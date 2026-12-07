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
# Outcomes established without any selected engine credential fact.
ENGINE_INDEPENDENT_REASONS = frozenset((
    'agents_missing', 'legacy_import_pending', 'config_invalid',
    'config_route_unresolved', 'config_agents_compatible',
))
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
                      'config_agents_compatible': ('pass', ()),
                      'config_inputs_unavailable': ('not_observed', ('review_settings',)),
                      'config_metadata_ambiguous': ('not_observed', ('review_settings',)),
                      'config_route_unresolved': ('attention', ('review_settings',)),
                      'config_credentials_missing': ('attention', ('review_settings',)),
                      'config_credentials_unavailable': ('not_observed', ('review_settings',)),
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
               'target_unavailable': ('not_observed', ('check_release',)),
               'target_readiness_available': ('pass', ()),
               'target_readiness_unavailable': ('not_observed', ('check_release',)),
               'target_prerequisites_not_met': ('fail', ('check_release',))},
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


def _item(name, value, *, census_component=False):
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
    # A readable census is only one component of configuration compatibility.
    # Never present its success as the final configuration/Agents Pass.
    if name == 'config_agents' and value['reason'] == 'agents_readable' and not census_component:
        return {'id':name,'state':'not_observed','reason':'config_inputs_unavailable',
                'actions':['review_settings'],'checked_at':stamp}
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
    if name == 'config_agents' and value['reason'] in ('agents_readable','config_agents_compatible'):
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
    if scratch == '-shm':
        return fields
    # A read-only open as root re-owns the WAL, which only moves its ctime.
    # New frames still change its size or mtime.
    if scratch == '-wal':
        return fields + (metadata.st_mtime_ns,)
    return fields + (metadata.st_mtime_ns, metadata.st_ctime_ns)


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
        if current is None or _identity(os.fstat(fd), scratch=suffix) != _identity(metadata, scratch=suffix):
            raise _ChangedInput
        if _identity(current[1], scratch=suffix) != _identity(metadata, scratch=suffix):
            raise _ChangedInput
    # An RO WAL open may leave empty housekeeping files. A new nonempty WAL or
    # journal is concurrent business activity, not a current stable observation.
    for suffix in after.keys() - before.keys():
        if suffix not in ('-wal', '-shm') or (suffix == '-wal' and after[suffix][1].st_size != 0):
            raise _ChangedInput


def _agent_query(connection, total_deadline):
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
    return query


def _agent_rows(connection, total_deadline):
    query = _agent_query(connection,total_deadline)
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


def _collect_process(argv, payload=None):
    """One bounded child, no inherited credentials/FDs, no stderr projection."""
    if payload is not None and (not isinstance(payload,bytes) or len(payload) > 256 * 1024):
        raise _OversizedInput
    process = subprocess.Popen(argv, stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True,
        env={'PATH': os.defpath, 'LC_ALL': 'C'})
    selector = None
    output = bytearray()
    deadline = time.monotonic() + PROCESS_SECONDS
    completed = False
    sent = 0
    try:
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ,'output')
        if payload:
            os.set_blocking(process.stdin.fileno(),False)
            selector.register(process.stdin,selectors.EVENT_WRITE,'input')
        elif payload is not None:
            process.stdin.close()
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _UnavailableInput
            events = selector.select(remaining)
            if not events:
                raise _UnavailableInput
            for key,_ in events:
                if key.data == 'input':
                    try:
                        sent += os.write(process.stdin.fileno(),payload[sent:sent+4096])
                    except BlockingIOError:
                        continue
                    if sent == len(payload):
                        selector.unregister(process.stdin)
                        process.stdin.close()
                    continue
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
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()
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
        selected = _item(name, value['observation'],census_component=(mode == '--agents'))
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


_INJECTION_FAMILIES = (
    {'name':'openai','secret_fields':{'OPENAI_API_KEY':'api_key'},'types':('openai','openai_realtime'),'gated_types':('openai',),'prefixes':('openai',),'exact':(),'suffixes':(),'url_fields':('chat_base_url','tts_base_url','realtime_base_url','base_url','ws_url'),'has_hosts':True},
    {'name':'groq','secret_fields':{'GROQ_API_KEY':'api_key'},'types':('groq',),'gated_types':(),'prefixes':('groq',),'exact':(),'suffixes':(),'url_fields':('chat_base_url',),'has_hosts':True},
    {'name':'minimax','secret_fields':{'MINIMAX_API_KEY':'api_key'},'types':('minimax',),'gated_types':(),'prefixes':('minimax',),'exact':(),'suffixes':(),'url_fields':('chat_base_url','base_url'),'has_hosts':True},
    {'name':'telnyx','secret_fields':{'TELNYX_API_KEY':'api_key'},'types':('telnyx',),'gated_types':(),'prefixes':('telnyx','telenyx'),'exact':(),'suffixes':(),'url_fields':('chat_base_url','base_url'),'has_hosts':True},
    {'name':'azure','secret_fields':{'AZURE_SPEECH_KEY':'api_key'},'types':('azure',),'gated_types':(),'prefixes':('azure_stt',),'exact':('azure_tts',),'suffixes':(),'url_fields':(),'has_hosts':False},
    {'name':'grok','secret_fields':{'XAI_API_KEY':'api_key'},'types':('grok','xai'),'gated_types':(),'prefixes':('grok','xai'),'exact':(),'suffixes':(),'url_fields':(),'has_hosts':False},
    {'name':'elevenlabs','secret_fields':{'ELEVENLABS_API_KEY':'api_key','ELEVENLABS_AGENT_ID':'agent_id'},'types':('elevenlabs','elevenlabs_agent'),'gated_types':(),'prefixes':('elevenlabs',),'exact':(),'suffixes':(),'url_fields':(),'has_hosts':False},
    {'name':'deepgram','secret_fields':{'DEEPGRAM_API_KEY':'api_key'},'types':('deepgram',),'gated_types':(),'prefixes':('deepgram',),'exact':(),'suffixes':(),'url_fields':(),'has_hosts':False},
    {'name':'google_live','secret_fields':{'GOOGLE_API_KEY':'api_key'},'types':('google_live',),'gated_types':(),'prefixes':('google_live',),'exact':(),'suffixes':('_google_live',),'url_fields':(),'has_hosts':False},
)


def _injection_candidates(name,selected):
    """The ordered matcher used by both assessment and required-source discovery."""
    kind = _scalar(selected.get('type'),default='')
    if not isinstance(name,str) or not isinstance(kind,str):
        raise _AmbiguousMetadata
    lower,kind = name.lower(),kind.lower()
    # Runtime iterates families, checking type/name/host inside each family.
    # An unknown earlier host can select a different secret than a later type.
    candidates = []
    uncertain = False
    for spec in _INJECTION_FAMILIES:
        direct = (kind in spec['types'] and kind not in spec['gated_types'])
        named = (any(lower.startswith(prefix) for prefix in spec['prefixes'])
                 or lower in spec['exact'] or any(lower.endswith(suffix) for suffix in spec['suffixes']))
        hosts, unknown = False, False
        for field in spec['url_fields']:
            token = selected.get(field)
            if token is None:
                continue
            witness = token.get('host_membership') if isinstance(token,dict) else None
            if witness is None:
                unknown = True
            elif witness[spec['name']]:
                hosts = True
        if direct or named or hosts:
            candidates.append(spec)
            return (None if uncertain else spec),tuple(candidates)
        if unknown:
            uncertain = True
            candidates.append(spec)
    return None,tuple(candidates)


def apply_provider_injection_metadata(name, selected, environment):
    """Canonical env-only injection on metadata, before factory admission.

    Ordered type/name/host matching mirrors runtime env-only injection.
    Inline expansion never overrides a family stripping an unset secret.
    File/env selectors retain their terminal resolution precedence.
    """
    if (not isinstance(name,str) or not isinstance(selected,dict) or not isinstance(environment,dict)
            or any(key not in _CONFIG_METADATA_FIELDS['providers'] or not _valid_metadata_token(value,_CONFIG_METADATA_FIELDS['providers'][key]) for key,value in selected.items())):
        raise _UnavailableInput
    result = dict(selected)
    for field,token in selected.items():
        if token == {'typing':'ambiguous'}:
            raise _AmbiguousMetadata
        if _CONFIG_METADATA_FIELDS['providers'][field] != 'credential':
            continue
        if isinstance(token,dict) and 'environment' in token:
            resolution = _reference_resolution(token,environment)
            if resolution == 'unknown':
                raise _AmbiguousMetadata
            result[field] = ({'literal_present':True} if resolution == 'present' else
                             {'literal_present':False,'raw_nonempty':True} if resolution == 'blank' else
                             {'literal_present':False})
    def unknown():
        return {**result,'api_key':{'typing':'ambiguous'},'agent_id':{'typing':'ambiguous'}}
    try:
        kind = _scalar(selected.get('type'),default='')
    except _AmbiguousMetadata:
        return unknown()
    if not isinstance(kind,str):
        return unknown()
    spec,candidates = _injection_candidates(name,selected)
    if spec is not None:
        for env_name,field in spec['secret_fields'].items():
            fact = environment.get(env_name)
            if not _valid_presence_fact(fact) or fact['state'] == 'unavailable':
                result[field] = {'typing':'ambiguous'}
            elif fact['state'] in ('unset','empty'):
                result.pop(field,None)
            elif fact['nonblank']:
                result[field] = {'literal_present':True}
            else:
                result[field] = {'literal_present':False,'raw_nonempty':True}
    elif candidates:
        return unknown()
    return result


def _valid_presence_fact(value):
    if not isinstance(value,dict):
        return False
    if value.get('state') in ('unset','empty','unavailable'):
        return set(value) == {'state'}
    return (value.get('state') == 'nonempty' and {'state','nonblank'} <= set(value) <= {'state','nonblank','yaml_null','yaml_value','yaml_quoted_safe'}
            and type(value['nonblank']) is bool and type(value.get('yaml_null',False)) is bool
            and ('yaml_quoted_safe' not in value or type(value['yaml_quoted_safe']) is bool)
            and ('yaml_value' not in value or isinstance(value['yaml_value'],str)
                 and value['yaml_value'] in ('null','falsy','blank','truthy','unknown')))


def _environment_presence(value):
    # Old booleans remain an internal component protocol, never a qualified
    # real-source observation. New observations preserve definition/truthiness.
    if type(value) is bool:
        return value
    if not _valid_presence_fact(value) or value['state'] == 'unavailable':
        return None
    return value['nonblank'] if value['state'] == 'nonempty' else False


def qualified_environment_facts(observation):
    """Combine engine-container bindings with the collected dotenv facts.

    Legacy caller-process observations still require agreement. Engine bindings
    take precedence; only an unset engine binding falls back to the dotenv file.
    A failed whole source is not rescued by a known process fact.
    """
    if not isinstance(observation,dict) or type(observation.get('schema_version')) is not int or observation['schema_version'] != 2:
        raise _UnavailableInput
    if set(observation) == {'schema_version','source_state'}:
        if observation['source_state'] == 'changed':
            raise _ChangedInput
        if observation['source_state'] == 'too_large':
            raise _OversizedInput
        raise _UnavailableInput
    if (set(observation) != {'schema_version','source_state','process_profile','process','file'}
            or observation['source_state'] != 'observed' or observation['process_profile'] not in ('caller_process','engine_container')):
        raise _UnavailableInput
    file,process = observation['file'],observation['process']
    if (not isinstance(file,dict) or set(file) != {'schema_version','source_state','parser_profile','values'}
            or type(file['schema_version']) is not int or file['schema_version'] != 1
            or file['source_state'] != 'observed'
            or file['parser_profile'] not in ('python_dotenv_last_binding','go_cli_first_binding')
            or not isinstance(process,dict) or not isinstance(file['values'],dict)
            or len(process) > 256 or set(process) != set(file['values'])):
        raise _UnavailableInput
    result = _EngineEnvironment() if observation['process_profile'] == 'engine_container' else _QualifiedEnvironment()
    for name,fact in process.items():
        other = file['values'][name]
        if (not isinstance(name,str) or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',name) is None
                or not _valid_presence_fact(fact) or not _valid_presence_fact(other)):
            raise _UnavailableInput
        if observation['process_profile'] == 'engine_container':
            # Engine values are authoritative; absent bindings can be supplied
            # by the collected dotenv file. Unknown sources stay unknown.
            result[name] = other if fact['state'] == 'unset' else fact
        else:
            result[name] = fact if fact == other else {'state':'unavailable'}
    return result


def _reference_resolution(token, environment):
    """Resolve redacted references using qualified presence and engine parse proof."""
    if not _valid_metadata_token(token,'credential') or 'reference_kind' not in token:
        return 'unknown'
    fact = environment.get(token['environment'])
    if not _valid_presence_fact(fact) or fact['state'] == 'unavailable':
        return 'unknown'
    if fact['state'] == 'nonempty':
        if not isinstance(environment,_EngineEnvironment):
            return 'unknown'
        if token['quoted']:
            # Raw presence proves quoted expansion only when both quote
            # contexts and the loader's second dollar expansion are safe.
            if fact.get('yaml_quoted_safe') is not True:
                return 'unknown'
            return 'present' if fact['nonblank'] else 'blank'
        # The witness describes the parsed expansion, whose truthiness can
        # differ from its raw environment string. Unknown typing never proves
        # presence; old null-only facts retain their original safe evidence.
        if 'yaml_value' in fact:
            return {'null':'empty','falsy':'empty','blank':'blank',
                    'truthy':'present','unknown':'unknown'}[fact['yaml_value']]
        return 'empty' if fact.get('yaml_null',False) else 'unknown'
    if token['reference_kind'] == 'bare':
        return 'empty' if isinstance(environment,_EngineEnvironment) or fact['state'] == 'empty' else 'unknown'
    if not token['default_safe']:
        return 'unknown'
    if not token['default_raw_nonempty']:
        return 'empty'
    if token['quoted']:
        return 'present' if token['default_present'] else 'blank'
    return 'unknown' if token['default_present'] else 'empty'


def credential_presence(kind, fields, environment, *, api_key_legacy_names=None):
    """Presence only, from whitelisted metadata; never authenticate a provider.

    File/environment/literal precedence and ADC uncertainty are evaluated once
    here, shared by Web and CLI. Unsupported adapters stay unknown.
    """
    if kind in ('local', 'ollama'):
        return 'not_required'
    if not isinstance(kind, str) or kind not in _CREDENTIAL_ENV or not isinstance(fields, dict) or not isinstance(environment, dict):
        return 'unknown'
    legacy_valid = (isinstance(api_key_legacy_names,tuple) and 1 <= len(api_key_legacy_names) <= 2
                    and all(isinstance(name,str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',name) is not None for name in api_key_legacy_names))

    def env(name):
        return _environment_presence(environment.get(name))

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
            if 'reference_kind' in source:
                resolution = _reference_resolution(source,environment)
                if resolution == 'present':
                    return True
                if resolution == 'blank':
                    return None if file_value is None else False
                if resolution != 'empty':
                    return None
                # Expanded empty strings (or unquoted YAML null) allow the
                # existing resolver's legacy fallback, unlike nonempty blanks.
            elif set(source) == {'environment', 'default_present'}:
                if not isinstance(source['environment'], str) or type(source['default_present']) is not bool:
                    return None
                if isinstance(environment.get(source['environment']),dict):
                    # This old reference token loses bare/default/quoting
                    # provenance; precise observations must not guess it back.
                    return None
                value = env(source['environment'])
                if value is True or source['default_present']:
                    return True
                return None if file_value is None else value
            elif source == {'literal_present':False,'raw_nonempty':True} and type(source['literal_present']) is bool and type(source['raw_nonempty']) is bool:
                return None if file_value is None else False
            elif set(source) != {'literal_present'} or type(source['literal_present']) is not bool:
                return None
            elif source['literal_present']:
                return True
        if field == 'api_key' and api_key_legacy_names is not None:
            if not legacy_valid:
                return None
            candidates = [env(name) for name in api_key_legacy_names]
            value = True if any(value is True for value in candidates) else False if all(value is False for value in candidates) else None
        else:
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
        'base_url':'endpoint', 'ws_url':'endpoint', 'chat_base_url':'endpoint',
        'tts_base_url':'endpoint','realtime_base_url':'endpoint'},
    'pipelines': {'provider':'identifier', 'provider_shorthand':'identifier',
                  'enabled':'boolean', 'stt':'identifier', 'llm':'identifier',
                  'tts':'identifier', 'options':'options'},
    'contexts': {'provider':'identifier', 'pipeline':'identifier','_retired_demo':'boolean'},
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
        if set(value) == {'literal_present','raw_nonempty'}:
            return (type(value['literal_present']) is bool and value['literal_present'] is False
                    and type(value['raw_nonempty']) is bool and value['raw_nonempty'] is True)
        if set(value) == {'literal_present'}:
            return type(value['literal_present']) is bool
        if set(value) == {'environment','default_present','reference_kind','quoted','default_raw_nonempty','default_safe'}:
            return (isinstance(value['environment'],str)
                    and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value['environment']) is not None
                    and all(type(value[field]) is bool for field in ('default_present','quoted','default_raw_nonempty','default_safe'))
                    and value['reference_kind'] in ('bare','default')
                    and (value['default_raw_nonempty'] or not value['default_present'] and value['default_safe'])
                    and (value['reference_kind'] != 'bare' or not value['default_raw_nonempty'] and not value['default_present'] and value['default_safe']))
        return (set(value) == {'environment','default_present'}
                and isinstance(value['environment'],str)
                and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',value['environment']) is not None
                and type(value['default_present']) is bool)
    if kind == 'file':
        return set(value) == {'file_state'} and value['file_state'] in ('present','missing','unknown')
    if kind == 'endpoint':
        return (set(value) in ({'endpoint_configured'},{'endpoint_configured','host_membership'})
                and type(value['endpoint_configured']) is bool
                and ('host_membership' not in value or isinstance(value['host_membership'],dict)
                     and set(value['host_membership']) == {'openai','groq','minimax','telnyx'}
                     and all(type(flag) is bool for flag in value['host_membership'].values())))
    if set(value) != {'value'}:
        return False
    if kind == 'boolean':
        return type(value['value']) is bool
    pattern = r'[A-Za-z_][A-Za-z0-9_]{0,127}' if kind == 'environment' else r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}'
    return isinstance(value['value'],str) and re.fullmatch(pattern,value['value']) is not None


def _config_metadata_model(source):
    if not isinstance(source,dict) or type(source.get('schema_version')) is not int or source['schema_version'] != 1:
        raise _UnavailableInput
    allowed = {'schema_version','source_state','document_null','default_provider','active_pipeline','pipeline_order', *_CONFIG_METADATA_FIELDS}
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
    if 'pipeline_order' in source:
        order = source['pipeline_order']
        pipelines = model.get('pipelines')
        if (not isinstance(order,list) or len(order)>1000
                or any(not isinstance(name,str) for name in order)
                or len(set(order)) != len(order) or not isinstance(pipelines,dict)
                or pipelines == {'typing':'ambiguous'} or set(order) != set(pipelines)):
            raise _UnavailableInput
        model['pipeline_order'] = order
    return model


def _merge_config_metadata(base, override):
    # Wrapped scalars replace whole wrapped scalars. An explicit true must
    # discard an earlier ambiguity marker, rather than merge it into the value.
    wrapped = (isinstance(base,dict) and
               (base == {'typing':'ambiguous'} or
                set(base) == {'value'} and type(base['value']) in (str,bool) or
                set(base) in ({'literal_present'},{'literal_present','raw_nonempty'}) and type(next(iter(base.values()))) is bool or
                _valid_metadata_token(base,'endpoint') or
                set(base) == {'file_state'} and isinstance(base['file_state'],str) or
                'environment' in base and _valid_metadata_token(base,'credential')))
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
        if 'pipelines' in override:
            merged.pop('pipeline_order',None)
            pipelines = merged.get('pipelines')
            if isinstance(pipelines,dict) and pipelines != {'typing':'ambiguous'}:
                base_order = base.get('pipeline_order',[] if 'pipelines' not in base else None)
                override_order = override.get('pipeline_order')
                if base_order is not None and override_order is not None:
                    merged['pipeline_order'] = [name for name in base_order if name in pipelines]
                    merged['pipeline_order'] += [name for name in override_order if name in pipelines and name not in merged['pipeline_order']]
        for section in _CONFIG_METADATA_FIELDS:
            if base.get(section) == {'typing':'ambiguous'} and section in override and override[section] is not None:
                merged[section] = {'typing':'ambiguous'}
        return {'source_state':'observed','model':merged}
    except _OversizedInput:
        return {'source_state':'too_large'}
    except (TypeError,ValueError,RecursionError,_UnavailableInput):
        return {'source_state':'unavailable'}


# These are the same finite implementation identities accepted by the existing
# runtime. No arbitrary suffix prefix becomes a recognized implementation.
_FULL_AGENT_KINDS = frozenset(('local','deepgram','openai_realtime','google_live','elevenlabs_agent','grok'))
_MODULAR_ROLE_KINDS = {
    'stt':frozenset(('local','openai','google','deepgram','groq','azure')),
    'llm':frozenset(('local','ollama','openai','google','telnyx','telenyx','minimax')),
    'tts':frozenset(('local','openai','google','deepgram','groq','azure','elevenlabs','cambai','fishaudio')),
}


class _QualifiedEnvironment(dict):
    """Qualified schema2 facts; caller facts still require source agreement."""
    pass


class _EngineEnvironment(_QualifiedEnvironment):
    """Qualified presence backed by the running engine container."""
    pass


class _AmbiguousMetadata(Exception):
    pass


def _scalar(token, *, default=None):
    if token == {'typing':'ambiguous'}:
        raise _AmbiguousMetadata
    if token is None:
        return default
    if not isinstance(token,dict) or set(token) != {'value'}:
        raise _UnavailableInput
    return token['value']


def _configuration_sources(inputs):
    if (not isinstance(inputs,dict) or set(inputs) != {'schema_version','main','local','external','environment'}
            or type(inputs['schema_version']) is not int or inputs['schema_version'] not in (1,2)):
        raise _UnavailableInput
    for role in ('main','local'):
        value = inputs[role]
        if (not isinstance(value,dict) or type(value.get('schema_version')) is not int or value['schema_version'] != 1):
            raise _UnavailableInput
        if value.get('source_state') == 'observed':
            _config_metadata_model(value)
        elif set(value) != {'schema_version','source_state'} or value.get('source_state') not in ('changed','too_large','missing','unavailable','invalid'):
            raise _UnavailableInput
        elif value['source_state'] == 'changed':
            raise _ChangedInput
        elif value['source_state'] == 'too_large':
            raise _OversizedInput
    for role in ('external','environment'):
        value = inputs[role]
        expected_version = 2 if role == 'environment' and inputs['schema_version'] == 2 else 1
        if (not isinstance(value,dict) or type(value.get('schema_version')) is not int or value['schema_version'] != expected_version):
            raise _UnavailableInput
        if value.get('source_state') in ('changed','too_large') and set(value) == {'schema_version','source_state'}:
            raise _ChangedInput if value['source_state'] == 'changed' else _OversizedInput
        if value.get('source_state') != 'observed':
            raise _UnavailableInput
    external,environment = inputs['external'],inputs['environment']
    if set(external) != {'schema_version','source_state','contexts'}:
        raise _UnavailableInput
    external_model = _config_metadata_model({'schema_version':1,'source_state':'observed','contexts':external['contexts']})
    if not isinstance(external_model.get('contexts'),dict) or external_model['contexts'] == {'typing':'ambiguous'}:
        raise _UnavailableInput
    if inputs['schema_version'] == 2:
        values = qualified_environment_facts(environment)
    else:
        if set(environment) != {'schema_version','source_state','values'}:
            raise _UnavailableInput
        values = environment['values']
        if (not isinstance(values,dict) or len(values) > 256
                or any(not isinstance(name,str) or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',name) is None
                       or type(value) not in (bool,type(None)) for name,value in values.items())):
            raise _UnavailableInput
    return external_model['contexts'],values,inputs['schema_version'] == 2


def _configuration_agents(agents):
    if (not isinstance(agents,dict) or set(agents) != {'source_state','migration_complete','rows'}
            or agents['source_state'] != 'observed' or type(agents['migration_complete']) is not bool
            or not isinstance(agents['rows'],list)):
        raise _UnavailableInput
    if len(agents['rows']) > MAX_COUNT:
        raise _OversizedInput
    rows = agents['rows']
    for row in rows:
        if (not isinstance(row,dict) or set(row) != {'slug','active','default','provider','pipeline'}
                or not isinstance(row['slug'],str) or re.fullmatch(r'[a-z0-9_]{1,64}',row['slug']) is None
                or type(row['active']) is not bool or type(row['default']) is not bool):
            raise _UnavailableInput
        for field in ('provider','pipeline'):
            value = row[field]
            if value is not None and (not isinstance(value,str) or value and re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}',value) is None):
                raise _UnavailableInput
    return rows


def _provider_source_name(model,name,role):
    providers = model.get('providers')
    if isinstance(providers,dict) and name not in providers and role is not None:
        for family in ('local','openai'):
            if name == family+'_'+role and family in providers:
                return family
    return name


def _provider_selection(model, name, *, role=None, environment=None):
    providers = model.get('providers')
    if not isinstance(providers,dict) or providers == {'typing':'ambiguous'}:
        return None,None,'config_metadata_ambiguous'
    source_name = _provider_source_name(model,name,role)
    provider = providers.get(source_name)
    if not isinstance(provider,dict):
        return None,None,'config_route_unresolved'
    enabled = _scalar(provider.get('enabled'),default=True)
    if type(enabled) is not bool:
        return None,None,'config_metadata_ambiguous'
    if not enabled:
        return None,None,'config_route_unresolved'
    if isinstance(environment,_QualifiedEnvironment):
        provider = apply_provider_injection_metadata(source_name,provider,environment)
    kind = _scalar(provider.get('type'))
    if role is None:
        if any(name.endswith('_'+slot) for slot in ('stt','llm','tts')):
            return None,None,'config_route_unresolved'
        if kind in (None,'full') and name in _FULL_AGENT_KINDS:
            kind = name
        if kind not in _FULL_AGENT_KINDS:
            return None,None,'config_metadata_ambiguous'
    else:
        if not name.endswith('_'+role) or not name[:-len(role)-1]:
            return None,None,'config_metadata_ambiguous'
        if isinstance(kind,str):
            kind = kind.lower()
        if kind in (None,'full','modular','stt','llm','tts'):
            suffix = '_'+role
            kind = name[:-len(suffix)] if name.endswith(suffix) else None
        if kind == 'deepgram_flux':
            kind = 'deepgram'
        if kind not in _MODULAR_ROLE_KINDS[role]:
            return None,None,'config_metadata_ambiguous'
        capabilities = provider.get('capabilities')
        if capabilities is not None:
            if not isinstance(capabilities,list) or role not in [_scalar(token) for token in capabilities]:
                return None,None,'config_metadata_ambiguous'
    selected = provider
    # Canonical OpenAI roles inherit the existing enabled shared block. Custom
    # instances do not borrow another instance's credentials or configuration.
    if role is not None and kind == 'openai' and name in ('openai_stt','openai_llm','openai_tts'):
        base = providers.get('openai')
        if isinstance(base,dict) and _scalar(base.get('enabled'),default=True) is True:
            if isinstance(environment,_QualifiedEnvironment):
                base = apply_provider_injection_metadata('openai',base,environment)
            selected = _merge_config_metadata(base,selected)
    return kind,selected,None


def _required_provider(model, name, environment, *, role=None, options=None):
    kind,selected,failure = _provider_selection(model,name,role=role,environment=environment)
    if failure:
        return failure
    # Registration consumes provider/base settings only. Pipeline options do
    # not rescue a factory the runtime has already refused to register.
    presence = _provider_credential_presence(kind,selected,environment,role=role,name=name)
    if (not isinstance(environment,_EngineEnvironment) and role is None and presence == 'missing'
            and any(isinstance(selected.get(field),dict) and selected[field].get('endpoint_configured') is True
                    for field in ('base_url','ws_url'))):
        presence = 'unknown'
    failure = _credential_failure(presence)
    if failure:
        return failure
    if role is not None and kind == 'fishaudio':
        # Actual hydration additionally requires reference_id. This metadata
        # protocol has no qualified witness for it, so cannot certify admission.
        return 'config_metadata_ambiguous'
    if role is not None and options and 'api_key' in options and kind not in ('local','ollama'):
        if kind != 'openai':
            # Other adapters have distinct option composition rules, not a
            # generic provider secret-resolution fallback. Do not guess them.
            return 'config_metadata_ambiguous'
        return _credential_failure(_option_key_presence(options['api_key'],environment))
    return None


def _credential_failure(presence):
    return {'present':None,'not_required':None,'missing':'config_credentials_missing',
            'unknown':'config_credentials_unavailable'}[presence]


def _provider_credential_presence(kind,selected,environment,*,role,name):
    legacy_names = None
    if role == 'llm' and kind in ('openai','google','telnyx','telenyx','minimax'):
        # Match configured-LLM registration's actual legacy_env_names. A custom
        # OpenAI instance uses its prefix, not an unrelated OPENAI_API_KEY.
        # Explicit references/selectors retain their original name lookup;
        # prefix names apply only if inline resolution actually falls through.
        instance_env = name.rsplit('_',1)[0].upper()+'_API_KEY'
        legacy_names = (instance_env,)
        if kind != 'openai':
            legacy_names += (_CREDENTIAL_ENV[kind],)
    presence = credential_presence(kind,selected,environment,api_key_legacy_names=legacy_names)
    if presence == 'missing' and kind in ('google','google_live') and _environment_presence(environment.get('GOOGLE_APPLICATION_CREDENTIALS')) is not False:
        presence = 'unknown'
    return presence


def _option_key_presence(token,environment):
    # Actual OpenAI STT/LLM/TTS .get composition preserves an explicit empty
    # option. It does not retry provider file/env/default secret resolution.
    if token is None:
        return 'missing'
    if isinstance(token,dict) and set(token) == {'literal_present'} and type(token['literal_present']) is bool:
        return 'present' if token['literal_present'] else 'missing'
    if token == {'literal_present':False,'raw_nonempty':True} and _valid_metadata_token(token,'credential'):
        return 'missing'
    if isinstance(token,dict) and 'reference_kind' in token:
        return {'present':'present','empty':'missing','blank':'missing','unknown':'unknown'}[_reference_resolution(token,environment)]
    if isinstance(token,dict) and set(token) == {'environment','default_present'}:
        fact = environment.get(token['environment'])
        if fact is True or token['default_present'] is True:
            return 'present'
        return 'missing' if fact is False else 'unknown'
    return 'unknown'


def _route_components(model,row,environment=None,discover=False):
    pipeline = row['pipeline']
    target = row['provider'] or _scalar(model.get('default_provider'))
    pipelines = model.get('pipelines')
    if not pipeline:
        providers = model.get('providers')
        provider = providers.get(target) if isinstance(providers,dict) else None
        if isinstance(provider,dict):
            kind = _scalar(provider.get('type'),default=target)
            if kind == 'full' and target in _FULL_AGENT_KINDS:
                kind = target
            if kind in _FULL_AGENT_KINDS and not any(target.endswith('_'+slot) for slot in ('stt','llm','tts')):
                enabled = _scalar(provider.get('enabled'),default=True)
                if type(enabled) is not bool:
                    return [],'config_metadata_ambiguous'
                if enabled:
                    # Engine assignment bypasses the automatic pipeline only
                    # for a selected monolithic provider in its registry.
                    return [(target,None,None)],None
        active = _scalar(model.get('active_pipeline'))
        if active:
            pipeline = active
        elif pipelines:
            order = model.get('pipeline_order')
            if not isinstance(order,list):
                return [],'config_metadata_ambiguous'
            if 'active_pipeline' not in model:
                # normalize_pipelines pins an absent key before validation.
                pipeline = order[0] if order else None
            else:
                return _ordered_pipeline_components(model,order,environment,discover)
        elif target in _MODULAR_ROLE_KINDS['llm'] | _MODULAR_ROLE_KINDS['stt'] | _MODULAR_ROLE_KINDS['tts']:
            # Runtime may generate a default modular pipeline. This protocol
            # does not observe that normalization/admission result yet.
            return [],'config_metadata_ambiguous'
        elif target:
            return [(target,None,None)],None
        else:
            return [],'config_route_unresolved'
    if not isinstance(pipelines,dict) or pipelines == {'typing':'ambiguous'}:
        return [],'config_metadata_ambiguous'
    entry = pipelines.get(pipeline)
    if entry is not None and not isinstance(entry,dict) or pipeline not in pipelines:
        return [],'config_route_unresolved'
    entry = entry or {}
    hint = _scalar(entry.get('provider_shorthand')) or _scalar(entry.get('provider')) or _scalar(model.get('default_provider'))
    options = entry.get('options') or {}
    if not isinstance(options,dict):
        return [],'config_metadata_ambiguous'
    components = []
    for role in ('stt','llm','tts'):
        try:
            component = _scalar(entry.get(role),default=hint+'_'+role if hint else None)
        except _AmbiguousMetadata:
            return components,'config_metadata_ambiguous'
        if not isinstance(component,str):
            return components,'config_metadata_ambiguous'
        components.append((component,role,options.get(role)))
    return components,None


def _ordered_pipeline_components(model,order,environment,discover):
    candidates = []
    missing_credentials = False
    for pipeline in order:
        try:
            components,failure = _route_components(model,{'provider':None,'pipeline':pipeline})
            invalid = failure == 'config_route_unresolved'
            if failure and not invalid:
                if discover:
                    continue
                return [],'config_metadata_ambiguous'
            selections = []
            for name,role,options in components:
                kind,selected,failure = _provider_selection(model,name,role=role,environment=None if discover else environment)
                if failure == 'config_route_unresolved':
                    invalid = True
                elif failure:
                    if discover:
                        invalid = True
                    else:
                        return [],'config_metadata_ambiguous'
                selections.append((name,role,options,kind,selected))
            if invalid:
                continue
            if discover:
                candidates.extend(components)
                continue
            for name,role,options,kind,selected in selections:
                presence = _provider_credential_presence(kind,selected,environment,role=role,name=name)
                if presence == 'unknown' or kind == 'fishaudio':
                    return [],'config_metadata_ambiguous'
                if presence == 'missing':
                    # The supported keyed factories are refused before static
                    # pipeline validation when their resolved secret is absent.
                    invalid = True
                    missing_credentials = True
            if not invalid:
                return components,None
        except _AmbiguousMetadata:
            if discover:
                continue
            return [],'config_metadata_ambiguous'
    if discover:
        return candidates,None
    return [],'config_credentials_missing' if missing_credentials else 'config_route_unresolved'


def _required_route(model,row,environment):
    components,failure = _route_components(model,row,environment)
    for name,role,options in components:
        provider_failure = _required_provider(model,name,environment,role=role,options=options)
        if provider_failure:
            return provider_failure
    return failure


def configuration_requirements(inputs,agents):
    """Canonical discovery before credential reads, internal to the owned child.

    Returned provider/field associations stay in the native observer. Only the
    bounded selected environment names form the parent's fact request; no Agent
    rows, source paths, credentials or source hashes are projected.
    """
    try:
        if (not isinstance(inputs,dict) or set(inputs) != {'schema_version','main','local','external'}
                or type(inputs['schema_version']) is not int or inputs['schema_version'] != 1):
            raise _UnavailableInput
        _configuration_sources({**inputs,'environment':{'schema_version':1,'source_state':'observed','values':{}}})
        combined = combine_config_metadata(inputs['main'],inputs['local'])
        if combined['source_state'] != 'observed':
            return {'schema_version':1,'source_state':combined['source_state']}
        model = combined['model']
        names,providers,files = set(),set(),set()
        def add(name):
            if not isinstance(name,str) or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',name) is None:
                raise _UnavailableInput
            names.add(name)
            if len(names) > 256:
                raise _OversizedInput
        blocks = model.get('providers')
        if isinstance(blocks,dict):
            for block in blocks.values():
                if not isinstance(block,dict):
                    continue
                for field,token in block.items():
                    if (_CONFIG_METADATA_FIELDS['providers'].get(field) == 'credential'
                            and isinstance(token,dict) and 'environment' in token):
                        add(token['environment'])
        for row in _configuration_agents(agents):
            if not row['active']:
                continue
            components,failure = _route_components(model,row,discover=True)
            if failure:
                raise _UnavailableInput
            for name,role,options in components:
                kind,selected,failure = _provider_selection(model,name,role=role)
                if failure:
                    raise _UnavailableInput
                if kind in ('local','ollama'):
                    continue
                providers.add((name,role or 'full'))
                source_name = _provider_source_name(model,name,role)
                originals = [(source_name,model['providers'][source_name])]
                if role is not None and kind == 'openai' and name in ('openai_stt','openai_llm','openai_tts'):
                    base = model['providers'].get('openai')
                    if isinstance(base,dict) and _scalar(base.get('enabled'),default=True) is True:
                        originals.append(('openai',base))
                for owner,original in originals:
                    _,candidates = _injection_candidates(owner,original)
                    for spec in candidates:
                        for env_name in spec['secret_fields']:
                            add(env_name)
                for field in ('api_key','agent_id'):
                    token = selected.get(field)
                    if isinstance(token,dict) and 'environment' in token:
                        add(token['environment'])
                if isinstance(options,dict):
                    token = options.get('api_key')
                    if isinstance(token,dict) and 'environment' in token:
                        add(token['environment'])
                api_selector = selected.get('api_key_env')
                if api_selector is not None:
                    add(_scalar(api_selector))
                elif role == 'llm' and kind in ('openai','google','telnyx','telenyx','minimax'):
                    add(name.rsplit('_',1)[0].upper()+'_API_KEY')
                    if kind != 'openai':
                        add(_CREDENTIAL_ENV[kind])
                elif kind in _CREDENTIAL_ENV:
                    add(_CREDENTIAL_ENV[kind])
                file_fields = ['api_key_file']
                if kind in ('google','google_live'):
                    add('GOOGLE_APPLICATION_CREDENTIALS')
                    file_fields.append('credentials_path')
                if kind == 'elevenlabs_agent':
                    agent_selector = selected.get('agent_id_env')
                    add(_scalar(agent_selector) if agent_selector is not None else 'ELEVENLABS_AGENT_ID')
                    file_fields.append('agent_id_file')
                for field in file_fields:
                    if selected.get(field) is not None:
                        owner = name
                        if field not in model['providers'][source_name] and len(originals)>1:
                            owner = 'openai'
                        files.add((owner,field))
        result = {'schema_version':1,'source_state':'observed','environment_names':sorted(names),
                  'provider_sources':[{'provider':name,'role':role} for name,role in sorted(providers)],
                  'file_fields':[{'provider':name,'field':field} for name,field in sorted(files)]}
        if len(json.dumps(result,allow_nan=False).encode()) > 128*1024:
            raise _OversizedInput
        return result
    except _ChangedInput:
        return {'schema_version':1,'source_state':'changed'}
    except _OversizedInput:
        return {'schema_version':1,'source_state':'too_large'}
    except (TypeError,ValueError,KeyError,RecursionError,_AmbiguousMetadata,_UnavailableInput):
        return {'schema_version':1,'source_state':'unavailable'}


def assess_configuration(inputs, agents, *, checked_at):
    """Canonical complete metadata aggregate; never a migration or provider call.

    Agent routing facts are internal to the owned report child. Only counts and
    fixed codes leave this function; a readable census alone is insufficient.
    """
    try:
        external,environment,precise = _configuration_sources(inputs)
        combined = combine_config_metadata(inputs['main'],inputs['local'])
        state = combined['source_state']
        if state == 'changed':
            raise _ChangedInput
        if state == 'too_large':
            raise _OversizedInput
        if state == 'invalid':
            return _observation('config_invalid',checked_at)
        if state != 'observed':
            raise _UnavailableInput
        model = combined['model']
        contexts = model.get('contexts') or {}
        if not isinstance(contexts,dict) or contexts == {'typing':'ambiguous'}:
            raise _UnavailableInput
        contexts = {**external,**contexts}
        contexts = dict(contexts)
        for name,fields in list(contexts.items()):
            if isinstance(fields,dict) and '_retired_demo' in fields:
                if name.strip() != 'demo_project_expert':
                    raise _UnavailableInput
                retired = _scalar(fields['_retired_demo'])
                if type(retired) is not bool:
                    raise _UnavailableInput
                if retired:
                    contexts.pop(name)
        if len(contexts) > 1000:
            raise _OversizedInput
        rows = sorted(_configuration_agents(agents),key=lambda row:row['slug'])
        counts = {'agents':len(rows),'active_agents':sum(row['active'] for row in rows),
                  'default_agents':sum(row['default'] for row in rows),'legacy_contexts':len(contexts),
                  'slug_collisions':len(rows)-len({row['slug'] for row in rows})}
        if not rows and not agents['migration_complete'] and contexts:
            # Match the actual runtime's slug normalization without moving its
            # store constructor or importing any migration/write path.
            slugs = [re.sub(r'_+','_',re.sub(r'[^a-z0-9_]+','_',name.strip().lower().replace('-','_')).strip('_')[:64]) for name in contexts]
            counts['slug_collisions'] = len(slugs)-len(set(slugs))
            reason = 'agent_slug_collisions' if counts['slug_collisions'] else 'legacy_import_pending'
            return _observation(reason,checked_at,counts)
        if not rows:
            return _observation('agents_missing',checked_at,counts)
        if counts['slug_collisions']:
            return _observation('agent_slug_collisions',checked_at,counts)
        if counts['default_agents'] != 1 or not any(row['active'] and row['default'] for row in rows):
            return _observation('config_invalid',checked_at,counts)
        for row in rows:
            if row['active']:
                failure = _required_route(model,row,environment)
                if failure:
                    return _observation(failure,checked_at,counts)
        return _observation('config_agents_compatible',checked_at,counts)
    except _ChangedInput:
        return _unchecked('input_changed')
    except _OversizedInput:
        return _unchecked('input_too_large')
    except _AmbiguousMetadata:
        return _observation('config_metadata_ambiguous',checked_at)
    except (TypeError,ValueError,KeyError,RecursionError,_UnavailableInput):
        return _observation('config_inputs_unavailable',checked_at)


def _agent_configuration(connection,deadline):
    query = _agent_query(connection,deadline)
    marker = query("SELECT type FROM sqlite_schema WHERE name='schema_migrations' LIMIT 2",1)
    if marker != [('table',)]:
        raise _UnavailableInput
    migrated = query("SELECT typeof(version) FROM schema_migrations WHERE version=1 LIMIT 2",1)
    if migrated not in ([],[('integer',)]):
        raise _UnavailableInput
    # SQLite extracts only bounded route metadata. Never transport extra_json,
    # prompts, names, tools, policies or arbitrary JSON into Python/output.
    safe_extra = """CASE WHEN is_active=1 AND typeof(extra_json)='text'
        AND length(CAST(extra_json AS BLOB))<=8192 AND extra_json!=''
        THEN CASE WHEN json_valid(extra_json) THEN CASE WHEN json_type(extra_json)='object'
        THEN extra_json END END END"""
    sql = """SELECT slug,is_active,is_default,
        CASE WHEN is_active=0 THEN '' WHEN typeof(provider)='text' AND length(CAST(provider AS BLOB))<=128 THEN provider END,
        CASE WHEN is_active=0 OR extra_json IS NULL OR extra_json='' THEN 'empty'
             WHEN typeof(extra_json)!='text' THEN 'invalid'
             WHEN length(CAST(extra_json AS BLOB))>8192 THEN 'oversized'
             WHEN json_valid(extra_json)=0 THEN 'invalid'
             WHEN json_type(extra_json)!='object' THEN 'invalid' ELSE 'object' END,
        json_type("""+safe_extra+""",'$.pipeline'),
        CASE WHEN json_type("""+safe_extra+""",'$.pipeline')='text'
             AND length(CAST(json_extract("""+safe_extra+""",'$.pipeline') AS BLOB))<=128
             THEN json_extract("""+safe_extra+""",'$.pipeline') END
        FROM agents LIMIT """+str(MAX_COUNT+1)
    rows = []
    for slug,active,default,provider,state,pipeline_type,pipeline in query(sql,MAX_COUNT):
        if state == 'oversized':
            raise _OversizedInput
        if (state == 'invalid' or provider is None or pipeline_type not in (None,'null','text')
                or pipeline_type == 'text' and pipeline is None):
            raise _UnavailableInput
        rows.append({'slug':slug,'active':bool(active),'default':bool(default),
                     'provider':provider,'pipeline':pipeline})
    return {'source_state':'observed','migration_complete':bool(migrated),'rows':rows}


def _observe_configuration(path,checked_at,inputs):
    handles = []
    before = None
    connection = None
    result = _observation('config_inputs_unavailable',checked_at)
    try:
        deadline = time.monotonic()+COLLECTION_SECONDS
        before = _family_witness(path,handles)
        connection = sqlite3.connect(Path(path).absolute().as_uri()+'?mode=ro',
            uri=True,timeout=.25,isolation_level=None)
        reason,counts = _agent_rows(connection,deadline)
        if reason not in ('agents_readable','agents_missing'):
            result = _observation(reason,checked_at,counts)
        else:
            facts = _agent_configuration(connection,deadline)
            result = assess_configuration(inputs,facts,checked_at=checked_at)
        if time.monotonic() >= deadline:
            raise _UnavailableInput
    except _OversizedInput:
        result = _unchecked('input_too_large')
    except _ChangedInput:
        result = _unchecked('input_changed')
    except (sqlite3.Error,OSError,TypeError,ValueError,_UnavailableInput):
        result = _observation('config_inputs_unavailable',checked_at)
    finally:
        if connection is not None:
            connection.close()
        if before is not None:
            try:
                _check_family(path,before,handles)
            except _OversizedInput:
                result = _unchecked('input_too_large')
            except (_ChangedInput,_UnavailableInput,OSError):
                result = _unchecked('input_changed')
        for fd in handles:
            os.close(fd)
    return result


def observe_configuration(path,inputs,*,checked_at=None):
    """Internal serving-safe configuration aggregate; always owns a child."""
    stamp = _timestamp(checked_at) if checked_at is not None else datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    try:
        if stamp is None:
            raise _UnavailableInput
        # Validate the whitelist before stdin: source text/unknown fields never
        # enter even this owned child. No HTTP body supplies these inputs.
        _configuration_sources(inputs)
        payload = json.dumps(inputs,allow_nan=False,separators=(',',':')).encode()
        raw = _collect_process([sys.executable,'-I','-B',str(Path(__file__).resolve()),
            '--configuration',os.fspath(path),'--checked-at',stamp],payload)
        value = json.loads(raw)
        if not isinstance(value,dict) or set(value) != {'schema_version','observation'} or type(value['schema_version']) is not int or value['schema_version'] != 1:
            raise _UnavailableInput
        selected = _item('config_agents',value['observation']);selected.pop('id')
        return selected
    except _ChangedInput:
        return _unchecked('input_changed')
    except _OversizedInput:
        return _unchecked('input_too_large')
    except (OSError,TypeError,ValueError,RecursionError,subprocess.SubprocessError,_UnavailableInput):
        return _observation('config_inputs_unavailable',stamp)


def _main():
    # A fixed internal protocol, not a shell command or a source-data exporter.
    readers = {'--agents': _observe_agents, '--accounts': _observe_accounts,'--configuration':_observe_configuration}
    if len(sys.argv) != 5 or sys.argv[1] not in readers or sys.argv[3] != '--checked-at' or _timestamp(sys.argv[4]) is None:
        return 2
    if sys.argv[1] == '--configuration':
        raw = sys.stdin.buffer.read(256 * 1024+1)
        if len(raw)>256 * 1024:
            return 2
        try:
            inputs = json.loads(raw)
        except (ValueError,RecursionError):
            return 2
        result = _observe_configuration(sys.argv[2],sys.argv[4],inputs)
    else:
        result = readers[sys.argv[1]](sys.argv[2], sys.argv[4])
    encoded = json.dumps({'schema_version': 1, 'observation': result}, allow_nan=False, separators=(',', ':'))
    if len(encoded.encode()) > MAX_OUTPUT_BYTES:
        return 2
    print(encoded)
    return 0


if __name__ == '__main__':
    raise SystemExit(_main())


def migration_note_ids(readiness):
    """Project a validated migration state without extending the manifest's closed notes list."""
    state = readiness.get('account_migration')
    if state in ('included', 'not_included'):
        return ('account_migration_' + state,)
    return ()


def build_report_v2(observations, *, checked_at, generation, target, backup, record, can_record, target_note_ids=()):
    """Closed public preparation DTO; no receipt identities or binding inputs escape."""
    report=build_report(observations)
    if tuple(target_note_ids) in (('account_migration_not_included',), ('account_migration_included',)):
        next(item for item in report['items'] if item['id'] == 'target')['actions'].append(target_note_ids[0])
    public_target={name:target.get(name) for name in ('state','ref','commit','reason')}
    public_backup={name:backup.get(name) for name in ('state','reason','path','completed_at','age_seconds','provenance')}
    public_record={name:record.get(name) for name in ('id','expires_at','state')}
    result=dict(schema_version=2,checked_at=checked_at,generation=generation,
                target=public_target,items=report['items'],backup=public_backup,
                can_record=bool(can_record),can_upgrade=bool(can_record and public_record['state']=='valid'),record=public_record)
    encoded=json.dumps(result,allow_nan=False,separators=(',',':')).encode()
    if len(encoded)>32768:raise ValueError('Preparation report is unavailable.')
    return result


def expand_listener_yaml(text, environment):
    """Match engine loader expansion using the inspected engine environment.

    Expansion precedes YAML in the engine, including outside health. Applying
    the actual finite environment here preserves that behavior without treating
    ordinary credential references as unknown or exposing their values.
    """
    if not isinstance(environment, list) or len(environment) > 4096:
        raise ValueError('Listener configuration is unavailable.')
    values = {}
    for row in environment:
        if not isinstance(row, str) or '=' not in row:
            raise ValueError('Listener configuration is unavailable.')
        key, value = row.split('=', 1)
        if key in values:
            raise ValueError('Listener configuration is unavailable.')
        values[key] = value
    parts = []
    copied = 0
    opening = None
    size = 0
    for token in re.finditer(r'\$\{|\}', text):
        if token.group() == '${':
            opening = token.start()
            continue
        if opening is None:
            continue
        body = text[opening + 2:token.start()]
        name, separator, suffix = body.partition(':')
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) is not None and (not separator or suffix and suffix[0] in '-='):
            value = values.get(name)
            replacement = (value or suffix[1:]) if separator else (value if value is not None else text[opening:token.end()])
            fragment = text[copied:opening] + replacement
            size += len(fragment)
            if size > 1024 * 1024:
                raise ValueError('Listener configuration is too large.')
            parts.append(fragment)
            copied = token.end()
        opening = None
    parts.append(text[copied:])
    expanded = ''.join(parts)
    if len(expanded) > 1024 * 1024:
        raise ValueError('Listener configuration is too large.')
    expanded_size = len(expanded)
    def simple(match):
        nonlocal expanded_size
        name = match.group(1)
        if name.startswith('{') and name.endswith('}'):
            name = name[1:-1]
        replacement = values.get(name, match.group(0))
        expanded_size += len(replacement) - len(match.group(0))
        if expanded_size > 1024 * 1024:
            raise ValueError('Listener configuration is too large.')
        return replacement
    expanded = re.sub(r'\$(\w+|\{[^}]*\})', simple, expanded, flags=re.ASCII)
    if len(expanded.encode('utf-8')) > 1024 * 1024:
        raise ValueError('Listener configuration is too large.')
    return expanded
