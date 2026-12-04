"""Home page reads: alerts, setup checklist, overview totals, agent health, topology and activity."""
import asyncio
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from catalog import Refused, adapter
from catalog.adapters import NoParams, Params, is_admin
from catalog.paging import PAGE_FIELDS, PageInfo, field_page, position
from services import alerts, checklist, home_health


class AlertParams(Params):
    field: Literal['alerts'] | None = None
    cursor: str | None = Field(None, max_length=80, description="Continuation within the selected latest limit alerts, not older history; restart without cursor if source changes.")

    @model_validator(mode='after')
    def valid_cursor(self):
        position(self.cursor, self.field, ('alerts',))
        return self

    state: Literal["open", "acknowledged", "resolved"] | None = None
    limit: int = Field(25, ge=1, le=100, description="Select the latest matching alerts, at most 100. Continuation stays within this selection; not all alert history.")


class Alert(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    kind: str
    subject: str
    severity: str
    summary: str
    detail: str | None = None
    first_seen: str | None = None
    last_seen: str | None = None
    state: str
    acknowledged_at: str | None = None
    resolution_reason: str | None = None
    href: str


class AlertSelection(BaseModel):
    state: str | None
    limit: int
    order: Literal['latest'] = 'latest'
    maximum_available: Literal[100] = 100


class Alerts(BaseModel):
    page_info: PageInfo | None = Field(None, exclude_if=lambda value: value is None)
    next_cursor: str | None = Field(None, exclude_if=lambda value: value is None)
    selection: AlertSelection | None = Field(None, exclude_if=lambda value: value is None)
    alerts: list[Alert]
    attention: Alert | None


_ALERT = {k: "business" for k in Alert.model_fields}


@adapter(policy="cap:config.read", audiences=("direct",), params=AlertParams, result=Alerts,
         fields={**{f"alerts[].{k}": v for k, v in _ALERT.items()}, **{f"attention.{k}": v for k, v in _ALERT.items()}, **PAGE_FIELDS,
                 **{f"selection.{k}": "business" for k in AlertSelection.model_fields}})
async def list_alerts(actor, params: AlertParams):
    options = {"include_actor": is_admin(actor), "include_calls": actor.has("calls.read")}
    rows = await alerts.list_alerts(state=params.state, limit=params.limit, **options)
    priority = await alerts.list_alerts(state="open", limit=1, priority=True, **options)
    data = Alerts(alerts=rows, attention=next(iter(priority), None)).model_dump(mode='json')
    page = field_page(data, ('alerts',), actor=actor, resource='home.alerts',
        query=params.model_dump(mode='json', exclude={'cursor'}), field=params.field,
        cursor=params.cursor, limit=min(params.limit, 50), context_fields=('attention',))
    if page.get('page_info'):
        page['selection'] = dict(state=params.state, limit=params.limit)
    return Alerts.model_validate(page)


class Pending(BaseModel):
    agents: bool
    asterisk: bool
    chat: bool


class WhatsNew(BaseModel):
    available: bool
    dismissed: bool
    pending: Pending | None = None


class Item(BaseModel):
    id: str
    label: str
    detail: str
    href: str
    state: Literal["done", "todo", "unknown"]


class Checklist(BaseModel):
    whats_new: WhatsNew
    dismissed: bool
    show_chat_card: bool
    items: list[Item]


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=Checklist,
         fields={"whats_new.available": "business", "whats_new.dismissed": "business",
                 **{f"whats_new.pending.{k}": "business" for k in Pending.model_fields},
                 "dismissed": "business", "show_chat_card": "business",
                 **{f"items[].{k}": "business" for k in Item.model_fields}})
async def read_checklist(actor, params: NoParams):
    return Checklist.model_validate(await checklist.read(actor.id if getattr(actor, "kind", None) == "user" else None))


class OverviewParams(Params):
    window: Literal["24h", "7d", "30d", "all"] = "24h"


class Window(BaseModel):
    since: str | None
    until: str | None
    hours: int | None
    timezone: str


class Duration(BaseModel):
    average_seconds: float | None = None
    median_seconds: float | None = None
    sample_calls: int = 0
    denominator: str | None = None


class LatencySummary(BaseModel):
    median_ms: float | None = None
    sample_calls: int = 0
    sample_turns: int = 0
    coverage: str | None = None
    definition: str | None = None


class History(BaseModel):
    state: str
    total: int | None
    outcomes: dict[str, int] | None
    hangup: dict[str, int] | None
    duration: Duration
    latency: LatencySummary
    attention_total: int | None


class AgentTotals(BaseModel):
    state: str
    enabled: int | None
    disabled: int | None
    total: int | None
    issues: int | None


class Overview(BaseModel):
    window: Window
    observed_at: str
    history: History
    agents: AgentTotals


@adapter(policy="cap:config.read", audiences=("direct",), params=OverviewParams, result=Overview,
         fields={**{f"window.{k}": "business" for k in Window.model_fields}, "observed_at": "business",
                 **{f"history.{k}": "business" for k in ("state", "total", "attention_total")},
                 "history.outcomes{}": "business", "history.hangup{}": "business",
                 **{f"history.duration.{k}": "business" for k in Duration.model_fields},
                 **{f"history.latency.{k}": "business" for k in LatencySummary.model_fields},
                 **{f"agents.{k}": "business" for k in AgentTotals.model_fields}})
async def overview(actor, params: OverviewParams):
    """Totals only. Recent and attention call rows, arrivals and agent rows stay on the page."""
    from services.dashboard import overview as read

    result = await asyncio.to_thread(read, actor, 5, section="all", window=params.window, calls_window="24h")
    return Overview.model_validate(result)


class HealthParams(Params):
    cursor: str | None = Field(None, max_length=64, description="Slug from next_cursor.")
    limit: int = Field(12, ge=1, le=50)


class AgentHealth(BaseModel):
    slug: str
    calls: int
    failed: int
    unknown: int
    outcomes: list[str]


class AgentHealthPage(BaseModel):
    agents: list[AgentHealth]
    next_cursor: str | None


@adapter(policy="cap:config.read", audiences=("direct",), params=HealthParams, result=AgentHealthPage,
         fields={**{f"agents[].{k}": "business" for k in ("slug", "calls", "failed", "unknown")},
                 "agents[].outcomes[]": "business", "next_cursor": "business"})
async def agent_health(actor, params: HealthParams):
    if not actor.has("calls.read"):
        raise Refused("calls.read")  # The route also requires call read access.
    grouped = await asyncio.to_thread(home_health.agent_health, after=params.cursor or "", limit=params.limit + 1)
    rows = [{"slug": slug, **observations} for slug, observations in grouped.items()]
    return AgentHealthPage(agents=rows[:params.limit],
                           next_cursor=rows[params.limit - 1]["slug"] if len(rows) > params.limit else None)


class TopologyProvider(BaseModel):
    name: str
    kind: str | None
    enabled: bool
    full_agent: bool


class TopologyPipeline(BaseModel):
    name: str
    components: dict[str, str | None]
    component_kinds: dict[str, str | None]
    local_components: list[str]
    enabled: bool
    mode: str


class Route(BaseModel):
    kind: str
    provider_instance: str | None
    pipeline_name: str | None
    mode: str


class TopologyAgent(BaseModel):
    slug: str
    name: str
    enabled: bool
    route: Route


class Topology(BaseModel):
    state: str
    observed_at: str
    providers: list[TopologyProvider]
    pipelines: list[TopologyPipeline]
    agents: list[TopologyAgent]


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=Topology,
         fields={"state": "business", "observed_at": "business",
                 **{f"providers[].{k}": "business" for k in TopologyProvider.model_fields},
                 **{f"pipelines[].{k}": "business" for k in ("name", "enabled", "mode")},
                 "pipelines[].components{}": "business", "pipelines[].component_kinds{}": "business",
                 "pipelines[].local_components[]": "business",
                 **{f"agents[].{k}": "business" for k in ("slug", "name", "enabled")},
                 **{f"agents[].route.{k}": "business" for k in Route.model_fields}})
async def topology(actor, params: NoParams):
    from services.dashboard import topology_catalog

    return Topology.model_validate(await asyncio.to_thread(topology_catalog))


class Activity(BaseModel):
    window_hours: int
    bucket_hours: int
    buckets: list[dict[str, str | int | None]] | None
    active_calls: int | None


@adapter(policy="cap:calls.read", audiences=("direct", "call_content"), params=NoParams, result=Activity,
         fields={"window_hours": "business", "bucket_hours": "business", "buckets[]{}": "business",
                 "active_calls": "business"})
async def activity(actor, params: NoParams):
    from api.live_status import get_live_status

    end = datetime.now(timezone.utc).replace(microsecond=0)
    trend, snapshot = await asyncio.gather(asyncio.to_thread(home_health.trends, end), get_live_status(),
                                           return_exceptions=True)
    sessions = (snapshot.get("components") or {}).get("sessions") if isinstance(snapshot, dict) else None
    count = None
    if sessions and sessions.get("freshness") == "fresh" and sessions.get("state") == "ready":
        value = (sessions.get("details") or {}).get("active_calls")
        count = value if type(value) is int and value >= 0 else None
    return Activity(window_hours=24, bucket_hours=4, buckets=trend if isinstance(trend, list) else None,
                    active_calls=count)
