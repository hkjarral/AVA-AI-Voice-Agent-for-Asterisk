"""In-memory live-status registry for the Admin UI backend.

The hub stores normalized component status snapshots and fans updates out to
SSE clients. It deliberately has no dependency on FastAPI so the state machine
can be tested directly.
"""

from __future__ import annotations

import asyncio
import copy
import math
import uuid
from weakref import WeakSet
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional


Component = Dict[str, Any]
Snapshot = Dict[str, Any]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _default_monotonic() -> float:
    import time

    return time.monotonic()


def _overall_state(components: Dict[str, Component]) -> str:
    states = {str(component.get("state") or "unknown") for component in components.values()}
    if not states:
        return "unknown"
    if "unreachable" in states or "error" in states:
        return "error"
    if "degraded" in states or "stale" in states or "warning" in states:
        return "degraded"
    if states == {"ready"}:
        return "ready"
    if "unknown" in states:
        return "unknown"
    return "degraded"


def _confirmed_external_pipelines(engine: Component) -> frozenset[str]:
    """Only a pipeline default with fully classified runtime adapters qualifies."""
    runtime = engine.get("details")
    if not isinstance(runtime, dict) or engine.get("state") not in ("ready", "degraded"):
        return frozenset()
    routes = runtime.get("pipelines")
    default = runtime.get("default_target")
    if (runtime.get("local_full_agent_in_use") is False and isinstance(routes, dict)
            and isinstance(default, str) and default in routes
            and all(isinstance(row, dict) and row.get("uses_builtin_llm") is False
                    for row in routes.values())):
        return frozenset(routes)
    return frozenset()


def _check_running_llm_usage(
    components: Dict[str, Component], probed: frozenset[str], valid_for_ms: int,
) -> None:
    """Qualify saved minimal-mode exemptions against this snapshot's running routes.

    Work on the snapshot copy. A new engine observation or expiry must invalidate
    the exemption without renewing the independent Local AI observation.
    """
    local = components.get("local_ai_server", {})
    details = local.get("details") or {}
    saved = details.get("pipeline_llm") if isinstance(details, dict) else None
    if not isinstance(saved, dict) or saved.get("builtin_llm_needed") is not False or saved.get("local") is not False:
        return
    engine = components.get("ai_engine", {})
    pipeline = saved.get("pipeline")
    saved.pop("usage_valid_for_ms", None)
    if (valid_for_ms > 0 and local.get("freshness") == "fresh" and engine.get("freshness") == "fresh"
            and isinstance(pipeline, str) and pipeline in probed and pipeline in _confirmed_external_pipelines(engine)):
        saved["usage_valid_for_ms"] = valid_for_ms
        return
    saved["builtin_llm_needed"] = True
    models = details.get("models")
    if not isinstance(models, dict) or not isinstance(models.get("llm"), dict) or models["llm"].get("loaded") is True:
        return
    if local.get("state") == "ready":
        local["state"] = "degraded"
        local["summary"] = "Local AI built-in LLM unloaded, running routes may require it"
    elif "built-in LLM off in minimal mode" in str(local.get("summary")):
        local["summary"] = "Local AI built-in LLM unloaded, running routes may require it"
    metrics = local.get("metrics")
    if isinstance(metrics, dict) and "models_total" in metrics:
        metrics["models_total"] = len(models)


class EngineProbe:
    """One request's evidence can only narrow while its HTTP result is pending."""

    def __init__(self, started: float):
        self.started = started
        self.allowed: frozenset[str] | None = None

    def narrow(self, routes: frozenset[str]) -> None:
        self.allowed = routes if self.allowed is None else self.allowed & routes


class StatusHub:
    """Small async-safe status registry with bounded subscriber queues."""

    def __init__(
        self,
        *,
        stale_after_seconds: float = 15.0,
        unreachable_after_seconds: float = 45.0,
        queue_size: int = 8,
        monotonic_clock: Callable[[], float] = _default_monotonic,
        wall_clock: Callable[[], str] = utc_now_iso,
    ) -> None:
        self.stale_after_seconds = stale_after_seconds
        self.unreachable_after_seconds = unreachable_after_seconds
        self.queue_size = queue_size
        self._clock_id = uuid.uuid4().hex
        self._monotonic_clock = monotonic_clock
        self._wall_clock = wall_clock
        self._components: Dict[str, Component] = {}
        self._observed_at: Dict[str, float] = {}
        # Push publishers share one credential. A push may invalidate an
        # exemption, but only a direct engine probe can establish or renew it.
        self._probed_external: frozenset[str] = frozenset()
        self._engine_probe_at = float("-inf")
        # Cancelled probes need no explicit deregistration.
        self._pending_probes: WeakSet[EngineProbe] = WeakSet()
        self._event_id = 0
        self._lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue[dict]] = set()
        self.observation_cadence_seconds: float | None = None

    def configure_cadence(self, seconds: float) -> None:
        """Service-owned fixed metadata; permit refresh time before declaring stale."""
        if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<=0:
            seconds=10.0
        self.observation_cadence_seconds=float(seconds)
        self.stale_after_seconds=max(15.0,2.5*seconds)
        self.unreachable_after_seconds=max(45.0,3*self.stale_after_seconds)

    def begin_engine_probe(self) -> EngineProbe:
        probe = EngineProbe(self._monotonic_clock())
        self._pending_probes.add(probe)
        return probe

    async def upsert_components(
        self, components: Dict[str, Component], *, engine_probe: EngineProbe | None = None,
    ) -> Snapshot:
        """Merge component updates and broadcast the resulting snapshot."""
        now_mono = self._monotonic_clock()
        now_wall = self._wall_clock()
        async with self._lock:
            for name, component in components.items():
                normalized = copy.deepcopy(component)
                normalized.setdefault("updated_at", now_wall)
                normalized.setdefault("source", "probe")
                if name == "ai_engine":
                    routes = _confirmed_external_pipelines(normalized)
                    if normalized["source"] == "probe":
                        probe = engine_probe or EngineProbe(now_mono)
                        self._pending_probes.discard(probe)
                        if probe.allowed is not None:
                            routes &= probe.allowed
                        if probe.started >= self._engine_probe_at:
                            self._probed_external = routes
                            self._engine_probe_at = probe.started
                        else:
                            self._probed_external &= routes
                    else:
                        self._probed_external &= routes
                        # Intersect every intervening push, including the first
                        # after startup. Confirming heartbeats preserve proof.
                        for pending in self._pending_probes:
                            pending.narrow(routes)
                if self._should_keep_existing_locked(name, normalized, now_mono):
                    continue
                self._components[name] = normalized
                self._observed_at[name] = now_mono
            self._event_id += 1
            snapshot = self._build_snapshot_locked(now_mono, now_wall)

        await self._broadcast({"event": "snapshot", "id": snapshot["event_id"], "data": snapshot})
        return snapshot

    def _should_keep_existing_locked(self, name: str, incoming: Component, now_mono: float) -> bool:
        existing = self._components.get(name)
        if not existing:
            return False
        incoming_source = str(incoming.get("source") or "probe")
        existing_source = str(existing.get("source") or "probe")
        existing_age = max(0.0, now_mono - self._observed_at.get(name, now_mono))
        return (
            existing_source == "push"
            and incoming_source == "probe"
            and existing_age < self.stale_after_seconds
        )

    async def snapshot(self) -> Snapshot:
        now_mono = self._monotonic_clock()
        now_wall = self._wall_clock()
        async with self._lock:
            return self._build_snapshot_locked(now_mono, now_wall)

    async def subscribe(self) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=self.queue_size)
        async with self._lock:
            self._subscribers.add(queue)
            snapshot = self._build_snapshot_locked(self._monotonic_clock(), self._wall_clock())
        await self._put_latest(queue, {"event": "snapshot", "id": snapshot["event_id"], "data": snapshot})
        return queue

    async def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        async with self._lock:
            self._subscribers.discard(queue)

    def _build_snapshot_locked(self, now_mono: float, now_wall: str) -> Snapshot:
        components: Dict[str, Component] = {}
        for name, component in self._components.items():
            normalized = copy.deepcopy(component)
            age = max(0.0, now_mono - self._observed_at.get(name, now_mono))
            normalized["age_seconds"] = round(age, 3)
            if age >= self.unreachable_after_seconds:
                normalized["freshness"] = "expired"
                if normalized.get("state") not in {"disabled", "unknown"}:
                    normalized["state"] = "unreachable"
            elif age >= self.stale_after_seconds:
                normalized["freshness"] = "stale"
            else:
                normalized["freshness"] = "fresh"
            components[name] = normalized

        # A healthy push for either component cannot renew the independent
        # direct observation. Send a relative lifetime to avoid client clock skew.
        valid_for_ms = 0
        if self._probed_external and "local_ai_server" in components and "ai_engine" in components:
            oldest = min(self._engine_probe_at, self._observed_at["local_ai_server"], self._observed_at["ai_engine"])
            valid_for_ms = max(0, int((self.stale_after_seconds - (now_mono - oldest)) * 1000))
        _check_running_llm_usage(components, self._probed_external, valid_for_ms)
        snapshot: Snapshot = {
            "version": 1,
            "event_id": self._event_id,
            "generated_at": now_wall,
            "clock_id": self._clock_id,
            "generated_monotonic_ms": now_mono * 1000,
            "summary": {
                "state": _overall_state(components),
                "component_count": len(components),
            },
            "components": components,
        }
        if self.observation_cadence_seconds is not None:
            snapshot['observation_cadence_seconds']=self.observation_cadence_seconds
        # Convenience aliases for the frontend migration. The canonical data
        # remains under `components`.
        snapshot.update(components)
        return snapshot

    async def _broadcast(self, event: dict) -> None:
        subscribers = list(self._subscribers)
        for queue in subscribers:
            await self._put_latest(queue, event)

    async def _put_latest(self, queue: asyncio.Queue[dict], event: dict) -> None:
        while queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                break
        queue.put_nowait(copy.deepcopy(event))


def component(
    *,
    state: str,
    summary: str,
    source: str = "probe",
    details: Optional[dict] = None,
    metrics: Optional[dict] = None,
    warnings: Optional[list] = None,
    errors: Optional[list] = None,
    updated_at: Optional[str] = None,
) -> Component:
    return {
        "state": state,
        "summary": summary,
        "source": source,
        "updated_at": updated_at or utc_now_iso(),
        "details": details or {},
        "metrics": metrics or {},
        "warnings": warnings or [],
        "errors": errors or [],
    }
