"""Provision local service credentials and verify their hashes on each request."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3

from services.accounts import AccountStore

_NAMES = {"assistant", "gateway"}


def service_token_path(name):
    import auth
    if name not in _NAMES:
        raise ValueError("Unknown service identity")
    return Path(auth.USERS_PATH).parent / "service-credentials" / name / "credential.token"


def _digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


@contextmanager
def _provision_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o700)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        os.close(fd)


def _read_token(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        data = stream.read(50).strip()
    return data.decode("ascii") if re.fullmatch(rb"avs_[A-Za-z0-9_-]{43}", data) else None


def _finish(store, name, path, directory_fd):
    # Both installation and rotation can resume after either durable write.
    staged = path.with_suffix(".next")
    with store.transaction() as db:
        row = db.execute("SELECT pending_hash FROM service_tokens WHERE name=?", (name,)).fetchone()
        if not row or not row[0]:
            return
        current = _read_token(path)
        if not current or _digest(current) != row[0]:
            next_token = _read_token(staged)
            if not next_token or _digest(next_token) != row[0]:
                return
            os.replace(staged, path)
            os.fsync(directory_fd)
        db.execute("UPDATE service_tokens SET token_hash=pending_hash,pending_hash=NULL,rotated_at=? WHERE name=?",
                   (store._now(), name))


def _provision(name, *, rotate):
    path = service_token_path(name)
    store = AccountStore()
    with _provision_lock(path.parent) as directory_fd:
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS service_tokens(
                name TEXT PRIMARY KEY, token_hash TEXT, pending_hash TEXT, created_at TEXT NOT NULL, rotated_at TEXT)""")
        _finish(store, name, path, directory_fd)
        current = _read_token(path)
        if current and not rotate:
            with closing(store._connect()) as db:
                if db.execute("SELECT 1 FROM service_tokens WHERE name=? AND token_hash=?", (name,_digest(current))).fetchone():
                    return
        token = "avs_" + secrets.token_urlsafe(32)
        # Persist only a recoverable candidate on disk until SQLite records its
        # expected hash. Another process can finish publication on restart.
        staged = path.with_suffix(".next")
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as pending:
            os.fchmod(fd, 0o600)
            pending.write(token + "\n")
            pending.flush()
            os.fsync(fd)
        os.fsync(directory_fd)
        with store.transaction() as db:
            db.execute("""INSERT INTO service_tokens(name,pending_hash,created_at) VALUES(?,?,?)
                          ON CONFLICT(name) DO UPDATE SET pending_hash=excluded.pending_hash""",
                       (name, _digest(token), store._now()))
        _finish(store, name, path, directory_fd)
        return token if rotate else None


def issue_service_token(name):
    return _provision(name, rotate=True)


def ensure_service_token(name):
    _provision(name, rotate=False)


def verify_service_token(token):
    from auth import USERS_PATH
    if not re.fullmatch(r"avs_[A-Za-z0-9_-]{43}",token):
        return None
    path = Path(USERS_PATH).with_name("accounts.db")
    if not path.is_file():
        return None
    digest = _digest(token)
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_tokens'").fetchone():
            return None
        row = db.execute("SELECT name FROM service_tokens WHERE token_hash=?", (digest,)).fetchone()
        return row[0] if row else None


def is_issued_bearer(token: str) -> bool:
    """Prevent an issued local token from doubling as a dedicated engine or speech key."""
    if not re.fullmatch(r"(?:avs|ava)_[A-Za-z0-9_-]{43}", token):
        return False
    import auth
    path = Path(auth.USERS_PATH).with_name("accounts.db")
    if not path.exists():
        return False
    table = "service_tokens" if token.startswith("avs_") else "api_tokens"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                return False
            if table == "service_tokens":
                query = "SELECT 1 FROM service_tokens WHERE ? IN (token_hash, pending_hash)"
            else:
                query = "SELECT 1 FROM api_tokens WHERE token_hash=?"
            return db.execute(query, (_digest(token),)).fetchone() is not None
    except sqlite3.Error:
        return True
