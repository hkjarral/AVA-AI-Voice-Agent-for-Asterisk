"""System reads: engine and local AI health, the connection check and the live status hub.

Administrators receive the same narrow projection as viewers here; the raw Admin
health documents are unstructured and stay on the Admin pages.
"""
from typing import Literal

from pydantic import BaseModel

from catalog import adapter
from catalog.adapters import NoParams
from services import connection_check

HealthState = Literal["ready", "degraded", "error", "unreachable", "stale", "warning", "disabled", "unknown"]


class Connection(BaseModel):
    status: Literal["connected", "error"]


class Health(BaseModel):
    components: dict[str, Connection]


@adapter(policy="cap:config.read", audiences=("direct", "counts"), params=NoParams, result=Health,
         fields={"components{}.status": "business"})
async def health(actor, params: NoParams):
    from api.system import get_system_health

    raw = await get_system_health()
    return Health(components={
        name: {"status": "connected" if item.get("status") == "connected" else "error"}
        for name, item in raw.items() if name in {"ai_engine", "local_ai_server"} and isinstance(item, dict)})


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=connection_check.Report,
         fields={**{f"checks[].{k}": "business" for k in connection_check.Check.model_fields},
                 **{f"ports[].{k}": "business" for k in connection_check.Port.model_fields}})
async def connection(actor, params: NoParams):
    return await connection_check.report()


class Summary(BaseModel):
    state: HealthState
    component_count: int


class Component(BaseModel):
    state: HealthState


class LiveStatus(BaseModel):
    summary: Summary
    components: dict[str, Component]
    generated_at: str | None = None


class _Viewer:
    """Project the hub snapshot through the viewer rules for every actor."""
    is_admin = False

    def __init__(self, actor):
        self.has = actor.has


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=LiveStatus,
         fields={"summary.state": "business", "summary.component_count": "business",
                 "components{}.state": "business", "generated_at": "business"})
async def live_status(actor, params: NoParams):
    from api.live_status import get_live_status
    from services.topology import public_snapshot

    snapshot = public_snapshot(await get_live_status(), _Viewer(actor))
    return LiveStatus(summary=snapshot["summary"], generated_at=snapshot.get("generated_at"),
                      components={name: {"state": row["state"]} for name, row in snapshot["components"].items()})
