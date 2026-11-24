"""Core-owned links between named operator accounts and channel identities."""
from contextlib import closing
import hashlib
import re
import secrets
import time
import uuid

from services.accounts import AccountStore, _legacy
from services.admin_state import AdminStateError, validate_admin_state

_now = time.time
CHANNELS = {"telegram", "slack", "whatsapp"}
AUDIENCES = {"counts", "call_content"}


class Refused(Exception):
    pass


class RateLimited(Exception):
    pass


def _store():
    if validate_admin_state() is None:
        raise AdminStateError("Chat linking requires private Admin storage.")
    return AccountStore()


def _identity(channel, external_id):
    return (channel in CHANNELS and isinstance(external_id, str) and
            re.fullmatch(r"[!-~]{1,200}", external_id) is not None)


def _enabled(db, account_id):
    row = db.execute("SELECT id,username_key,token_version FROM accounts WHERE id=? AND disabled=0",
                     (account_id,)).fetchone()
    if row and row["username_key"] not in {name.casefold() for name in _legacy()}:
        return row
    return None


def issue(owner, channel):
    if channel not in CHANNELS:
        raise Refused()
    now = _now()
    with _store().transaction() as db:
        account = _enabled(db, owner)
        if account is None:
            raise Refused()
        db.execute("DELETE FROM chat_link_codes WHERE expires<=?", (now,))
        count = db.execute("SELECT COUNT(*) FROM chat_link_codes WHERE account_id=?", (owner,)).fetchone()[0]
        if count >= 5:
            raise RateLimited()
        value = "avl_" + secrets.token_urlsafe(16)
        expires = now + 600
        db.execute("""INSERT INTO chat_link_codes(digest,account_id,auth_version,channel,expires)
                      VALUES(?,?,?,?,?)""", (hashlib.sha256(value.encode()).digest(), owner,
                                             account["token_version"], channel, expires))
    return {"code": value, "expires_at": expires}


def redeem(channel, external_id, code):
    if not _identity(channel, external_id) or not isinstance(code, str) or not re.fullmatch(r"avl_[A-Za-z0-9_-]{22}", code):
        return False
    now = _now()
    digest = hashlib.sha256(code.encode()).digest()
    with _store().transaction() as db:
        row = db.execute("""SELECT * FROM chat_link_codes WHERE digest=? AND channel=?
                            AND consumed=0 AND expires>?""", (digest, channel, now)).fetchone()
        if row is None:
            return False
        account = _enabled(db, row["account_id"])
        if account is None or row["auth_version"] != account["token_version"]:
            return False
        db.execute("UPDATE chat_link_codes SET consumed=1 WHERE digest=?", (digest,))
        inserted = db.execute("""INSERT INTO chat_links(id,account_id,channel,external_id,linked_at)
                                 VALUES(?,?,?,?,?) ON CONFLICT(channel,external_id) DO NOTHING""",
                              (uuid.uuid4().hex, account["id"], channel, external_id, now))
        return inserted.rowcount == 1


def list_links(owner=None):
    with closing(_store()._connect()) as db:
        sql = "SELECT id,account_id,channel,external_id,linked_at,last_used_at FROM chat_links"
        params = ()
        if owner is not None:
            sql += " WHERE account_id=?"
            params = (owner,)
        return [dict(row) for row in db.execute(sql + " ORDER BY channel,linked_at,id", params)]


def remove_link(link_id, *, owner=None):
    with _store().transaction() as db:
        if owner is None:
            result = db.execute("DELETE FROM chat_links WHERE id=?", (link_id,))
        else:
            result = db.execute("DELETE FROM chat_links WHERE id=? AND account_id=?", (link_id, owner))
        return result.rowcount == 1


def resolve_account(channel, external_id):
    if not _identity(channel, external_id):
        return None
    with closing(_store()._connect()) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT account_id FROM chat_links WHERE channel=? AND external_id=?",
                         (channel, external_id)).fetchone()
        if row and _enabled(db, row[0]):
            return row[0]
    return None


def allow_group(channel, group_id, *, owner, audience="counts"):
    if not _identity(channel, group_id) or audience not in AUDIENCES:
        raise Refused()
    with _store().transaction() as db:
        db.execute("""INSERT INTO chat_groups(channel,group_id,audience,added_by) VALUES(?,?,?,?)
                      ON CONFLICT(channel,group_id) DO UPDATE SET audience=excluded.audience,added_by=excluded.added_by""",
                   (channel, group_id, audience, owner))


def groups():
    with closing(_store()._connect()) as db:
        return [dict(row) for row in db.execute("SELECT * FROM chat_groups ORDER BY channel,group_id")]


def remove_group(channel, group_id):
    with _store().transaction() as db:
        return db.execute("DELETE FROM chat_groups WHERE channel=? AND group_id=?", (channel, group_id)).rowcount == 1
