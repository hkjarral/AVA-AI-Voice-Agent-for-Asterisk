"""Positive transfer aliases in the active agents' effective configuration."""

import json
import sqlite3
import unicodedata
from services import chat_phone_lines as lines
from services.accounts import AccountStore


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def extension_directory():
    from services.agent_writes import _agent_reader
    from services.chat_alert_sources import _config
    from src.tools.runtime_config import resolve_agent_tool_config

    cfg = _config()
    result = []
    with _agent_reader() as db:
        if db is None:
            return None
        rows = db.execute(
            "SELECT slug,display_name,tools_json,tool_configs_json FROM agents WHERE is_active=1 ORDER BY slug LIMIT 501"
        ).fetchall()
        if len(rows) > 500:
            return None
        for row in rows:
            selected = json.loads(row["tools_json"] or "[]")
            if not isinstance(selected, list) or not {
                "blind_transfer",
                "attended_transfer",
                "live_agent_transfer",
            }.intersection(selected):
                continue
            effective = resolve_agent_tool_config(cfg, row["tool_configs_json"]).config
            transfer = (effective.get("tools") or {}).get("transfer") or {}
            tech = transfer.get("technology", "PJSIP")
            if tech not in {"PJSIP", "SIP"}:
                continue
            agents = set()
            for value in (
                row["slug"],
                row["slug"].replace("_", " "),
                row["display_name"],
            ):
                try:
                    agents.add(lines.safe_name(value))
                except ValueError:
                    pass
            destinations = transfer.get("destinations") or {}
            if not isinstance(destinations, dict):
                return None
            for alias, destination in destinations.items():
                if not isinstance(alias, str):
                    continue
                if (
                    not isinstance(destination, dict)
                    or destination.get("type") != "extension"
                ):
                    continue
                import re

                target = destination.get("target")
                if not isinstance(target, str) or not re.fullmatch(
                    "[0-9]{1,6}", target
                ):
                    continue
                names = set()
                for value in (
                    alias,
                    alias.replace("_", " "),
                    destination.get("description"),
                ):
                    try:
                        names.add(lines.safe_name(value))
                    except ValueError:
                        pass
                if names:
                    result.append(
                        {
                            "resource": target,
                            "technology": tech,
                            "agents": sorted(agents),
                            "names": sorted(names),
                        }
                    )
                if len(result) > 500:
                    return None
    return result


def resolve_extension(principal, name=None, agent=None):
    store = AccountStore()
    with store.transaction() as db:
        lines._actor(db, store, principal)
    try:
        rows = extension_directory()
    except (ValueError, TypeError, OSError, sqlite3.Error):
        rows = None
    if rows is None:
        return {
            "state": "unavailable",
            "question": "Which configured extension phone do you mean? The current transfer directory is unavailable.",
            "choices": [],
        }
    if agent:
        rows = [row for row in rows if norm(agent) in {norm(a) for a in row["agents"]}]
    named = [
        row for row in rows if name and norm(name) in {norm(a) for a in row["names"]}
    ]
    if not name:
        named = rows if agent else []
    targets = {(r["technology"], r["resource"]) for r in named}
    if len(targets) == 1:
        technology, resource = next(iter(targets))
        return {
            "state": "resolved",
            "resource": resource,
            "technology": technology,
            "directory": rows,
        }
    candidates = named or rows
    choices = sorted({alias for row in candidates for alias in row["names"]})[:8]
    return {
        "state": "ambiguous" if candidates else "unavailable",
        "question": (
            "Which configured extension phone do you mean: " + ", ".join(choices) + "?"
            if choices
            else "Which configured extension phone do you mean? No current transfer alias matches that name."
        ),
        "choices": choices,
    }
