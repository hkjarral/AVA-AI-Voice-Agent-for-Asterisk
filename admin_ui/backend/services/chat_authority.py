"""Resolve a signed channel message to the linked account and current audience."""
from dataclasses import dataclass
import time

from services import chat_links
from services.accounts import _account
from services.principal import Principal

_now = time.time
PER_ACCOUNT = 20
PER_CHANNEL = 120
COUNT_TOOLS = frozenset({"call_stats", "list_active_calls", "system_health", "pbx_trunk_status", "pbx_extension_status", "pbx_live_calls", "pbx_diagnose"})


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


def resolve(channel, external_id, group_id=None, *, record_use=False, generation, installation_binding):
    if not chat_links._identity(channel, external_id):
        return None
    if group_id is not None and not chat_links._identity(channel, group_id):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        return _resolve(db, store, channel, external_id, group_id, generation, installation_binding, record_use)


def _resolve(db, store, channel, external_id, group_id, generation, installation_binding, record_use=False):
    if not chat_links.active(db, channel, generation=generation, installation_binding=installation_binding):
        return None
    link = db.execute("SELECT id,account_id FROM chat_links WHERE channel=? AND external_id=? AND installation_binding=?",
                      (channel, external_id, installation_binding)).fetchone()
    if not link or not chat_links._enabled(db, link["account_id"]):
        return None
    account = _account(store._named(db, link["account_id"]))
    audience = "direct"
    if group_id is not None:
        group = db.execute("SELECT audience FROM chat_groups WHERE channel=? AND group_id=? AND installation_binding=?",
                           (channel, group_id, installation_binding)).fetchone()
        if not group or group["audience"] not in chat_links.AUDIENCES:
            return None
        audience = group["audience"]
    if record_use:
        db.execute("UPDATE chat_links SET last_used_at=? WHERE id=?", (_now(), link["id"]))
    person = Principal("user", account.id, account.username, account.capabilities, account.role == "admin")
    caps = person.capabilities
    if audience == "counts":
        caps = caps & {"calls.read","config.read"}
    elif audience == "call_content":
        caps = caps & {"calls.read", "calls.content"}
    return ChatPrincipal("service", "gateway", "gateway", caps, False, person, channel, external_id,
                         group_id, audience, link["id"], account.token_version, generation, installation_binding,account.edit_version)


def current(principal):
    return resolve(principal.channel, principal.external_id, principal.group_id, generation=principal.generation,
                   installation_binding=principal.installation_binding) == principal


def current_in(db, store, principal):
    return _resolve(db, store, principal.channel, principal.external_id, principal.group_id,
                    principal.generation, principal.installation_binding) == principal


def admit(account_id, channel):
    now = _now()
    with chat_links._store().transaction() as db:
        db.execute("DELETE FROM chat_request_usage WHERE at<=?", (now - 600,))
        by_account, by_channel = db.execute(
            "SELECT count(CASE WHEN account_id=? THEN 1 END),count(CASE WHEN channel=? THEN 1 END) FROM chat_request_usage",
            (account_id, channel)).fetchone()
        if by_account >= PER_ACCOUNT or by_channel >= PER_CHANNEL:
            return False
        db.execute("INSERT INTO chat_request_usage(account_id,channel,at) VALUES(?,?,?)",(account_id,channel,now))
        return True
