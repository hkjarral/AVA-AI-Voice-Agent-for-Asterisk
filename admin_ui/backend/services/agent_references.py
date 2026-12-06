"""Referential integrity between saved Agents and configured pipelines/providers.

Agents live in SQLite while pipelines and providers live in YAML. Every check
here runs while the caller holds the shared configuration writer lock, so a
delete and an Agent assignment can never both commit against stale reads.
"""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import JSONResponse

_SECTIONS = {"pipeline": "pipelines", "provider": "providers"}


class AgentReferenceError(HTTPException):
    """HTTP error whose JSON body carries the referencing agents or field."""

    def __init__(self, status_code, body):
        super().__init__(status_code, body["detail"])
        self.body = body

    def response(self):
        return JSONResponse(status_code=self.status_code, content=self.body)


def agent_references(provider, extra_json):
    """Return the (field, name) pairs an Agent row routes through."""
    refs = set()
    if isinstance(provider, str) and provider.strip():
        refs.add(("provider", provider.strip()))
    try:
        extra = json.loads(extra_json) if isinstance(extra_json, str) else extra_json
    except (TypeError, ValueError):
        extra = None
    pipeline = extra.get("pipeline") if isinstance(extra, dict) else None
    if isinstance(pipeline, str) and pipeline.strip():
        refs.add(("pipeline", pipeline.strip()))
    return refs


def _names(config, field):
    section = config.get(_SECTIONS[field]) if isinstance(config, dict) else None
    return set(section) if isinstance(section, dict) else set()


def _current_config():
    from services.onboarding import effective_config
    try:
        return effective_config()
    except Exception:
        raise HTTPException(503, "Cannot verify pipeline and provider references. Repair the configuration and retry.") from None


def assert_agent_references(provider, extra_json, previous=None):
    """422 when a new or changed Agent reference names a missing pipeline/provider."""
    unchanged = agent_references(previous.get("provider"), previous.get("extra_json")) if previous else set()
    refs = sorted(agent_references(provider, extra_json) - unchanged)
    if not refs:
        return
    config = _current_config()
    for field, name in refs:
        if name not in _names(config, field):
            raise AgentReferenceError(422, {"detail": f"Unknown {field}", "field": field, "value": name})


def _agent_rows():
    import agents_store
    path = Path(os.getenv("AGENTS_DB_PATH") or agents_store.DB_DEFAULT)
    if not path.exists():
        return []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT slug, display_name, provider, extra_json FROM agents").fetchall()
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Cannot verify Agent usage. Repair the Agent store and retry.") from None


def assert_removed_unreferenced(old_config, new_config):
    """409 with the referencing Agent names when a used pipeline/provider is removed."""
    removed = {(field, name) for field in _SECTIONS
               for name in _names(old_config, field) - _names(new_config, field)}
    if not removed:
        return
    users = sorted({str(display_name or slug) for slug, display_name, provider, extra in _agent_rows()
                    if agent_references(provider, extra) & removed})
    if users:
        raise AgentReferenceError(409, {"detail": "In use by agents", "agents": users})


def dangling_references():
    """Describe saved Agent references to missing pipelines/providers (import warnings)."""
    config = _current_config()
    warnings = []
    for slug, display_name, provider, extra in _agent_rows():
        for field, name in sorted(agent_references(provider, extra)):
            if name not in _names(config, field):
                warnings.append(f"Agent {display_name or slug} references missing {field} {name}")
    return warnings
