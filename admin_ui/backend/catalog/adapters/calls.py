"""Call history reads: the same store calls and projections as the Call History routes."""
import asyncio
from dataclasses import asdict
from datetime import timezone
from typing import Literal, get_args

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from api import calls as api
from catalog import adapter
from catalog.adapters import NoParams, Params, is_admin
from catalog.paging import PAGE_FIELDS, PageInfo, cursor_for, decode_offset, field_page, position
from services.viewer_projection import call_reference, display_id

Label = str
_LABEL = Field(None, min_length=1, max_length=160)


class Filters(Params):
    start_date: AwareDatetime | None = None
    end_date: AwareDatetime | None = None
    provider_name: Label | None = _LABEL
    pipeline_name: Label | None = _LABEL
    context_name: Label | None = _LABEL
    outcome: str | None = Field(None, max_length=512, description="Keep only these outcomes (comma-separated).")
    exclude_outcome: str | None = Field(None, max_length=512)
    has_tool_calls: bool | None = None
    min_duration: float | None = Field(None, ge=0)
    max_duration: float | None = Field(None, ge=0)
    caller_number: str | None = Field(None, min_length=1, max_length=40, description="Requires calls.content.")
    caller_name: str | None = Field(None, min_length=1, max_length=128, description="Requires calls.content.")
    transcript_search: str | None = Field(None, min_length=1, max_length=256, description="Requires calls.content.")


def _filters(params: Filters) -> dict:
    """Keyword arguments in the exact shape `api.calls.call_history_filters` returns."""
    def utc(value):
        return value.astimezone(timezone.utc) if value is not None else None

    values = params.model_dump(include=set(Filters.model_fields))
    values.update(start_date=utc(params.start_date), end_date=utc(params.end_date),
                  call_metadata_key=None, call_metadata_value=None)
    return values


async def _store():
    return await asyncio.to_thread(api._get_call_history_store)


# ---- calls.list ----

class ListParams(Filters):
    cursor: str | None = Field(None, pattern=r"^(?:[1-9][0-9]{0,6}|offset:[a-z]{1,7})$", description="Copy next_cursor unchanged.")
    page_size: int = Field(20, ge=1, le=50)

    @model_validator(mode="after")
    def valid_cursor(self):
        if self.cursor and self.cursor.startswith('offset:'):
            decode_offset(self.cursor.removeprefix('offset:'))
        return self


class CallPage(api.CallListResponse):
    next_cursor: str | None = None
    offset: int | None = Field(None, exclude_if=lambda value: value is None)


_SUMMARY_FIELDS = {
    "id": "business", "call_id": "business", "start_time": "business", "end_time": "business",
    "duration_seconds": "business", "provider_name": "business", "pipeline_name": "business",
    "context_name": "business", "routing_method": "business", "agent_slug": "business", "agent_name": "business",
    "outcome": "business", "avg_turn_latency_ms": "business", "total_turns": "business",
    "barge_in_count": "business", "created_at": "business", "ended_by": "business",
    "median_latency_ms": "business", "turns": "business", "interruptions": "business",
    "has_transcript": "business", "has_recording": "business", "match_in[]": "business",
    "caller_number": "caller_pii", "caller_name": "caller_pii", "called_number": "caller_pii",
    "error_message": "caller_pii",
    # External platform identifiers and dispositions belong to integrations, not the agent.
    "external_platform": "drop", "external_call_id": "drop", "external_direction": "drop",
    "external_disposition": "drop",
}


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=ListParams, result=CallPage,
         fields={**{f"calls[].{k}": v for k, v in _SUMMARY_FIELDS.items()},
                 "total": "business", "page": "business", "page_size": "business", "total_pages": "business",
                 "next_cursor": "business", "offset": "business"})
async def list_calls(actor, params: ListParams):
    filters = api._call_window(_filters(params))
    api._require_filter_grants(_GrantView(actor), filters)
    offset = (decode_offset(params.cursor.removeprefix('offset:'))
              if params.cursor and params.cursor.startswith('offset:')
              else (int(params.cursor or 1) - 1) * params.page_size)
    page = offset // params.page_size + 1
    store = await _store()
    total = await store.count(**filters)
    records = await store.list(limit=params.page_size, offset=offset,
                               order_by="start_time", order_dir="DESC", include_details=False, **filters)
    pages = (total + params.page_size - 1) // params.page_size if total > 0 else 1
    additions = await api._row_additions(store, records, filters.get("transcript_search"))
    if is_admin(actor):
        names = await asyncio.to_thread(api._agent_name_map)
        rows = [api._record_to_summary_response(r, names).model_copy(update=additions[r.id]).model_dump() for r in records]
    else:
        rows = [{**api._public_call(actor, r, {}), **additions[r.id]} for r in records]
    following = None
    if offset + len(rows) < total:
        following = cursor_for('offset', offset + len(rows)) if offset % params.page_size else str(page + 1)
    return CallPage(calls=rows, total=total, page=page, page_size=params.page_size, total_pages=pages,
                    next_cursor=following, offset=offset if params.cursor and params.cursor.startswith('offset:') else None)


class _GrantView:
    """`_require_filter_grants` reads `is_admin`; only a direct administrator keeps it."""

    def __init__(self, actor):
        self._actor, self.is_admin = actor, is_admin(actor)

    def has(self, name):
        return self._actor.has(name)


class AggregatePage(BaseModel):
    page_info: PageInfo | None = Field(None, exclude_if=lambda value: value is None)
    next_cursor: str | None = Field(None, exclude_if=lambda value: value is None)


class AggregateParams(Params):
    cursor: str | None = Field(None, max_length=80, description="Copy next_cursor unchanged; restart without cursor if the source changes.")
    limit: int = Field(50, ge=1, le=50)

    @model_validator(mode='after')
    def valid_cursor(self):
        position(self.cursor, self.field, get_args(get_args(type(self).model_fields['field'].annotation)[0]))
        return self


def _aggregate_page(model, data, fields, actor, resource, params):
    data = model.model_validate(data).model_dump(mode='json', exclude_none=False)
    data.pop('page_info', None)
    data.pop('next_cursor', None)
    return model.model_validate(field_page(data, fields, actor=actor, resource=resource,
        query=params.model_dump(mode='json', exclude={'cursor'}), field=params.field,
        cursor=params.cursor, limit=params.limit))


class StatsParams(Filters, AggregateParams):
    field: Literal['providers', 'contexts', 'outcomes', 'pipelines'] | None = None


class StatsPage(api.CallStatsResponse, AggregatePage):
    pass


# ---- calls.stats ----

@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=StatsParams, result=StatsPage,
         fields={"total_calls": "business", "avg_duration_seconds": "business", "max_duration_seconds": "business",
                 "min_duration_seconds": "business", "total_duration_seconds": "business",
                 "avg_latency_ms": "business", "total_turns": "business", "total_barge_ins": "business",
                 "outcomes": "business", "providers": "business", "pipelines": "business", "contexts": "business",
                 "calls_per_day[]": "business", "top_callers[]": "caller_pii", "calls_with_tools": "business",
                 "top_tools": "business", "active_calls": "business", **PAGE_FIELDS})
async def call_stats(actor, params: StatsParams):
    from api.system import _fetch_ai_engine_sessions_stats
    from assistant.redaction import redact_for

    filters = _filters(params)
    api._require_filter_grants(_GrantView(actor), filters)
    stats = dict(await (await _store()).get_stats(**filters))
    live = await _fetch_ai_engine_sessions_stats()
    stats["active_calls"] = live["active_calls"] if isinstance(live, dict) and type(live.get("active_calls")) is int else 0
    if not is_admin(actor):
        for key in ("providers", "pipelines", "contexts", "outcomes", "top_tools"):
            counts = {}
            for label, count in stats.get(key, {}).items():
                counts[display_id(label)] = counts.get(display_id(label), 0) + count
            stats[key] = counts
        stats["top_callers"] = [
            {"number": redact_for(actor, {"caller_number": item["number"]})["caller_number"], "count": item["count"]}
            for item in stats.get("top_callers", []) if isinstance(item, dict) and {"number", "count"} <= set(item)]
    return _aggregate_page(StatsPage, stats, ('providers', 'contexts', 'outcomes', 'pipelines'), actor, 'calls.stats', params)


# ---- calls.summary, calls.by_agent, calls.by_provider ----

Period = Literal["24h", "7d", "15d", "30d", "all"]


class PeriodParams(Filters):
    period: Period = "all"


class SummaryParams(PeriodParams):
    agent: str | None = Field(None, max_length=256, description="Agent (context) name, or 'all'.")


class Bucket(BaseModel):
    start: str
    count: int


class Total(BaseModel):
    count: int
    bucket: str
    buckets: list[Bucket]


class Quality(BaseModel):
    agent_hangups: int
    caller_hangups: int
    unknown_hangups: int
    median_turns: float | None
    median_latency_ms: float | None
    median_interruptions: float | None
    measured_calls: int


class ToolCount(BaseModel):
    name: str
    count: int
    ok: int
    failed: int


class Tools(BaseModel):
    top: list[ToolCount]
    calls_with_tools: int
    excluded: list[str]


class Summary(BaseModel):
    period: str
    generated_at: str
    total: Total
    outcomes: dict[str, int]
    quality: Quality
    tools: Tools


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=SummaryParams, result=Summary,
         fields={"period": "business", "generated_at": "business", "total.count": "business",
                 "total.bucket": "business", "total.buckets[].start": "business", "total.buckets[].count": "business",
                 "outcomes{}": "business", **{f"quality.{k}": "business" for k in Quality.model_fields},
                 **{f"tools.top[].{k}": "business" for k in ToolCount.model_fields},
                 "tools.calls_with_tools": "business", "tools.excluded[]": "business"})
async def call_summary(actor, params: SummaryParams):
    from services.call_history_summary import summarize

    filters = _filters(params)
    if params.agent and params.agent != "all":
        filters["context_name"] = params.agent
    api._require_filter_grants(_GrantView(actor), filters)
    now = api._utcnow()
    filters = api._call_window(filters, params.period, now)
    rows = await (await _store()).call_measures(include_tools=True, **filters)
    result = await asyncio.to_thread(summarize, rows, params.period, now)
    if not is_admin(actor):
        for tool in result["tools"]["top"]:
            tool["name"] = display_id(tool["name"])
    return Summary.model_validate(result)


class AgentRow(BaseModel):
    agent: str
    calls: int
    transfers: int
    abandoned: int
    median_duration_s: float | None
    median_latency_ms: float | None
    measured_calls: int
    issues: int | None


class AgentTotals(BaseModel):
    calls: int
    transfers: int
    median_duration_s: float | None
    median_latency_ms: float | None


class AgentPageParams(PeriodParams, AggregateParams):
    field: Literal['agents'] | None = None


class ByAgent(AggregatePage):
    period: str
    agents: list[AgentRow]
    totals: AgentTotals


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=AgentPageParams, result=ByAgent,
         fields={"period": "business", **{f"agents[].{k}": "business" for k in AgentRow.model_fields},
                 **{f"totals.{k}": "business" for k in AgentTotals.model_fields}, **PAGE_FIELDS})
async def by_agent(actor, params: AgentPageParams):
    import sqlite3
    from services.call_history_summary import by_agent as summarize

    filters = _filters(params)
    api._require_filter_grants(_GrantView(actor), filters)
    filters = api._call_window(filters, params.period, api._utcnow())
    rows = await (await _store()).call_measures(**filters)
    try:
        agents = await asyncio.to_thread(api._agent_issue_rows)
    except (OSError, sqlite3.Error):
        agents = []
    result = summarize(rows, agents, params.period)
    if not is_admin(actor):
        for row in result["agents"]:
            row["agent"] = display_id(row["agent"])
    return _aggregate_page(ByAgent, result, ('agents',), actor, 'calls.by_agent', params)


class FullAgent(BaseModel):
    provider: str
    calls: int
    median_first_reply_ms: float | None
    measured_calls: int
    failed_calls: int
    last_error: str | None


class Modular(BaseModel):
    provider: str
    kind: str
    calls: int
    median_stage_ms: float | None
    measured_calls: int


class ProviderPageParams(PeriodParams, AggregateParams):
    field: Literal['full_agents', 'modular'] | None = None


class ByProvider(AggregatePage):
    period: str
    full_agents: list[FullAgent]
    modular: list[Modular]
    stages: dict[str, str]


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=ProviderPageParams, result=ByProvider,
         fields={"period": "business", **{f"full_agents[].{k}": "business" for k in FullAgent.model_fields},
                 "full_agents[].last_error": "caller_pii",
                 **{f"modular[].{k}": "business" for k in Modular.model_fields}, "stages{}": "business", **PAGE_FIELDS})
async def by_provider(actor, params: ProviderPageParams):
    from assistant.redaction import redact_for
    from services.call_history_summary import by_provider as summarize

    filters = _filters(params)
    api._require_filter_grants(_GrantView(actor), filters)
    filters = api._call_window(filters, params.period, api._utcnow())
    result = summarize(await (await _store()).call_measures(include_providers=True, **filters), params.period)
    for row in result["full_agents"]:
        if row["last_error"] is not None:
            row["last_error"] = redact_for(actor, {"error": row["last_error"]})["error"]
    if not is_admin(actor):
        for row in result["full_agents"] + result["modular"]:
            row["provider"] = display_id(row["provider"])
    return _aggregate_page(ByProvider, result, ('full_agents', 'modular'), actor, 'calls.by_provider', params)


# ---- calls.latency, calls.filters, calls.stages ----

class LatencyParams(AggregateParams):
    field: Literal['stacks'] | None = None
    hours: int = Field(24, ge=1, le=24 * 365)


class Stack(BaseModel):
    stack: str
    samples: int
    median_ms: float
    p95_ms: float


class Latency(AggregatePage):
    window_hours: int
    stacks: list[Stack]


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=LatencyParams, result=Latency,
         fields={"window_hours": "business", **{f"stacks[].{k}": "business" for k in Stack.model_fields}, **PAGE_FIELDS})
async def latency(actor, params: LatencyParams):
    from datetime import datetime, timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(hours=params.hours)
    stacks = await (await _store()).latency_by_stack(since_ts=cutoff.timestamp())
    if not is_admin(actor):
        stacks = [{**row, "stack": display_id(row["stack"])} for row in stacks]
    return _aggregate_page(Latency, dict(window_hours=params.hours, stacks=stacks), ('stacks',), actor, 'calls.latency', params)


FILTER_FIELDS = ('providers', 'pipelines', 'contexts', 'outcomes')


class FilterParams(Params):
    field: Literal['providers', 'pipelines', 'contexts', 'outcomes'] | None = Field(None, description='Read one collection, or omit to page all collections.')
    cursor: str | None = Field(None, max_length=64, description="Copy next_cursor unchanged; if the source changes, restart without cursor.")
    limit: int = Field(50, ge=1, le=50)

    @model_validator(mode='after')
    def valid_cursor(self):
        position(self.cursor, self.field, FILTER_FIELDS)
        return self


class FilterPage(api.FilterOptionsResponse):
    page_info: PageInfo | None = Field(None, exclude_if=lambda value: value is None)
    next_cursor: str | None = Field(None, exclude_if=lambda value: value is None)


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=FilterParams,
         result=FilterPage,
         fields={"providers[]": "business", "pipelines[]": "business", "contexts[]": "business",
                 "outcomes[]": "business", **PAGE_FIELDS})
async def filters(actor, params: FilterParams):
    store = await _store()
    result = {key: await store.get_distinct_values(column) for key, column in (
        ("providers", "provider_name"), ("pipelines", "pipeline_name"),
        ("contexts", "context_name"), ("outcomes", "outcome"))}
    if not is_admin(actor):
        result = {key: sorted({display_id(label) for label in labels}) for key, labels in result.items()}
    result = api.FilterOptionsResponse.model_validate(result).model_dump(mode='json')
    return FilterPage.model_validate(field_page(result, FILTER_FIELDS, actor=actor, resource='calls.filters',
        query=params.model_dump(mode='json', exclude={'cursor'}), field=params.field, cursor=params.cursor, limit=params.limit))


class StageParams(Params):
    call_id: str = Field(min_length=1, max_length=160, pattern=r"^[^\s\x00-\x1f\x7f]+$")


class StageRow(BaseModel):
    name: str
    status: str
    source: str | None
    detail: str
    at_ms: int | None


class Explanation(BaseModel):
    failing_stage: str | None
    evidence: list[str]
    not_observed: list[str]
    next_step: str
    legacy: bool


class Stages(BaseModel):
    found: bool
    stages: list[StageRow] = []
    explain: Explanation | None = None


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=StageParams, result=Stages,
         fields={"found": "business", **{f"stages[].{k}": "business" for k in StageRow.model_fields},
                 **{f"explain.{k}": "business" for k in ("failing_stage", "next_step", "legacy")},
                 "explain.evidence[]": "business", "explain.not_observed[]": "business"})
async def stages(actor, params: StageParams):
    from src.core.call_stages import compute_stages, explain

    # The assistant's stage read accepts only public call references for non-administrators.
    if not is_admin(actor) and params.call_id != call_reference(params.call_id):
        return Stages(found=False)
    record = await (await _store()).get_by_call_id(params.call_id)
    if record is None:
        return Stages(found=False)
    data = vars(record)
    return Stages(found=True, stages=[asdict(stage) for stage in compute_stages(data)], explain=explain(data))


class Difference(BaseModel):
    field: str
    other: str | None
    this: str | None


class RevisionRef(BaseModel):
    rev: int
    ts: str
    summary: str | None = None


class Comparison(BaseModel):
    found: bool
    other_call_id: str | None = None
    basis: str | None = None
    differences: list[Difference] = []
    revisions_between: list[RevisionRef] = []


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=StageParams, result=Comparison,
         fields={"found": "business", "other_call_id": "business", "basis": "business",
                 **{f"differences[].{k}": "business" for k in Difference.model_fields},
                 **{f"revisions_between[].{k}": "business" for k in RevisionRef.model_fields}})
async def compare(actor, params: StageParams):
    from fastapi import HTTPException

    if not is_admin(actor) and params.call_id != call_reference(params.call_id):
        return Comparison(found=False)
    try:
        result = await api.compare_call(params.call_id, "last_good", viewer=None if is_admin(actor) else actor)
    except HTTPException as exc:
        if exc.status_code == 404:
            return Comparison(found=False)
        raise
    return Comparison(found=True, **result)


# ---- calls.recent_summaries: one compact read for a short narrative ----
class RecentSummaryParams(Params):
    limit: int | None = Field(None, ge=1, le=10, description="Last N calls; defaults to 2. Do not combine with call_ids.")
    call_ids: list[str] | None = Field(None, min_length=1, max_length=10, description="Exact call references, at most 10.")

    @model_validator(mode="after")
    def selection(self):
        if self.limit is not None and self.call_ids is not None:
            raise ValueError("Choose limit or call_ids")
        if self.call_ids and any(not value or len(value) > 160 or call_reference(value) != value for value in self.call_ids):
            raise ValueError("Use valid call references")
        return self


class CompactCall(BaseModel):
    call_id: str
    start_time: str | None
    context_name: str | None
    provider_name: str | None
    outcome: str | None
    duration_seconds: float | None
    total_turns: int | None
    avg_turn_latency_ms: float | None


class RecentSummaries(BaseModel):
    calls: list[CompactCall]
    missing_call_ids: list[str] = []


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=RecentSummaryParams,
         result=RecentSummaries,
         fields={**{f"calls[].{key}": "business" for key in CompactCall.model_fields},
                 "missing_call_ids[]": "business", **{f"calls[].{key}": value for key, value in _SUMMARY_FIELDS.items()},
                 **{key: "business" for key in ("page", "page_size", "total", "total_pages")}})
async def recent_summaries(actor, params):
    from assistant.redaction import redact_for
    rows = await (await _store()).recent_summaries(limit=params.limit or 2, call_ids=params.call_ids)
    # Historical labels are untrusted prose even for an administrator. Keep only
    # public routing identifiers and omit caller identity and all raw blobs.
    for row in rows:
        row["call_id"] = call_reference(row["call_id"])
        for key in ("context_name", "provider_name", "outcome"):
            row[key] = display_id(row[key], None)
        row.update(redact_for(actor, row))
        for key, value in row.items():
            if isinstance(value, str):
                row[key] = value.encode()[:160 if key == "call_id" else 64].decode("utf-8", "ignore")
    found = {row["call_id"] for row in rows}
    from assistant.dispatcher import ToolError, _size
    result = RecentSummaries(calls=rows, missing_call_ids=[value for value in params.call_ids or [] if value not in found])
    # Include the ava_read envelope in the bound. Keep a further 512 bytes for
    # gateway metadata; this remains below the harness's 8192-byte blob cutoff.
    data = result.model_dump(mode="json")
    if any(_size(row) > 768 for row in data["calls"]) or _size(
            {"data": data, "truncated": False, "next_cursor": None}) > 7400:
        raise ToolError("too_large")
    return result
