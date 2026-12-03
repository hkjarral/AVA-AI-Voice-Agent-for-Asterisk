"""Resolve a signed channel message to the linked account and current audience."""
from dataclasses import dataclass
import hashlib
import time

from services import chat_links
from services.accounts import _account
from services.principal import Principal

_now = time.time
PER_ACCOUNT = 20
PER_CHANNEL = 120
PER_GROUP = 30
# A group's audience is the ceiling for everyone in it. An unlinked member gets exactly this.
CEILINGS = {"counts": frozenset({"calls.read", "config.read"}), "call_content": frozenset({"calls.read", "calls.content"})}
COUNT_TOOLS = frozenset({"self_description","call_stats", "list_active_calls", "system_health", "pbx_trunk_status", "pbx_extension_status", "pbx_live_calls", "pbx_diagnose",
                         # ava_read serves a counts audience only resources that declare it.
                         "discover", "ava_read"})


@dataclass(frozen=True)
class ChatPrincipal(Principal):
    channel: str = ""
    external_id: str = ""
    group_id: str | None = None
    audience: str = ""
    link_id: str = ""
    account_version: int = 0
    generation: int = 0
    installation_binding: str = ""
    access_version: str = ""
    reply_mode: str = ""


def group_key(channel, group_id):
    """A stable, non-reversible name for a group in quotas and limits; never the native ID."""
    return "group:" + hashlib.sha256(f"{channel}\0{group_id}".encode()).hexdigest()[:24]


def resolve(channel, external_id, group_id=None, *, record_use=False, generation, installation_binding, guest=False):
    if not chat_links._identity(channel, external_id):
        return None
    if group_id is not None and not chat_links._identity(channel, group_id):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        return _resolve(db, store, channel, external_id, group_id, generation, installation_binding, record_use, guest=guest)


def _resolve(db, store, channel, external_id, group_id, generation, installation_binding, record_use=False, *, guest=False):
    """Only the signed message path asks for a group guest; every other caller gets a person or None."""
    if not chat_links.active(db, channel, generation=generation, installation_binding=installation_binding):
        return None
    audience, reply_mode = "direct", ""
    if group_id is not None:
        group = db.execute("SELECT audience,state,reply_mode FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                           (channel, group_id, installation_binding)).fetchone()
        if (not group or group["audience"] not in chat_links.AUDIENCES or group["state"] != "active"
                or chat_links.paused(db)):
            return None
        audience, reply_mode = group["audience"], group["reply_mode"]
    link = db.execute("SELECT id,account_id FROM chat_links WHERE channel=? AND external_id=? AND installation_binding=?",
                      (channel, external_id, installation_binding)).fetchone()
    if not link and guest and group_id is not None:
        return ChatPrincipal("group_guest", group_key(channel, group_id), "group", CEILINGS[audience], False, None,
                             channel, external_id, group_id, audience, "", 0, generation, installation_binding, "", reply_mode)
    if not link or not chat_links._enabled(db, link["account_id"]):
        return None
    account = _account(store._named(db, link["account_id"]))
    if record_use:
        db.execute("UPDATE chat_links SET last_used_at=? WHERE id=?", (_now(), link["id"]))
    person = Principal("user", account.id, account.username, account.capabilities, account.role == "admin")
    caps = person.capabilities
    if audience == "counts":
        caps = caps & {"calls.read","config.read"}
    elif audience == "call_content":
        caps = caps & {"calls.read", "calls.content"}
    return ChatPrincipal("service", "gateway", "gateway", caps, False, person, channel, external_id,
                         group_id, audience, link["id"], account.token_version, generation, installation_binding,account.edit_version,
                         reply_mode)


def is_guest(principal):
    return getattr(principal, "kind", None) == "group_guest"


def current(principal):
    return resolve(principal.channel, principal.external_id, principal.group_id, generation=principal.generation,
                   installation_binding=principal.installation_binding, guest=is_guest(principal)) == principal


def current_in(db, store, principal):
    """True while the principal still matches what Core would resolve now for the same chat.

    "Current" means: the chat app's installation (binding and generation) is still active, the link still exists
    for this account, the account is enabled, and its role, grants, token version and edit version, the chat's
    audience and reply mode are unchanged. A relink makes a new link with a new id, so the old principal is no
    longer current, while the new link's principal is: an administrator's grants follow the account, not the link.
    """
    return _resolve(db, store, principal.channel, principal.external_id, principal.group_id,
                    principal.generation, principal.installation_binding, guest=is_guest(principal)) == principal


def admit(account_id, channel, group=None):
    """Per person, per channel and, in a group, one budget shared by every member of that group."""
    now = _now()
    with chat_links._store().transaction() as db:
        db.execute("DELETE FROM chat_request_usage WHERE at<=?", (now - 600,))
        by_account, by_channel, by_group = db.execute(
            "SELECT count(CASE WHEN account_id=? THEN 1 END),"
            "count(CASE WHEN channel=? THEN 1 END),"
            "count(CASE WHEN account_id=? THEN 1 END) FROM chat_request_usage",
            (account_id, channel, group)).fetchone()
        if ((account_id is not None and by_account >= PER_ACCOUNT) or by_channel >= PER_CHANNEL
                or (group is not None and by_group >= PER_GROUP)):
            return False
        # A linked member's request already counts for the channel under the person.
        for key, scope in ((account_id, channel), (group, "" if account_id is not None else channel)):
            if key is not None:
                db.execute("INSERT INTO chat_request_usage(account_id,channel,at) VALUES(?,?,?)", (key, scope, now))
        return True
