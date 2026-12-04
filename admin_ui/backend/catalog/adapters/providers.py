"""Provider reads: call outcomes per provider, voice metadata and the cost estimate."""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from api import calls as calls_api
from catalog import adapter
from catalog.adapters import Params, is_admin
from catalog.paging import PAGE_FIELDS, PageInfo, SourceChanged, field_page, position
from services.viewer_projection import display_id


class RosterParams(Params):
    field: Literal['providers'] | None = None
    cursor: str | None = Field(None, max_length=80, description="Copy next_cursor unchanged; restart without cursor if the source changes.")
    limit: int = Field(50, ge=1, le=50)

    @model_validator(mode='after')
    def valid_cursor(self):
        position(self.cursor, self.field, ('providers',))
        return self


class RosterPage(BaseModel):
    page_info: PageInfo | None = Field(None, exclude_if=lambda value: value is None)
    next_cursor: str | None = Field(None, exclude_if=lambda value: value is None)


class Health(calls_api.ProviderHealthResponse, RosterPage):
    pass


def _page(model, data, actor, resource, params):
    data = model.model_validate(data).model_dump(mode='json')
    if data['providers'] is None:
        # Unavailable cost configuration is distinct from an empty roster.
        if params.cursor is not None:
            raise SourceChanged()
        return model.model_validate(data)
    return model.model_validate(field_page(data, ('providers',), actor=actor, resource=resource,
        query=params.model_dump(mode='json', exclude={'cursor'}), field=params.field,
        cursor=params.cursor, limit=params.limit))


@adapter(policy="cap:config.read", audiences=("direct",), params=RosterParams,
         result=Health,
         fields={**{f"providers{{}}.{k}": "business" for k in ("status", "total", "failures", "summary")}, **PAGE_FIELDS})
async def health(actor, params: RosterParams):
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
    return _page(Health, dict(providers=result), actor, 'providers.health', params)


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


class Meta(RosterPage):
    providers: list[VoiceProvider]


@adapter(policy="cap:config.read", audiences=("direct",), params=RosterParams, result=Meta,
         fields={**{f"providers[].{k}": "business" for k in VoiceProvider.model_fields if k != "voices"},
                 "providers[].voices[]{}": "business", **PAGE_FIELDS})
async def meta(actor, params: RosterParams):
    from api.config import get_providers_voice_meta

    result = await get_providers_voice_meta()
    if not is_admin(actor):
        for row in result["providers"]:
            row["name"] = display_id(row["name"])
    return _page(Meta, result, actor, 'providers.meta', params)


class CostParams(RosterParams):
    tab: Literal["full", "modular"] = "full"


class CostRow(BaseModel):
    provider: str
    unit: str
    rate: float | None
    rate_source: str | None
    total: float | None
    status: str


class Cost(RosterPage):
    rate_table_date: str | None
    currency: str
    total_estimate: float | None
    providers: list[CostRow] | None


@adapter(policy="cap:config.read", audiences=("direct",), params=CostParams, result=Cost,
         fields={"rate_table_date": "business", "currency": "business", "total_estimate": "business",
                 **{f"providers[].{k}": "business" for k in CostRow.model_fields}, **PAGE_FIELDS})
async def cost_estimate(actor, params: CostParams):
    body = await asyncio.to_thread(calls_api._cost_estimate, params.tab)
    if not is_admin(actor):
        for row in body["providers"] or []:
            row["provider"] = display_id(row["provider"])
    return _page(Cost, body, actor, 'providers.cost_estimate', params)
