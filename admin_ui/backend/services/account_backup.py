"""Versioned, allowlisted logical backup of named operator access."""
from contextlib import closing
from datetime import timezone
import hashlib
import json
import re
import sqlite3
from typing import Annotated, Literal

from passlib.hash import pbkdf2_sha256
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from services.accounts import AccountStore, CAPABILITIES, account_db_path, _legacy_login_enabled, validate_username
from services.api_tokens import SCOPES

MEMBER = "operator/accounts.json"
MAX_BYTES = 16 * 1024 * 1024
Id = Annotated[str, Field(pattern="^[0-9a-f]{32}$")]
Label = Annotated[str, Field(min_length=1, max_length=128)]
_ACCOUNT_COLUMNS = "id,username,role,extra_capabilities,disabled,password_hash,token_version"
_TOKEN_COLUMNS = "id,name,token_hash,scopes,created_by,created_at,expires_at,revoked_at,recovery_creator"


class InvalidSnapshot(ValueError):
    def __init__(self):
        super().__init__("Invalid operator account backup.")


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    @field_validator("username", "name", check_fields=False)
    @classmethod
    def label(cls, value):
        if value.strip() != value:
            raise ValueError
        return value


def _current_password_rounds():
    import auth
    return auth.pwd_context.handler('pbkdf2_sha256').default_rounds


class Named(_Input):
    id: Id
    username: str = Field(min_length=3, max_length=64)

    _username = field_validator("username")(validate_username)
    role: Literal["admin", "viewer"]
    extra_capabilities: list[str] = Field(max_length=len(CAPABILITIES))
    disabled: bool
    password_hash: str = Field(max_length=256)
    token_version: int = Field(ge=1, le=2**63-2)

    @field_validator("extra_capabilities")
    @classmethod
    def valid_grants(cls, value):
        if len(set(value)) != len(value) or not set(value).issubset(CAPABILITIES):
            raise ValueError
        return value

    @field_validator("password_hash")
    @classmethod
    def supported_hash(cls, value):
        hashed = pbkdf2_sha256.from_string(value)
        if not hashed.checksum or len(hashed.checksum) != 32 or not _current_password_rounds() <= hashed.rounds <= 1_000_000:
            raise ValueError
        return value


class Scoped(_Input):
    id: Id
    name: Label
    token_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))
    created_by: Id | Literal["recovery"]
    recovery_creator: str | None = Field(default=None, max_length=1024)
    created_at: AwareDatetime
    expires_at: AwareDatetime | None
    revoked_at: AwareDatetime | None

    @field_validator("scopes")
    @classmethod
    def valid_scopes(cls, value):
        if len(set(value)) != len(value) or not set(value).issubset(SCOPES):
            raise ValueError
        return value


class Snapshot(_Input):
    format: Literal["ava-operator-access-v1"]
    accounts: list[Named] = Field(max_length=10000)
    api_tokens: list[Scoped] = Field(max_length=20000)

    @model_validator(mode="after")
    def unique_rows(self):
        for values in ([a.id for a in self.accounts], [a.username.casefold() for a in self.accounts],
                       [t.id for t in self.api_tokens], [t.token_hash for t in self.api_tokens]):
            if len(values) != len(set(values)):
                raise ValueError
        return self


def _ownership(snapshot):
    import auth
    recovery = auth.load_users()
    names = {key.casefold() for key in recovery}
    if any(account.username.casefold() in names for account in snapshot.accounts):
        raise InvalidSnapshot()
    if not any(_legacy_login_enabled(user) for user in recovery.values()) and not any(
            a.role == "admin" and not a.disabled for a in snapshot.accounts):
        raise InvalidSnapshot()


def parse(data):
    if len(data) > MAX_BYTES:
        raise InvalidSnapshot()
    try:
        parsed = Snapshot.model_validate_json(data)
        _ownership(parsed)
        return parsed
    except (ValueError, TypeError, RecursionError):
        pass
    raise InvalidSnapshot()


def export_snapshot():
    store = AccountStore()
    with closing(store._connect()) as db:
        db.execute("BEGIN")
        accounts = [dict(row) for row in db.execute("SELECT " + _ACCOUNT_COLUMNS + " FROM accounts ORDER BY id")]
        tokens = [dict(row) for row in db.execute("SELECT " + _TOKEN_COLUMNS + " FROM api_tokens ORDER BY id")]
    for account in accounts:
        account["extra_capabilities"] = json.loads(account["extra_capabilities"])
        account["disabled"] = bool(account["disabled"])
    for token in tokens:
        token["scopes"] = json.loads(token["scopes"])
    data = json.dumps({"format": "ava-operator-access-v1", "accounts": accounts, "api_tokens": tokens},
                      separators=(",", ":"), ensure_ascii=False).encode()
    parse(data)
    return data


def archive_contains_issued_secret(archive):
    """Check streamed member contents against issued credentials, including split tokens."""
    path = account_db_path()
    if not path.exists():
        return False
    if path.is_symlink():
        raise OSError("Operator state unavailable")
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        service_hashes = set()
        if "service_tokens" in tables:
            service_hashes = {digest for row in db.execute("SELECT token_hash,pending_hash FROM service_tokens")
                              for digest in row if digest}
        token_hashes = set(service_hashes)
        for table in ("api_tokens", "account_import_token_bindings"):
            if table in tables:
                token_hashes.update(row[0] for row in db.execute(f"SELECT token_hash FROM {table}"))
    if not token_hashes:
        return False
    sensitive = [value.encode("ascii") for value in service_hashes]
    candidates = re.compile(rb"(?=((?:ava|avs)_[A-Za-z0-9_-]{43}))")
    def contains(region):
        lower = region.lower()
        return (any(digest in lower for digest in sensitive)
                or any(hashlib.sha256(match[1]).hexdigest() in token_hashes for match in candidates.finditer(region)))
    for member in archive.infolist():
        if contains(member.filename.encode("utf-8")):
            return True
        tail = b""
        with archive.open(name=member, mode="r") as stream:
            while chunk := stream.read(65536):
                region = tail + chunk
                if contains(region):
                    return True
                tail = region[-63:]
    return False


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds") if value else None


def _enqueue_restore(db, group, actor, target, change, before, after):
    # The outbox and access tables commit together. Its event ID also binds the
    # immutable revision to the same group as the YAML and environment members.
    from services.account_audit import identity
    db.execute("""INSERT INTO account_audit(event_id,ts,actor,actor_principal_id,target,summary,changes) VALUES(?,?,?,?,?,?,?)""",
               ("import:" + group + ":" + target, AccountStore._now(), *identity(actor), target, "Backup imported",
                json.dumps([{"path": change, "before": before, "after": after}])))


def _token_bindings(db, snapshot):
    columns = "id,token_hash,created_by,scopes,expires_at,revoked_at,recovery_creator"
    rows = db.execute(f"SELECT {columns} FROM account_import_token_bindings UNION ALL SELECT {columns} FROM api_tokens")
    known = {row["id"]: row for row in rows}
    ids = {row["token_hash"]: row["id"] for row in known.values()}
    for token in snapshot.api_tokens:
        old = known.get(token.id)
        if old and (old["token_hash"] != token.token_hash or old["created_by"] != token.created_by
                    or (token.recovery_creator is not None and old["recovery_creator"] != token.recovery_creator)
                    or set(json.loads(old["scopes"])) != set(token.scopes) or old["expires_at"] != _stamp(token.expires_at)):
            raise InvalidSnapshot()
        if token.token_hash in ids and ids[token.token_hash] != token.id:
            raise InvalidSnapshot()
    return known


def check_destination(snapshot):
    store = AccountStore()
    with closing(store._connect()) as db:
        _token_bindings(db, snapshot)


def restore(snapshot, group, actor):
    store = AccountStore()
    with store.transaction() as db:
        _ownership(snapshot)
        now = store._now()
        desired = {a.id for a in snapshot.accounts}
        existing = {row["id"]: row for row in db.execute("SELECT id,created_at,token_version FROM accounts")}
        old_tokens = _token_bindings(db, snapshot)
        live_tokens = {row["id"]: row for row in db.execute("SELECT id,name,revoked_at,last_used_at FROM api_tokens")}
        # A later archive cannot revive a locally revoked bearer, change its
        # immutable grants or repeat a previously completed issuance request.
        db.execute("""INSERT OR REPLACE INTO account_import_token_bindings
                      SELECT id,token_hash,created_by,scopes,expires_at,revoked_at,recovery_creator FROM api_tokens""")
        db.execute("""INSERT OR IGNORE INTO account_import_issuance
                      SELECT created_by,issuance_id FROM api_tokens WHERE issuance_id IS NOT NULL""")
        db.execute("DELETE FROM accounts")
        db.execute("DELETE FROM api_tokens")
        for account in snapshot.accounts:
            old = existing.get(account.id)
            version = max(account.token_version, old["token_version"] if old else 0) + 1
            db.execute("""INSERT INTO accounts(id,username,username_key,password_hash,role,extra_capabilities,
                        disabled,token_version,created_at,updated_at,session_generation) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                       (account.id, account.username, account.username.casefold(), account.password_hash, account.role,
                        json.dumps(sorted(account.extra_capabilities)), account.disabled, version,
                        old["created_at"] if old else now, now, group))
            _enqueue_restore(db, group, actor, "user:" + account.id, "session_version", old["token_version"] if old else None, version)
        for ident in existing.keys() - desired:
            _enqueue_restore(db, group, actor, "user:" + ident, "exists", True, False)
        for token in snapshot.api_tokens:
            old = old_tokens.get(token.id)
            revoked = (old["revoked_at"] if old else None) or _stamp(token.revoked_at)
            if token.created_by != "recovery" and token.created_by not in desired:
                revoked = revoked or now
            recovery_creator = token.recovery_creator
            if token.created_by == 'recovery' and recovery_creator is None:
                import auth
                names = list(auth.load_users())
                recovery_creator = old['recovery_creator'] if old else (names[0] if len(names)==1 else '')
            current = live_tokens.pop(token.id, None)
            db.execute("""INSERT INTO api_tokens(id,name,token_hash,scopes,created_by,created_at,
                          expires_at,revoked_at,last_used_at,recovery_creator) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                       (token.id, token.name, token.token_hash, json.dumps(sorted(token.scopes)), token.created_by,
                        _stamp(token.created_at), _stamp(token.expires_at), revoked,
                        current["last_used_at"] if current else None,recovery_creator))
            if current is None:
                _enqueue_restore(db, group, actor, "api_token:" + token.id, "exists", False, True)
            elif current["revoked_at"] != revoked or current["name"] != token.name:
                _enqueue_restore(db, group, actor, "api_token:" + token.id, "configuration", "previous", "restored")
        for ident in live_tokens:
            _enqueue_restore(db, group, actor, "api_token:" + ident, "exists", True, False)
        if not db.execute("SELECT 1 FROM account_audit WHERE event_id GLOB ?", ("import:" + group + ":*",)).fetchone():
            _enqueue_restore(db, group, actor, "service identities", "credentials", {"secret": True}, {"secret": True})
        db.execute("""INSERT OR REPLACE INTO account_import_token_bindings
                      SELECT id,token_hash,created_by,scopes,expires_at,revoked_at,recovery_creator FROM api_tokens""")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_tokens'").fetchone():
            db.execute("DELETE FROM service_tokens")
        db.execute("INSERT INTO account_import_receipts(id) VALUES(?)",(group,))


def committed(group):
    # A missing or inaccessible store after the commit decision is ambiguous.
    # Do not create a replacement database or discard file recovery evidence.
    path = account_db_path()
    if path.is_symlink():
        raise OSError("Operator state unavailable")
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro",uri=True)) as db:
        return bool(db.execute("SELECT 1 FROM account_import_receipts WHERE id=?",(group,)).fetchone())


def ensure_services():
    from services.service_identities import ensure_service_token
    for name in ("assistant", "gateway"):
        ensure_service_token(name)
