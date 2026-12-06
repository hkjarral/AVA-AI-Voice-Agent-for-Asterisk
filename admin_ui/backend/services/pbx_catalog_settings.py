"""Independent default-off display groups, versioned and account-audited."""

from contextlib import closing
import json
import sqlite3
from typing import Literal
from pydantic import BaseModel, ConfigDict, StrictBool, model_validator
from services import account_audit, chat_links

LEGACY_GROUPS = ("uptime", "channels", "pjsip_module")
PREVIOUS_GROUPS = (*LEGACY_GROUPS, "queues", "endpoints", "contacts")
VERSION_GROUPS = (*PREVIOUS_GROUPS, "version")
MEDIA_GROUPS = (*VERSION_GROUPS, "media_inventory")
MODULE_GROUPS = (*MEDIA_GROUPS, "modules")
WORKLOAD_GROUPS = (*MODULE_GROUPS, "workload")
APPLICATION_GROUPS = (*WORKLOAD_GROUPS, "applications")
BRIDGE_GROUPS = (*APPLICATION_GROUPS, "bridge_inventory")
GROUPS = (*BRIDGE_GROUPS, "installed_display")


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: dict[
        Literal[
            "uptime",
            "channels",
            "pjsip_module",
            "queues",
            "endpoints",
            "contacts",
            "version",
            "media_inventory",
            "modules",
            "workload",
            "applications",
            "bridge_inventory",
            "installed_display",
        ],
        StrictBool,
    ]

    @model_validator(mode="after")
    def complete(self):
        if set(self.enabled) not in (set(GROUPS), set(BRIDGE_GROUPS)):
            raise ValueError("Choose every group.")
        return self


class Unavailable(ValueError):
    pass


class Stale(ValueError):
    pass


def defaults():
    return {"version": 1, "enabled": {key: False for key in GROUPS}}


def create_tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS pbx_catalog_settings(id INTEGER PRIMARY KEY CHECK(id=1),document TEXT NOT NULL,version INTEGER NOT NULL)"
    )
    db.execute(
        "INSERT OR IGNORE INTO pbx_catalog_settings VALUES(1,?,1)",
        (json.dumps({"enabled": defaults()["enabled"]}, sort_keys=True),),
    )


def read_in(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='pbx_catalog_settings'"
    ).fetchone():
        return defaults()
    row = db.execute(
        "SELECT document,version FROM pbx_catalog_settings WHERE id=1"
    ).fetchone()
    try:
        if row is None or type(row[1]) is not int or not 1 <= row[1] < 2**63:
            raise ValueError()
        document = json.loads(row[0])
        if (
            type(document) is dict
            and set(document) == {"enabled"}
            and type(document["enabled"]) is dict
            and set(document["enabled"])
            in (
                set(LEGACY_GROUPS),
                set(PREVIOUS_GROUPS),
                set(VERSION_GROUPS),
                set(MEDIA_GROUPS),
                set(MODULE_GROUPS),
                set(WORKLOAD_GROUPS),
                set(APPLICATION_GROUPS),
                set(BRIDGE_GROUPS),
            )
        ):
            document = {"enabled": {**defaults()["enabled"], **document["enabled"]}}
        return {
            **Policy.model_validate(document).model_dump(),
            "version": row[1],
        }
    except (ValueError, TypeError):
        raise Unavailable() from None


def read():
    from services.accounts import account_db_path

    path = account_db_path()
    if path.is_symlink():
        raise Unavailable()
    if not path.is_file():
        return defaults()
    try:
        with closing(
            sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            return read_in(db)
    except sqlite3.Error:
        raise Unavailable() from None


def configure(document, *, expected, actor):
    from services.revisions import Actor
    from services.route_policy import SESSION_APPROVAL, permits
    from fastapi import HTTPException

    if not permits(SESSION_APPROVAL, actor, "/api/pbx/catalog/settings"):
        raise HTTPException(403, "Administrator approval permission is required.")
    value = Policy.model_validate(document).model_dump()
    store = chat_links._store()
    with store.transaction() as db:
        create_tables(db)
        old = read_in(db)
        if old["version"] != expected:
            raise Stale()
        value["enabled"] = {**old["enabled"], **value["enabled"]}
        if old["enabled"] != value["enabled"]:
            db.execute(
                "UPDATE pbx_catalog_settings SET document=?,version=version+1 WHERE id=1",
                (json.dumps(value, sort_keys=True),),
            )
            account_audit.enqueue(
                db,
                actor=Actor(actor.name, "user", actor.id),
                target="pbx",
                summary="Configured curated PBX display groups",
                changes=[
                    {
                        "path": "pbx.display_groups",
                        "before": old["enabled"],
                        "after": value["enabled"],
                    }
                ],
            )
        result = read_in(db)
    account_audit.deliver_after_write(store)
    return result
