"""Core-owned links between named operator accounts and channel identities."""
from contextlib import closing
import hashlib
import json
import re
import secrets
import time

from services.accounts import AccountStore, _legacy
from services.admin_state import AdminStateError, validate_admin_state

_now = time.time
CHANNELS = {"telegram", "slack", "whatsapp"}
MAX_ACTIVE_CODES = 5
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


def active(db, channel, *, generation=None, installation_binding=None):
    row = db.execute("SELECT * FROM active_chat_installations WHERE channel=?", (channel,)).fetchone()
    if row is None or (generation is not None and row["generation"] != generation):
        return None
    if installation_binding is not None and row["binding"] != installation_binding:
        return None
    return row


def bind_verified(db, channel, identity, generation):
    prior = db.execute("SELECT * FROM chat_installations WHERE channel=?", (channel,)).fetchone()
    if prior and prior["identity"] == identity:
        binding = prior["binding"]
        db.execute("UPDATE chat_installations SET generation=? WHERE channel=?", (generation,channel))
    else:
        binding = secrets.token_hex(16)
        epoch = prior["epoch"] + 1 if prior else 1
        for table in ("chat_link_codes", "chat_links", "chat_groups", "bot_exchange_receipts"):
            db.execute(f"DELETE FROM {table} WHERE channel=?", (channel,))
        if prior:
            db.execute("DELETE FROM bot_exchange_counts WHERE installation_binding=?", (prior["binding"],))
            db.execute("DELETE FROM bot_exchange_daily WHERE installation_binding=?", (prior["binding"],))
        db.execute("INSERT OR REPLACE INTO chat_installations(channel,identity,binding,generation,epoch) "
                   "VALUES(?,?,?,?,?)", (channel,identity,binding,generation,epoch))
    return binding


def _expected_link_id(code):
    # Public correlation for the browser; the separate redemption digest stays private.
    return hashlib.sha256(b"ava-chat-link-id-v1\x00" + code.encode()).hexdigest()[:32]


def issue(owner, channel):
    if channel not in CHANNELS:
        raise Refused()
    now = _now()
    with _store().transaction() as db:
        account = _enabled(db, owner)
        install = active(db, channel)
        if account is None or install is None:
            raise Refused()
        db.execute("DELETE FROM chat_link_codes WHERE expires<=?", (now,))
        count = db.execute("SELECT COUNT(*) FROM chat_link_codes WHERE account_id=?", (owner,)).fetchone()[0]
        if count >= MAX_ACTIVE_CODES:
            raise RateLimited()
        value = "avl_" + secrets.token_urlsafe(16)
        expires = now + 600
        db.execute("""INSERT INTO chat_link_codes(digest,account_id,auth_version,channel,expires,installation_binding)
                      VALUES(?,?,?,?,?,?)""", (hashlib.sha256(value.encode()).digest(), owner,
                                             account["token_version"], channel, expires, install["binding"]))
        result = {"code": value, "expires_at": expires, "expected_link_id": _expected_link_id(value)}
        if channel == "telegram":
            username = db.execute("SELECT telegram_username FROM bot_install WHERE id=1").fetchone()[0]
            if username:
                result["start_url"] = f"https://t.me/{username}?start={value}"
    return result


def redeem(channel, external_id, code, *, generation, installation_binding):
    if not _identity(channel, external_id) or not isinstance(code, str) or not re.fullmatch(r"avl_[A-Za-z0-9_-]{22}", code):
        return False
    now = _now()
    digest = hashlib.sha256(code.encode()).digest()
    with _store().transaction() as db:
        if not active(db, channel, generation=generation, installation_binding=installation_binding):
            return False
        row = db.execute("""SELECT * FROM chat_link_codes WHERE digest=? AND channel=?
                            AND installation_binding=? AND consumed=0 AND expires>?""", (digest, channel, installation_binding, now)).fetchone()
        if row is None:
            return False
        account = _enabled(db, row["account_id"])
        if account is None or row["auth_version"] != account["token_version"]:
            return False
        db.execute("UPDATE chat_link_codes SET consumed=1 WHERE digest=?", (digest,))
        link_id = _expected_link_id(code)
        inserted = db.execute("""INSERT INTO chat_links(id,account_id,channel,external_id,linked_at,installation_binding)
                                 VALUES(?,?,?,?,?,?) ON CONFLICT(channel,external_id) DO NOTHING""",
                              (link_id, account["id"], channel, external_id, now, installation_binding))
        if inserted.rowcount == 0:
            return False

        from services.chat_call_feed import add_default

        add_default(db, link_id, account["id"], now)
        return True


def _link_readiness(db, owner):
    if not _enabled(db, owner):
        raise Refused()
    now = _now()
    count = db.execute("SELECT count(*) FROM chat_link_codes WHERE account_id=? AND expires>?",
                       (owner, now)).fetchone()[0]
    states = {channel: "waiting" for channel in CHANNELS}
    from services.bot_control import API_VERSION
    observations = db.execute("""
        SELECT channel, health, last_seen_at, (SELECT api_version FROM bot_install WHERE id=1) FROM active_chat_installations
        JOIN (
            SELECT 'telegram' AS channel, health, last_seen_at FROM bot_install
            UNION ALL SELECT channel, health, last_seen_at FROM chat_channel_settings
        ) AS reports USING(channel)
    """)
    for channel, health, last_seen, version in observations:
        states[channel] = "not_ready"
        if version != API_VERSION or not last_seen or not 0 <= now - last_seen <= 60:
            continue
        try:
            report = json.loads(health or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(report, dict) or report.get("state") != "ready":
            continue
        if report.get("license_state") == "lapsed" or report.get("last_error") == "invalid_license":
            states[channel] = "paused"
        elif report.get("license_state") in {"trial", "licensed", "grace"}:
            states[channel] = "limited" if count >= MAX_ACTIVE_CODES else "ready"
    return states


def list_links(owner=None, *, include_readiness=False):
    with closing(_store()._connect()) as db:
        db.execute("BEGIN")
        sql = "SELECT id,account_id,channel,external_id,linked_at,last_used_at FROM chat_links "
        sql += "WHERE installation_binding IN (SELECT binding FROM active_chat_installations)"
        params = ()
        if owner is not None:
            sql += " AND account_id=?"
            params = (owner,)
        from services.chat_subscriptions import report_capabilities
        capabilities = report_capabilities(db)
        links = [{**dict(row), "report":capabilities[row["channel"]]}
                 for row in db.execute(sql + " ORDER BY channel,linked_at,id", params)]
        if include_readiness:
            return {"links": links, "readiness": _link_readiness(db, owner)}
        return links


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
        row = db.execute("SELECT account_id FROM chat_links WHERE channel=? AND external_id=? "
                         "AND installation_binding IN (SELECT binding FROM active_chat_installations)",
                         (channel, external_id)).fetchone()
        if row and _enabled(db, row[0]):
            return row[0]
    return None


def allow_group(channel, group_id, *, owner, audience="counts", expected_epoch=None):
    if channel == "whatsapp" or not _identity(channel, group_id) or audience not in AUDIENCES:
        raise Refused()
    with _store().transaction() as db:
        install = active(db, channel)
        if not install or (expected_epoch is not None and install["epoch"] != expected_epoch):
            raise Refused()
        db.execute("""INSERT INTO chat_groups(channel,group_id,audience,added_by,installation_binding) VALUES(?,?,?,?,?)
                      ON CONFLICT(channel,group_id) DO UPDATE SET audience=excluded.audience,added_by=excluded.added_by""",
                   (channel, group_id, audience, owner, install["binding"]))


def groups():
    with closing(_store()._connect()) as db:
        rows = db.execute("""SELECT g.channel,group_id,audience,added_by,i.epoch AS installation_epoch
            FROM chat_groups g JOIN active_chat_installations i ON i.binding=g.installation_binding
            ORDER BY g.channel,group_id""")
        return [dict(row) for row in rows]


def remove_group(channel, group_id, *, expected_epoch=None):
    with _store().transaction() as db:
        install = active(db, channel)
        if not install or (expected_epoch is not None and install["epoch"] != expected_epoch):
            return False
        return db.execute("DELETE FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                          (channel, group_id, install["binding"])).rowcount == 1
