"""Private Slack and Evolution settings for the paired chat service."""
from contextlib import closing
import base64
from ipaddress import ip_address
import json
import time
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from services import bot_control, chat_links
from services.account_audit import deliver_after_write, enqueue
from services.bot_control import Count, EvolutionConnected, Mismatch, SlackConnected, Stale, Strict

Channel = Literal["slack", "whatsapp"]
SECRETS = {"app_token", "bot_token", "api_key"}
SLACK_IDS = ("team_id", "app_id", "bot_user_id")
# One short-lived image in the Admin process. SQLite, logs and public status never contain its bytes.
_pairing = None


class Update(Strict):
    expected: Count
    enabled: bool | None = None


class Slack(Update):
    team_id: str | None = Field(None, pattern=r"^T[A-Z0-9]{2,40}$")
    app_id: str | None = Field(None, pattern=r"^A[A-Z0-9]{2,40}$")
    bot_user_id: str | None = Field(None, pattern=r"^U[A-Z0-9]{2,40}$")
    app_token: str | None = Field(None, min_length=8, max_length=1024, pattern=r"^xapp-[A-Za-z0-9-]+$")
    bot_token: str | None = Field(None, min_length=8, max_length=1024, pattern=r"^xoxb-[A-Za-z0-9-]+$")


class WhatsApp(Update):
    template_name: str | None = Field(None, pattern=r"^[a-z0-9_]{1,128}$")
    template_language: str | None = Field(None, pattern=r"^[a-z]{2,3}(?:_[A-Z]{2})?$")
    template_layout: Literal["report_notice_no_parameters"] | None = None
    url: str | None = Field(None, max_length=512)
    instance: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,80}$")
    mode: Literal["WHATSAPP-BAILEYS", "WHATSAPP-BUSINESS"] | None = None
    sending_number: str | None = Field(None, pattern=r"^[1-9][0-9]{1,19}$")
    api_key: str | None = Field(None, min_length=1, max_length=1024, pattern=r"^[!-~]+$")
    risk_acknowledged: bool | None = None
    self_mode: bool | None = None

    @field_validator("url")
    @classmethod
    def endpoint(cls, value):
        if value is None:
            return None
        parts = urlsplit(value)
        host = parts.hostname
        try:
            local = bool(host and ip_address(host).is_loopback)
        except ValueError:
            local = False
        # An operator's remote Evolution instance must use TLS.
        if (not host or parts.username is not None or parts.password is not None or parts.query
                or parts.fragment or parts.path not in {"", "/"} or not value.isascii() or not value.isprintable()
                or (parts.scheme != "https" and not (parts.scheme == "http" and (local or host in {"localhost", "evolution-api"})))):
            raise ValueError("Invalid Evolution endpoint.")
        port = parts.port
        authority = f"[{host}]" if ":" in host else host
        if port is not None and port != (443 if parts.scheme == "https" else 80):
            authority += f":{port}"
        return f"{parts.scheme}://{authority}"


MODELS = {"slack": Slack, "whatsapp": WhatsApp}
REQUIRED = {
    "slack": ("app_token", "bot_token"),
    "whatsapp": ("url", "instance", "mode", "sending_number", "api_key"),
}


def project(db, row):
    channel = row["channel"]
    config = json.loads(row["settings"])
    active = chat_links.active(db, channel)
    # The Slack bot user ID is never shown, whether typed as a pin or derived.
    safe = {k: config[k] for k in MODELS[channel].model_fields.keys() - SECRETS - {"bot_user_id"} if k in config}
    safe.update({f"{k}_set": bool(config.get(k)) for k in REQUIRED[channel] if k in SECRETS})
    health = json.loads(row["health"] or "{}")
    seen = health.get("_reported_at", row["last_seen_at"])
    state = "disabled" if not row["enabled"] else "awaiting_connection"
    if row["enabled"] and seen:
        state = health.get("state", "awaiting_connection") if bot_control._now() - seen <= 60 else "offline"
    if channel == "slack":
        safe.update(_slack_identity(db, config))
    last_error = health.get("last_error")
    if safe.get("identity") == "mismatch":
        last_error = "slack_identity_mismatch"
    return {**safe, "channel_state":state, "last_error":last_error, "channel": channel, "generation": row["generation"], "enabled": bool(row["enabled"]),
            "installation_epoch": active["epoch"] if active else None,
            "proactive": bool(active and row["proactive"]), "template_verified": bool(active and row["template_verified"]),
            "last_seen_at": seen}


def _slack_identity(db, config):
    """Typed IDs are pins. Without them the bot's first verified connection decides; the bot user stays private."""
    row = db.execute("SELECT * FROM chat_slack_identity WHERE id=1").fetchone()
    derived = {"team_id": row["team_id"], "app_id": row["app_id"]} if row["team_id"] else None
    identity = ("mismatch" if row["mismatch"] else "pinned" if any(config.get(k) for k in SLACK_IDS)
                else "derived" if derived else "pending")
    return {"derived": derived, "identity": identity}


def public(db):
    return {r["channel"]: project(db, r) for r in db.execute("SELECT * FROM chat_channel_settings")}


def configure(channel, payload, *, actor):
    body = MODELS[channel].model_validate(payload)
    store = chat_links._store()
    with store.transaction() as db:
        from services import bot_removal
        if bot_removal.state(db)=='removing':raise Stale
        row = db.execute("SELECT * FROM chat_channel_settings WHERE channel=?", (channel,)).fetchone()
        if row["generation"] != body.expected:
            raise Stale
        old = json.loads(row["settings"])
        updates = body.model_dump(exclude={"expected", "enabled"}, exclude_unset=True)
        config = {k:v for k,v in {**old, **updates}.items() if v is not None}
        if channel == "whatsapp":
            if any(config.get(key) != old.get(key) for key in ("url", "instance")) and "api_key" not in updates:
                config.pop("api_key", None)
            template_fields = {"template_name","template_language","template_layout"}
            if config.keys() & template_fields and not template_fields <= config.keys():
                raise ValueError("Set the approved template name, language and fixed layout together.")
        if channel == "whatsapp" and any(old.get(k) != config.get(k) for k in ("url","instance","mode","sending_number")):
            config["risk_acknowledged"] = updates.get("risk_acknowledged") is True
        enabled = bool(row["enabled"]) if body.enabled is None else body.enabled
        if enabled and not all(config.get(k) for k in REQUIRED[channel]):
            raise ValueError("Complete the channel settings before enabling it.")
        if enabled and config.get("mode") == "WHATSAPP-BAILEYS" and config.get("risk_acknowledged") is not True:
            raise ValueError("Acknowledge the linked-device risk before pairing.")
        if channel == "slack" and config != old and (
                any(config.get(k) != old.get(k) for k in SLACK_IDS)
                or all(config.get(k) != old.get(k) for k in ("app_token", "bot_token"))):
            # New pins or a complete new pair of tokens start a new identity; one swapped token does not.
            db.execute("UPDATE chat_slack_identity SET team_id=NULL,app_id=NULL,bot_user_id=NULL,mismatch=0 WHERE id=1")
        elif channel == "slack" and config != old:
            db.execute("UPDATE chat_slack_identity SET mismatch=0 WHERE id=1")
        if config != old or enabled != bool(row["enabled"]):
            db.execute("""UPDATE chat_channel_settings SET settings=?, enabled=?, generation=generation+1,
                health=NULL,last_seen_at=NULL,proactive=0,template_verified=0 WHERE channel=?""",
                (json.dumps(config), int(enabled), channel))
            # All adapter material, including identifiers and server addresses, stays out of history.
            enqueue(db,actor=actor,target="ava_bot",summary="Updated chat channel settings",
                    changes=[{"path":channel,"before":{"secret":True},"after":{"secret":True}}])
        result = project(db, db.execute("SELECT * FROM chat_channel_settings WHERE channel=?", (channel,)).fetchone())
    deliver_after_write(store)
    return result


def private(db, supported):
    result = {}
    for row in db.execute("SELECT * FROM chat_channel_settings WHERE enabled=1"):
        channel = row["channel"]
        if channel in supported:
            config = json.loads(row["settings"])
            config.pop("risk_acknowledged", None)
            result[channel] = {**config, "generation":row["generation"]}
            if channel == "whatsapp":
                # Active groups only; pending groups get no replies.
                result[channel]["groups"] = [r[0] for r in db.execute("""SELECT g.group_id FROM chat_groups g
                    JOIN active_chat_installations i ON i.binding=g.installation_binding
                    WHERE g.channel='whatsapp' AND g.state='active' ORDER BY g.group_id""")]
    return result

def observe(db, cmd, installation, now, core_time):
    global _pairing
    row = db.execute("SELECT * FROM chat_channel_settings WHERE channel=?", (cmd.channel,)).fetchone()
    if not row or not row["enabled"] or row["generation"] != cmd.generation:
        raise Stale
    config = json.loads(row["settings"])
    if isinstance(cmd, SlackConnected):
        derived = db.execute("SELECT * FROM chat_slack_identity WHERE id=1").fetchone()
        # Zero to three typed pins, and every ID derived earlier, must match this connection.
        if any(value and value != getattr(cmd, k) for k in SLACK_IDS for value in (config.get(k), derived[k])):
            raise Mismatch
        db.execute("UPDATE chat_slack_identity SET team_id=?,app_id=?,bot_user_id=?,mismatch=0 WHERE id=1",
                   (cmd.team_id, cmd.app_id, cmd.bot_user_id))
        identity = (cmd.team_id, cmd.app_id)
        proactive = cmd.proactive
    elif isinstance(cmd, EvolutionConnected):
        expected = "linked_device_open" if cmd.mode == "WHATSAPP-BAILEYS" else "inbound_customer"
        if (cmd.evidence != expected or config["url"] != cmd.origin
                or any(config[k] != getattr(cmd, k) for k in ("instance","mode","sending_number"))):
            raise Stale
        identity = (cmd.origin, cmd.instance, cmd.instance_id, cmd.mode, cmd.sending_number)
        proactive = False
    else:
        if cmd.state == "ready" and not chat_links.active(db, cmd.channel):
            raise Stale
        if "qr_png" in cmd.model_fields_set:
            if (cmd.channel != "whatsapp" or config.get("mode") != "WHATSAPP-BAILEYS"
                    or config.get("risk_acknowledged") is not True):
                raise Stale
            if cmd.qr_png is None:
                _pairing = None
            else:
                if cmd.state not in {"connecting", "reconnecting"}:
                    raise Stale
                png = base64.b64decode(cmd.qr_png, validate=True)
                if len(png) < 24 or png[:8] != bytes.fromhex("89504e470d0a1a0a") or png[12:16] != b"IHDR":
                    raise ValueError("Invalid pairing image.")
                _pairing = (installation["install_id"], cmd.generation, now + 45, cmd.qr_png, time.monotonic() + 45)
        health = cmd.model_dump(include={"state","last_error","count","license_state","days_remaining","warn"})
        health["_reported_at"] = now
        db.execute("UPDATE chat_channel_settings SET health=?, last_seen_at=? WHERE channel=?",
                   (json.dumps(health), now, cmd.channel))
        return {"ok":True}

    if cmd.channel == "whatsapp":
        _pairing = None
    binding = chat_links.bind_verified(db, cmd.channel, json.dumps(identity), cmd.generation)
    db.execute("UPDATE chat_channel_settings SET health=?,proactive=?,last_seen_at=? WHERE channel=?",
               (bot_control._health_before_presence(row),int(proactive), now, cmd.channel))
    db.execute("UPDATE bot_install SET first_connected_at=COALESCE(first_connected_at,?) WHERE id=1", (core_time,))
    first = installation["first_connected_at"]
    return {"installation_binding":binding,"first_connected_at":core_time if first is None else first}

def pairing_image():
    global _pairing
    image = _pairing
    if not image:
        return None
    if image[2] <= bot_control._now() or image[4] <= time.monotonic():
        if _pairing is image:
            _pairing = None
        return None
    with closing(chat_links._store()._connect()) as db:
        row = db.execute("""SELECT b.install_id,c.generation FROM chat_channel_settings c
            JOIN bot_install b ON b.id=1 WHERE c.channel='whatsapp' AND c.enabled=1""").fetchone()
        if not row or tuple(row) != image[:2]:
            return None
    return {"png":image[3], "expires_at":image[2]}
