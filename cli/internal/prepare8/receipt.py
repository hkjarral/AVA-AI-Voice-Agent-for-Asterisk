"""Bounded immutable receipt validation. Never opens backup contents or executes tools."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys

def _binding():
    spec = importlib.util.spec_from_file_location('_immutable_receipt_binding', Path(__file__).with_name('receipt_binding.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
binding = _binding()

def _completed_time(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)', value):
        raise ValueError('Invalid receipt completion time')
    normalized = value[:-1] if value.endswith('Z') else value[:-6]
    return datetime.strptime(normalized, '%Y-%m-%dT%H:%M:%S.%f' if '.' in normalized else '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)


def unavailable(reason='invalid'):
    return {'state': 'not_verified', 'reason': reason, 'receipt': None}

def identity(info):
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

def _inside(host, raw):
    matches = []
    rows = []
    if not isinstance(raw, str) or not 0 < len(raw) <= 16384:
        raise ValueError
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 3 or any((not re.fullmatch('[0-9]+', v) for v in parts)):
            raise ValueError
        start, base, count = map(int, parts)
        if not 0 < count <= 2 ** 32 or min(start, base) < 0 or max(start + count, base + count) > 2 ** 32:
            raise ValueError
        for a, b, n in rows:
            if not (start + count <= a or a + n <= start) or not (base + count <= b or b + n <= base):
                raise ValueError
        rows.append((start, base, count))
        if len(rows) > 16:
            raise ValueError
        if base <= host < base + count:
            matches.append(start + host - base)
    if len(matches) != 1:
        raise ValueError
    return matches[0]

def _host(namespace, raw):
    rows = []
    if not isinstance(raw, str) or not 0 < len(raw) <= 16384:
        raise ValueError
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) != 3:
            raise ValueError
        start, base, count = map(int, parts)
        if start <= namespace < start + count:
            rows.append(base + namespace - start)
    if len(rows) != 1:
        raise ValueError
    _inside(rows[0], raw)
    return rows[0]

def _issuer(value, info, mapping):
    if mapping['reader_uid'] != 1000 or mapping['reader_gid'] != 1000:
        raise ValueError
    uid, gid = (value['host_uid'], value['host_gid'])
    expected = binding.issuer_from_maps(uid, gid, _host(1000, mapping['uid_map']), _host(1000, mapping['gid_map']), mapping['uid_map'], mapping['gid_map'])
    file_uid = uid if mapping.get('visibility', 'reader') == 'host' else _inside(uid, mapping['uid_map'])
    file_gid = gid if mapping.get('visibility', 'reader') == 'host' else _inside(gid, mapping['gid_map'])
    if expected != value or file_uid != info.st_uid or file_gid != info.st_gid:
        raise ValueError
    return 'operator_trusted' if expected['profile'] == 'operator_trusted_same_uid' else 'distinct_uid'

def read_receipts(root, expected, mapping, *, now):
    """Internal trusted observations only; mapping must derive from the installed mount.

    expected is the current producer-compatible binding, never receipt-derived.
    The owned collector supplies a qualified namespace/mount observation and
    brackets these reads with its source and Docker identity rechecks.
    """
    fds = []
    try:
        if set(expected) != {'install_path', 'source_commit', 'tool', 'selection', 'configuration'}:
            raise ValueError
        if set(mapping) - {'visibility'} != {'uid_map', 'gid_map', 'reader_uid', 'reader_gid', 'device'} or mapping.get('visibility', 'reader') not in ('host', 'reader'):
            raise ValueError
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError
        root = Path(root)
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise ValueError
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(fd)
        before_root = identity(os.fstat(fd))
        if before_root[0] != mapping['device']:
            raise ValueError
        edges = []
        data = None
        for component in ('data', 'upgrade-prep', 'backup-receipts'):
            before = os.stat(component, dir_fd=fd, follow_symlinks=False)
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(child)
            if identity(before) != identity(os.fstat(child)) or before.st_dev != mapping['device'] or before.st_mode & 2:
                raise ValueError
            if component == 'data':
                data = before
            if component == 'upgrade-prep' and (before.st_uid, before.st_gid) != (data.st_uid, data.st_gid):
                raise ValueError
            if component == 'backup-receipts' and stat.S_IMODE(before.st_mode) != 493:
                raise ValueError
            edges.append((fd, component, child, identity(before)))
            fd = child
        directory = os.fstat(fd)
        names = []
        # Python 3.6 lacks scandir(fd); Linux procfs keeps iteration bound to
        # this owned descriptor without materializing an unbounded name list.
        scan_path = fd
        if os.scandir not in os.supports_fd:
            if sys.version_info >= (3, 7) or not sys.platform.startswith('linux'):
                raise ValueError
            scan_path = '/proc/self/fd/' + str(fd)
        with os.scandir(scan_path) as entries:
            for entry in entries:
                names.append(entry.name)
                if len(names) >= 64:
                    return unavailable('too_many_records')
        candidates = []
        invalid = False
        stale = False
        for name in sorted(names):
            if not re.fullmatch('[a-f0-9]{32}\\.json', name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 384:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 420 or (info.st_dev != mapping['device']) or (info.st_size > binding.MAX_BYTES) or ((info.st_uid, info.st_gid) != (directory.st_uid, directory.st_gid)):
                invalid = True
                continue
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                if identity(info) != identity(os.fstat(child)):
                    raise ValueError
                raw = bytearray()
                while len(raw) <= binding.MAX_BYTES:
                    part = os.read(child, min(65536, binding.MAX_BYTES + 1 - len(raw)))
                    if not part:
                        break
                    raw.extend(part)
                if len(raw) > binding.MAX_BYTES or identity(info) != identity(os.fstat(child)) or identity(info) != identity(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                    raise ValueError
                value = json.loads(raw, object_pairs_hook=binding._unique)
                binding.validate(value)
                if value['backup_id'] + '.json' != name:
                    raise ValueError
                provenance = _issuer(value['issuer'], info, mapping)
                if any((value[k] != expected[k] for k in expected)):
                    stale = True
                    continue
                completed = _completed_time(value['completed_at'])
                age = (now - completed).total_seconds()
                if not 0 <= age <= 86400:
                    stale = True
                    continue
                candidates.append({'receipt_id': value['backup_id'], 'file_sha256': hashlib.sha256(raw).hexdigest(), 'file_identity': identity(info), 'completed_at': value['completed_at'], 'path': value['backup_path'], 'age_seconds': int(age), 'provenance': provenance})
            except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
                invalid = True
            finally:
                os.close(child)
        if identity(os.lstat(root)) != before_root:
            raise ValueError
        for parent, name, child, witness in edges:
            if witness != identity(os.fstat(child)) or witness != identity(os.stat(name, dir_fd=parent, follow_symlinks=False)):
                raise ValueError
        candidates.sort(key=lambda item: _completed_time(item['completed_at']), reverse=True)
        if len(candidates) > 1 and _completed_time(candidates[0]['completed_at']) == _completed_time(candidates[1]['completed_at']):
            return unavailable('ambiguous')
        # Invalid records never authorize a pass or obscure a separately valid
        # newest record. Equal completion instants are ambiguous.
        if candidates:
            return {'state': 'verified', 'reason': 'verified', 'receipt': candidates[0]}
        return unavailable('stale_or_changed' if stale else 'invalid' if invalid else 'not_found')
    except FileNotFoundError:
        return unavailable('not_found')
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return unavailable()
    finally:
        for fd in reversed(fds):
            os.close(fd)

def public_backup(result):
    receipt = result.get('receipt') if result.get('state') == 'verified' else None
    return {'state': 'verified' if receipt else 'not_verified', 'reason': result['reason'], 'path': receipt['path'] if receipt else None, 'completed_at': receipt['completed_at'] if receipt else None, 'age_seconds': receipt['age_seconds'] if receipt else None, 'provenance': receipt['provenance'] if receipt else 'none'}
