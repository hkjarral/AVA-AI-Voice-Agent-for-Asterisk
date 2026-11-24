"""Versioned reads share the assistant tools' data sources, grants and projections."""
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.openapi.utils import get_openapi

from assistant.dispatcher import ToolError, call_tool
from assistant.tools import agents, calls, changes, system
from services.token_reads import invoke
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import AUTHENTICATED, cap, policy, policy_of

router = APIRouter(route_class=PrivateInputRoute)
Caller = Annotated[Principal, Depends(get_principal)]
BASE = "/api/v1"


async def _read(principal, name, args):
    try:
        return await invoke(principal, name, args, call_tool)
    except ToolError as exc:
        status = {"forbidden": 403, "bad_args": 422, "too_large": 413}.get(exc.code, 503)
        raise HTTPException(status, exc.code) from None


@router.get("/calls", response_model=calls.CallsResult, summary="List recorded calls")
@policy(cap("calls.read"))
async def list_calls(principal: Caller, filters: Annotated[calls.ListCallsArgs, Query()]):
    return await _read(principal, "list_calls", filters.model_dump())


class StatsResult(calls.CallTotals):
    """Published v1 statistics always represent a rolling number of hours."""
    window_hours: int


@router.get("/calls/stats", response_model=StatsResult, summary="Get call totals and average duration")
@policy(cap("calls.read"))
async def call_stats(principal: Caller, filters: Annotated[calls.SlidingStatsArgs, Query()]):
    return await _read(principal, "call_stats", filters.model_dump())


@router.get("/calls/{id}", response_model=calls.CallResult, summary="Get a recorded call")
@policy(cap("calls.read"))
async def get_call(id: calls.Identifier, principal: Caller,
                   turns_from: Annotated[int | None, Query(ge=0, le=2**31-1)] = None,
                   turns_limit: Annotated[int | None, Query(ge=1, le=100)] = None):
    args = {"call_id": id}
    if turns_from is not None:
        args["turns_from"] = turns_from
    if turns_limit is not None:
        args["turns_limit"] = turns_limit
    return await _read(principal, "get_call", args)


@router.get("/calls/{id}/stages", response_model=calls.StagesResult, summary="Get observed call stages and explanation")
@policy(cap("calls.read"))
async def get_call_stages(id: calls.Identifier, principal: Caller):
    return await _read(principal, "get_call_stages", {"call_id": id})


@router.get("/agents", response_model=agents.AgentPage, summary="List configured agents")
@policy(cap("config.read"))
async def list_agents(principal: Caller, filters: Annotated[agents.ListAgentsArgs, Query()]):
    return await _read(principal, "list_agents", filters.model_dump())


@router.get("/agents/{slug}", response_model=agents.AgentDetail, summary="Get an agent's routing and voice")
@policy(cap("config.read"))
async def get_agent(slug: Annotated[str, Path(min_length=1, max_length=128)], principal: Caller):
    return await _read(principal, "get_agent", {"slug": slug})


@router.get("/health", response_model=system.Health, summary="Get service health")
@policy(cap("config.read"))
async def system_health(principal: Caller):
    return await _read(principal, "system_health", {})


@router.get("/changes", response_model=changes.PageResult, summary="List configuration revisions")
@policy(cap("config.read"))
async def list_changes(principal: Caller, filters: Annotated[changes.ListArgs, Query()]):
    return await _read(principal, "list_changes", filters.model_dump())


@router.get("/changes/{rev}", response_model=changes.DetailResult, summary="Get a redacted revision")
@policy(cap("config.read"))
async def get_change(rev: Annotated[int, Path(ge=1, le=2**63 - 1)], principal: Caller):
    return await _read(principal, "get_change", {"rev": rev})


@lru_cache(maxsize=8)
def schema_for(*, calls_read: bool, calls_content: bool, config_read: bool):
    granted = {"calls.read": calls_read, "config.read": config_read}
    routes = [route for route in router.routes if route.include_in_schema and granted[policy_of(route).names[0]]]
    schema = get_openapi(title="AVA read API", version="1", routes=routes)
    schema["paths"] = {BASE + path: methods for path, methods in schema["paths"].items()}
    for route in routes:
        operation = schema["paths"][BASE + route.path]["get"]
        operation["x-capability"] = policy_of(route).names[0]
    components = schema.setdefault("components", {})
    components["securitySchemes"] = {"Bearer": {"type": "http", "scheme": "bearer"}}
    schema["security"] = [{"Bearer": []}]
    if calls_read and not calls_content:
        listing = schema["paths"][BASE + "/calls"]["get"]
        listing["parameters"] = [p for p in listing["parameters"] if p["name"] != "caller_contains"]
        detail = schema["paths"][BASE + "/calls/{id}"]["get"]
        detail["parameters"] = [p for p in detail["parameters"] if p["name"] not in ("turns_from", "turns_limit")]
        models = components["schemas"]
        choices = models["CallResult"]["properties"]["call"]["anyOf"]
        choices[:] = [item for item in choices if item.get("$ref") != "#/components/schemas/CallWithContent"]
        del models["CallWithContent"], models["Message"]
    return schema


@router.get("/openapi.json", include_in_schema=False)
@policy(AUTHENTICATED)
async def openapi_schema(principal: Caller):
    return schema_for(calls_read=principal.has("calls.read"), calls_content=principal.has("calls.content"),
                      config_read=principal.has("config.read"))
