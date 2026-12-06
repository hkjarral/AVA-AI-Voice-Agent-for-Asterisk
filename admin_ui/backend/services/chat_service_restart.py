"""Allowlisted restart requests, bound to the observed container incarnation."""

import os
from datetime import datetime
from typing import Literal

import docker
import httpx
from pydantic import BaseModel, ConfigDict, Field

from services.chat_action_dispatch import Defer, Refuse

Service = Literal["ai_engine", "admin_ui", "local_ai_server"]
LABELS = {"ai_engine": "AI engine", "admin_ui": "Admin", "local_ai_server": "Local AI"}
SERVICE_ALIASES = {
    "engine": "ai_engine",
    "ai engine": "ai_engine",
    "admin": "admin_ui",
    "admin ui": "admin_ui",
    "local ai": "local_ai_server",
}
UNKNOWN_CALLS = (
    "AVA cannot see whether calls are in progress. Open Home and check the AI engine connection, "
    "then request the restart again."
)


class RestartInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    service: Service


class BoundRestart(RestartInput):
    container_id: str = Field(min_length=1, max_length=128)
    started: str = Field(min_length=1, max_length=80)


def _container(service):
    client = docker.from_env(timeout=5)
    try:
        container = client.containers.get(service)
        state = container.attrs.get("State", {})
        return {
            "id": container.id,
            "started": state.get("StartedAt"),
            "running": state.get("Running") is True,
            "healthy": (state.get("Health") or {}).get("Status") == "healthy",
            "health_present": bool(state.get("Health")),
        }
    finally:
        client.close()


def _calls():
    from api import system

    # The UI telemetry reader falls back to Docker exec, whose worker cannot be
    # cancelled by an asyncio timeout. This safety gate instead uses bounded,
    # authenticated read-only HTTP attempts and refuses unknown telemetry.
    token = system._get_health_api_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with httpx.Client(timeout=2, trust_env=False) as client:
        for url in system._ai_engine_sessions_stats_urls()[:4]:
            try:
                response = client.get(url, headers=headers)
                if response.status_code == 200:
                    return response.json()
            except Exception:
                continue
    return None


def prepare(person, inputs, *, room=None):
    try:
        state = _container(inputs.service)
        if not state["running"] or not state["id"] or not _instant(state["started"]):
            raise ValueError("unavailable")
        bound = BoundRestart(service=inputs.service, container_id=state["id"], started=state["started"])
        checked = precheck(person, bound)
        return checked if isinstance(checked, Refuse) else bound
    except Exception:
        return Refuse("AVA cannot identify a running service to restart. Check Docker Services first.")


def preview(inputs):
    return [
        ["Service", LABELS[inputs.service]],
        ["Before restart", "Wait until AVA verifies there are no active calls."],
        ["After restart", "AVA will check that the service started again and is healthy."],
    ]


def precheck(person, inputs):
    try:
        state = _container(inputs.service)
        if (state["id"], state["started"]) != (inputs.container_id, inputs.started) or not state["running"]:
            return Refuse("The service changed since this card was prepared. Request a fresh restart card.")
        stats = _calls()
        if not isinstance(stats, dict) or stats.get("error") or stats.get("reachable") is False:
            return Refuse(UNKNOWN_CALLS)
        counts = (
            [stats[key] for key in ("active_calls", "active_sessions") if key in stats]
            if isinstance(stats, dict)
            else []
        )
        if not counts or any(type(value) is not int or value < 0 for value in counts):
            return Refuse(UNKNOWN_CALLS)
        if len(set(counts)) != 1:
            return Refuse("The active-call counts disagree. Nothing was restarted.")
        if counts[0]:
            return Defer("Active calls are in progress. Nothing has been restarted yet.")
    except Exception:
        return Refuse(UNKNOWN_CALLS)
    return None


def execute(person, inputs, *, on_refusal=None):
    from api import system
    from services.chat_action_dispatch import AwaitingEvidence

    def idle_at_restart():
        checked = precheck(person, inputs)
        if isinstance(checked, Defer):
            raise system.RestartRefused("Nothing was restarted. Active calls are in progress. Request a new card after they finish.")
        if isinstance(checked, Refuse):
            reason = checked.text
            if "nothing was restarted" not in reason.lower():
                reason = "Nothing was restarted. " + reason
            raise system.RestartRefused(reason)

    try:
        idle_at_restart()
        if inputs.service == "ai_engine":
            try:
                system._validate_websocket_restart_environment(recreate=False)
            except Exception:
                return Refuse("Nothing was restarted. Open Audio Transport and check the engine’s media settings before trying again.")
        # Both entry points use the same unforced SDK operation. Only the web
        # recovery route can create or rebuild a service.
        result = system._restart_via_sdk(
            inputs.service,
            expected_identity=(inputs.container_id, inputs.started),
            before_restart=idle_at_restart,
            on_refusal=on_refusal,
        )
    except system.RestartRefused as exc:
        return Refuse(str(exc))
    if not isinstance(result, dict) or result.get("status") != "success":
        return None
    return AwaitingEvidence(
        f"{LABELS[inputs.service]} restart requested. AVA is waiting to verify the new start and health."
    )


def _instant(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo is not None and stamp.year > 1970 else None
    except (AttributeError, TypeError, ValueError):
        return None


def _ready(service, state):
    if state.get("health_present"):
        return state["healthy"]
    # Local AI's Compose health check verifies its WebSocket protocol. Without
    # that evidence, running alone cannot prove model/server readiness.
    if service == "local_ai_server":
        return False
    from api import system

    urls = (
        system._ai_engine_health_urls("/ready")
        if service == "ai_engine"
        else [f"http://127.0.0.1:{os.environ.get('UVICORN_PORT', '3003')}/health"]
    )
    with httpx.Client(timeout=2, trust_env=False) as client:
        for url in urls[:4]:
            try:
                response = client.get(url)
                if response.status_code == 200:
                    return service != "admin_ui" or response.json().get("status") == "healthy"
            except Exception:
                continue
    return False


def observe(inputs):
    try:
        state = _container(inputs.service)
        before, after = _instant(inputs.started), _instant(state["started"])
        if (
            state["id"] != inputs.container_id
            or not state["running"]
            or not before
            or not after
            or after <= before
            or not _ready(inputs.service, state)
        ):
            return None
        return f"{LABELS[inputs.service]} restart verified: a fresh start is healthy."
    except Exception:
        return None


def actions():
    from services.chat_actions import Action

    return {
        "service.restart": Action(
            "service.restart",
            "Restart an AVA service",
            "Restarting briefly interrupts this service. AVA waits for active calls to finish.",
            "config.approve",
            "config.approve",
            RestartInput,
            False,
            5,
            preview,
            precheck,
            execute,
            prepare=prepare,
            bound_inputs=BoundRestart,
            observe=observe,
            reports_delayed_refusal=True,
        )
    }
