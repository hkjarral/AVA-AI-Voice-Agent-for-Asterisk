"""Admin editor for transactionally enforced calling controls in the history DB."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from src.core import oneshot_controls as core

SETTING_FIELDS = (
    "timezone",
    "window_start",
    "window_end",
    "daily_cap",
    "ring_timeout_seconds",
    "connected_cap_seconds",
    "outbound_agent_slug",
)


class Stale(ValueError):
    pass


def _zone():
    from services.chat_subscriptions import _zone as installation_zone

    return installation_zone()


def _accounts():
    from services.accounts import AccountStore

    return AccountStore().list()


def _agents():
    from services.agent_writes import _agent_reader
    from src.core.oneshot_content import agent_tools, validate_agent

    result = []
    with _agent_reader() as db:
        for row in db.execute("SELECT * FROM agents") if db is not None else ():
            agent = dict(row)
            try:
                validate_agent(agent)
                reason = None
            except ValueError as exc:
                reason = str(exc)
            result.append(
                {
                    "slug": agent["slug"],
                    "name": agent.get("display_name") or agent["slug"],
                    "eligible": reason is None,
                    "reason": reason,
                    "tools": agent_tools(agent),
                    "is_default": bool(agent.get("is_default")),
                }
            )
    return result


def _eligible_agents():
    return [{"slug": agent["slug"], "name": agent["name"]} for agent in _agents() if agent["eligible"]]


def _suggested(agents):
    eligible = [agent for agent in agents if agent["eligible"]]
    default = [agent for agent in eligible if agent["is_default"]]
    return (default or eligible or [{"slug": None}])[0]["slug"]


def _path():
    # This is the canonical OutboundStore / CallHistoryStore configuration.
    return Path(os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db")).resolve()


@contextmanager
def connection():
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=2)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA busy_timeout=2000")
        core.create_tables(db, timezone_name=_zone())
        from src.core.oneshot_jobs import create_tables as create_jobs

        create_jobs(db)
        db.execute(
            """CREATE TABLE IF NOT EXISTS chat_calling_audit(
            seq INTEGER PRIMARY KEY AUTOINCREMENT,event_id TEXT UNIQUE NOT NULL,ts TEXT NOT NULL,
            actor TEXT,actor_principal_id TEXT,target TEXT NOT NULL,summary TEXT NOT NULL,changes TEXT NOT NULL)"""
        )
        db.commit()
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def _audit(db, actor, summary, changes):
    db.execute(
        "INSERT INTO chat_calling_audit(event_id,ts,actor,actor_principal_id,target,summary,changes) VALUES(?,?,?,?,?,?,?)",
        (
            uuid4().hex,
            datetime.now(timezone.utc).isoformat(),
            actor.name,
            actor.id,
            "ava_bot",
            summary,
            json.dumps(changes, allow_nan=False),
        ),
    )


def flush_audit():
    from services.revisions import RevisionStore

    path = _path()
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=2)) as existing:
        if not existing.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_calling_audit'"
        ).fetchone():
            return
        if not existing.execute("SELECT 1 FROM chat_calling_audit LIMIT 1").fetchone():
            return
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        for event in db.execute("SELECT * FROM chat_calling_audit ORDER BY seq LIMIT 100").fetchall():
            RevisionStore().append_access_event(event)
            db.execute("DELETE FROM chat_calling_audit WHERE seq=?", (event["seq"],))


def _deliver():
    try:
        flush_audit()
    except Exception:
        logging.getLogger(__name__).warning("Calling control history delivery deferred")


def view():
    accounts = [
        account
        for account in _accounts()
        if not account.is_recovery and not account.disabled and "outbound.call" in account.capabilities
    ]
    agents = _agents()
    with connection() as db:
        values = core.read_in(db)
        overrides = dict(db.execute("SELECT account_id,daily_cap FROM chat_calling_caps"))
        total = db.execute("SELECT count(*) FROM chat_calling_dnc").fetchone()[0]
        return {
            "settings": values,
            "suppressed": [
                row[0] for row in db.execute("SELECT number FROM chat_calling_dnc ORDER BY number LIMIT 1000")
            ],
            "suppressed_total": total,
            "eligible_agents": [{"slug": agent["slug"], "name": agent["name"]} for agent in agents if agent["eligible"]],
            "agents": agents,
            "suggested_agent_slug": None if values["outbound_agent_slug"] else _suggested(agents),
            "accounts": [
                {
                    "id": account.id,
                    "name": account.username,
                    "daily_cap": overrides.get(account.id, values["daily_cap"]),
                }
                for account in accounts
            ],
            "bounds": core.BOUNDS,
        }


def configure(values, caps, *, expected, actor):
    if set(values) != set(SETTING_FIELDS):
        raise ValueError("All calling settings are required")
    core.validate_settings(values)
    if values["outbound_agent_slug"] is not None and values["outbound_agent_slug"] not in {
        row["slug"] for row in _eligible_agents()
    }:
        raise ValueError("Choose an eligible outbound agent")
    known = {account.id for account in _accounts() if not account.is_recovery and not account.disabled}
    if not isinstance(caps, dict) or any(
        key not in known or type(value) is not int or not 1 <= value <= 50 for key, value in caps.items()
    ):
        raise ValueError("Choose current accounts and daily caps from 1 to 50")
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old = core.read_in(db)
        if old["version"] != expected:
            raise Stale()
        old_values = {key: old[key] for key in SETTING_FIELDS}
        old_caps = dict(db.execute("SELECT account_id,daily_cap FROM chat_calling_caps"))
        if old_values != values or old_caps != caps:
            db.execute(
                """UPDATE chat_calling_settings SET timezone=?,window_start=?,window_end=?,daily_cap=?,
                ring_timeout_seconds=?,connected_cap_seconds=?,outbound_agent_slug=?,version=version+1 WHERE id=1""",
                tuple(values[key] for key in SETTING_FIELDS),
            )
            db.execute("DELETE FROM chat_calling_caps")
            db.executemany("INSERT INTO chat_calling_caps VALUES(?,?)", caps.items())
            _audit(
                db,
                actor,
                "Updated chat calling limits",
                [
                    {"path": "calling.settings", "before": old_values, "after": values},
                    {"path": "calling.account_caps", "before": old_caps, "after": caps},
                ],
            )
    _deliver()
    return view()


def suppress(number, *, expected, actor, remove=False):
    key = core.number_key(number)
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if core.read_in(db)["version"] != expected:
            raise Stale()
        exists = db.execute("SELECT 1 FROM chat_calling_dnc WHERE number=?", (key,)).fetchone() is not None
        if exists != (not remove):
            count_before = db.execute("SELECT count(*) FROM chat_calling_dnc").fetchone()[0]
            if not remove and count_before >= 10000:
                raise ValueError("The do-not-call list limit is 10000 entries")
            if remove:
                db.execute("DELETE FROM chat_calling_dnc WHERE number=?", (key,))
            else:
                db.execute(
                    "INSERT INTO chat_calling_dnc VALUES(?,?)", (key, datetime.now(timezone.utc).isoformat())
                )
            db.execute("UPDATE chat_calling_settings SET version=version+1 WHERE id=1")
            # History carries the operator's explicit list edit, not caller records.
            _audit(
                db,
                actor,
                "Removed a suppressed number" if remove else "Suppressed a number for chat calls",
                [
                    {
                        "path": "calling.do_not_call_count",
                        "before": count_before,
                        "after": count_before + (-1 if remove else 1),
                    }
                ],
            )
    _deliver()
    return view()
