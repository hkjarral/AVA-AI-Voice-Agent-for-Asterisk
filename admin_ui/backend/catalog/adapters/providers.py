"""Provider reads: call outcomes per provider, voice metadata and the cost estimate."""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel

from api import calls as calls_api
from catalog import adapter
from catalog.adapters import NoParams, Params, is_admin
from services.viewer_projection import display_id


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams,
         result=calls_api.ProviderHealthResponse,
         fields={f"providers{{}}.{k}": "business" for k in ("status", "total", "failures", "summary")})
async def health(actor, params: NoParams):
    """The route's 24-hour aggregation, page by page over the same store call."""
    store = await asyncio.to_thread(calls_api._get_call_history_store)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    stats: dict[str, dict] = {}
    offset = 0
    while True:
        records = await store.list(limit=1000, offset=offset, start_date=cutoff, include_details=False)
        for record in records:
            name = (record.provider_name or "unknown").lower()
            if not is_admin(actor):
                name = display_id(name)
            item = stats.setdefault(name, {"total": 0, "failed": 0})
            item["total"] += 1
            item["failed"] += record.outcome in ("error", "abandoned")
        if len(records) < 1000:
            break
        offset += 1000
    result = {}
    for name, item in stats.items():
        total, failed = item["total"], item["failed"]
        status = "healthy" if failed == 0 else "degraded" if failed / total < 0.3 else "error"
        result[name] = {"status": status, "total": total, "failures": failed,
                        "summary": f"{total - failed}/{total} calls succeeded in last 24h"}
    return calls_api.ProviderHealthResponse(providers=result)


class VoiceProvider(BaseModel):
    name: str
    kind: str | None
    is_full_agent: bool
    enabled: bool
    voice_mode: str
    voices: list[dict[str, str | None]]
    default_voice: str | None
    agent_language: str | None
    tts_version: str | None


class Meta(BaseModel):
    providers: list[VoiceProvider]


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=Meta,
         fields={**{f"providers[].{k}": "business" for k in VoiceProvider.model_fields if k != "voices"},
                 "providers[].voices[]{}": "business"})
async def meta(actor, params: NoParams):
    from api.config import get_providers_voice_meta

    result = await get_providers_voice_meta()
    if not is_admin(actor):
        for row in result["providers"]:
            row["name"] = display_id(row["name"])
    return Meta.model_validate(result)


class CostParams(Params):
    tab: Literal["full", "modular"] = "full"


class CostRow(BaseModel):
    provider: str
    unit: str
    rate: float | None
    rate_source: str | None
    total: float | None
    status: str


class Cost(BaseModel):
    rate_table_date: str | None
    currency: str
    total_estimate: float | None
    providers: list[CostRow] | None


@adapter(policy="cap:config.read", audiences=("direct",), params=CostParams, result=Cost,
         fields={"rate_table_date": "business", "currency": "business", "total_estimate": "business",
                 **{f"providers[].{k}": "business" for k in CostRow.model_fields}})
async def cost_estimate(actor, params: CostParams):
    body = await asyncio.to_thread(calls_api._cost_estimate, params.tab)
    if not is_admin(actor):
        for row in body["providers"] or []:
            row["provider"] = display_id(row["provider"])
    return Cost.model_validate(body)
