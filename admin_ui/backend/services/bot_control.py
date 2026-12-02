"""Private bot settings, public status and fixed commands for the paired service."""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from services import chat_authority, chat_links
from services.admin_state import AdminStateError, configured_state_dir, validate_admin_state
from services.accounts import account_db_path
from services.account_audit import deliver_after_write, enqueue
from src import __version__

API_VERSION = 2
_now = time.time
Install = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Count = Annotated[int, Field(ge=0, le=2**31-1)]


class Stale(ValueError):
    pass


class Mismatch(Stale):
    """A Slack connection names another app, workspace or bot user than the saved identity."""


class PackageUnavailable(Exception):
    """The optional installer failed: its exit code (None when the helper never ran) and a safe output tail."""

    def __init__(self, code=None, detail=""):
        super().__init__()
        self.code, self.detail = code, detail


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Settings(Strict):
    expected: Count
    enabled: bool | None = None
    reconnect: bool = False
    telegram_token: str | None = Field(None, pattern=r"^[0-9]{5,16}:[A-Za-z0-9_-]{20,128}$")
    license_key: str | None = Field(None, min_length=1, max_length=4096, pattern=r"^[!-~]+$")


class Handshake(Strict):
    supported_channels: list[Literal["slack","telegram","whatsapp"]] | None = Field(None, min_length=1, max_length=3)
    op: Literal["handshake"]
    api_version: Count


class Active(Strict):
    api_version: Count
    generation: Count
    install_id: Install
    channel: Literal["telegram","slack","whatsapp"]


class Connected(Active):
    channel: Literal["telegram"]
    bot_id: str = Field(pattern=r"^[1-9][0-9]{0,15}$")
    bot_username: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{1,28}[bB][oO][tT]$")
    op: Literal["connected"]


class SlackConnected(Active):
    op: Literal["connected"]
    channel: Literal["slack"]
    team_id: str = Field(pattern=r"^T[A-Z0-9]{2,40}$")
    app_id: str = Field(pattern=r"^A[A-Z0-9]{2,40}$")
    bot_user_id: str = Field(pattern=r"^U[A-Z0-9]{2,40}$")
    proactive: bool = False


class EvolutionConnected(Active):
    op: Literal["connected"]
    channel: Literal["whatsapp"]
    origin: str = Field(min_length=1, max_length=512)
    instance: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    instance_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    mode: Literal["WHATSAPP-BAILEYS","WHATSAPP-BUSINESS"]
    sending_number: str = Field(pattern=r"^[1-9][0-9]{1,19}$")
    evidence: Literal["linked_device_open","inbound_customer"]


class Health(Active):
    boot_id: str | None = Field(None,pattern=r"^[a-f0-9]{32}$")
    qr_png: str | None = Field(None, max_length=120 * 1024)
    op: Literal["health"]
    state: Literal["stopped","connecting","ready","degraded","reconnecting"]
    last_error: Literal["connection_failed","disconnect_failed","handler_failed","invalid_license","delivery_failed"] | None
    count: Count
    license_state: Literal["idle","trial","licensed","grace","lapsed"]
    days_remaining: Annotated[int,Field(ge=0,le=100_000)]
    warn: bool


class GroupScope(Strict):
    api_version: Count | None = None
    install_id: Install | None = None
    channel: Literal["telegram","slack","whatsapp"]
    generation: Count
    installation_binding: Install


class GroupEvent(GroupScope):
    group_id: str = Field(pattern=r"^[!-~]{1,200}$")


class GroupJoined(GroupEvent):
    op: Literal["group_joined"]
    title: str | None = Field(None, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$")
    added_by_external_id: str | None = Field(None, pattern=r"^[!-~]{1,200}$")


class GroupLeft(GroupEvent):
    op: Literal["group_left"]


class MembershipSync(GroupScope):
    op: Literal["membership_sync"]
    groups: list[Annotated[str, Field(pattern=r"^[!-~]{1,200}$")]] = Field(max_length=10_000)


Connection = Annotated[Connected | SlackConnected | EvolutionConnected, Field(discriminator="channel")]
_COMMAND = TypeAdapter(Annotated[Handshake | Connection | Health | GroupJoined | GroupLeft | MembershipSync, Field(discriminator="op")])


def _health_before_presence(row):
    """Freeze a legacy Health observation before a non-Health presence write."""
    health = json.loads(row["health"] or "{}")
    if health and "_reported_at" not in health:
        health["_reported_at"] = row["last_seen_at"]
        return json.dumps(health)
    return row["health"]


def _public(row, total, mine, tests, today, install):
    h = json.loads(row["health"] or "{}")
    seen = h.get("_reported_at", row["last_seen_at"])
    state = h.get("state", "stopped")
    if not seen or _now() - seen > 60:
        state = "offline"
    elif row["api_version"] != API_VERSION:
        state = "version_mismatch"
    return {
        "installation_epoch": install["epoch"] if install else None,
        "generation": row["generation"], "enabled": bool(row["enabled"]), "install_id": row["install_id"],
        "core_version": __version__, "api_version": API_VERSION, "telegram_username": row["telegram_username"] if install else None, "telegram_token_set": bool(row["telegram_token"]),
        "license_key_set": bool(row["license_key"]), "first_connected_at": row["first_connected_at"],
        "last_seen_at": seen, "channel_state": state, "last_error": h.get("last_error"),
        "license_state": h.get("license_state"), "days_remaining": h.get("days_remaining"),
        "warn": bool(h.get("warn")), "exchange_count": total, "my_exchange_count": mine, "my_test_exchange_count":tests, "activity_today":today,
    }


def home_progress():
    """Read optional setup progress locally even if the bot is unavailable."""
    try:
        directory = configured_state_dir()
        if directory is None:
            return False, False
        path = account_db_path()
        if directory.is_symlink() or path.is_symlink():
            return None, None
        if not path.is_file():
            return False, False
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=.2)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_install'").fetchone():
                return False, False
            first, enabled, version, last, health = db.execute(
                "SELECT first_connected_at,enabled,api_version,last_seen_at,health FROM bot_install WHERE id=1"
            ).fetchone()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='optional_migrations'").fetchone():
                latest=db.execute('SELECT kind,state,authoritative FROM optional_migrations ORDER BY epoch DESC LIMIT 1').fetchone()
                if latest and ((latest[0].startswith('remove_') and latest[1]!='failed') or latest[2].startswith('removed:')):
                    return first is not None,False
            native = []
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_channel_settings'").fetchone():
                native = db.execute("""SELECT c.last_seen_at,c.health,i.binding
                    FROM chat_channel_settings c LEFT JOIN active_chat_installations i ON i.channel=c.channel
                    WHERE c.enabled=1""").fetchall()
        ever = first is not None
        if not enabled and not native:
            return ever, False
        observations = ([(last, health, ever and version == API_VERSION)] if enabled else [])
        observations.extend(native)
        uncertain = False
        for seen, report, verified in observations:
            if report:
                seen = json.loads(report).get("_reported_at", seen)
            if not seen or _now() - seen > 60 or not report:
                uncertain = True
            elif verified and json.loads(report)["state"] == "ready":
                return ever, True
        return ever, None if uncertain else False
    except (AdminStateError, OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return None, None


def public(account_id=None):
    from api.calls import _get_server_timezone
    from services import chat_channels
    now = datetime.now(timezone.utc)
    midnight = now.astimezone(_get_server_timezone()).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    with closing(chat_links._store()._connect()) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
        install = chat_links.active(db, "telegram")
        total,mine,tests = db.execute("SELECT coalesce(sum(delivered),0),coalesce(sum(CASE WHEN account_id=? "
                                "THEN delivered END),0), coalesce(sum(CASE WHEN account_id=? THEN tests_delivered END),0) "
                                "FROM bot_exchange_counts WHERE installation_binding=?",
                                (account_id,account_id,install["binding"] if install else None)).fetchone()
        today = db.execute("SELECT count(*) FROM assistant_actions WHERE at>=? AND at<=?",
                           (midnight.astimezone(timezone.utc).isoformat(),now.isoformat())).fetchone()[0]
        channels = chat_channels.public(db)
        setup = chat_links.setup_state(db)
        from services import bot_removal
        removal = bot_removal.state(db)
    projected=_public(row, total, mine, tests, today, install)
    if removal:
        projected['channel_state']='stopped'
        channels={name:{**value,'channel_state':'stopped'} for name,value in channels.items()}
    return {**projected, "channels":channels,
            **({'removal':removal} if removal else {}),
            "telegram_name_sync": setup["telegram_name_sync"],
            "telegram_name_sync_error": setup["telegram_name_sync_error"], "groups_paused": bool(setup["groups_paused"])}


_LICENSE = {"idle": "awaiting", "trial": "trial", "licensed": "licensed", "grace": "grace", "lapsed": "expired"}


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts is not None else None


def summary(*, verifier_started_ns=0):
    """UTC-day counts and status for the AVA Bot page, without chat content or identifiers."""
    from services import chat_approval, chat_approval_settings
    status = public()
    now = _now()
    day = datetime.fromtimestamp(now, timezone.utc).date()
    with closing(chat_links._store()._connect()) as db:
        requests = db.execute("SELECT count(*) FROM assistant_actions WHERE kind='message' AND substr(at,1,10)=?",
                              (day.isoformat(),)).fetchone()[0]
        used = db.execute("SELECT count FROM chat_apply_usage WHERE day=?", (int(now) // 86400,)).fetchone()
        undo = db.execute("SELECT max(expires) FROM chat_decision_cards WHERE action='undo' AND native IS NOT NULL "
                          "AND used=0 AND expires>?", (int(now),)).fetchone()[0]
        approvals_on = chat_approval_settings.enabled(db)
        install = chat_links.active(db, "telegram")
        delivered_today = db.execute("SELECT coalesce(sum(delivered),0) FROM bot_exchange_daily "
                                     "WHERE installation_binding=? AND day=?",
                                     (install["binding"] if install else None, day.isoformat())).fetchone()[0]
        setup = chat_links.setup_state(db)
        package_seen = db.execute("SELECT last_seen_at FROM bot_install WHERE id=1").fetchone()[0]
    views = [("telegram", status)] + list(status["channels"].items())
    channel, view = next(((c, v) for c, v in views if v["installation_epoch"] is not None), (None, None))
    # The service heartbeats before any chat app is set up; that is installed, not missing.
    seen = package_seen
    reporting = seen is not None and now - seen <= 60
    if status.get('removal'):reporting=False
    license_state = _LICENSE.get(status["license_state"], "awaiting")
    expires = None
    if license_state in ("trial", "licensed", "grace") and status["days_remaining"] is not None and status["last_seen_at"]:
        expires = _iso(status["last_seen_at"] + status["days_remaining"] * 86400)
    connection_status = ('installing' if _installing() else 'installed' if reporting else 'not_installed') if view is None else 'online' if view['channel_state']=='ready' else 'offline'
    if status.get('removal'):
        connection_status = 'removing' if status['removal']=='removing' else 'not_installed'
    from services import bot_clock_status
    diagnostic = None if status.get("removal") or not (seen or view) else bot_clock_status.read(
        status["install_id"], now=now, verifier_started_ns=verifier_started_ns)
    clock = signing = None
    if diagnostic is bot_clock_status.UNAVAILABLE:
        connection_status = "not_ready"
    elif diagnostic:
        connection_status = "not_ready"
        if diagnostic["reason"] == "clock_moved_back":
            clock = diagnostic
        else:
            signing = diagnostic
    return {
        "generated_at": _iso(now), "day": day.isoformat(), "day_basis": "UTC",
        "connection": {"channel": channel,
                       **({"signing": signing} if signing else {}),
                       **({"clock": {"reason": clock["reason"], "resume_at": _iso(clock["resume_at"])}} if clock else {}),
                       **({'data_kept':True} if status.get('removal')=='kept' else {}),
                       "status": connection_status,
                       "bot_reporting": reporting,
                       "last_report_at": _iso(view["last_seen_at"]) if view else None,
                       "install_error": setup["install_error"],
                       "install_error_detail": install_reading(json.loads(setup["install_failure"] or "null"))
                       if setup["install_error"] == "failed" else None},
        "agent": agent_summary(),
        "onboarding": {"last_step": setup["last_step"], "completed_at": setup["completed_at"]},
        # Delivered replies are counted without a timestamp, and inbound requests are pruned after ten minutes.
        "today": {"requests": requests, "replies_delivered": None},
        "lifetime": {"requests": None, "replies_delivered": status["exchange_count"]},
        # Same delivery acknowledgements as the lifetime count, for the current installation and UTC day.
        "replies_delivered_today": delivered_today,
        "approvals": {"enabled": approvals_on, "used_today": used[0] if used else 0, "limit": chat_approval.DAILY_APPLIES,
                      "undo_available": undo is not None, "undo_expires_at": _iso(undo)},
        "license": {"state": license_state, "expires_at": expires},
    }


class Onboarding(Strict):
    step: Annotated[int, Field(ge=1, le=5)]
    outcome: Literal["entered", "completed", "abandoned", "error"]
    channel: Literal["telegram", "slack", "whatsapp"] | None = None


def record_onboarding(body):
    """Counters only: no account, time per event or chat detail."""
    with chat_links._store().transaction() as db:
        db.execute("""INSERT INTO bot_onboarding_counts VALUES(?,?,?,1) ON CONFLICT(step,outcome,channel)
                      DO UPDATE SET count=min(count+1,2147483647)""", (body.step, body.outcome, body.channel or ""))
        if body.outcome in ("entered", "completed"):
            db.execute("UPDATE bot_setup_state SET last_step=? WHERE id=1", (body.step,))
        if body.step == 5 and body.outcome == "completed":
            db.execute("UPDATE bot_setup_state SET completed_at=coalesce(completed_at,?) WHERE id=1", (_iso(_now()),))


def configure(payload, *, actor, account_id=None):
    body = Settings.model_validate(payload)
    store = chat_links._store()
    with store.transaction() as db:
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
        from services import bot_removal
        if bot_removal.state(db)=='removing':raise Stale
        if body.expected != row["generation"]:
            raise Stale
        enabled = body.enabled if body.enabled is not None else bool(row["enabled"])
        token = body.telegram_token if "telegram_token" in body.model_fields_set else row["telegram_token"]
        key = body.license_key if "license_key" in body.model_fields_set else row["license_key"]
        if enabled and not token:
            raise ValueError("A Telegram token is required.")
        changes = []
        if body.reconnect:
            if not enabled or not row["enabled"] or body.model_fields_set != {"expected","reconnect"}:
                raise ValueError("Reconnect an enabled channel separately.")
            changes.append({"path":"connection","before":"configured","after":"reconnect requested"})
        if bool(row["enabled"]) != enabled:
            changes.append({"path":"enabled","before":bool(row["enabled"]),"after":enabled})
        for field, value in [("telegram_token",token),("license_key",key)]:
            if row[field] != value:
                changes.append({"path":field,"before":{"secret":True},"after":{"secret":True}})
        if changes:
            db.execute("UPDATE bot_install SET generation=generation+1,enabled=?,telegram_token=?,telegram_username=?,license_key=?,health=NULL WHERE id=1",
                       (int(enabled), token, row["telegram_username"] if token == row["telegram_token"] and enabled else None, key))
            enqueue(db,actor=actor,target="ava_bot",summary="Updated AVA Bot settings",changes=changes)
    deliver_after_write(store)
    return public(account_id)


def control(payload, *, verified_order_ns=None):
    cmd = _COMMAND.validate_python(payload)
    if isinstance(cmd, GroupScope):
        return _group_event(cmd)
    try:
        return _control(cmd, verified_order_ns=verified_order_ns)
    except Mismatch:
        # The refused connection rolls back; the mismatch itself stays visible to the administrator.
        with chat_links._store().transaction() as db:
            db.execute("UPDATE chat_slack_identity SET mismatch=1 WHERE id=1")
        raise


def _group_event(cmd):
    with closing(chat_links._store()._connect()) as db:
        row = db.execute("SELECT install_id FROM bot_install WHERE id=1").fetchone()
    if (cmd.api_version not in (None, API_VERSION)) or cmd.install_id not in (None, row["install_id"]):
        raise Stale
    scope = {"generation": cmd.generation, "installation_binding": cmd.installation_binding}
    if isinstance(cmd, MembershipSync):
        result = chat_links.membership_sync(cmd.channel, cmd.groups, **scope)
    elif isinstance(cmd, GroupJoined):
        result = chat_links.group_joined(cmd.channel, cmd.group_id, title=cmd.title,
                                         added_by=cmd.added_by_external_id, **scope)
    else:
        result = chat_links.group_left(cmd.channel, cmd.group_id, **scope)
    if result is None:
        raise Stale
    return result


def _control(cmd, *, verified_order_ns=None):
    if isinstance(cmd, Handshake):
        from services import business_profile
        bot_name = business_profile.for_assistant().bot_name or "AVA"
    if isinstance(cmd, Handshake) and cmd.api_version == API_VERSION:
        from services.chat_approval import recover

        recover()
    now = int(_now())
    with chat_links._store().transaction() as db:
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
        from services import bot_removal
        removal = bot_removal.state(db)
        db.execute("UPDATE bot_clock SET latest=? WHERE id=1 AND latest<?", (now, now))
        core_time = db.execute("SELECT latest FROM bot_clock WHERE id=1").fetchone()[0]
        if isinstance(cmd, Handshake):
            # Retain the last successful Health observation before separately
            # refreshing package presence. Old stores have no internal timestamp.
            db.execute("UPDATE bot_install SET health=?,api_version=?,last_seen_at=? WHERE id=1",
                       (_health_before_presence(row),cmd.api_version,now))
            compatible = cmd.api_version == API_VERSION
            result = {"compatible":compatible, "api_version":API_VERSION, "core_version":__version__,
                      "install_id":row["install_id"], "generation":row["generation"],"channels":{},
                      "first_connected_at":row["first_connected_at"], "core_time":core_time, "features":["call_boot_id", "operator_alert_buttons_v1", "operator_alert_buttons_v2", "chat_language"]}
            if not compatible:
                return result
            if removal in ('kept','erased'):
                return result
            supported = cmd.supported_channels or ["telegram"]
            if "telegram" in supported and row["enabled"] and row["telegram_token"]:
                result["channels"] = {"telegram":{"token":row["telegram_token"]}}
            if cmd.supported_channels:
                from services import chat_channels
                result["channels"].update(chat_channels.private(db, supported))
            for settings in result["channels"].values():
                settings["bot_name"] = bot_name
            if result["channels"] and row["license_key"]:
                result["license_key"] = row["license_key"]
            return result
        if removal in ('kept','erased') or cmd.api_version != API_VERSION or cmd.install_id != row["install_id"]:
            raise Stale
        if isinstance(cmd,Health) and cmd.boot_id:
            installation=chat_links.active(db,cmd.channel,generation=cmd.generation)
            if installation:
                from services.chat_call_flow import check_boot_order_in
                if not check_boot_order_in(db,cmd.channel,cmd.generation,installation['binding'],cmd.boot_id,verified_order_ns):
                    return {'ok':True}  # Equal signed same-boot report is an idempotent no-op.
        if cmd.channel != "telegram":
            from services import chat_channels
            result=chat_channels.observe(db, cmd, row, now, core_time)
            if isinstance(cmd,Health) and cmd.boot_id:
                installation=chat_links.active(db,cmd.channel,generation=cmd.generation)
                if installation:
                    from services.chat_call_flow import observe_boot_in
                    observe_boot_in(db,cmd.channel,cmd.generation,installation["binding"],cmd.boot_id,now,cmd.state=="ready",order_ns=verified_order_ns)
            return result
        if isinstance(cmd, Health) and "qr_png" in cmd.model_fields_set:
            raise ValueError("Invalid Telegram health report.")
        if cmd.generation != row["generation"]:
            raise Stale
        if isinstance(cmd, Connected):
            if (not row["enabled"] or not row["telegram_token"] or int(cmd.bot_id) >= 2**52
                    or cmd.bot_id != row["telegram_token"].partition(":")[0]):
                raise Stale
            binding = chat_links.bind_verified(db, cmd.channel, cmd.bot_id, cmd.generation)
            db.execute("UPDATE bot_install SET health=?,first_connected_at=coalesce(first_connected_at,?),last_seen_at=?,telegram_username=? WHERE id=1",(_health_before_presence(row),core_time,now,cmd.bot_username))
            return {"installation_binding":binding, "first_connected_at":row["first_connected_at"] if row["first_connected_at"] is not None else core_time}
        if cmd.state == "ready" and not chat_links.active(db, cmd.channel):
            raise Stale
        if cmd.boot_id:
            installation=chat_links.active(db,cmd.channel,generation=cmd.generation)
            if installation:
                from services.chat_call_flow import observe_boot_in
                observe_boot_in(db,cmd.channel,cmd.generation,installation["binding"],cmd.boot_id,now,cmd.state=="ready",order_ns=verified_order_ns)
        health = cmd.model_dump(include={"state","last_error","count","license_state","days_remaining","warn"})
        health["_reported_at"] = now
        db.execute("UPDATE bot_install SET health=?,last_seen_at=? WHERE id=1",(json.dumps(health),now))
        return {"ok":True}


def _owner(principal):
    # A group guest has no account; its receipts and counts are kept under the group's key.
    return principal.id if chat_authority.is_guest(principal) else principal.on_behalf_of.id


def issue_receipt(principal, conversation, setup_test=False, *, turn=None, decision=None, privacy_notice=False, feed_protection=None, feed_welcome=False, memory=None, memory_welcome=False,call_page=None):
    now = int(_now())
    token = secrets.token_urlsafe(24)
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, principal):
            return None
        db.execute("DELETE FROM bot_exchange_receipts WHERE expires_at<=?", (now,))
        db.execute("""INSERT INTO bot_exchange_receipts(
            receipt, account_id, link_id, channel, conversation, expires_at, setup_test,
            installation_binding, generation, audience, account_version, privacy_notice, feed_welcome
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
            hashlib.sha256(token.encode()).hexdigest(), _owner(principal), principal.link_id,
            principal.channel, conversation, now + 600, int(setup_test), principal.installation_binding,
            principal.generation, principal.audience, principal.account_version, int(privacy_notice), int(feed_welcome),
        ))
        if memory_welcome:
            db.execute("UPDATE bot_exchange_receipts SET memory_welcome=1 WHERE receipt=?",
                       (hashlib.sha256(token.encode()).hexdigest(),))
        if memory is not None:
            from services import chat_memory

            epoch, question, reply, refs = memory
            digest = hashlib.sha256(token.encode()).hexdigest()
            if not chat_memory.stage_in(db, store, principal, conversation, epoch, digest, question, reply, refs):
                db.execute("DELETE FROM bot_exchange_receipts WHERE receipt=?", (digest,))
                return None
        if feed_protection is not None:
            from services.call_feed_actions import stage_reply

            stage_reply(db, principal, hashlib.sha256(token.encode()).hexdigest(), feed_protection, now)
        if call_page is not None:
            from services.chat_call_pages import stage_in
            if not stage_in(db,principal,conversation,hashlib.sha256(token.encode()).hexdigest(),call_page):
                db.rollback()
                return None
        if decision is not None:
            from services.chat_approval import stage

            try:
                stage(db, principal, conversation, token, turn, decision)
            except ValueError:
                # An action switch or grant can change after preview. Retire
                # all of this reply's staged rows together before native send.
                db.rollback()
                return None
        db.execute("DELETE FROM bot_exchange_receipts WHERE rowid <= (SELECT rowid FROM bot_exchange_receipts "
                   "ORDER BY rowid DESC LIMIT 1 OFFSET 4096)")
    return token


def accept_receipt(principal, conversation, token, *, check_delivery, native_ref=None, wait_validation=None, pbx_validation=None):
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, principal):
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = db.execute("""SELECT setup_test, privacy_notice, feed_welcome, memory_welcome FROM bot_exchange_receipts
            WHERE receipt=? AND account_id=? AND link_id=? AND channel=? AND conversation=? AND expires_at>?
            AND installation_binding=? AND generation=? AND admitted=? AND audience=? AND account_version=?""", (
                digest, _owner(principal), principal.link_id, principal.channel, conversation, int(_now()),
                principal.installation_binding, principal.generation, int(not check_delivery), principal.audience,
                principal.account_version,
        )).fetchone()
        if row is None:
            return False
        if chat_authority.is_guest(principal):
            # A guest reply stages nothing else: no memory, feed, page or decision rows.
            if check_delivery:
                db.execute("UPDATE bot_exchange_receipts SET admitted=1 WHERE receipt=?", (digest,))
                return True
            db.execute("DELETE FROM bot_exchange_receipts WHERE receipt=?", (digest,))
            _count_delivery(db, principal, row[0])
            return True
        from services import chat_memory
        from services.call_feed_actions import check_reply

        from services import chat_wait_details
        if check_delivery and not chat_wait_details.admit_validation_in(db, principal, digest, wait_validation):
            return False
        from services import chat_pbx_alert_details
        if check_delivery and not chat_pbx_alert_details.admit_validation_in(db,principal,digest,pbx_validation):
            return False
        if not check_reply(db, principal, digest, delivered=False):
            return False
        if not chat_memory.check_delivery_in(db, store, principal, conversation, digest, delivered=not check_delivery):
            return False
        from services.chat_call_pages import check_in as check_call_page
        if not check_call_page(db,principal,conversation,digest,delivered=not check_delivery,native=native_ref):
            return False
        if not check_delivery:
            check_reply(db, principal, digest, delivered=True)
        if check_delivery:
            db.execute("UPDATE bot_exchange_receipts SET admitted=1 WHERE receipt=?", (digest,))
            return True
        if row["feed_welcome"]:
            db.execute("UPDATE chat_call_feed SET welcomed=1 WHERE link_id=?", (principal.link_id,))
        if row["memory_welcome"]:
            db.execute("DELETE FROM chat_memory_first_use WHERE link_id=?", (principal.link_id,))
        if row["privacy_notice"]:
            db.execute("""INSERT OR REPLACE INTO chat_privacy_notices(link_id,account_version,generation)
                         VALUES(?,?,?)""",(principal.link_id,principal.account_version,principal.generation))
        from services.chat_approval import displayed
        displayed(db, principal, conversation, token, native_ref)
        from services.chat_call_flow import edit_delivered_in
        edit_delivered_in(db,principal,conversation,digest,native_ref)
        db.execute("DELETE FROM bot_exchange_receipts WHERE receipt=?", (digest,))
        _count_delivery(db, principal, row[0])
        return True


def _count_delivery(db, principal, setup_test):
    db.execute("INSERT INTO bot_exchange_counts VALUES(?,?,1,?) ON CONFLICT(account_id,installation_binding) DO UPDATE SET "
               "delivered=delivered+1,tests_delivered=tests_delivered+excluded.tests_delivered",
               (_owner(principal), principal.installation_binding, setup_test))
    day = datetime.fromtimestamp(_now(), timezone.utc).date().isoformat()
    db.execute("DELETE FROM bot_exchange_daily WHERE day<?", (day,))
    db.execute("INSERT INTO bot_exchange_daily VALUES(?,?,1) ON CONFLICT(installation_binding,day) DO UPDATE SET "
               "delivered=delivered+1", (principal.installation_binding, day))


def _installing():
    """True while an install-and-retry run holds its lock."""
    directory = validate_admin_state()
    if directory is None:
        return False
    try:
        fd = os.open(directory / "optional-bot-retry.lock", os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


_SECRET_TEXT = re.compile(
    r"\b[0-9]{5,16}:[A-Za-z0-9_-]{20,}|\b(?:xox[a-z]|xapp|sk|gsk|avl|avs|ava)[-_][A-Za-z0-9_-]{6,}"
    r"|(?i:(?:token|key|secret|password|passwd|authorization|bearer)[\"']?\s*[=:]\s*)\S+"
    r"|\b[A-Za-z0-9+/_-]{32,}={0,2}")
_READINGS = (
    (re.compile(r"iptables|DOCKER-FORWARD|DOCKER-ISOLATION|failed to (?:create|set ?up) (?:the )?(?:endpoint|network)"
                r"|network [^\n]* not found", re.I),
     "Docker lost its network rules on this server (usually after a firewall restart), so AVA cannot create the "
     "network for its optional services. Select Fix host network."),
    (re.compile(r"failed to solve|failed to build|error building|build failed|target [^\n]*: failed", re.I),
     "The {image} could not be built on this server."),
    (re.compile(r"updater|no such image|pull access denied|runner image", re.I), "The update helper could not start."),
)
UPDATER_UNAVAILABLE = "The update helper could not start."
STORAGE_STALE = "storage_marker_stale"
HOST_NETWORK = "host_network"
PREFLIGHT = "preflight_refused"


def sanitize_output(output):
    """The installer's last 12 lines, with anything credential-shaped removed, at most 1500 characters."""
    lines = [line for line in (output or "").splitlines() if line.strip()][-12:]
    text = _SECRET_TEXT.sub("[redacted]", "\n".join(lines))
    return "".join(c for c in text if c.isprintable() or c == "\n")[-1500:]


def install_reading(failure, image="bot image"):
    """One operator line for a stored installer failure."""
    if not failure:
        return None
    if "refused: preceding definition not retained" in (failure.get("detail") or ""):
        return ("The update did not change AVA Bot. The current bot and agent keep running. "
                "For pre-release recovery, follow UPGRADE_8.md: return to the previous revision, "
                "then update through Updates or the current CLI.")
    if failure.get("detail") == STORAGE_STALE:
        from services.host_network_check import SENTENCES, STORAGE_COMMAND
        command = failure.get("command") or f"(in the AVA folder) {STORAGE_COMMAND}"
        return f"{SENTENCES[STORAGE_STALE]} On the server, run: {command}"
    if failure.get("detail") == HOST_NETWORK:
        from services.host_network_check import SENTENCES
        return f"{SENTENCES.get(failure.get('cause'), SENTENCES['check_unavailable'])} Select Fix host network."
    if failure.get("detail") == PREFLIGHT and failure.get("reading"):
        return failure["reading"]
    if failure.get("code") is None:
        return UPDATER_UNAVAILABLE
    detail = failure.get("detail") or ""
    for pattern, reading in _READINGS:
        if pattern.search(detail):
            return reading.format(image=image)
    return next((line.strip()[:200] for line in detail.splitlines() if line.strip()), None)


def _failure_record(failure):
    record = {"at": _iso(_now()), "code": failure.code, "detail": failure.detail}
    for extra in ("command", "cause", "reading"):
        if value := getattr(failure, extra, None):
            record[extra] = value
    return record


def start_install():
    """Install/retry the one package; captured intent owns its assistant lane."""
    try:
        result = retry_install()
    except PackageUnavailable as failure:
        record = _failure_record(failure)
        chat_links.set_setup_state(install_error="failed", install_failure=json.dumps(record))
        failure.reading = install_reading(record)
        logging.getLogger(__name__).warning("AVA Bot install failed: %s",failure.reading)
        raise
    chat_links.set_setup_state(install_error="disabled" if result["status"] == "disabled" else None,
                               install_failure=None)
    return result


def _captured_package_intent(db):
    try:
        row = db.execute("SELECT intent_json,state FROM optional_migrations ORDER BY epoch DESC LIMIT 1").fetchone()
    except sqlite3.OperationalError:
        return None
    return json.loads(row["intent_json"]) if row and row["state"] in ("completed","failed") else None


def remove_package(*, erase=False):
    """Run the same locked removal used by the host CLI; no license is required."""
    from api import system
    try:
        host = system._project_host_root_from_admin_ui_container()
        runner_env = {'PROJECT_ROOT':host}
        if project := os.getenv('COMPOSE_PROJECT_NAME'):
            runner_env['COMPOSE_PROJECT_NAME'] = project
        code, output = system._run_updater_ephemeral(host,env=runner_env,
            command='exec bash "$PROJECT_ROOT/scripts/optional-bot.sh" --remove'+(' --erase' if erase else ''),
            timeout_sec=1800)
    except Exception as exc:
        raise PackageUnavailable(None,type(exc).__name__) from None
    if code:
        raise PackageUnavailable(code,sanitize_output(output))
    return {'status':'erased' if erase else 'data_kept'}


def retry_install(*, enable_harness=False, force_repair=False):
    """One installer action, with enabled-harness freshness in the retry gate."""
    from fastapi import HTTPException
    from api import system
    from services import agent_readiness, host_network_check, update_preflight
    directory = validate_admin_state()
    if directory is None:
        raise AdminStateError("Bot setup requires private Admin storage.")
    fd = os.open(directory / "optional-bot-retry.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stale from None
        with closing(chat_links._store()._connect()) as db:
            package = db.execute("SELECT last_seen_at,install_id FROM bot_install WHERE id=1").fetchone()
            seen = package["last_seen_at"]
            intent = _captured_package_intent(db)
            row = _agent_row(db)
            from services import bot_removal
            removal = bot_removal.state(db)
        if intent is not None and not removal:
            from services import bot_clock_status
            diagnostic = bot_clock_status.read(package["install_id"], now=_now(), verifier_started_ns=0)
            if isinstance(diagnostic, dict) and diagnostic.get("reason") in {
                    "clock_moved_back", "health_time_missing", "health_time_corrupt"}:
                raise HTTPException(409, "Chat is paused. Complete the clock or signing-metadata recovery shown under AVA Bot Connection before retrying.")
        action = 'start' if intent is None else agent_readiness.retry_action(intent,channels_seen=seen,agent=row)
        if removal:
            action = 'start'
        if enable_harness:
            action = 'enable'
        elif force_repair and intent is not None and agent_readiness.harness_enabled(intent):
            action = 'repair'
        if action == 'running':
            return {"status":"running"}
        host = None
        try:
            host = system._project_host_root_from_admin_ui_container()
            check = host_network_check.check("ava-bot",host_root=host,use_cache=False)
            blocking = next((f for f in check["findings"] if f["code"] in AGENT_BLOCKING),None)
            if blocking:
                failure = PackageUnavailable(None,STORAGE_STALE if blocking["code"] == STORAGE_STALE else HOST_NETWORK)
                if blocking["code"] == STORAGE_STALE:failure.command = host_network_check.storage_command(host)
                else:failure.cause = blocking["code"]
                raise failure
            try:
                update_preflight.check(host,["ava_bot"])
            except HTTPException as refusal:
                if "--prepare-external-storage" in str(refusal.detail):raise
                failure = PackageUnavailable(None,PREFLIGHT)
                failure.reading = str(refusal.detail)[-600:]
                raise failure from None
            runner_env = {"PROJECT_ROOT":host}
            if project := os.getenv("COMPOSE_PROJECT_NAME"):runner_env["COMPOSE_PROJECT_NAME"] = project
            option = ' --enable-harness' if action == 'enable' else ' --repair-harness' if action == 'repair' else ''
            code, output = system._run_updater_ephemeral(host,env=runner_env,
                command='exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"'+option,timeout_sec=1800)
        except PackageUnavailable:
            raise
        except Exception as exc:
            if host and "--prepare-external-storage" in str(getattr(exc,"detail","")):
                failure = PackageUnavailable(None,STORAGE_STALE)
                failure.command = host_network_check.storage_command(host)
                raise failure from None
            raise PackageUnavailable(None,type(exc).__name__) from None
        if code:
            raise PackageUnavailable(code,sanitize_output(output))
        return {"status":"disabled" if "AVA Bot disabled." in (output or "").splitlines() else "started"}
    finally:
        os.close(fd)


# The optional agent -------------------------------------------------------------------
# Core observes the agent through its own bootstrap (agent_install, schema v44). The
# package installer reconciles both lanes through one project lock.

AGENT_API_VERSION = 1
AGENT_HEALTH_SECONDS = 30  # the routing gate's recency window
AGENT_INSTALL_SECONDS = 420  # build or pull, start and the script's 90 s readiness wait
# Detected host causes that make an agent install pointless until fixed.
AGENT_BLOCKING = ("docker_chains_missing", "docker_restart_needs_downtime", "freepbx_firewall_blocks_bridge",
                  "bridge_unreachable", "storage_marker_stale")
_log = logging.getLogger(__name__)


def agent_supported():
    """This deployment wires the agent (Compose gives Admin the agent's bridge address)."""
    return bool(os.getenv("AVA_AGENT_PEER_IP", "").strip())


def _agent_row(db):
    try:
        return db.execute("""SELECT first_bootstrapped_at,last_seen_at,health,api_version,install_failure
            FROM agent_install WHERE id=1""").fetchone()
    except sqlite3.OperationalError:
        return None  # Core predates the agent tables.


def _agent_online(row, now=None):
    now = _now() if now is None else now
    return bool(row and row["health"] == "bootstrapped" and row["api_version"] == AGENT_API_VERSION
                and row["last_seen_at"] is not None and now - row["last_seen_at"] <= AGENT_HEALTH_SECONDS)


def _agent_installing():
    """Both lanes share the package install lock."""
    return _installing()


def _set_agent_failure(record):
    try:
        with chat_links._store().transaction() as db:
            db.execute("UPDATE agent_install SET install_failure=? WHERE id=1",
                       (json.dumps(record) if record is not None else None,))
    except sqlite3.OperationalError:
        _log.warning("AVA agent install state could not be recorded: Core has no agent tables.")


def agent_summary():
    """Agent: online, installing, offline or not installed, with its own install outcome."""
    if not agent_supported():
        return {"status": "unavailable", "lane": "unknown", "install_error": None, "install_error_detail": None, "last_report_at": None}
    with closing(chat_links._store()._connect()) as db:
        row = _agent_row(db)
        from services import bot_removal
        removal = bot_removal.state(db)
        lane = "unknown"
        try:
            from services import agent_readiness
            intent_row = db.execute("SELECT intent_json FROM optional_migrations WHERE state IN ('completed','failed') ORDER BY epoch DESC LIMIT 1").fetchone()
            if intent_row:
                lane = "enabled" if agent_readiness.harness_enabled(json.loads(intent_row["intent_json"])) else "off"
        except (ValueError, sqlite3.OperationalError):
            pass  # An older/malformed journal is not proof of an intentionally off lane.
    try:
        installing = _agent_installing()
    except AdminStateError:
        installing = False
    failure = json.loads(row["install_failure"]) if row and row["install_failure"] else None
    if removal:
        status = 'removing' if removal=='removing' else 'not_installed'
    elif installing:
        status = "installing"
    elif _agent_online(row):
        status = "online"
    elif row and row["first_bootstrapped_at"] is not None:
        status = "offline"
    else:
        status = "not_installed"
    error = None if status in ("online", "installing") or not failure else (
        "disabled" if failure.get("disabled") else "failed")
    return {"status": status, "lane": lane, "install_error": error,
            "install_error_detail": install_reading(failure, "assistant image") if error == "failed" else None,
            "last_report_at": _iso(row["last_seen_at"]) if row and row["last_seen_at"] else None}


def retry_agent_install():
    """Compatibility alias of enabled-only package harness repair."""
    return retry_install(force_repair=True)


def install_agent():
    """Run the agent install and keep its outcome in agent_install; never raises."""
    try:
        result = retry_install(enable_harness=True)
    except Stale:
        return "installing"
    except PackageUnavailable as failure:
        record = _failure_record(failure)
        _set_agent_failure(record)
        _log.warning("AVA agent install failed: %s", install_reading(record, "assistant image"))
        return "failed"
    except Exception as exc:
        _set_agent_failure({"at": _iso(_now()), "code": None, "detail": type(exc).__name__})
        _log.warning("AVA agent install failed: %s", type(exc).__name__)
        return "failed"
    _set_agent_failure({"at": _iso(_now()), "disabled": True} if result["status"] == "disabled" else None)
    return result["status"]


def _spawn(function):
    threading.Thread(target=function, name="ava-agent-install", daemon=True).start()


def start_agent_install():
    """Start the agent install in the background unless it already runs or is running."""
    with closing(chat_links._store()._connect()) as db:
        intent = _captured_package_intent(db)
        if intent and intent["agent"]["installed"] and _agent_online(_agent_row(db)):
            return "running"
    if _agent_installing():
        return "installing"
    _spawn(install_agent)
    return "installing"
