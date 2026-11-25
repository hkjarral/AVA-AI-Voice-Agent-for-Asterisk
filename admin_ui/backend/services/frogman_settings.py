"""CAS settings and credentials in the existing Admin-only account store.

Never read a Frogman token from dotenv or the process environment. Packaged
engine, Local AI and bot containers do not mount this private volume.
"""

from contextlib import closing
import os
import sqlite3
import stat
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from services import account_audit
from services.accounts import AccountStore, account_db_path
from services.admin_state import configured_state_dir, validate_admin_state, AdminStateError
from services.config_actor import actor_from_principal


class Unavailable(ValueError):
    pass


class Stale(ValueError):
    pass


class Invalid(ValueError):
    pass


class Forbidden(ValueError):
    pass


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected: int = Field(ge=1, lt=2**63)
    enabled: bool
    origin: str = Field(max_length=512)
    token: SecretStr | None = Field(default=None, max_length=4096)


def _path():
    try:
        directory = configured_state_dir()
        if directory is None:
            raise Unavailable()
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise Unavailable()
        path = account_db_path()
        if path.parent != directory or path.is_symlink():
            raise Unavailable()
        if path.exists():
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise Unavailable()
        return path
    except (OSError, ValueError, AdminStateError):
        raise Unavailable() from None


def _defaults():
    return {"version": 1, "enabled": False, "origin": "", "token": None}


def _read_in(db):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='frogman_connection'").fetchone():
        return _defaults()
    row = db.execute("SELECT version,enabled,origin,token FROM frogman_connection WHERE id=1").fetchone()
    if (
        not row or type(row[0]) is not int or row[0] < 1 or row[1] not in (0, 1)
        or not isinstance(row[2], str) or row[3] is not None and not isinstance(row[3], str)
    ):
        raise Unavailable()
    from services.frogman import validate_origin
    try:
        if row[2] and validate_origin(row[2]) != row[2]:
            raise ValueError()
        if row[3] is not None and (not row[3] or len(row[3]) > 4096 or any(not 33 <= ord(char) <= 126 for char in row[3])):
            raise ValueError()
        if row[1] and (not row[2] or not row[3]):
            raise ValueError()
    except ValueError:
        raise Unavailable() from None
    return {"version": row[0], "enabled": bool(row[1]), "origin": row[2], "token": row[3]}


def read_private():
    path = _path()
    if not path.is_file():
        return _defaults()
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            return _read_in(db)
    except sqlite3.Error:
        raise Unavailable() from None


def public(value=None):
    row = read_private() if value is None else value
    return {key: row[key] for key in ("version", "enabled", "origin")} | {"token_set": bool(row["token"])}


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS frogman_connection(
        id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL,
        enabled INTEGER NOT NULL, origin TEXT NOT NULL, token TEXT)""")
    db.execute("INSERT OR IGNORE INTO frogman_connection VALUES(1,1,0,'',NULL)")


def configure(body, *, actor):
    from services.frogman import _allowed, validate_origin

    if not _allowed(actor):
        raise Forbidden()
    _path()
    try:
        if validate_admin_state() is None:
            raise Unavailable()
    except (OSError, AdminStateError):
        raise Unavailable() from None
    try:
        origin = validate_origin(body.origin) if body.origin else ""
    except ValueError:
        raise Invalid() from None
    store = AccountStore()
    with store.transaction() as db:
        if not actor.id.startswith("legacy:"):
            current = db.execute("SELECT role,disabled FROM accounts WHERE id=?", (actor.id,)).fetchone()
            if current is None or current[0] != "admin" or current[1]:
                raise Forbidden()
        create_tables(db)
        before = _read_in(db)
        if before["version"] != body.expected:
            raise Stale()
        token = before["token"]
        if "token" in body.model_fields_set:
            token = body.token.get_secret_value() if body.token is not None else None
            if token is not None and (not token or len(token) > 4096 or any(not 33 <= ord(char) <= 126 for char in token)):
                raise Invalid()
        if origin != before["origin"] and before["token"] and token == before["token"]:
            # A new origin requires a newly supplied, different credential; even
            # retyping the saved value cannot transfer it to another host.
            raise Invalid()
        if body.enabled and (not origin or not token):
            raise Invalid()
        if (body.enabled, origin, token) != (before["enabled"], before["origin"], before["token"]):
            db.execute("UPDATE frogman_connection SET version=version+1,enabled=?,origin=?,token=? WHERE id=1",
                       (int(body.enabled), origin, token))
            account_audit.enqueue(
                db, actor=actor_from_principal(actor), target="frogman",
                summary="Changed private Frogman connection settings",
                changes=[{"path": "frogman.connection", "before": {"secret": True}, "after": {"secret": True}}],
            )
        result = public(_read_in(db))
    account_audit.deliver_after_write(store)
    return result
