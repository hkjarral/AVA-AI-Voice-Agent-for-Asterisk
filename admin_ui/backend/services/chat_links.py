"""Core-owned links between named operator accounts and channel identities."""
from contextlib import closing
import hashlib
import json
import re
import secrets
import time

from services.accounts import AccountStore, _legacy
from services.account_audit import deliver_after_write, enqueue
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
    store = AccountStore()
    with closing(store._connect()) as db:
        ready = "language_override" in {row[1] for row in db.execute("PRAGMA table_info(chat_links)")}
    if not ready:
        with store.transaction() as db:
            migrate(db)
    return store


def migrate(db):
    """Group states and one-row bot setup state. Idempotent; runs once per store."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(chat_groups)")}
    for column, definition in (("title", "TEXT"), ("state", "TEXT NOT NULL DEFAULT 'active'"),
                               ("reply_mode", "TEXT NOT NULL DEFAULT 'always'")):
        if column not in columns:
            db.execute(f"ALTER TABLE chat_groups ADD COLUMN {column} {definition}")
    db.execute("""CREATE TABLE IF NOT EXISTS bot_setup_state(id INTEGER PRIMARY KEY CHECK(id=1),
        install_error TEXT, last_step INTEGER, completed_at TEXT, telegram_name_sync TEXT,
        groups_paused INTEGER NOT NULL DEFAULT 0)""")
    setup_columns = {row[1] for row in db.execute("PRAGMA table_info(bot_setup_state)")}
    for column in ("install_failure", "telegram_name_sync_error", "telegram_name_sync_not_before",
                   "telegram_name_synced"):
        if column not in setup_columns:
            db.execute(f"ALTER TABLE bot_setup_state ADD COLUMN {column} TEXT")
    db.execute("INSERT OR IGNORE INTO bot_setup_state(id) VALUES(1)")
    link_columns = {row[1] for row in db.execute("PRAGMA table_info(chat_links)")}
    for column in ("detected_language", "language_override"):
        if column not in link_columns:
            db.execute(f"ALTER TABLE chat_links ADD COLUMN {column} TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS bot_onboarding_counts(step INTEGER NOT NULL, outcome TEXT NOT NULL,
        channel TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(step,outcome,channel))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_slack_identity(id INTEGER PRIMARY KEY CHECK(id=1),
        team_id TEXT, app_id TEXT, bot_user_id TEXT, mismatch INTEGER NOT NULL DEFAULT 0)""")
    db.execute("INSERT OR IGNORE INTO chat_slack_identity(id) VALUES(1)")


def setup_state(db):
    return db.execute("SELECT * FROM bot_setup_state WHERE id=1").fetchone()


def set_setup_state(**values):
    with _store().transaction() as db:
        for column, value in values.items():
            db.execute(f"UPDATE bot_setup_state SET {column}=? WHERE id=1", (value,))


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
        if version != API_VERSION:
            continue
        try:
            report = json.loads(health or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(report, dict) or report.get("state") != "ready":
            continue
        observed = report.get("_reported_at", last_seen)
        if type(observed) not in (int, float) or not 0 <= now - observed <= 60:
            continue
        if report.get("license_state") == "lapsed" or report.get("last_error") == "invalid_license":
            states[channel] = "paused"
        elif report.get("license_state") in {"trial", "licensed", "grace"}:
            states[channel] = "limited" if count >= MAX_ACTIVE_CODES else "ready"
    return states


_FEED = ("level", "quiet_start", "quiet_end", "digest_at", "announce_answered", "card_fields", "separate_live_messages")


def _feed(row):
    from services.chat_call_feed import card_fields

    return {**{k: row[k] for k in _FEED}, "announce_answered": bool(row["announce_answered"]),
            "card_fields": list(card_fields(row["card_fields"])),
            "separate_live_messages": bool(row["separate_live_messages"])}


def list_links(owner=None, *, include_readiness=False):
    profile = _profile()
    with closing(_store()._connect()) as db:
        db.execute("BEGIN")
        sql = """SELECT l.id,l.account_id,l.channel,l.external_id,l.linked_at,l.last_used_at,l.detected_language,
            l.language_override,f.level,f.quiet_start,f.quiet_end,f.digest_at,
            f.announce_answered,f.card_fields,f.separate_live_messages
            FROM chat_links l LEFT JOIN chat_call_feed f ON f.link_id=l.id """
        sql += "WHERE l.installation_binding IN (SELECT binding FROM active_chat_installations)"
        params = ()
        if owner is not None:
            sql += " AND l.account_id=?"
            params = (owner,)
        from services.chat_subscriptions import report_capabilities
        capabilities = report_capabilities(db)
        links = [{**{k: row[k] for k in row.keys() if k not in _FEED}, "report":capabilities[row["channel"]],
                  "effective_language": _effective(profile, row),
                  "feed": _feed(row) if row["level"] is not None else None}
                 for row in db.execute(sql + " ORDER BY l.channel,l.linked_at,l.id", params)]
        if include_readiness:
            return {"links": links, "readiness": _link_readiness(db, owner)}
        return links


def _profile():
    from services import business_profile
    return business_profile.for_assistant()


def _effective(profile, row):
    from services import business_profile
    return business_profile.effective_language(profile, override=row["language_override"], detected=row["detected_language"])


def observe_language(channel, external_id, language, *, installation_binding):
    """The chat app's language for a linked sender; the latest value seen wins."""
    if language is None or not _identity(channel, external_id):
        return
    with _store().transaction() as db:
        db.execute("""UPDATE chat_links SET detected_language=? WHERE channel=? AND external_id=?
                      AND installation_binding=? AND detected_language IS NOT ?""",
                   (language.lower(), channel, external_id, installation_binding, language.lower()))


def set_language(owner, channel, language):
    """The caller's own link on a channel; None returns it to Auto."""
    store = _store()
    with store.transaction() as db:
        row = db.execute("""SELECT l.id,l.language_override FROM chat_links l
            JOIN active_chat_installations i ON i.channel=l.channel AND i.binding=l.installation_binding
            WHERE l.account_id=? AND l.channel=? ORDER BY l.linked_at LIMIT 1""", (owner, channel)).fetchone()
        if row is None:
            return None
        if row["language_override"] != language:
            db.execute("UPDATE chat_links SET language_override=? WHERE id=?", (language, row["id"]))
            enqueue(db, actor=owner, target="ava_bot", summary="Reply language changed",
                    changes=[{"path": "language_override", "before": row["language_override"] or "auto",
                              "after": language or "auto"}])
        link_id = row["id"]
    deliver_after_write(store)
    return next(link for link in list_links(owner) if link["id"] == link_id)


def reply_language(principal):
    """The language model-written replies follow for this chat."""
    from services import business_profile
    profile = _profile()
    if principal.group_id is not None or not principal.link_id:
        return business_profile.default_language(profile)
    with closing(_store()._connect()) as db:
        row = db.execute("SELECT detected_language,language_override FROM chat_links WHERE id=?",
                         (principal.link_id,)).fetchone()
    return _effective(profile, row) if row else business_profile.default_language(profile)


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


REPLY_MODES = {"always", "addressed"}
PENDING_REPLY = "Ask an AVA admin to allow this group."


_GROUP_ROWS = """SELECT g.channel,g.group_id,g.title,g.audience,g.state,g.reply_mode,
    u.username AS added_by_name,i.epoch AS installation_epoch
    FROM chat_groups g JOIN active_chat_installations i ON i.binding=g.installation_binding
    LEFT JOIN accounts u ON u.id=g.added_by"""


def _row(db, channel, group_id):
    return db.execute(_GROUP_ROWS + " WHERE g.channel=? AND g.group_id=?", (channel, group_id)).fetchone()


def _activate(db, install, channel, group_id, owner, audience, title=None):
    db.execute("""INSERT INTO chat_groups(channel,group_id,audience,added_by,installation_binding,title,state)
                  VALUES(?,?,?,?,?,?,'active') ON CONFLICT(channel,group_id) DO UPDATE SET audience=excluded.audience,
                  added_by=excluded.added_by,state='active',title=coalesce(excluded.title,chat_groups.title)""",
               (channel, group_id, audience, owner, install["binding"], title))


def allow_group(channel, group_id, *, owner, audience="counts", expected_epoch=None):
    if not _identity(channel, group_id) or audience not in AUDIENCES:
        raise Refused()
    with _store().transaction() as db:
        install = active(db, channel)
        if not install or (expected_epoch is not None and install["epoch"] != expected_epoch):
            raise Refused()
        _activate(db, install, channel, group_id, owner, audience)


def groups():
    with closing(_store()._connect()) as db:
        rows = db.execute(_GROUP_ROWS + " ORDER BY g.channel,g.group_id")
        return [dict(row) for row in rows]


def allow_pending(channel, group_id, *, owner, audience):
    """An administrator turns a pending group on; an unknown group is unavailable."""
    if audience not in AUDIENCES:
        raise Refused()
    with _store().transaction() as db:
        install = active(db, channel)
        if not install or not _row(db, channel, group_id):
            return None
        _activate(db, install, channel, group_id, owner, audience)
        return dict(_row(db, channel, group_id))


def change_group(channel, group_id, *, audience=None, reply_mode=None):
    if (audience is not None and audience not in AUDIENCES) or (reply_mode is not None and reply_mode not in REPLY_MODES):
        raise Refused()
    with _store().transaction() as db:
        if not active(db, channel) or not _row(db, channel, group_id):
            return None
        if audience is not None:
            db.execute("UPDATE chat_groups SET audience=? WHERE channel=? AND group_id=? AND audience!=?",
                       (audience, channel, group_id, audience))
        if reply_mode is not None:
            db.execute("UPDATE chat_groups SET reply_mode=? WHERE channel=? AND group_id=?", (reply_mode, channel, group_id))
        return dict(_row(db, channel, group_id))


def paused(db):
    return bool(setup_state(db)["groups_paused"])


def set_paused(value, *, actor):
    store = _store()
    with store.transaction() as db:
        before = paused(db)
        if before != value:
            db.execute("UPDATE bot_setup_state SET groups_paused=? WHERE id=1", (int(value),))
            enqueue(db, actor=actor, target="ava_bot", summary="Group replies paused" if value else "Group replies resumed",
                    changes=[{"path": "groups_paused", "before": before, "after": value}])
    deliver_after_write(store)
    return {"paused": value}


def group_joined(channel, group_id, *, title, added_by, generation, installation_binding):
    """Being added by an enabled linked person turns a group on at the counts audience."""
    from services import business_profile

    if not _identity(channel, group_id) or (added_by is not None and not _identity(channel, added_by)):
        raise ValueError("Invalid group")
    store = _store()
    with store.transaction() as db:
        install = active(db, channel, generation=generation, installation_binding=installation_binding)
        if not install:
            return None
        row = _row(db, channel, group_id)
        link = None if added_by is None else db.execute(
            "SELECT account_id FROM chat_links WHERE channel=? AND external_id=? AND installation_binding=?",
            (channel, added_by, installation_binding)).fetchone()
        owner = link["account_id"] if link and _enabled(db, link["account_id"]) else None
        quiet = paused(db)
        if channel == "whatsapp" and json.loads(db.execute(
                "SELECT settings FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()[0]).get("self_mode"):
            # The owner's own number has no auto-activation; groups come from the picker.
            return {"state": "ignored", "reply": None}
        if row and row["state"] == "active":
            if owner:
                return {"state": "active", "reply": None}
            # A lost leave report must not let an unknown person revive a group: an admin re-allows it.
            db.execute("UPDATE chat_groups SET state='pending' WHERE channel=? AND group_id=? AND installation_binding=?",
                       (channel, group_id, installation_binding))
            result = {"state": "pending", "reply": None if quiet else PENDING_REPLY}
        elif owner:
            _activate(db, install, channel, group_id, owner, "counts", title)
            # A title can name a person or carry a number. History records only the event.
            enqueue(db, actor=owner, target="ava_bot", summary="Group activated",
                    changes=[{"path": "groups", "before": "not active", "after": "active"}])
            result = {"state": "active", "reply": None if quiet else business_profile.current_greeting(channel)}
        elif row:
            return {"state": "pending", "reply": None}
        else:
            # Pending rows never answer; they make the admin request a one-time reply.
            db.execute("""INSERT INTO chat_groups(channel,group_id,audience,added_by,installation_binding,title,state)
                          VALUES(?,?,'counts','',?,?,'pending')""", (channel, group_id, install["binding"], title))
            result = {"state": "pending", "reply": None if quiet else PENDING_REPLY}
    deliver_after_write(store)
    return result


def group_left(channel, group_id, *, generation, installation_binding):
    with _store().transaction() as db:
        if not active(db, channel, generation=generation, installation_binding=installation_binding):
            return None
        db.execute("DELETE FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                   (channel, group_id, installation_binding))
        return {"state": "removed", "reply": None}


def membership_sync(channel, group_ids, *, generation, installation_binding):
    """The bot's current group list after a reconnect: rows for groups it has left are removed."""
    with _store().transaction() as db:
        if not active(db, channel, generation=generation, installation_binding=installation_binding):
            return None
        known = set(group_ids)
        stale = [r[0] for r in db.execute("SELECT group_id FROM chat_groups WHERE channel=? AND installation_binding=?",
                                          (channel, installation_binding)) if r[0] not in known]
        db.executemany("DELETE FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                       [(channel, group_id, installation_binding) for group_id in stale])
        return {"removed": len(stale)}


def remove_group(channel, group_id, *, expected_epoch=None):
    with _store().transaction() as db:
        install = active(db, channel)
        if not install or (expected_epoch is not None and install["epoch"] != expected_epoch):
            return False
        return db.execute("DELETE FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                          (channel, group_id, install["binding"])).rowcount == 1
