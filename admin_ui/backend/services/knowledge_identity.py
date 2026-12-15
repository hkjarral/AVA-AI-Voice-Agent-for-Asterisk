"""Bind the canonical vault to its Admin installation before indexing or writing."""
from contextlib import contextmanager
import fcntl
import os
import re
import stat
from uuid import uuid4

from services.admin_state import state_path
from src.knowledge.vault import _directory

_MARKER = ".ava-vault-id"
_ANCHOR = ".ava-knowledge-vault"
_RECORD = re.compile(rb"(ready|pending) ([0-9a-f]{32}) ([0-9]+) ([0-9]+)\n")


class VaultIdentityError(OSError):
    def __init__(self):
        super().__init__("The knowledge vault identity changed or is missing.")


def anchor_path(layout):
    return state_path(_ANCHOR, legacy=layout.root.parent / _ANCHOR)


def _read(directory, name):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 160:
            raise VaultIdentityError()
        return os.read(fd, 161)
    finally:
        os.close(fd)


def _anchor(directory):
    raw = _read(directory, _ANCHOR)
    if raw is None:
        return None
    match = _RECORD.fullmatch(raw)
    if not match:
        raise VaultIdentityError()
    phase, token, device, inode = match.groups()
    return phase, token, int(device), int(inode)


def _pins(record, info, marker):
    # Remounts can renumber the device. Only a matching marker authenticates
    # the vault across that change. Before first publication we have no token
    # in the vault, so recovery must still match both original stat fields.
    phase, token, device, inode = record
    if inode != info.st_ino:
        return False
    if marker is None:
        return phase == b"pending" and device == info.st_dev
    return marker == token


def _publish(directory, name, raw, *, create):
    if name not in (_ANCHOR, _MARKER):
        raise VaultIdentityError()
    temporary = ".ava-init-" + uuid4().hex
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        else:
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


@contextmanager
def _knowledge(layout):
    with _directory(layout.root.parent) as data, _directory(layout.root.name, parent_fd=data) as root:
        yield root


def _indexed(layout, root):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.stat(layout.index.name + suffix, dir_fd=root, follow_symlinks=False)
            return True
        except FileNotFoundError:
            continue
    return False


def _check(layout, *, allow_fresh=False):
    with _directory(anchor_path(layout).parent) as private:
        record = _anchor(private)
        try:
            with _knowledge(layout) as root:
                if allow_fresh and record is None and not _indexed(layout, root):
                    try:
                        with _directory("vault", parent_fd=root) as directory:
                            if _read(directory, _MARKER) is not None:
                                raise VaultIdentityError()
                    except FileNotFoundError:
                        pass
                    return
                if allow_fresh and record is not None and record[0] == b"pending" and not _indexed(layout, root):
                    with _directory("vault", parent_fd=root) as directory:
                        info = os.fstat(directory)
                        if _pins(record, info, _read(directory, _MARKER)):
                            return
                if record is None or record[0] != b"ready":
                    raise VaultIdentityError()
                with _directory("vault", parent_fd=root) as directory:
                    info = os.fstat(directory)
                    if not _pins(record, info, _read(directory, _MARKER)):
                        raise VaultIdentityError()
                    return record[1]
        except FileNotFoundError:
            if allow_fresh and record is None:
                return
            raise VaultIdentityError() from None


def verify(layout):
    """Read two bounded identity files. A cold scan never creates or adopts a marker."""
    return _check(layout)


def health(layout, observation):
    if observation.get("state") not in {"ready", "missing"}:
        return observation
    try:
        _check(layout, allow_fresh=True)
    except VaultIdentityError:
        return {"state": "vault_changed"}
    except (OSError, ValueError, RuntimeError):
        return {"state": "unavailable"}
    return observation


def initialize(layout):
    """Install both markers only on first use, or resume an interrupted first pairing."""
    with _directory(anchor_path(layout).parent) as private, _knowledge(layout) as root:
        fcntl.flock(private, fcntl.LOCK_EX)
        record = _anchor(private)
        if record is not None and record[0] == b"ready":
            verify(layout)
            return
        if _indexed(layout, root):
            raise VaultIdentityError()
        if record is None:
            try:
                os.mkdir("vault", 0o750, dir_fd=root)
                os.fsync(root)
            except FileExistsError:
                pass
        try:
            with _directory("vault", parent_fd=root) as directory:
                info = os.fstat(directory)
                marker = _read(directory, _MARKER)
                if record is None:
                    if marker is not None:
                        raise VaultIdentityError()
                    token = uuid4().hex.encode("ascii")
                    payload = b"%s %d %d\n" % (token, info.st_dev, info.st_ino)
                    _publish(private, _ANCHOR, b"pending " + payload, create=True)
                else:
                    token = record[1]
                    if not _pins(record, info, marker):
                        raise VaultIdentityError()
                    payload = b"%s %d %d\n" % (token, info.st_dev, info.st_ino)
                if marker is None:
                    _publish(directory, _MARKER, token, create=True)
                with _knowledge(layout) as visible, _directory("vault", parent_fd=visible) as current:
                    if not os.path.samestat(info, os.fstat(current)):
                        raise VaultIdentityError()
                _publish(private, _ANCHOR, b"ready " + payload, create=False)
        except FileNotFoundError:
            raise VaultIdentityError() from None
