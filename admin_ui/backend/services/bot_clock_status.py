"""Read a small, typed diagnostic from the current local bot package.

The archive request runs in a killable process, never an abandoned daemon thread.
No container command or log reader is used.
"""
import json
import subprocess
import sys
import threading
import time

UNAVAILABLE = object()
LIMIT = 16 * 1024
DEADLINE = 1.5
_lock = threading.Lock()
_cache = (None, 0.0, None)
# Fixed read-only Docker operations; select only this Admin container's Compose project.
_READER = r'''
import docker, io, json, os, tarfile
from contextlib import closing
with closing(docker.from_env(timeout=1)) as client:
    host_root = (os.getenv('HOST_PROJECT_ROOT') or '').strip()
    project_root = os.getenv('PROJECT_ROOT', '/app/project')
    if not os.path.isabs(host_root) or not os.path.isabs(project_root):
        raise ValueError('unavailable')
    matches = {}
    names = [os.getenv('AAVA_ADMIN_UI_CONTAINER_NAME'), 'admin_ui', os.getenv('HOSTNAME')]
    for name in dict.fromkeys(value.strip() for value in names if value and value.strip()):
        try:
            candidate = client.containers.get(name)
        except docker.errors.NotFound:
            continue
        labels = candidate.labels or {}
        project = labels.get('com.docker.compose.project')
        mounts = candidate.attrs.get('Mounts') or []
        if (labels.get('com.docker.compose.service') == 'admin_ui' and isinstance(project, str) and project.strip()
                and any(mount.get('Type') == 'bind' and mount.get('Source') == host_root
                        and mount.get('Destination') == project_root for mount in mounts)):
            matches[candidate.id] = candidate
    if len(matches) != 1:
        raise ValueError('unavailable')
    own = next(iter(matches.values()))
    project = own.labels['com.docker.compose.project']
    rows = client.containers.list(filters={'label': [
        'com.docker.compose.project='+project, 'com.docker.compose.service=ava_bot']})
    if len(rows) != 1:
        raise ValueError('unavailable')
    chunks, _ = rows[0].get_archive('/tmp/ava-bot-status.json', chunk_size=4096)
    data = bytearray()
    for chunk in chunks:
        data.extend(chunk)
        if len(data) > 32768:
            raise ValueError('oversized')
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        if len(members) != 1 or not members[0].isfile() or members[0].size > 16384:
            raise ValueError('invalid')
        raw = archive.extractfile(members[0]).read(16385)
    # Only a bounded record leaves the child; no file contents or exception output.
    channels = json.loads(raw)['channels']
    value = {'state': channels['state']}
    for name in ('clock','signing'):
        if name in channels:
            value[name] = channels[name]
    print(json.dumps({'channels': value}))
'''


def parse(raw, install_id, *, now, verifier_started_ns):
    try:
        if len(raw) > LIMIT:
            return None
        value = json.loads(raw)['channels']['clock']
        if (not isinstance(value, dict) or set(value) != {'reason', 'install_id', 'resume_at', 'observed_at'}
                or value['reason'] != 'clock_moved_back' or value['install_id'] != install_id
                or not isinstance(install_id, str) or len(install_id) != 32
                or any(c not in '0123456789abcdef' for c in install_id)
                or any(type(value[k]) is not int for k in ('resume_at', 'observed_at'))
                or not now - 60 <= value['observed_at'] <= now + 5
                or not 0 < value['resume_at'] <= 253402300799):
            return None
        return {'reason': 'clock_moved_back', 'resume_at': max(value['resume_at'], (verifier_started_ns + 999999999)//1000000000)}
    except (ValueError, TypeError, KeyError, OverflowError):
        return None


def _decode(raw, install_id, *, now, verifier_started_ns):
    try:
        if raw is None or len(raw) > LIMIT:
            return UNAVAILABLE
        channels = json.loads(raw)['channels']
        if not isinstance(channels, dict) or channels.get('state') not in {'starting','running','backoff','stopped','off'}:
            return UNAVAILABLE
        if 'signing' in channels:
            if 'clock' in channels:
                return UNAVAILABLE
            value = channels['signing']
            if (not isinstance(value, dict) or set(value) != {'reason','repair','install_id','observed_at'}
                    or value['install_id'] != install_id or not isinstance(install_id,str)
                    or len(install_id) != 32 or any(c not in '0123456789abcdef' for c in install_id)
                    or type(value['observed_at']) is not int or not now-60 <= value['observed_at'] <= now+5
                    or (value['reason'],value['repair']) not in {
                        ('health_time_missing','validated_marker'),('health_time_missing','private_backup'),
                        ('health_time_corrupt','private_backup')}):
                return UNAVAILABLE
            return {'reason':value['reason'],'repair':value['repair']}
        if 'clock' not in channels:
            return None if channels['state'] == 'running' else UNAVAILABLE
        return parse(raw, install_id, now=now, verifier_started_ns=verifier_started_ns) or UNAVAILABLE
    except (ValueError, TypeError, KeyError):
        return UNAVAILABLE


def read(install_id, *, now, verifier_started_ns):
    global _cache
    key, expiry, raw = _cache
    if key == install_id and time.monotonic() < expiry:
        return _decode(raw, install_id, now=now, verifier_started_ns=verifier_started_ns)
    if not _lock.acquire(blocking=False):
        return _decode(raw, install_id, now=now, verifier_started_ns=verifier_started_ns) if key == install_id else UNAVAILABLE
    try:
        result = subprocess.run([sys.executable, '-c', _READER], timeout=DEADLINE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
        _cache = (install_id, time.monotonic()+2, result.stdout if len(result.stdout) <= LIMIT else None)
        return _decode(result.stdout, install_id, now=now, verifier_started_ns=verifier_started_ns)
    except (OSError, subprocess.SubprocessError):
        _cache = (install_id, time.monotonic()+2, None)
        return UNAVAILABLE
    finally:
        _lock.release()
