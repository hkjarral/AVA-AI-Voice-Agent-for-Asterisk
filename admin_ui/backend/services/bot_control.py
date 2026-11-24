"""Private bot settings, public status and fixed commands for the paired service."""
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
import secrets
import sqlite3
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from services import chat_links
from services.admin_state import AdminStateError, configured_state_dir, validate_admin_state
from services.accounts import account_db_path
from services.account_audit import deliver_after_write, enqueue
from src import __version__

API_VERSION = 1
_now = time.time
Install = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Count = Annotated[int, Field(ge=0, le=2**31-1)]


class Stale(ValueError):
    pass


class PackageUnavailable(Exception):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Settings(Strict):
    expected: Count
    enabled: bool | None = None
    reconnect: bool = False
    telegram_token: str | None = Field(None, pattern=r"^[0-9]{5,16}:[A-Za-z0-9_-]{20,128}$")
    license_key: str | None = Field(None, min_length=1, max_length=4096, pattern=r"^[!-~]+$")


class Handshake(Strict):
    op: Literal["handshake"]
    api_version: Count


class Active(Strict):
    api_version: Count
    generation: Count
    install_id: Install
    channel: Literal["telegram"]


class Connected(Active):
    bot_username: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{1,28}[bB][oO][tT]$")
    op: Literal["connected"]


class Health(Active):
    op: Literal["health"]
    state: Literal["stopped","connecting","ready","degraded","reconnecting"]
    last_error: Literal["connection_failed","disconnect_failed","handler_failed","invalid_license","delivery_failed"] | None
    count: Count
    license_state: Literal["idle","trial","licensed","grace","lapsed"]
    days_remaining: Annotated[int,Field(ge=0,le=100_000)]
    warn: bool


_COMMAND = TypeAdapter(Annotated[Handshake | Connected | Health, Field(discriminator="op")])


def _public(row, total, mine, tests, today):
    h = json.loads(row["health"] or "{}")
    seen = row["last_seen_at"]
    state = h.get("state", "stopped")
    if not seen or _now() - seen > 60:
        state = "offline"
    elif row["api_version"] != API_VERSION:
        state = "version_mismatch"
    return {
        "generation": row["generation"], "enabled": bool(row["enabled"]), "install_id": row["install_id"],
        "core_version": __version__, "api_version": API_VERSION, "telegram_username": row["telegram_username"] if row["enabled"] else None, "telegram_token_set": bool(row["telegram_token"]),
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
        ever = first is not None
        if not enabled:
            return ever, False
        if not last or _now() - last > 60 or not health:
            return ever, None
        return ever, bool(ever and version == API_VERSION and json.loads(health)["state"] == "ready")
    except (AdminStateError, OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return None, None


def public(account_id=None):
    from api.calls import _get_server_timezone
    now = datetime.now(timezone.utc)
    midnight = now.astimezone(_get_server_timezone()).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    with closing(chat_links._store()._connect()) as db:
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
        total,mine,tests = db.execute("SELECT coalesce(sum(delivered),0),coalesce(sum(CASE WHEN account_id=? "
                                "THEN delivered END),0), coalesce(sum(CASE WHEN account_id=? THEN tests_delivered END),0) "
                                "FROM bot_exchange_counts", (account_id,account_id)).fetchone()
        today = db.execute("SELECT count(*) FROM assistant_actions WHERE at>=? AND at<=?",
                           (midnight.astimezone(timezone.utc).isoformat(),now.isoformat())).fetchone()[0]
    return _public(row,total,mine,tests,today)


def configure(payload, *, actor, account_id=None):
    body = Settings.model_validate(payload)
    store = chat_links._store()
    with store.transaction() as db:
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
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


def control(payload):
    cmd = _COMMAND.validate_python(payload)
    now = int(_now())
    with chat_links._store().transaction() as db:
        row = db.execute("SELECT * FROM bot_install WHERE id=1").fetchone()
        if isinstance(cmd, Handshake):
            db.execute("UPDATE bot_install SET api_version=?,last_seen_at=? WHERE id=1",(cmd.api_version,now))
            compatible = cmd.api_version == API_VERSION
            result = {"compatible":compatible, "api_version":API_VERSION, "core_version":__version__,
                      "install_id":row["install_id"], "generation":row["generation"],"channels":{},
                      "first_connected_at":row["first_connected_at"]}
            if compatible and row["enabled"] and row["telegram_token"]:
                result["channels"] = {"telegram":{"token":row["telegram_token"]}}
                if row["license_key"]:
                    result["license_key"] = row["license_key"]
            return result
        if (cmd.api_version != API_VERSION or cmd.install_id != row["install_id"]
                or cmd.generation != row["generation"]):
            raise Stale
        if isinstance(cmd, Connected):
            if not row["enabled"] or not row["telegram_token"]:
                raise Stale
            db.execute("UPDATE bot_install SET first_connected_at=coalesce(first_connected_at,?),last_seen_at=?,telegram_username=? WHERE id=1",(now,now,cmd.bot_username))
            return {"first_connected_at":row["first_connected_at"] if row["first_connected_at"] is not None else now}
        health = cmd.model_dump(include={"state","last_error","count","license_state","days_remaining","warn"})
        db.execute("UPDATE bot_install SET health=?,last_seen_at=? WHERE id=1",(json.dumps(health),now))
        return {"ok":True}


def issue_receipt(principal, conversation, setup_test=False):
    now = int(_now())
    token = secrets.token_urlsafe(24)
    with chat_links._store().transaction() as db:
        db.execute("DELETE FROM bot_exchange_receipts WHERE expires_at<=?", (now,))
        db.execute("INSERT INTO bot_exchange_receipts VALUES(?,?,?,?,?,?,?)", (
            hashlib.sha256(token.encode()).hexdigest(),principal.on_behalf_of.id,principal.link_id,
            principal.channel,conversation,now+600,int(setup_test)))
        db.execute("DELETE FROM bot_exchange_receipts WHERE rowid <= (SELECT rowid FROM bot_exchange_receipts "
                   "ORDER BY rowid DESC LIMIT 1 OFFSET 4096)")
    return token


def accept_receipt(principal, conversation, token):
    with chat_links._store().transaction() as db:
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = db.execute("SELECT setup_test FROM bot_exchange_receipts WHERE receipt=? AND account_id=? AND "
            "link_id=? AND channel=? AND conversation=? AND expires_at>?", (
                digest,principal.on_behalf_of.id,principal.link_id,principal.channel,conversation,int(_now()))).fetchone()
        if row is None:
            return False
        db.execute("DELETE FROM bot_exchange_receipts WHERE receipt=?", (digest,))
        db.execute("INSERT INTO bot_exchange_counts VALUES(?,1,?) ON CONFLICT(account_id) DO UPDATE SET "
                   "delivered=delivered+1,tests_delivered=tests_delivered+excluded.tests_delivered",
                   (principal.on_behalf_of.id, row[0]))
        return True


def telegram_start_link(code):
    with closing(chat_links._store()._connect()) as db:
        row = db.execute("SELECT telegram_username FROM bot_install WHERE id=1 AND enabled=1").fetchone()
    return "https://t.me/" + row[0] + "?start=" + code if row and row[0] else None

def retry_install():
    """Run the existing fixed optional installer only after an explicit administrator retry."""
    from api import system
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
            seen = db.execute("SELECT last_seen_at FROM bot_install WHERE id=1").fetchone()[0]
        if seen is not None and _now() - seen <= 60:
            raise Stale
        try:
            host = system._project_host_root_from_admin_ui_container()
            code, output = system._run_updater_ephemeral(
                host, env={"PROJECT_ROOT":host}, command='exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"',
                timeout_sec=300)
        except Exception:
            raise PackageUnavailable from None
        if code:
            raise PackageUnavailable
        return {"status":"disabled" if "AVA Bot disabled." in (output or "").splitlines() else "started"}
    finally:
        os.close(fd)
