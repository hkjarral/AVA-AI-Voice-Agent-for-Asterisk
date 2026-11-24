"""One-time issuance and current authorization of scoped operator API tokens."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import sqlite3
import uuid

from services.account_audit import enqueue, identity
from services.accounts import account_db_path, _account, _legacy_login_enabled, ROLE_CAPABILITIES

SCOPES = ("calls.read", "calls.content", "config.read", "mcp")
_TOKEN = re.compile(r"ava_[A-Za-z0-9_-]{43}")
_FIELDS = "id,name,scopes,created_by,created_at,expires_at,last_used_at,revoked_at,recovery_creator"


@dataclass(frozen=True)
class TokenIdentity:
    id: str
    name: str
    scopes: frozenset[str]


class AlreadyIssued(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _public(row):
    item = dict(row)
    item.pop('recovery_creator',None)
    item['scopes'] = json.loads(item['scopes'])
    return item


def _creator_status(db, row, scopes, legacy):
    if row['created_by'] == 'recovery':
        if not _legacy_login_enabled(legacy.get(row['recovery_creator'])):
            return 'creator disabled'
        capabilities = ROLE_CAPABILITIES['admin']
        creator_is_admin = True
    else:
        account = _account(db.execute('SELECT * FROM accounts WHERE id=?', (row['created_by'],)).fetchone())
        if account is None:
            return 'creator unavailable'
        if account.disabled or any(key.casefold()==account.username.casefold() for key in legacy):
            return 'creator disabled'
        capabilities = account.capabilities
        creator_is_admin = account.role == "admin"
    for scope in scopes:
        if scope == "mcp" and creator_is_admin:
            continue
        if scope not in capabilities:
            return 'creator no longer has ' + scope
    return None


def _legacy_directory():
    import auth
    return auth.read_login_directory()[0]


def list_tokens(store):
    with closing(store._connect()) as db:
        result = []
        legacy = _legacy_directory()
        db.execute('BEGIN')
        for row in db.execute('SELECT ' + _FIELDS + ' FROM api_tokens ORDER BY created_at DESC,id'):
            item = _public(row)
            item['suspended_reason'] = _creator_status(db, row, item['scopes'], legacy)
            result.append(item)
        return result


def issue(store, *, name, scopes, expires_at, actor, creator_id, request_id=None):
    name = name.strip()
    grants = sorted(set(scopes))
    now = _now()
    if not name or len(name) > 128 or _TOKEN.search(name):
        raise ValueError("Enter a token name")
    if not grants or not set(grants).issubset(SCOPES):
        raise ValueError("Select a supported read scope")
    if expires_at is not None and (expires_at.tzinfo is None or expires_at <= now):
        raise ValueError("Choose a future expiry with a timezone")
    token = "ava_" + secrets.token_urlsafe(32)
    ident = uuid.uuid4().hex
    with store.transaction() as db:
        if request_id is not None and db.execute(
            """SELECT 1 FROM api_tokens WHERE created_by=?1 AND issuance_id=?2
               UNION ALL SELECT 1 FROM account_import_issuance WHERE created_by=?1 AND issuance_id=?2""",
            (creator_id, str(request_id))
        ).fetchone():
            raise AlreadyIssued("This token was already issued. Revoke it if you did not receive it.")
        db.execute("""INSERT INTO api_tokens(id,name,token_hash,scopes,created_by,created_at,expires_at,issuance_id,recovery_creator)
                      VALUES(?,?,?,?,?,?,?,?,?)""", (ident,name,hashlib.sha256(token.encode("ascii")).hexdigest(),
                    json.dumps(grants),creator_id,_utc(now),_utc(expires_at) if expires_at else None,
                    str(request_id) if request_id else None, identity(actor)[0] if creator_id=="recovery" else None))
        enqueue(db,actor=actor,target="api_token:"+ident,summary="API token issued",
                changes=[{"path":"scopes","before":{"missing":True},"after":grants}])
        row=db.execute("SELECT "+_FIELDS+" FROM api_tokens WHERE id=?",(ident,)).fetchone()
    return {**_public(row),"token":token}


def revoke(store, ident, actor):
    with store.transaction() as db:
        row=db.execute("SELECT revoked_at FROM api_tokens WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise KeyError
        if row["revoked_at"] is None:
            db.execute("UPDATE api_tokens SET revoked_at=? WHERE id=?", (_utc(_now()),ident))
            enqueue(db,actor=actor,target="api_token:"+ident,summary="API token revoked",
                    changes=[{"path":"revoked","before":False,"after":True}])


def verify_token(text):
    """Return only the identity and scopes that remain valid at this request."""
    if not isinstance(text, str) or not _TOKEN.fullmatch(text):
        return None
    path = account_db_path()
    if path.is_symlink() or not path.is_file():
        return None
    query = """SELECT id,name,scopes,last_used_at,created_by,recovery_creator FROM api_tokens WHERE token_hash=? AND revoked_at IS NULL
               AND (expires_at IS NULL OR expires_at>?)"""
    now=_now()
    arguments=(hashlib.sha256(text.encode("ascii")).hexdigest(),_utc(now))
    threshold=_utc(now-timedelta(minutes=1))
    try:
        # mode=rw prevents an unauthenticated request from creating or migrating
        # the accounts database. Ordinary recent uses need only a SELECT.
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row
            row=db.execute(query,arguments).fetchone()
            if row is None:
                return None
            scopes = json.loads(row['scopes'])
            if not isinstance(scopes,list) or not scopes or any(scope not in SCOPES for scope in scopes):
                return None
            if _creator_status(db, row, scopes, _legacy_directory()):
                return None
            if row["last_used_at"] is None or row["last_used_at"]<=threshold:
                with db:
                    db.execute("""UPDATE api_tokens SET last_used_at=? WHERE id=? AND revoked_at IS NULL
                                  AND (expires_at IS NULL OR expires_at>?) AND (last_used_at IS NULL OR last_used_at<=?)""",
                               (_utc(now),row["id"],_utc(now),threshold))
                    row=db.execute(query,arguments).fetchone()
                    if row is None or _creator_status(db,row,scopes,_legacy_directory()):
                        return None
            return TokenIdentity(row['id'],row['name'],frozenset(scopes))
    except (sqlite3.Error, ValueError, TypeError):
        return None
    return None
