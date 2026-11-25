"""Approved passive groups, bound to one private connection revision."""

import json
import sqlite3
from contextlib import closing
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services import frogman_settings as settings, account_audit
from services.accounts import AccountStore
from services.config_actor import actor_from_principal

GROUPS = {
    "inventory_counts": 2,
    "extension_directory": 1,
    "trunk_directory": 1,
    "ring_groups": 2,
    "modules": 1,
}


class Update(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected: int = Field(ge=1, lt=2**63)
    connection_version: int = Field(ge=1, lt=2**63)
    enabled: dict[str, bool]

    @model_validator(mode="after")
    def complete(self):
        if set(self.enabled) != set(GROUPS):
            raise ValueError("Use the complete reviewed group map")
        return self


def _read_in(db):
    connection = settings._read_in(db)
    row = None
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='frogman_groups'").fetchone():
        row = db.execute(
            "SELECT version,connection_version,enabled FROM frogman_groups WHERE id=1"
        ).fetchone()
    flags = {key: False for key in GROUPS}
    version = 1
    if row:
        version, revision, raw = row
        try:
            enabled = json.loads(raw)
            if (
                type(version) is not int
                or version < 1
                or set(enabled) != set(GROUPS)
                or any(type(v) is not bool for v in enabled.values())
            ):
                raise ValueError()
        except (ValueError, TypeError):
            raise settings.Unavailable() from None
        if (
            revision == connection["version"]
            and connection["enabled"]
            and connection["origin"]
            and connection["token"]
        ):
            flags = enabled
    return {
        "version": version,
        "connection_version": connection["version"],
        "groups": [
            {
                "id": key,
                "tool_count": count,
                "enabled": flags[key],
                "requires_root": False,
            }
            for key, count in GROUPS.items()
        ],
    }


def public():
    path = settings._path()
    if not path.is_file():
        return {
            "version": 1,
            "connection_version": 1,
            "groups": [
                {
                    "id": key,
                    "tool_count": count,
                    "enabled": False,
                    "requires_root": False,
                }
                for key, count in GROUPS.items()
            ],
        }
    try:
        with closing(
            sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            return _read_in(db)
    except sqlite3.Error:
        raise settings.Unavailable() from None


def authority(actor):
    from services.frogman import _allowed

    if not _allowed(actor) or actor.id.startswith("legacy:"):
        raise settings.Forbidden()
    settings._path()
    account = AccountStore().get(actor.id)
    if (
        not account
        or account.disabled
        or account.role != "admin"
        or not {"config.read", "config.approve"} <= account.capabilities
    ):
        raise settings.Forbidden()
    return account.token_version, account.session_generation


def save(body, *, actor, authority_stamp=None):
    stamp = authority(actor) if authority_stamp is None else authority_stamp
    settings._path()
    store = AccountStore()
    with store.transaction() as db:
        row = db.execute(
            "SELECT role,disabled,token_version,session_generation FROM accounts WHERE id=?",
            (actor.id,),
        ).fetchone()
        from services.frogman import _allowed

        if (
            not _allowed(actor)
            or actor.id.startswith("legacy:")
            or not row
            or row[0] != "admin"
            or row[1]
            or tuple(row[2:]) != tuple(stamp)
        ):
            raise settings.Forbidden()
        before = _read_in(db)
        connection = settings._read_in(db)
        if (
            before["version"] != body.expected
            or connection["version"] != body.connection_version
        ):
            raise settings.Stale()
        if any(body.enabled.values()) and not (
            connection["enabled"] and connection["origin"] and connection["token"]
        ):
            raise settings.Invalid()
        db.execute(
            "CREATE TABLE IF NOT EXISTS frogman_groups(id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL,connection_version INTEGER NOT NULL,enabled TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR REPLACE INTO frogman_groups VALUES(1,?,?,?)",
            (
                before["version"] + 1,
                connection["version"],
                json.dumps(body.enabled, sort_keys=True),
            ),
        )
        account_audit.enqueue(
            db,
            actor=actor_from_principal(actor),
            target="frogman",
            summary="Changed reviewed passive Frogman groups",
            changes=[
                {
                    "path": "frogman.groups",
                    "before": {r["id"]: r["enabled"] for r in before["groups"]},
                    "after": body.enabled,
                }
            ],
        )
        result = _read_in(db)
    account_audit.deliver_after_write(store)
    return result
