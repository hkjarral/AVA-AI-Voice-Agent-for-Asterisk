"""Bounded read-only diagnostics from the package's existing public volume.

This display record never substitutes for signed Core Health or authorization.
"""
import json
import os
from pathlib import Path
import re
import stat

UNAVAILABLE = object()
LIMIT = 16 * 1024
PUBLIC = Path('/run/ava-chat-public')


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
        projection = json.loads(raw)
        if (not isinstance(projection, dict) or set(projection) != {'version','install_id','observed_at','channels'}
                or type(projection['version']) is not int or projection['version'] != 1
                or not isinstance(install_id, str) or re.fullmatch(r'[0-9a-f]{32}', install_id) is None
                or projection['install_id'] != install_id or type(projection['observed_at']) is not int
                or not now-60 <= projection['observed_at'] <= now+5):
            return UNAVAILABLE
        channels = projection['channels']
        if (not isinstance(channels, dict) or not set(channels) <= {'state','clock','signing'}
                or channels.get('state') not in {'starting','running','backoff','stopped','off'}):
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
    directory = descriptor = None
    try:
        directory = os.open(PUBLIC, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
        parent = os.fstat(directory)
        if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) & 0o022:
            return UNAVAILABLE
        descriptor = os.open('status.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != parent.st_uid
                or stat.S_IMODE(info.st_mode) != 0o644 or not 0 < info.st_size <= LIMIT):
            return UNAVAILABLE
        raw = os.read(descriptor, LIMIT+1)
        if len(raw) != info.st_size or len(raw) > LIMIT:
            return UNAVAILABLE
        return _decode(raw, install_id, now=now, verifier_started_ns=verifier_started_ns)
    except (OSError, ValueError, TypeError, UnicodeError):
        return UNAVAILABLE
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)
