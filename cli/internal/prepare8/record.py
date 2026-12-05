"""Preparation record core; callers hold updates/control.lock and reobserve inputs.

No function grants job admission or consumes authority. The durable update job
owns those transitions. Unsafe filesystem state is refused, never repaired.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import secrets
import stat

MAX_BYTES = 16384
LIFETIME_SECONDS = 900
BINDING_KEYS = ('install_path', 'source_commit', 'target_ref', 'target_commit',
                'daemon_id', 'project', 'selection_sha256', 'prior_runtime_sha256',
                'configuration', 'tool_sha256', 'readiness_evidence_sha256')
ITEM_IDS = frozenset(('server', 'ownership', 'accounts', 'config_agents', 'active_calls', 'backup', 'target'))
# Fixed report vocabulary. Callers still enforce whether each state admits a job.
REASONS = frozenset(('server_available', 'server_unavailable', 'disk_low',
    'ownership_matches', 'ownership_mismatch', 'ownership_unavailable',
    'accounts_readable', 'accounts_need_review', 'accounts_unavailable',
    'agents_readable', 'config_agents_compatible', 'config_inputs_unavailable',
    'config_metadata_ambiguous', 'config_route_unresolved', 'config_credentials_missing',
    'config_credentials_unavailable', 'agents_missing', 'agents_older_schema',
    'legacy_import_pending', 'agent_slug_collisions', 'config_unavailable', 'config_invalid',
    'calls_idle', 'calls_active', 'calls_unavailable', 'backup_verified', 'backup_unavailable',
    'target_resolved', 'target_unavailable', 'target_readiness_available',
    'target_readiness_unavailable', 'target_prerequisites_not_met'))


class Unavailable(ValueError):
    def __init__(self):
        super().__init__('Preparation record is unavailable.')


class Conflict(Unavailable):
    pass


class VerifiedBackupConflict(Conflict):
    def __init__(self):
        ValueError.__init__(self, 'A verified backup is already recorded. Check again.')


def _require(condition):
    if not condition:
        raise Unavailable()


def _keys(value, keys):
    _require(type(value) is dict and set(value) == set(keys))


def _hex(value, length):
    _require(type(value) is str and re.fullmatch('[0-9a-f]{%d}' % length, value))


def _text(value, maximum):
    _require(type(value) is str and 0 < len(value.encode('utf-8')) <= maximum
             and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _time(value):
    _require(type(value) is str and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value))
    try:
        return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        raise Unavailable() from None


def _receipt_time(value):
    _require(type(value) is str and re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)', value))
    try:
        normalized = value[:-1] if value.endswith('Z') else value[:-6]
        return datetime.strptime(normalized, '%Y-%m-%dT%H:%M:%S.%f' if '.' in normalized else '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError:
        raise Unavailable() from None


def _canonical(value):
    try:
        raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
        _require(len(raw) <= MAX_BYTES)
        return raw
    except (TypeError, ValueError, RecursionError):
        raise Unavailable() from None


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _decode(raw):
    try:
        _require(type(raw) is bytes and len(raw) <= MAX_BYTES)
        return json.loads(raw, object_pairs_hook=_unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(Unavailable()))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise Unavailable() from None


def validate_request(value):
    if type(value) is bytes:
        value = _decode(value)
    _canonical(value)
    _keys(value, ('schema_version', 'generation', 'own_backup_acknowledged', 'request_id'))
    _require(type(value['schema_version']) is int and value['schema_version'] == 1)
    _hex(value['generation'], 64)
    _hex(value['request_id'], 32)
    _require(type(value['own_backup_acknowledged']) is bool)
    return value


def validate_binding(value):
    _canonical(value)
    _keys(value, BINDING_KEYS)
    _text(value['install_path'], 1024)
    _require(os.path.isabs(value['install_path']) and os.path.normpath(value['install_path']) == value['install_path'])
    for key in ('source_commit', 'target_commit'):
        _hex(value[key], 40)
    for key in ('selection_sha256', 'prior_runtime_sha256', 'tool_sha256', 'readiness_evidence_sha256'):
        _hex(value[key], 64)
    for key in ('target_ref', 'daemon_id', 'project'):
        _text(value[key], 256)
    _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,200}', value['project']))
    config = value['configuration']
    _keys(config, ('profile', 'files_count', 'sha256'))
    _require(config['profile'] == 'prep_config_generation_v1')
    _require(type(config['files_count']) is int and 0 <= config['files_count'] <= 256)
    _hex(config['sha256'], 64)
    return value


def generation(binding):
    validate_binding(binding)
    return hashlib.sha256(_canonical({'schema_version': 1, 'binding': binding})).hexdigest()


def _backup(value, created, current):
    _require(type(value) is dict and type(value.get('state')) is str)
    state = value['state']
    if state == 'none':
        _keys(value, ('state',))
    elif state == 'own':
        _keys(value, ('state', 'acknowledged_at'))
        _require(_time(value['acknowledged_at']) == created)
    elif state == 'verified':
        _keys(value, ('state', 'receipt_id', 'file_sha256', 'file_identity', 'completed_at'))
        _hex(value['receipt_id'], 32)
        _hex(value['file_sha256'], 64)
        identity = value['file_identity']
        _require(type(identity) is list and len(identity) == 8
                 and all(type(n) is int and 0 <= n < 2**64 for n in identity))
        age = (current - _receipt_time(value['completed_at'])).total_seconds()
        _require(0 <= age <= 86400)
    else:
        raise Unavailable()


def validate_record(value, *, now):
    if type(value) is bytes:
        value = _decode(value)
    _canonical(value)
    _keys(value, ('schema_version', 'record_id', 'request_id', 'created_at', 'expires_at', 'binding', 'readiness', 'backup'))
    _require(type(value['schema_version']) is int and value['schema_version'] == 1)
    _hex(value['record_id'], 32)
    _hex(value['request_id'], 32)
    created = _time(value['created_at'])
    expires = _time(value['expires_at'])
    current = _time(now)
    _require((expires - created).total_seconds() == LIFETIME_SECONDS and created <= current < expires)
    validate_binding(value['binding'])
    observations = value['readiness']
    _require(type(observations) is dict and set(observations) <= ITEM_IDS)
    for observation in observations.values():
        _keys(observation, ('state', 'reason', 'checked_at'))
        _require(type(observation['state']) is str and observation['state'] in ('pass', 'attention', 'fail', 'not_observed', 'not_checked'))
        _require(type(observation['reason']) is str and observation['reason'] in REASONS)
        _require(_time(observation['checked_at']) <= created)
    _backup(value['backup'], created, current)
    return value


def make_record(request, binding, readiness, backup, *, now, existing=None):
    """Create/replay only after caller independently establishes can_record.

    A verified receipt permits only acknowledgment=false; this keeps the
    closed backup union sufficient to prove exact request replay.
    """
    request = validate_request(request)
    _require(type(backup) is dict and backup.get('state') in ('none', 'own', 'verified'))
    if existing is not None:
        _require(type(existing) is dict)
    if backup.get('state') == 'verified' and request['own_backup_acknowledged']:
        raise VerifiedBackupConflict()
    if request['generation'] != generation(binding):
        raise Conflict()
    if existing is not None and existing.get('request_id') == request['request_id']:
        validate_record(existing, now=now)
        original = dict(schema_version=1, generation=generation(existing['binding']),
                        request_id=existing['request_id'], own_backup_acknowledged=existing['backup']['state'] == 'own')
        if (original != request or existing['binding'] != binding
                or (existing['backup']['state'] == 'verified' and existing['backup'] != backup)):
            raise Conflict()
        return existing
    created = _time(now)
    selected = backup
    if backup.get('state') != 'verified':
        selected = dict(state='own', acknowledged_at=now) if request['own_backup_acknowledged'] else dict(state='none')
    value = dict(schema_version=1, record_id=secrets.token_hex(16), request_id=request['request_id'],
                 created_at=now, expires_at=(created + timedelta(seconds=LIFETIME_SECONDS)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                 binding=binding, readiness=readiness, backup=selected)
    validate_record(value, now=now)
    return json.loads(_canonical(value))


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory(path, owner_uid):
    # Walk with openat/no-follow, retaining a directory handle at each step.
    path = os.fspath(path)
    _require(os.path.isabs(path) and os.path.normpath(path) == path)
    fd = os.open(os.path.sep, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.split(os.path.sep)[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        _require(info.st_uid == owner_uid and not info.st_mode & 0o022)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _check_directory(path, directory_fd, owner_uid):
    named = _directory(path, owner_uid)
    try:
        current = os.fstat(directory_fd)
        observed = os.fstat(named)
        _require((current.st_dev, current.st_ino) == (observed.st_dev, observed.st_ino))
    finally:
        os.close(named)


def _read_at(directory_fd, owner_uid):
    before = os.stat('8.0.json', dir_fd=directory_fd, follow_symlinks=False)
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
             and before.st_uid == owner_uid and before.st_mode & 0o777 == 0o600
             and before.st_size <= MAX_BYTES)
    fd = os.open('8.0.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    try:
        _require(_identity(before) == _identity(os.fstat(fd)))
        data = b''
        while len(data) <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
        _require(len(data) <= MAX_BYTES and _identity(before) == _identity(os.fstat(fd))
                 and _identity(before) == _identity(os.stat('8.0.json', dir_fd=directory_fd, follow_symlinks=False)))
        return data, _identity(before)
    finally:
        os.close(fd)


def read_record(directory, *, owner_uid, now):
    fd = None
    try:
        fd = _directory(directory, owner_uid)
        data, _ = _read_at(fd, owner_uid)
        _check_directory(directory, fd, owner_uid)
        return validate_record(data, now=now)
    except (OSError, ValueError, TypeError):
        raise Unavailable() from None
    finally:
        if fd is not None:
            os.close(fd)


def write_record(directory, value, *, owner_uid, now):
    """Atomic fsynced replacement; directory must already exist and be owned without group/world write.

    A failure after rename is durability-unknown: callers must reconcile, never
    silently retry or assume the record was not published.
    """
    validate_record(value, now=now)
    raw = _canonical(value)
    fd = temp_fd = None
    temporary = '.record-' + secrets.token_hex(16)
    try:
        fd = _directory(directory, owner_uid)
        try:
            old, old_identity = _read_at(fd, owner_uid)
            # Expiry alone is replaceable, malformed content is unsafe.
            previous = _decode(old)
            validate_record(previous, now=previous['created_at'])
            _require(_time(previous['created_at']) <= _time(now))
        except FileNotFoundError:
            old_identity = None
        temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        if os.fstat(temp_fd).st_uid != owner_uid and os.geteuid() == 0:
            os.fchown(temp_fd, owner_uid, -1)
        _require(os.fstat(temp_fd).st_uid == owner_uid)
        view = memoryview(raw)
        while view:
            written = os.write(temp_fd, view)
            _require(written > 0)
            view = view[written:]
        os.fsync(temp_fd)
        if old_identity is not None:
            _require(_identity(os.stat('8.0.json', dir_fd=fd, follow_symlinks=False)) == old_identity)
        else:
            try:
                os.stat('8.0.json', dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Unavailable()
        _check_directory(directory, fd, owner_uid)
        os.replace(temporary, '8.0.json', src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
        _check_directory(directory, fd, owner_uid)
    except (OSError, ValueError, TypeError, KeyError):
        raise Unavailable() from None
    finally:
        if temp_fd is not None:
            os.close(temp_fd)
        if fd is not None:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
            os.close(fd)
