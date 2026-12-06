"""Value-free evidence carried across a temporary revision-store outage."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

import settings


def marker_paths(path):
    scope = hashlib.sha256(os.fsencode(path)).hexdigest()[:16]
    return (path.with_suffix(".gap"), Path(settings.LOCAL_CONFIG_PATH).parent / f".ava-history-{scope}.gap")


def event(targets=()):
    return [uuid.uuid4().hex, datetime.now(timezone.utc).isoformat(), sorted(set(targets))]


def _legacy(info):
    # Empty markers written by older releases have no operation evidence.
    ts = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
    key = uuid.uuid5(uuid.NAMESPACE_OID, f"{info.st_dev}/{info.st_ino}/{info.st_mtime_ns}").hex
    return [key, ts, []]


def _sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def append_gap_events(marker, events):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(marker, flags | os.O_EXCL, 0o600)
        existing = False
    except FileExistsError:
        fd = os.open(marker, flags, 0o600)
        existing = True
    with os.fdopen(fd, "ab") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Invalid history marker")
        if existing and not info.st_size:
            events = [_legacy(info), *events]
        if existing and info.st_size:
            stream.write(b"\n")  # Separate a preceding interrupted append.
        for entry in events:
            stream.write(json.dumps(entry).encode() + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    _sync_parent(marker)


def read(marker):
    try:
        fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return []
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Invalid history marker")
        entries = []
        for line in stream:
            if not line.strip():
                continue
            try:
                key, timestamp, targets = json.loads(line)
                if (not re.fullmatch(r"[a-f0-9]{32}", key) or not isinstance(targets, list)
                        or not all(t in ("yaml", "yaml:base", "env") or re.fullmatch(r"agent:[a-zA-Z0-9_.-]+", t)
                                   for t in targets)):
                    raise ValueError
                when = datetime.fromisoformat(timestamp)
                if when.tzinfo is None:
                    raise ValueError
                entries.append([key, when.astimezone(timezone.utc).isoformat(), targets])
            except (TypeError, ValueError, UnicodeDecodeError):
                # A torn append proves an interruption, never a particular write.
                entries.append(_legacy(info))
        return entries or [_legacy(info)]


def remove_gap_marker(marker):
    try:
        marker.unlink()
    except (FileNotFoundError, NotADirectoryError):
        return
    _sync_parent(marker)
