"""Private Slack and Evolution settings for the paired chat service."""
from ipaddress import ip_address
import json
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from services import chat_links
from services.account_audit import deliver_after_write, enqueue
from services.bot_control import Count, Stale, Strict

Channel = Literal["slack", "whatsapp"]
SECRETS = {"app_token", "bot_token", "api_key"}


class Update(Strict):
    expected: Count
    enabled: bool | None = None


class Slack(Update):
    team_id: str | None = Field(None, pattern=r"^T[A-Z0-9]{2,40}$")
    app_id: str | None = Field(None, pattern=r"^A[A-Z0-9]{2,40}$")
    bot_user_id: str | None = Field(None, pattern=r"^[UW][A-Z0-9]{2,40}$")
    app_token: str | None = Field(None, min_length=8, max_length=1024, pattern=r"^xapp-[A-Za-z0-9-]+$")
    bot_token: str | None = Field(None, min_length=8, max_length=1024, pattern=r"^xoxb-[A-Za-z0-9-]+$")


class WhatsApp(Update):
    url: str | None = Field(None, max_length=512)
    instance: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,80}$")
    mode: Literal["WHATSAPP-BAILEYS", "WHATSAPP-BUSINESS"] | None = None
    sending_number: str | None = Field(None, pattern=r"^[1-9][0-9]{1,19}$")
    api_key: str | None = Field(None, min_length=1, max_length=1024, pattern=r"^[!-~]+$")
    risk_acknowledged: bool | None = None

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
    "slack": ("team_id", "app_id", "bot_user_id", "app_token", "bot_token"),
    "whatsapp": ("url", "instance", "mode", "sending_number", "api_key"),
}


def project(db, row):
    channel = row["channel"]
    config = json.loads(row["settings"])
    active = chat_links.active(db, channel)
    safe = {k: config[k] for k in MODELS[channel].model_fields.keys() - SECRETS if k in config}
    safe.update({f"{k}_set": bool(config.get(k)) for k in REQUIRED[channel] if k in SECRETS})
    return {**safe, "channel": channel, "generation": row["generation"], "enabled": bool(row["enabled"]),
            "installation_epoch": active["epoch"] if active else None,
            "proactive": bool(active and row["proactive"]), "template_verified": bool(active and row["template_verified"]),
            "last_seen_at": row["last_seen_at"]}


def public(db):
    return {r["channel"]: project(db, r) for r in db.execute("SELECT * FROM chat_channel_settings")}


def configure(channel, payload, *, actor):
    body = MODELS[channel].model_validate(payload)
    store = chat_links._store()
    with store.transaction() as db:
        row = db.execute("SELECT * FROM chat_channel_settings WHERE channel=?", (channel,)).fetchone()
        if row["generation"] != body.expected:
            raise Stale
        old = json.loads(row["settings"])
        updates = body.model_dump(exclude={"expected", "enabled"}, exclude_unset=True)
        config = {k:v for k,v in {**old, **updates}.items() if v is not None}
        if channel == "whatsapp" and any(old.get(k) != config.get(k) for k in ("url","instance","mode","sending_number")):
            config["risk_acknowledged"] = updates.get("risk_acknowledged") is True
        enabled = bool(row["enabled"]) if body.enabled is None else body.enabled
        if enabled and not all(config.get(k) for k in REQUIRED[channel]):
            raise ValueError("Complete the channel settings before enabling it.")
        if enabled and config.get("mode") == "WHATSAPP-BAILEYS" and config.get("risk_acknowledged") is not True:
            raise ValueError("Acknowledge the linked-device risk before pairing.")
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
    return result
