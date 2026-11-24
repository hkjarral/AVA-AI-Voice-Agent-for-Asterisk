"""Home alerts from the shared durable evaluator."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from services import alerts
from services.principal import Principal, get_principal
from services.route_policy import ADMIN, cap, policy

router = APIRouter()


@router.get("/alerts")
@policy(cap("config.read"))
async def read_alerts(state: Literal["open", "acknowledged", "resolved"] | None = None,
                      limit: int = Query(25, ge=1, le=100), principal: Principal = Depends(get_principal)):
    await alerts.evaluate()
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
