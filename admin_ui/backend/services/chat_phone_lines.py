"""Granted, current registration names and audited exact-object aliases.

The helper returns only a humanized object label and its opaque exact ID. Neither
ARI endpoint roles nor server/auth strings are a source of phone-line identity.
"""

import asyncio
import json
import math
import re
import time
import unicodedata
from fastapi import HTTPException
from services import account_audit, pbx_commands, chat_authority
from services.accounts import AccountStore, _account
from services.principal import Principal

LIMITATIONS = "This checks the configured outgoing phone-line connection, not whether incoming calls can arrive."


def safe_name(value):
    from services.credential_spans import credential_spans

    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= 80
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
        or any(c in value for c in "<>\\")
        or re.search(r"(?:\d[ ._-]*){7}", value)
        or credential_spans(value, template=True)
    ):
        raise ValueError(
            "Use a short single-line display name without phone numbers or credentials."
        )
    return " ".join(value.split())


def create_tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_phone_line_names(id INTEGER PRIMARY KEY CHECK(id=1),document TEXT NOT NULL,version INTEGER NOT NULL)"
    )
    db.execute("INSERT OR IGNORE INTO chat_phone_line_names VALUES(1,'{}',1)")


def _state(db):
    create_tables(db)
    row = db.execute(
        "SELECT document,version FROM chat_phone_line_names WHERE id=1"
    ).fetchone()
    value = json.loads(row[0])
    if (
        not isinstance(value, dict)
        or len(value) > 500
        or type(row[1]) is not int
        or row[1] < 1
    ):
        raise ValueError("Phone line names unavailable.")
    if any(
        not re.fullmatch("[0-9a-f]{24}", key) or safe_name(name) != name
        for key, name in value.items()
    ):
        raise ValueError("Phone line names unavailable.")
    return value, row[1]


def _actor(db, store, principal, write=False):
    if isinstance(principal, chat_authority.ChatPrincipal):
        if (
            principal.group_id is not None
            or principal.audience != "direct"
            or not chat_authority.current_in(db, store, principal)
        ):
            raise HTTPException(403, "Named direct administrator access is required.")
        person = principal.on_behalf_of
    else:
        person = principal
    if (
        not person
        or person.kind != "user"
        or person.on_behalf_of is not None
        or person.id == "recovery"
    ):
        raise HTTPException(403, "A named administrator session is required.")
    row = store._named(db, person.id)
    account = _account(row) if row else None
    needed = {"config.read"} | ({"config.approve"} if write else set())
    if (
        account is None
        or account.disabled
        or account.role != "admin"
        or not needed <= account.capabilities
    ):
        raise HTTPException(403, "Current administrator permission is required.")
    return Principal("user", account.id, account.username, account.capabilities, True)


async def _sample(person):
    return await pbx_commands.read_registration_directory(person)


def _format(sample, aliases, version):
    unknown = {
        "version": version,
        "coverage": "unknown",
        "observed_at": None,
        "reason": "Phone line names could not be verified. Enable outgoing phone-line checks in Alerts, then refresh. If they remain unavailable, check the Asterisk connection and installed AVA version.",
        "lines": [],
        "limitations": LIMITATIONS,
    }
    now = time.time()
    if (
        not isinstance(sample, pbx_commands.RegistrationDirectory)
        or sample.coverage != "known"
        or not math.isfinite(sample.observed_at)
        or not now - 15 <= sample.observed_at <= now + 5
    ):
        return unknown
    try:
        lines = [
            {
                "id": r.registration_id,
                "name": aliases.get(r.registration_id, safe_name(r.default_name)),
                "default_name": safe_name(r.default_name),
                "status": r.status,
                "custom_name": r.registration_id in aliases,
            }
            for r in sample.registrations
        ]
    except ValueError:
        return unknown
    return {
        **unknown,
        "coverage": "known",
        "observed_at": sample.observed_at,
        "reason": None,
        "lines": lines,
    }


async def view(principal):
    store = AccountStore()
    with store.transaction() as db:
        person = _actor(db, store, principal)
        _state(db)
    try:
        async with asyncio.timeout(4):
            sample = await _sample(person)
    except (TimeoutError, OSError, ValueError):
        sample = None
    with store.transaction() as db:
        _actor(db, store, principal)
        aliases, version = _state(db)
        return _format(sample, aliases, version)


async def name(principal, line_id, *, expected, value):
    if not isinstance(line_id, str) or not re.fullmatch("[0-9a-f]{24}", line_id):
        raise HTTPException(404, "Phone line not found.")
    try:
        value = safe_name(value) if value is not None else None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    store = AccountStore()
    with store.transaction() as db:
        person = _actor(db, store, principal, True)
        _state(db)
    try:
        async with asyncio.timeout(4):
            sample = await _sample(person)
    except (TimeoutError, OSError, ValueError):
        sample = None
    with store.transaction() as db:
        actor = _actor(db, store, principal, True)
        aliases, version = _state(db)
        if type(expected) is not int or expected != version:
            raise HTTPException(409, "Phone line names changed. Refresh before saving.")
        current = _format(sample, aliases, version)
        if current["coverage"] != "known":
            raise HTTPException(503, current["reason"])
        if line_id not in {r["id"] for r in current["lines"]}:
            raise HTTPException(
                409, "This phone line is no longer verified. Refresh before naming it."
            )
        if value is not None and any(
            r["id"] != line_id and r["name"].casefold() == value.casefold()
            for r in current["lines"]
        ):
            raise HTTPException(422, "Choose a distinct name for this phone line.")
        old = aliases.get(line_id)
        if old != value:
            if value is None:
                aliases.pop(line_id, None)
            else:
                aliases[line_id] = value
            if len(aliases) > 500:
                raise HTTPException(409, "Phone line naming capacity reached.")
            db.execute(
                "UPDATE chat_phone_line_names SET document=?,version=version+1 WHERE id=1",
                (json.dumps(aliases, sort_keys=True),),
            )
            from services.revisions import Actor

            account_audit.enqueue(
                db,
                actor=Actor(actor.name, "user", actor.id),
                target="ava_bot",
                summary="Named a phone line",
                changes=[
                    {
                        "path": "phone_lines." + line_id + ".name",
                        "before": old,
                        "after": value,
                    }
                ],
            )
            version += 1
        result = _format(sample, aliases, version)
    account_audit.deliver_after_write(store)
    return result


def resolve(snapshot, name=None):
    if snapshot["coverage"] != "known":
        return {"state": "unavailable", "question": snapshot["reason"], "choices": []}
    rows = snapshot["lines"]
    normalized = " ".join(unicodedata.normalize("NFKC", name or "").casefold().split())
    if normalized in {
        "",
        "the line",
        "the main line",
        "our phone line",
        "the phone line",
        "main line",
    }:
        selected = rows if len(rows) == 1 else []
    else:
        selected = [
            r
            for r in rows
            if normalized
            in {
                " ".join(unicodedata.normalize("NFKC", r[field]).casefold().split())
                for field in ("name", "default_name")
            }
        ]
    if len(selected) == 1:
        return {"state": "resolved", "line": selected[0]}
    choices = sorted({r["name"] for r in rows})[:8]
    question = (
        "Which phone line do you mean: " + ", ".join(choices) + "?"
        if choices
        else "Which phone line do you mean? No current named outgoing registration could be verified."
    )
    return {
        "state": "ambiguous" if rows else "unavailable",
        "question": question,
        "choices": choices,
    }
