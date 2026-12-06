"""Match provider readiness to the instance keys actually used for calls."""
from dataclasses import dataclass
from pathlib import Path
import sqlite3

import settings
from services.agent_writes import _agent_reader
from services.onboarding import effective_config
from services.viewer_projection import display_id
from src.config.normalization import normalize_pipelines

_ROLES = ("stt", "llm", "tts")


@dataclass
class ProviderScope:
    configured: set
    direct: set
    pipelines: dict
    roster_known: bool

    @property
    def used(self):
        return self.direct | {key for parts in self.pipelines.values() for key in parts.values()}


def active_agent_routes():
    targets, pipeline_targets = set(), set()
    roster_known = False
    try:
        with _agent_reader() as db:
            if db is not None:
                # The engine prefers an agent's pipeline over its provider override.
                columns = {column[1] for column in db.execute("PRAGMA table_info(agents)")}
                pipeline_column = "json_extract(extra_json,'$.pipeline')" if "extra_json" in columns else "NULL"
                rows = db.execute(f"SELECT DISTINCT provider, {pipeline_column} FROM agents WHERE is_active=1")
                for provider, pipeline in rows:
                    target = display_id(pipeline or provider, None)
                    if target:
                        (pipeline_targets if pipeline else targets).add(target)
                roster_known = True
    except (OSError, sqlite3.Error):
        pass  # Explicit default routes can still be evaluated.
    return targets, pipeline_targets, roster_known


def configured_scope():
    # A missing base or unreadable override cannot prove a provider was removed.
    if not Path(settings.CONFIG_PATH).is_file():
        return None
    config = effective_config()
    targets = set()
    pipeline_targets = set()
    active_pipeline = display_id(config.get("active_pipeline"), None)
    if active_pipeline:
        pipeline_targets.add(active_pipeline)
    agent_targets, agent_pipelines, roster_known = active_agent_routes()
    targets.update(agent_targets)
    pipeline_targets.update(agent_pipelines)
    normalize_pipelines(config)
    default = display_id(config["default_provider"], None)
    if default:
        targets.add(default)
    providers = config.get("providers") or {}
    configured = {name for name in providers if display_id(name, None)}
    direct = targets & configured
    pipeline_targets.update(targets - direct)
    pipelines = {}
    for name, pipeline in config["pipelines"].items():
        parts = {role: key for role in _ROLES if (key := display_id(pipeline.get(role), None))}
        configured.update(parts.values())
        if name in pipeline_targets:
            pipelines[name] = parts
    return ProviderScope(configured, direct, pipelines, roster_known)


def provider_facts(snapshot, scope):
    engine = (snapshot.get("components") or {}).get("ai_engine") or {}
    stamp = engine.get("updated_at")
    if (scope is None or engine.get("freshness") != "fresh" or engine.get("state") not in {"ready", "degraded"}
            or not isinstance(stamp, str)):
        return None, None
    details = engine.get("details") or {}
    readings = {}
    direct = details.get("providers")
    reported_pipelines = details.get("pipelines")
    used = scope.used
    # Preserve instance aliases. Two instances using the same implementation
    # can have different credentials, pipelines and readiness.
    for key, row in (direct.items() if isinstance(direct, dict) else ()):
        if key in used and isinstance(row, dict) and type(row.get("ready")) is bool:
            readings[key] = row["ready"]
    for pipeline, parts in scope.pipelines.items():
        live = reported_pipelines.get(pipeline) if isinstance(reported_pipelines, dict) else None
        if not isinstance(live, dict):
            continue
        failures = live.get("failures")
        if not isinstance(failures, list):
            failures = []
        for role, key in parts.items():
            if live.get(role) != key:
                continue  # Runtime still has an older pipeline binding.
            if any(isinstance(f, dict) and f.get("key") == key and f.get("component") == role for f in failures):
                readings[key] = False
            elif live.get("valid") is True and live.get("healthy") is True:
                readings.setdefault(key, True)
    return stamp, readings
