"""Normalized live status endpoints for the dashboard.

Phase 0 intentionally uses existing Admin UI probes as the source of truth.
AI Engine and Local AI push publishers can feed the same hub later without
changing the browser contract.
"""

from __future__ import annotations

from services.route_policy import AUTHENTICATED, cap, credential, policy
import asyncio
from dataclasses import dataclass, field
from weakref import WeakKeyDictionary
import hmac
import json
import logging
import os
from typing import Any, Dict

from services.principal import Principal, get_principal, stream_principal
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from api import system as system_api
from services.status_hub import StatusHub, component


logger = logging.getLogger(__name__)
router = APIRouter()
publish_router = APIRouter()
status_hub = StatusHub()
@dataclass
class _ProbeTasks:
    poll: asyncio.Task | None = None
    refresh: asyncio.Task | None = None
    components: dict[str, asyncio.Task] = field(default_factory=dict)


_loop_tasks = WeakKeyDictionary()


def _task_state() -> _ProbeTasks:
    return _loop_tasks.setdefault(asyncio.get_running_loop(), _ProbeTasks())


def _track_task(state, slot, task, *, component_name=None):
    loop = asyncio.get_running_loop()
    def finished(done):
        if component_name is not None:
            if state.components.get(component_name) is done:
                state.components.pop(component_name, None)
        elif getattr(state, slot) is done:
            setattr(state, slot, None)
        if not done.cancelled():
            done.exception()  # Observe failures after all shielded readers leave.
        if state.poll is None and state.refresh is None and not state.components:
            if _loop_tasks.get(loop) is state:
                _loop_tasks.pop(loop, None)
    task.add_done_callback(finished)
    return task
_PUSH_COMPONENTS = {"ai_engine", "local_ai_server", "sessions"}
_PROBE_COMPONENTS = {"directories", "platform", "asterisk", "metrics"}


def _state_from_bool(ok: bool | None, *, degraded: bool = False) -> str:
    if ok is True:
        return "degraded" if degraded else "ready"
    if ok is False:
        return "unreachable"
    return "unknown"


def _exception_component(name: str, exc: BaseException) -> dict:
    return component(
        state="error",
        summary=f"{name} probe failed",
        errors=[f"{type(exc).__name__}: {exc}"],
    )


def _push_token() -> str:
    return (
        system_api._dotenv_value("LIVE_STATUS_PUSH_TOKEN")
        or system_api._dotenv_value("HEALTH_API_TOKEN")
        or os.getenv("LIVE_STATUS_PUSH_TOKEN")
        or os.getenv("HEALTH_API_TOKEN")
        or ""
    ).strip()


def _require_push_auth(authorization: str | None) -> None:
    token = _push_token()
    if not token:
        raise HTTPException(status_code=503, detail="live-status push is not configured")
    expected = f"Bearer {token}"
    if not hmac.compare_digest((authorization or "").encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="invalid live-status push token")


def normalize_push_payload(payload: Dict[str, Any]) -> Dict[str, dict]:
    """Normalize service-pushed component updates into the hub contract."""
    raw_components = payload.get("components")
    if raw_components is None and payload.get("component"):
        raw_components = {payload["component"]: payload}
    if not isinstance(raw_components, dict) or not raw_components:
        raise HTTPException(status_code=400, detail="components is required")

    source = str(payload.get("source") or "push")
    updates: Dict[str, dict] = {}
    for name, raw in raw_components.items():
        if name not in _PUSH_COMPONENTS:
            raise HTTPException(status_code=400, detail=f"unsupported component: {name}")
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail=f"component {name} must be an object")
        state = str(raw.get("state") or "").strip()
        summary = str(raw.get("summary") or "").strip()
        if not state or not summary:
            raise HTTPException(status_code=400, detail=f"component {name} requires state and summary")
        updates[name] = component(
            state=state,
            summary=summary,
            source="push",
            details=raw.get("details") if isinstance(raw.get("details"), dict) else {},
            metrics=raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {},
            warnings=raw.get("warnings") if isinstance(raw.get("warnings"), list) else [],
            errors=raw.get("errors") if isinstance(raw.get("errors"), list) else [],
            updated_at=raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else None,
        )
        if name == "sessions":
            from services.topology import session_details
            updates[name]["details"] = session_details(raw.get("details"), include_calls=True, include_names=False)
            updates[name]["summary"] = "Active call observation"
            updates[name]["metrics"] = {}
            updates[name]["warnings"] = []
            updates[name]["errors"] = []
        updates[name]["publisher"] = source
    return updates


def _read_pipeline_config() -> dict | None:
    try:
        return system_api._read_merged_config_dict_for_system()
    except Exception:
        logger.debug("Live status could not read YAML config for the pipeline LLM", exc_info=True)
        return None


def _read_topology_catalog() -> dict | None:
    try:
        from services.dashboard import topology_catalog
        return topology_catalog()
    except Exception:
        logger.debug("Live status could not read the topology catalog", exc_info=True)
        return None


def _builtin_llm_needed(catalog: Any, pipelines: dict | None = None, default_name: str | None = None) -> bool:
    """Same rule as the Dashboard (localRuntimeHealth): an enabled pipeline or local full agent needs the built-in LLM."""
    if (not isinstance(catalog, dict) or catalog.get("state") != "ready"
            or any(not isinstance(catalog.get(field), list) for field in ("agents", "providers", "pipelines"))):
        return True  # Usage unknown (e.g. agents DB unreadable): keep the built-in LLM required.

    def rows(field):
        return [row for row in catalog.get(field) or [] if isinstance(row, dict)]

    # Shorthand entries can be absent from the topology catalog. The saved
    # default alone cannot establish what other enabled pipelines require.
    covered = {p["name"] for p in rows("pipelines")
               if p.get("enabled") is not False and isinstance(p.get("name"), str)}
    if any(name != default_name and (not isinstance(entry, dict) or (
        entry.get("enabled") is not False and name not in covered
    )) for name, entry in (pipelines or {}).items()):
        return True
    if any(a.get("enabled") and (not isinstance(a.get("route"), dict) or a["route"].get("kind") == "unresolved") for a in rows("agents")):
        return True
    if any(p.get("enabled") is not False and (
        not isinstance(p.get("local_components"), list)
        or isinstance(p.get("component_kinds"), dict) and any(p["component_kinds"].get(role) is None for role in ("stt", "llm", "tts"))
    ) for p in rows("pipelines")):
        return True
    local_agents = {p.get("name") for p in rows("providers") if p.get("kind") == "local" and p.get("full_agent")}
    return any(
        p.get("enabled") is not False and "llm" in (p.get("local_components") or []) for p in rows("pipelines")
    ) or any(
        a.get("enabled") and isinstance(a.get("route"), dict) and a["route"].get("kind") == "provider"
        and a["route"].get("provider_instance") in local_agents for a in rows("agents")
    )


def _default_pipeline_llm(config: Any, catalog: Any = None) -> dict | None:
    """The saved default pipeline LLM configuration; runtime checks stay on the engine observation."""
    if not isinstance(config, dict):
        return None
    pipelines = config.get("pipelines") if isinstance(config.get("pipelines"), dict) else {}
    providers = config.get("providers") if isinstance(config.get("providers"), dict) else {}
    default = config.get("default_provider")
    if isinstance(default, str) and default not in pipelines and (default in providers or not config.get("active_pipeline")):
        return None  # The default route is a full agent, not a pipeline.
    # Normalization preserves active_pipeline, otherwise selects in definition order.
    name = config.get("active_pipeline") or next(iter(pipelines), None)
    pipeline = pipelines.get(name) if isinstance(name, str) else None
    if isinstance(pipeline, str):
        pipeline = {"provider": pipeline}
    elif isinstance(name, str) and name in pipelines and pipeline is None:
        pipeline = {"provider": default}
    if not isinstance(pipeline, dict):
        return None
    key = pipeline.get("llm") or f"{pipeline.get('provider') or default}_llm"
    key = key.get("provider") if isinstance(key, dict) else key
    if not key or not isinstance(key, str):
        return None
    # Same lookup as the pipeline orchestrator: the full component key, then its prefix (openai_llm -> openai).
    prefix = key.rsplit("_", 1)[0]
    candidates = (key, prefix)
    hydrated_kind = None
    if key in {"telnyx_llm", "telenyx_llm"}:
        # Both spellings share the hydrated factory unless an explicit typed
        # component later replaces it in _register_configured_llm_factories.
        explicit = providers.get(key)
        if not isinstance(explicit, dict) or not str(explicit.get("type") or "").strip():
            candidates = ("telnyx_llm", "telenyx_llm", "telnyx", "telenyx")
            hydrated_kind = "telnyx"
    elif key == "minimax_llm" and not providers.get(key):
        hydrated_kind = "minimax"
    resolved = next((k for k in candidates if isinstance(providers.get(k), dict)
                     and (providers[k] or key not in {"telnyx_llm", "telenyx_llm", "minimax_llm"})), None)
    if resolved is None:
        return None  # Unknown provider: do not assume the built-in LLM is unused.
    provider = providers[resolved]
    if key == "openai_llm" and isinstance(providers.get("openai"), dict) and providers["openai"].get("enabled") is not False:
        provider = {**providers["openai"], **provider}
    if provider.get("enabled") is False:
        return None
    # The orchestrator binds an untyped local_llm block to the built-in adapter and lower-cases explicit types.
    kind = hydrated_kind or str(provider.get("type") or "").strip().lower() or prefix
    if kind not in {"local", "openai", "ollama", "google", "telnyx", "telenyx", "minimax"}:
        return None
    from src.utils.provider_catalog import provider_default
    if kind == "google":
        provider = {"llm_model": provider_default("google", "llm_model"), **provider}
    elif kind in {"telnyx", "telenyx", "minimax"}:
        catalog_key = "telnyx" if kind == "telenyx" else kind
        provider = {"chat_model": provider_default(catalog_key, "chat_model"), **provider}
    elif kind == "openai":
        provider = {"chat_model": provider_default("openai", "chat_model"), "max_tokens": 200, **provider}
    options = (pipeline.get("options") or {}).get("llm") if isinstance(pipeline.get("options"), dict) else None
    options = options if isinstance(options, dict) else {}

    def first(sources, *fields):
        return next((src[f] for src in sources for f in fields if src.get(f) is not None), None)

    # Model, reply limit and context follow the fields each adapter actually reads.
    context = None
    if kind == "ollama":
        model, max_tokens = first((options, provider), "model") or "llama3.2", first((options, provider), "max_tokens") or 200
        context = first(({**provider, **options},), "num_ctx", "context_window", "context_length")  # Adapter's merged-dict order.
    elif kind == "google":
        model, max_tokens = first((options,), "model") or provider.get("llm_model"), first((options,), "max_output_tokens")
    elif kind in {"telnyx", "telenyx", "minimax"}:
        model = first((options,), "chat_model", "model") or provider.get("chat_model")
        max_tokens = first((options, provider), "max_tokens")
    else:
        model = first((options,), "chat_model", "model") or provider.get("chat_model")
        # OpenAI-compatible adapter: pipeline token options replace the provider's.
        token_fields = ("max_completion_tokens", "max_tokens")
        tokens = options if any(f in options for f in token_fields) else provider
        max_tokens = first((tokens,), *token_fields)
    return {
        "pipeline": name,
        "provider": key,
        "type": kind,
        "local": kind == "local",
        "model": model,
        "max_tokens": max_tokens,
        "temperature": first((options, provider), "temperature"),
        "context": context,
        "builtin_llm_needed": _builtin_llm_needed(catalog, pipelines, name),
    }


def _builtin_llm_required(runtime_mode: Any, pipeline_llm: dict | None) -> bool:
    """Minimal mode leaves the built-in LLM unloaded on purpose; that is fine only when the default pipeline uses another LLM."""
    return (
        runtime_mode != "minimal" or not pipeline_llm
        or bool(pipeline_llm.get("local")) or bool(pipeline_llm.get("builtin_llm_needed"))
    )


def normalize_probe_results(results: Dict[str, Any]) -> Dict[str, dict]:
    """Convert existing dashboard probe responses into one stable status model."""
    components: Dict[str, dict] = {}

    health = results.get("health")
    if isinstance(health, BaseException):
        components["ai_engine"] = _exception_component("AI Engine", health)
        components["local_ai_server"] = _exception_component("Local AI Server", health)
    else:
        health = health or {}
        ai = health.get("ai_engine") or {}
        ai_details = ai.get("details") or {}
        ai_connected = ai.get("status") == "connected"
        ai_health_status = str(ai_details.get("status") or "healthy").lower()
        providers = ai_details.get("providers") or {}
        provider_warnings = [
            f"{name}: {info.get('reason') or 'not ready'}"
            for name, info in providers.items()
            if isinstance(info, dict) and info.get("ready") is False
        ]
        ai_warnings = []
        if ai.get("warning"):
            ai_warnings.append(ai["warning"])
        ai_warnings.extend(provider_warnings)
        if ai_connected and ai_health_status not in {"healthy", "ok"}:
            ai_warnings.append(f"health status: {ai_health_status}")
        if ai_connected and ai_details.get("ari_connected") is False:
            ai_warnings.append("ARI disconnected")
        ai_degraded = ai_connected and (
            bool(provider_warnings)
            or ai_health_status not in {"healthy", "ok"}
            or ai_details.get("ari_connected") is False
        )
        components["ai_engine"] = component(
            state=_state_from_bool(ai_connected, degraded=ai_degraded),
            summary=(
                "AI Engine degraded"
                if ai_degraded
                else "AI Engine connected" if ai_connected else "AI Engine unreachable"
            ),
            details={
                "config_hash": ai_details.get("config_hash"),
                "ari_connected": ai_details.get("ari_connected"),
                "audio_transport": ai_details.get("audio_transport"),
                "active_calls": ai_details.get("active_calls", 0),
                "active_sessions": ai_details.get("active_sessions", 0),
                "asterisk_channels": ai_details.get("asterisk_channels", 0),
                "providers": providers,
                "pipelines": ai_details.get("pipelines") or {},
                "default_target": ai_details.get("default_target"),
                "local_full_agent_in_use": ai_details.get("local_full_agent_in_use"),
                "probe": ai.get("probe") or {},
            },
            warnings=ai_warnings,
            errors=[] if ai_connected else [ai_details.get("error") or "AI Engine health endpoint unreachable"],
        )

        local = health.get("local_ai_server") or {}
        local_details = local.get("details") or {}
        local_connected = local.get("status") == "connected"
        local_config = local_details.get("config") or {}
        startup_errors = local_config.get("startup_errors") or {}
        models = local_details.get("models") or {}
        runtime_mode = local_config.get("runtime_mode")
        pipeline_llm = _default_pipeline_llm(results.get("config"), results.get("catalog"))
        required = {
            name: value for name, value in models.items()
            if isinstance(value, dict) and (name != "llm" or _builtin_llm_required(runtime_mode, pipeline_llm))
        }
        model_count = len(required)
        loaded_count = sum(1 for value in required.values() if value.get("loaded") is True)
        local_degraded = (
            bool(local_config.get("degraded"))
            or bool(startup_errors)
            or (model_count > 0 and loaded_count < model_count)
        )
        local_warnings = []
        if local.get("warning"):
            local_warnings.append(local["warning"])
        local_warnings.extend([f"{key}: {value}" for key, value in startup_errors.items()])
        components["local_ai_server"] = component(
            state=_state_from_bool(local_connected, degraded=local_degraded),
            summary=(
                f"Local AI connected, {loaded_count}/{model_count} models loaded"
                + (" (built-in LLM off in minimal mode)" if isinstance(models.get("llm"), dict) and "llm" not in required else "")
                if local_connected
                else "Local AI unreachable"
            ),
            details={
                "models": models,
                "runtime_mode": runtime_mode,
                "pipeline_llm": pipeline_llm,
                "mock_models": local_config.get("mock_models") is True,
                "degraded": local_config.get("degraded"),
                "gpu": local_details.get("gpu") or {},
                "probe": local.get("probe") or {},
            },
            warnings=local_warnings,
            errors=[] if local_connected else [local_details.get("error") or "Local AI status WebSocket unreachable"],
        )

    sessions = results.get("sessions")
    if isinstance(sessions, BaseException):
        components["sessions"] = _exception_component("Sessions", sessions)
    else:
        sessions = sessions or {}
        from services.topology import session_details
        safe_sessions = session_details(sessions, include_calls=True, include_names=False)
        reachable = sessions.get("reachable")
        components["sessions"] = component(
            state=_state_from_bool(reachable), summary="Active call observation",
            details=safe_sessions,
        )

    directories = results.get("directories")
    if isinstance(directories, BaseException):
        components["directories"] = _exception_component("Audio directories", directories)
    else:
        directories = directories or {}
        overall = directories.get("overall")
        dir_state = "ready" if overall == "healthy" else "degraded" if overall == "warning" else "error"
        errors = [
            f"{name}: {check.get('message')}"
            for name, check in (directories.get("checks") or {}).items()
            if isinstance(check, dict) and check.get("status") == "error"
        ]
        warnings = [
            f"{name}: {check.get('message')}"
            for name, check in (directories.get("checks") or {}).items()
            if isinstance(check, dict) and check.get("status") == "warning"
        ]
        components["directories"] = component(
            state=dir_state,
            summary=f"Audio directories {overall or 'unknown'}",
            details=directories,
            warnings=warnings,
            errors=errors,
        )

    platform = results.get("platform")
    if isinstance(platform, BaseException):
        components["platform"] = _exception_component("Platform", platform)
    else:
        platform = platform or {}
        summary = platform.get("summary") or {}
        checks = platform.get("checks") or []
        ready = summary.get("ready")
        has_warnings = bool(summary.get("warnings"))
        has_errors = bool(summary.get("errors"))
        platform_state = "ready"
        if ready is not True:
            platform_state = "error"
        elif has_warnings or has_errors:
            platform_state = "degraded"
        components["platform"] = component(
            state=platform_state,
            summary=f"{summary.get('passed', 0)}/{summary.get('total_checks', 0)} platform checks passed",
            details=platform,
            warnings=[c.get("message") for c in checks if isinstance(c, dict) and c.get("status") == "warning"],
            errors=[c.get("message") for c in checks if isinstance(c, dict) and c.get("status") == "error"],
        )

    asterisk = results.get("asterisk")
    if isinstance(asterisk, BaseException):
        components["asterisk"] = _exception_component("Asterisk", asterisk)
    else:
        asterisk = asterisk or {}
        live = asterisk.get("live") or {}
        reachable = live.get("ari_reachable")
        app_registered = live.get("app_registered")
        degraded = reachable is True and app_registered is False
        components["asterisk"] = component(
            state=_state_from_bool(reachable, degraded=degraded),
            summary="Asterisk ARI reachable" if reachable else "Asterisk ARI unreachable",
            details=asterisk,
            warnings=[] if app_registered or reachable is not True else ["Stasis app is not registered"],
            errors=[] if reachable else ["Asterisk ARI is not reachable"],
        )

    metrics = results.get("metrics")
    if isinstance(metrics, BaseException):
        components["metrics"] = _exception_component("System metrics", metrics)
    else:
        components["metrics"] = component(
            state="ready",
            summary="System metrics available",
            metrics=metrics or {},
        )

    return components


async def probe_live_status() -> Dict[str, Any]:
    probes = {
        "health": system_api.get_system_health,
        "sessions": system_api.get_active_sessions,
        "directories": system_api.get_directory_health,
        "platform": system_api.get_platform,
        "asterisk": system_api.asterisk_status,
        "metrics": system_api.get_system_metrics,
    }

    async def observe(name, probe):
        names = {"ai_engine", "local_ai_server"} if name == "health" else {name}
        # Start the direct evidence clock before the concurrent health checks.
        # Neither slower siblings nor config reads should extend its lifetime.
        started = status_hub.probe_clock() if name == "health" else None
        try:
            result = await probe()
            # Missing siblings are pending; never replace their observations.
            extra = {
                "config": await asyncio.to_thread(_read_pipeline_config),
                "catalog": await asyncio.to_thread(_read_topology_catalog),
            } if name == "health" else {}
            normalized = normalize_probe_results({name: result, **extra})
        except Exception as exc:
            result = exc
            # Malformed responses fail as observations too, rather than leaking
            # a task exception and leaving the component apparently pending.
            normalized = {key: _exception_component(key, exc) for key in names}
        await status_hub.upsert_components(
            {key: value for key, value in normalized.items() if key in names},
            engine_probe_started_at=started,
        )
        return name, result

    state = _task_state()
    tasks = []
    for name, probe in probes.items():
        task = state.components.get(name)
        if task is None or task.done():
            task = asyncio.create_task(observe(name, probe), name="live-status-" + name)
            state.components[name] = task
            _track_task(state, "components", task, component_name=name)
        tasks.append(task)
    # An optional slow component must neither stall the next sessions sample nor
    # spawn duplicate thread work each poll. Retain its task until it truly ends.
    done, _ = await asyncio.wait(tasks, timeout=_initial_probe_timeout_seconds())
    return dict(task.result() for task in done)


def _start_refresh() -> asyncio.Task:
    state = _task_state()
    if state.refresh is None or state.refresh.done():
        async def refresh():
            await probe_live_status()
            # Each observation is published when it arrives; batch completion
            # must not reset the freshness of a previously observed component.
            return await status_hub.snapshot()
        state.refresh = _track_task(state, "refresh", asyncio.create_task(refresh(), name="live-status-refresh"))
    return state.refresh


async def refresh_live_status() -> dict:
    # Reader timeouts cancel only their wait, never the shared producer.
    return await asyncio.shield(_start_refresh())


def _poll_interval_seconds() -> float:
    raw = (
        system_api._dotenv_value("LIVE_STATUS_POLL_INTERVAL_SECONDS")
        or os.getenv("LIVE_STATUS_POLL_INTERVAL_SECONDS")
        or "10"
    ).strip()
    try:
        import math
        value=float(raw)
        return max(2.0,value) if math.isfinite(value) else 10.0
    except ValueError:
        return 10.0


def _initial_probe_timeout_seconds() -> float:
    raw = (
        system_api._dotenv_value("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS")
        or os.getenv("LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS")
        or "2"
    ).strip()
    try:
        return max(0.1, float(raw))
    except ValueError:
        return 2.0


def _ensure_probe_loop() -> None:
    status_hub.configure_cadence(_poll_interval_seconds())
    state = _task_state()
    if state.poll and not state.poll.done():
        return
    state.poll = _track_task(state, "poll", asyncio.create_task(_probe_loop(), name="live-status-probe-loop"))


async def stop_probe_loop() -> None:
    # An app lifespan can stop only producers owned by its running event loop.
    # Never cancel, await or adopt tasks from a foreign or already closed loop.
    state = _loop_tasks.pop(asyncio.get_running_loop(), None)
    if state is None:
        return
    tasks = [task for task in (state.poll, state.refresh, *state.components.values()) if task is not None]
    state.poll = state.refresh = None
    state.components.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _probe_loop() -> None:
    while True:
        status_hub.configure_cadence(_poll_interval_seconds())
        try:
            await refresh_live_status()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("live-status probe refresh failed: %s", exc)
        interval = _poll_interval_seconds()
        await asyncio.sleep(interval)


def encode_sse(event: str, data: dict, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    payload = json.dumps(data, separators=(",", ":"), sort_keys=True)
    for line in payload.splitlines() or [""]:
        lines.append(f"data: {line}")
    lines.append("")
    return "\n".join(lines) + "\n"


def _viewer_snapshot(snapshot):
    from assistant.tools.system import _health_state
    components = {name: {"state": _health_state(item.get("state"))}
                  for name, item in (snapshot.get("components") or {}).items()
                  if name in _PROBE_COMPONENTS | _PUSH_COMPONENTS and isinstance(item, dict)}
    return {"summary": {"state": _health_state((snapshot.get("summary") or {}).get("state")),
                        "component_count": len(components)}, "components": components}


@router.get("/live-status")
@policy(cap("config.read"))
async def read_live_status(principal: Principal = Depends(get_principal)):
    snapshot = await get_live_status()
    from services.topology import public_snapshot_for
    return await public_snapshot_for(snapshot, principal)


async def get_live_status():
    _ensure_probe_loop()
    snapshot = await status_hub.snapshot()
    def useful(value):
        sessions = (value.get("components") or {}).get("sessions") or {}
        return sessions.get("freshness") == "fresh"
    if useful(snapshot):
        return snapshot
    _start_refresh()
    queue = await status_hub.subscribe()
    try:
        async def initial():
            while True:
                event = await queue.get()
                if useful(event["data"]):
                    return event["data"]
        return await asyncio.wait_for(initial(), timeout=_initial_probe_timeout_seconds())
    except asyncio.TimeoutError:
        return await status_hub.snapshot()
    finally:
        await status_hub.unsubscribe(queue)


@publish_router.post("/live-status/publish")
@policy(credential("engine_push"))
async def publish_live_status(payload: Dict[str, Any], authorization: str | None = Header(default=None)):
    _require_push_auth(authorization)
    updates = normalize_push_payload(payload)
    local = updates.get("local_ai_server")
    if local is not None:
        # Local AI does not know the pipeline config; add the default pipeline LLM and apply the probe's rule.
        try:
            pipeline_llm = _default_pipeline_llm(
                await asyncio.to_thread(_read_pipeline_config),
                await asyncio.to_thread(_read_topology_catalog),
            )
        except Exception:
            logger.debug("Live status could not add the pipeline LLM to a Local AI push", exc_info=True)
            pipeline_llm = None
        details = local["details"]
        details["pipeline_llm"] = pipeline_llm
        config = details.get("config") if isinstance(details.get("config"), dict) else {}
        llm = (details.get("models") or {}).get("llm") if isinstance(details.get("models"), dict) else None
        runtime_mode = details.get("runtime_mode") or config.get("runtime_mode")
        # Accept only the old producer's exact model-count-only degradation.
        models = details.get("models") or {}
        metrics = local.get("metrics") or {}
        if (local["state"] == "degraded" and runtime_mode == "minimal"
                and not _builtin_llm_required(runtime_mode, pipeline_llm)
                and isinstance(models, dict) and set(models) == {"stt", "llm", "tts"}
                and all(isinstance(models.get(role), dict) for role in models)
                and models["llm"].get("loaded") is False
                and all(models[role].get("loaded") is True for role in ("stt", "tts"))
                and config.get("degraded") is False and not config.get("startup_errors")
                and not local.get("warnings") and not local.get("errors")
                and metrics == {"models_loaded": 2, "models_total": 3, "runtime_mode": "minimal"}
                and local["summary"] == "Local AI degraded, 2/3 models loaded"):
            local["state"] = "ready"
            local["summary"] = "Local AI ready, 2/2 models loaded (built-in LLM off in minimal mode)"
            local["metrics"] = {**metrics, "models_loaded": 2, "models_total": 2}
        if (local["state"] == "ready" and isinstance(llm, dict) and llm.get("loaded") is not True
                and _builtin_llm_required(runtime_mode, pipeline_llm)):
            local["state"] = "degraded"
            local["summary"] = "Local AI degraded, built-in LLM not loaded in minimal mode"
    snapshot = await status_hub.upsert_components(updates)
    return {"ok": True, "event_id": snapshot["event_id"], "summary": snapshot["summary"]}


@publish_router.post("/live-status/call-moments")
@policy(credential("engine_push"))
async def publish_call_moments(payload: Dict[str, Any], authorization: str | None = Header(default=None)):
    """Ringing, answered and ended moments for live call cards; kept in memory only."""
    _require_push_auth(authorization)
    from services import chat_live_calls

    return {"ok": True, "accepted": chat_live_calls.record(payload.get("moments"))}


@router.get("/live-status/stream")
@policy(AUTHENTICATED)
async def stream_live_status(request: Request, principal: Principal = Depends(get_principal)):
    _ensure_probe_loop()
    queue = await status_hub.subscribe()

    async def events():
        current = principal
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    event = None
                current = await stream_principal(request, current)
                if current is None:
                    break
                if event is None:
                    yield ": ping\n\n"
                else:
                    from services.topology import public_snapshot_for
                    payload = await public_snapshot_for(event["data"], current)
                    yield encode_sse(event["event"], payload, event.get("id"))
        finally:
            await status_hub.unsubscribe(queue)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
