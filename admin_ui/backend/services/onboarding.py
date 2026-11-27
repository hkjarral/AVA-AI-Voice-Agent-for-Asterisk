"""Non-secret onboarding progress. Configuration and Agents retain ownership of settings."""
import json
import logging
import os
import sqlite3
import uuid
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from threading import Lock

import settings
from services.fs import atomic_write_text


_effective_config_lock = Lock()
_effective_config_cache = None


class _ConfigChanged(OSError):
    """A document changed while its config snapshot was being assembled."""


def _file_identity(stat):
    # ctime also invalidates rewrites that deliberately preserve size and mtime.
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _config_identity(paths):
    identities = []
    for path in paths:
        try:
            identities.append(_file_identity(path.stat()))
        except (FileNotFoundError, NotADirectoryError):
            identities.append(None)
    return tuple(identities)


def _read_config_document(path, identity):
    from api.config import _safe_load_no_duplicates
    if identity is None:
        return None
    with path.open("r", encoding="utf-8") as stream:
        # Pin the opened inode, not just the name: an atomic replacement or
        # symlink change must never publish another file under this cache key.
        if _file_identity(os.fstat(stream.fileno())) != identity:
            raise _ConfigChanged("Configuration changed while reading")
        content = stream.read()
        if _file_identity(os.fstat(stream.fileno())) != identity:
            raise _ConfigChanged("Configuration changed while reading")
    value = _safe_load_no_duplicates(content)
    if value is not None and not isinstance(value, dict):
        raise ValueError("Configuration must be a YAML mapping")
    return value


def effective_config() -> dict:
    """Return an isolated, current config; never reuse a changed invalid file."""
    from api.config import _deep_merge_dicts
    global _effective_config_cache
    paths = tuple(Path(filename).absolute() for filename in (settings.CONFIG_PATH, settings.LOCAL_CONFIG_PATH))
    # A single cold reader parses both documents; concurrent health/page requests
    # share that result without sharing mutable dictionaries or caching errors.
    with _effective_config_lock:
        for _ in range(3):
            identities = _config_identity(paths)
            key = (paths, identities)
            if _effective_config_cache is not None and _effective_config_cache[0] == key:
                result = deepcopy(_effective_config_cache[1])
                if _config_identity(paths) == identities:
                    return result
                _effective_config_cache = None
                continue
            _effective_config_cache = None
            try:
                base, local = [_read_config_document(path, identity) for path, identity in zip(paths, identities)]
                # Validate an orphan local file, but never let it replace a missing base.
                merged = {} if identities[0] is None else (base or {})
                if identities[0] is not None and local is not None:
                    merged = _deep_merge_dicts(merged, local)
                result = deepcopy(merged)
            except Exception as exc:
                if isinstance(exc, _ConfigChanged) or _config_identity(paths) != identities:
                    continue
                raise
            if _config_identity(paths) == identities:
                _effective_config_cache = (key, merged)
                return result
        raise _ConfigChanged("Configuration changed repeatedly while reading")


def state_path() -> Path:
    return Path(settings.PROJECT_ROOT) / "data" / "operator" / "onboarding.json"


def read_state() -> dict:
    try:
        value = json.loads(state_path().read_text())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def write_state(stage: str) -> None:
    # Callers hold the shared configuration lock. Never persist keys/form drafts.
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(str(path), json.dumps({"version": 1, "stage": stage, "revision": uuid.uuid4().hex}) + "\n", mode_from_existing=True)


def active_agents() -> list[dict]:
    from agents_store import DB_DEFAULT
    path = Path(os.getenv("AGENTS_DB_PATH", DB_DEFAULT))
    if not path.exists():
        return []
    # Status checks must not create a DB and shadow pending legacy migration.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM agents WHERE is_active=1 ORDER BY is_default DESC, slug")]


def status() -> dict:
    stage = read_state().get("stage")
    if stage == "in_progress":
        return {"configured": False, "stage": stage, "resume_required": True}
    if stage in {"configuration_saved", "verified", "manual"}:
        return {"configured": True, "stage": stage, "resume_required": stage == "configuration_saved"}
    # Upgrades with real Agents or pending legacy Contexts are already configured.
    # A preflight-created .env alone is never evidence of completed setup.
    from agents_migration import merged_effective_contexts
    try:
        existing = bool(active_agents()) or bool(merged_effective_contexts(
            settings.CONFIG_PATH, str(Path(settings.CONFIG_PATH).parent / "contexts")
        ))
    except Exception:
        # Keep repair pages reachable when an existing config or DB is unreadable.
        logging.getLogger(__name__).warning("Could not classify existing setup; allowing configuration repair")
        existing = True
    return {"configured": existing, "stage": "existing" if existing else "not_started", "resume_required": False}


def handoff(config: dict) -> dict:
    from services.dialplan import agent_dialplan, stasis_app
    rows = active_agents()
    selected = next((row for row in rows if row.get("is_default")), None)
    app = stasis_app(config)
    return {
        "stage": read_state().get("stage", "existing"),
        "agent_slug": selected["slug"] if selected else None,
        "agent_provider": selected["provider"] if selected else None,
        "agent_pipeline": json.loads(selected.get("extra_json") or "{}").get("pipeline") if selected else None,
        "app_name": app,
        "dialplan": agent_dialplan(selected["slug"], app) if selected else None,
        "destination": "from-ai-agent,s,1",
        "audio_transport": config.get("audio_transport", "audiosocket"),
        "message": None if selected else "Select an active default Agent in Agents. If legacy import is pending, start the engine first.",
    }
