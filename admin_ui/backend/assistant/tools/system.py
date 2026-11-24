"""Read-only system and provider health, and selected running engine settings."""

import asyncio
from typing import Literal, get_args

import httpx
from pydantic import BaseModel, ConfigDict, Field

from api import live_status
from api.system import _ai_engine_health_urls, _get_health_api_token
from src.core.assistant_settings import public_settings
from assistant.bounds import BoundedResult
from assistant.registry import direct_admin, tool
from services.viewer_projection import display_id
from services import connection_check


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


HealthState = Literal["ready", "degraded", "error", "unreachable", "stale", "warning", "disabled", "unknown"]
_HEALTH_STATES = frozenset(get_args(HealthState))


def _health_state(value):
    return value if isinstance(value, str) and value in _HEALTH_STATES else "unknown"


class Component(BaseModel):
    name: str
    state: HealthState


class OpenAlert(BaseModel):
    id: str
    kind: str
    subject: str
    severity: str
    summary: str
    href: str


class Health(BoundedResult):
    state: HealthState
    components: list[Component]
    checks: list[connection_check.Check] | None = Field(None, exclude_if=lambda value: value is None)
    alerts: list[OpenAlert] = Field(default_factory=list)


class Provider(BaseModel):
    name: str
    ready: bool | None


class Providers(BaseModel):
    available: bool
    providers: list[Provider]


class SectionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section: Literal["vad", "barge_in", "streaming", "llm", "audio_transport"]


class SettingsResult(BaseModel):
    section: str
    available: bool
    settings: dict[str, bool | int | float | str]


@tool("system_health", capability="config.read", args=NoArgs, returns=Health,
      summary="Read the status hub's overall state and component states.")
async def system_health(principal, args):
    from services.alerts import list_alerts
    snapshot, checks = await asyncio.gather(live_status.get_live_status(), connection_check.run_checks())
    if not direct_admin(principal):
        snapshot = live_status._viewer_snapshot(snapshot)
    return {
        "checks": [row.model_dump() for row in checks],
        "alerts": await list_alerts(state="open", limit=10, include_calls=principal.has("calls.read"), priority=True),
        "state": _health_state(snapshot.get("summary", {}).get("state")),
        "components": [
            {"name": name, "state": _health_state(item.get("state"))}
            for name, item in snapshot.get("components", {}).items() if isinstance(item, dict)
        ],
    }


@tool("provider_health", capability="config.read", args=NoArgs, returns=Providers,
      summary="Read provider readiness last reported by the engine.")
async def provider_health(principal, args):
    snapshot = await live_status.get_live_status()
    engine = snapshot.get("components", {}).get("ai_engine", {})
    raw = (engine.get("details") or {}).get("providers")
    if (engine.get("state") not in ("ready", "degraded") or
            engine.get("freshness") in ("expired", "stale") or not isinstance(raw, dict) or not raw):
        return {"available": False, "providers": []}
    providers = []
    for name, item in raw.items():
        if isinstance(item, dict) and (direct_admin(principal) or display_id(name, None) is not None):
            ready = item.get("ready")
            providers.append({"name": name, "ready": ready if type(ready) is bool else None})
    return {"available": bool(providers), "providers": providers}


async def _read_settings(section):
    urls = await asyncio.to_thread(_ai_engine_health_urls, "/config/state")
    token = await asyncio.to_thread(_get_health_api_token)
    headers = {"Authorization": "Bearer " + token} if token else {}
    async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
        for url in urls:
            try:
                response = await client.get(url, params={"section": section}, headers=headers)
            except httpx.ConnectError:
                continue
            if response.status_code != 200:
                return None
            body = response.json()
            # Older engines return reconciliation metadata and ignore section.
            if isinstance(body, dict) and body.get("section") == section and isinstance(body.get("settings"), dict):
                return public_settings(section, body["settings"])
            return None
    return None


@tool("effective_settings", capability="config.read", args=SectionArgs, returns=SettingsResult,
      summary="Read a selected section from the configuration running in the engine.")
async def effective_settings(principal, args):
    try:
        settings = await asyncio.wait_for(_read_settings(args.section), timeout=3)
    except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
        settings = None
    return {"section": args.section, "available": settings is not None, "settings": settings or {}}
