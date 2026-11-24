"""Discover and acknowledge displaced knowledge-note copies by note and opaque ID."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from heapq import nsmallest
import os
import re
import stat
from uuid import uuid4

from services import knowledge_writes as writes
from services.config_writers import writer_lock
from services.revisions import RevisionStore
from src.knowledge import vault


@dataclass(frozen=True)
class CopyInfo:
    path: str
    id: str
    size: int
    sha256: str | None
    readable: bool


@dataclass(frozen=True)
class CopyPreview:
    copy: CopyInfo
    text: str


def _canonical(path):
    return "/".join(vault._parts(path))


def _prefix(path):
    return ".ava-recovered-" + hashlib.sha256(_canonical(path).encode()).hexdigest() + "-"


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise ValueError("Invalid recovered copy identifier.")
    return value


def staging_name(path):
    ident = uuid4().hex
    return _prefix(path) + ident, ident


@contextmanager
def _directory(path, *, writable=False):
    # Only the verified parent is needed. A note deleted since the conflict
    # can still have its displaced copy inspected.
    with writes._area("vault", writable=writable):
        with vault.note_parent(path, data_dir=writes._layout().root.parent) as (directory, _):
            yield directory


def _snapshot(directory, path, ident):
    name = _prefix(path) + _id(ident)
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_size > vault.MAX_NOTE_BYTES:
        return CopyInfo(path, ident, info.st_size, None, False), None
    try:
        data = writes._bytes_at(directory, name)
        text = data.decode("utf-8")
    except FileNotFoundError:
        raise
    except (OSError, ValueError):
        return CopyInfo(path, ident, info.st_size, None, False), None
    return CopyInfo(path, ident, len(data), hashlib.sha256(data).hexdigest(), True), text


def list_copies(path, *, after=None, limit=20):
    """Page metadata, including inaccessible copies, without returning recovered prose."""
    path = _canonical(path)
    prefix = _prefix(path)
    cursor = "" if after is None else _id(after)
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("Use a recovered copy page size from 1 to 50.")
    with writer_lock(RevisionStore()), _directory(path) as directory:
        with os.scandir(directory) as entries:
            names = (e.name[len(prefix):] for e in entries if e.name.startswith(prefix))
            ids = nsmallest(limit, (i for i in names if i > cursor and re.fullmatch("[0-9a-f]{32}", i)))
        result = []
        for ident in ids:
            try:
                result.append(_snapshot(directory, path, ident)[0])
            except FileNotFoundError:
                continue
        return result


def inspect_copy(path, copy_id):
    path = _canonical(path)
    with writer_lock(RevisionStore()), _directory(path) as directory:
        info, text = _snapshot(directory, path, copy_id)
    if text is None:
        raise ValueError("The recovered copy cannot safely be previewed.")
    return CopyPreview(info, text)


def acknowledge_copy(path, copy_id, *, expected_sha256):
    """Remove exactly the inspected bytes. A changed competing copy remains available."""
    path = _canonical(path)
    name = _prefix(path) + _id(copy_id)
    if not isinstance(expected_sha256, str) or not re.fullmatch("[0-9a-f]{64}", expected_sha256):
        raise ValueError("Supply the fingerprint of the inspected recovered copy.")
    with writer_lock(RevisionStore()), _directory(path, writable=True) as directory:
        def verify():
            info, _ = _snapshot(directory, path, copy_id)
            if not info.readable or info.sha256 != expected_sha256:
                raise ValueError("The recovered copy changed. Inspect it again before acknowledging.")
        # If another outside edit occupies the old name during restoration,
        # the held bytes still have their own discoverable, note-scoped ID.
        held, _ = staging_name(path)
        writes._move_checked(directory, name, directory, held, expected_sha256, verify)
        os.unlink(held, dir_fd=directory)
        writes._sync_published(directory)
