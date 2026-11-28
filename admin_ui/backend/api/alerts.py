"""Home alerts from the shared durable evaluator."""
import asyncio
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from services import alerts, checklist, home_health
from services.principal import Principal, get_principal
from services.route_policy import ADMIN, cap, policy

router = APIRouter()


@router.get("/alerts")
@policy(cap("config.read"))
async def read_alerts(state: Literal["open", "acknowledged", "resolved"] | None = None,
                      limit: int = Query(25, ge=1, le=100), principal: Principal = Depends(get_principal)):
    options = {"include_actor": principal.is_admin, "include_calls": principal.has("calls.read")}
    rows = await alerts.list_alerts(state=state, limit=limit, **options)
    priority = await alerts.list_alerts(state="open", limit=1, priority=True, **options)
    return {"alerts": rows, "attention": next(iter(priority), None)}


@router.post("/alerts/{id}/acknowledge")
@policy(ADMIN)
async def acknowledge_alert(id: str, principal: Principal = Depends(get_principal)):
    row = await alerts.acknowledge(id, principal.id)
    if row is None:
        raise HTTPException(404, "Alert not found.")
    return row

@router.get("/home/checklist")
@policy(cap("config.read"))
async def read_checklist(principal: Principal = Depends(get_principal)):
    return await checklist.read(principal.id if principal.kind == "user" else None)


@router.post("/home/checklist/dismiss")
@policy(ADMIN)
async def dismiss_checklist(item: Literal["checklist", "chat", "whats-new-8.0", "agents-reviewed-8.0"] = "checklist"):
    await asyncio.to_thread(checklist.dismiss, item)
    return {"dismissed": True}

@router.get("/home/engine-recovery")
@policy(ADMIN)
async def home_engine_recovery(principal: Principal = Depends(get_principal)):
    from services import home_engine_recovery as recovery
    return {"item": await asyncio.to_thread(recovery.read, principal.is_admin)}


@router.get("/home/agents")
@policy(cap("config.read"))
async def home_agents(principal: Principal = Depends(get_principal), after: str = Query("",max_length=64),
                      limit: int = Query(12,ge=1,le=50)):
    if not principal.has("calls.read"):
        raise HTTPException(403,"Access denied.")
    grouped = await asyncio.to_thread(home_health.agent_health, after=after, limit=limit+1)
    rows = [{"slug":slug, **observations} for slug, observations in grouped.items()]
    return {"agents": rows[:limit], "next_after":rows[limit-1]["slug"] if len(rows)>limit else None}


@router.get("/home/activity")
@policy(cap("calls.read"))
async def home_activity():
    """Call activity uses the public ordinary-call DTO; system_phone is excluded."""
    from api.live_status import get_live_status
    end = datetime.now(timezone.utc).replace(microsecond=0)
    trend, snapshot = await asyncio.gather(asyncio.to_thread(home_health.trends,end), get_live_status(),
                                           return_exceptions=True)
    sessions = (snapshot.get("components") or {}).get("sessions") if isinstance(snapshot,dict) else None
    count = None
    if sessions and sessions.get("freshness")=="fresh" and sessions.get("state")=="ready":
        n=(sessions.get("details") or {}).get("active_calls")
        if type(n) is int and n>=0:
            count=n
    return {"window_hours":24,"bucket_hours":4,"buckets":trend if isinstance(trend,list) else None,"active_calls":count}


@router.get("/home/overview")
@policy(cap("config.read"))
async def home_overview(minutes: Optional[int] = Query(None), section: Literal['all', 'history', 'agents'] = Query('all'),
                        window: Literal['24h', '7d', '30d', 'all'] = Query('24h'),
                        calls_window: Optional[Literal['30m', '1h', '3h', '6h', '12h', '24h']] = Query(None),
                        principal: Principal = Depends(get_principal)):
    if minutes is not None and minutes not in (5,30):
        raise HTTPException(422, "Arrivals window must be 5 or 30 minutes.")
    if minutes is not None and calls_window is not None:
        raise HTTPException(422, "Choose either minutes or calls_window.")
    if minutes is None and calls_window is None:
        calls_window = '24h'
    from services.dashboard import overview
    return await asyncio.to_thread(overview, principal, minutes or 5, section=section, window=window, calls_window=calls_window)


@router.get("/home/topology")
@policy(cap("config.read"))
async def home_topology():
    from services.dashboard import topology_catalog
    return await asyncio.to_thread(topology_catalog)
