"""Read-only call tools. Project source records before dispatcher redaction."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from api.calls import _get_server_timezone
from api.log_events import parse_log_line
from api.logs import _extract_ids_from_kv, _read_container_logs_sync
from api.system import _fetch_ai_engine_sessions_stats
from assistant.dispatcher import ToolError
from assistant.redaction import redact_for
from assistant.bounds import BoundedResult
from assistant.registry import Principal, direct_admin, tool
from services.viewer_projection import call_reference, display_id
from services.revisions import JournalNotReady, RevisionStore
from src.core.call_history import get_call_history_store_async
from src.core.call_stages import Stage, compute_stages, explain


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


Identifier = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\s\x00-\x1f\x7f]+$")]
Outcome = Literal["completed", "transferred", "error", "abandoned", "no_input_timeout", "failed"]


class ListCallsArgs(Arguments):
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    agent: Identifier | None = None
    outcome: Outcome | None = None
    caller_contains: str | None = Field(
        default=None, min_length=1, max_length=40, pattern=r"^[0-9+(). -]*[0-9][0-9+(). -]*$",
        description="Search a caller number. Requires calls.content.",
    )
    limit: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def ordered(self):
        if self.since and self.until and self.since > self.until:
            raise ValueError("Reversed time range")
        return self


class WindowArgs(Arguments):
    window_hours: int = Field(default=24, ge=1, le=720)


class StatsArgs(WindowArgs):
    period: Literal["today"] | None = None

    @model_validator(mode="after")
    def one_window(self):
        if self.period and "window_hours" in self.model_fields_set:
            raise ValueError("Choose a calendar period or a sliding window")
        return self

    agent: Identifier | None = None


class CallArgs(Arguments):
    call_id: Identifier


class GetCallArgs(CallArgs):
    turns_from: int | None = Field(None, ge=0, le=2**31-1, description="Zero-based transcript message offset. Requires calls.content.")
    turns_limit: int = Field(30, ge=1, le=100, description="User and assistant messages per page. Defaults to the latest 30.")


class CompareArgs(CallArgs):
    other: Identifier = "last_good"


class LogsArgs(CallArgs):
    limit: int = Field(default=50, ge=1, le=200)


class CallSummary(BaseModel):
    call_id: str
    start_time: datetime | None
    end_time: datetime | None
    duration_seconds: float
    provider_name: str | None
    pipeline_name: str | None
    context_name: str | None
    outcome: str | None
    caller_number: str | None
    called_number: str | None
    total_turns: int
    avg_turn_latency_ms: float


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    at_ms: int | None = Field(None, ge=0, description="Recorded message time in milliseconds after call start. Unknown for untimed turns.")
    truncated: bool | None = Field(None, exclude_if=lambda value: value is None)
    original_length: int | None = Field(None, ge=0, exclude_if=lambda value: value is None,
                                        description="Character count of the redacted text before shortening.")


def _message_offset_ms(timestamp, start):
    if not isinstance(start, datetime) or start.tzinfo is None or timestamp is None or isinstance(timestamp, bool):
        return None
    try:
        if isinstance(timestamp, str) and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", timestamp):
            observed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if observed.tzinfo is None:
                return None
        else:
            # Current engines store Unix seconds. The call history UI also reads legacy milliseconds.
            seconds = float(timestamp)
            if seconds >= 1e12:
                seconds /= 1000
            observed = datetime.fromtimestamp(seconds, tz=timezone.utc)
        delta = observed - start
        if delta.days < 0:
            return None
        return delta // timedelta(milliseconds=1)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class CallWithContent(CallSummary):
    conversation_history: list[Message]
    turns_from: int = 0
    turns_total: int = 0
    next_turn: int | None = None


class CallsResult(BoundedResult):
    calls: list[CallSummary]


class CallResult(BoundedResult):
    found: bool
    call: CallWithContent | CallSummary | None = None


class StatsResult(BaseModel):
    answered: int = Field(description="Calls with an observed answer on the caller channel, including subsequently failed calls.")
    answer_unknown: int = Field(description="Calls without a recorded caller-answer observation.")
    window_hours: int | None = Field(default=None, exclude_if=lambda v: v is None)
    period: Literal["today"] | None = Field(default=None, exclude_if=lambda v: v is None)
    total: int
    completed: int
    failed: int
    transferred: int
    avg_duration_seconds: float


class Session(BaseModel):
    call_id: str
    provider: str | None = None
    pipeline: str | None = None
    context: str | None = None
    status: str | None = None
    conversation_state: str | None = None


class ActiveResult(BaseModel):
    available: bool
    active_calls: int | None = None
    sessions: list[Session] = Field(default_factory=list)


class Explanation(BaseModel):
    failing_stage: str | None
    evidence: list[str]
    not_observed: list[str]
    next_step: str
    legacy: bool


class StagesResult(BoundedResult):
    found: bool
    stages: list[Stage] = Field(default_factory=list)
    explain: Explanation | None = None


class Change(BaseModel):
    field: str
    other: str | None
    this: str | None


class RevisionRef(BaseModel):
    rev: int
    ts: str


class CompareResult(BaseModel):
    found: bool
    other_call_id: str | None = None
    basis: Literal["8.0 evidence", "legacy record", "selected call"] | None = None
    differences: list[Change] = Field(default_factory=list)
    revisions_available: bool | None = None
    revisions_between: list[RevisionRef] = Field(default_factory=list)


class Event(BaseModel):
    ts: datetime | None
    level: str
    category: str
    message: str


class LogsResult(BaseModel):
    found: bool
    available: bool = False
    events: list[Event] = Field(default_factory=list)


class Stack(BaseModel):
    stack: str
    samples: int
    median_ms: float
    p95_ms: float


class LatencyResult(BaseModel):
    window_hours: int
    stacks: list[Stack]


def _require_public_lookup(principal, *, call_ids=(), agent=None):
    if direct_admin(principal):
        return
    if any(value != call_reference(value) for value in call_ids) or (agent is not None and display_id(agent, None) is None):
        raise ToolError("forbidden")


def _routing_labels(principal, values, source):
    if direct_admin(principal):
        return values
    labels = {"call_id": call_reference(values["call_id"])}
    for key in ("provider_name", "pipeline_name", "context_name", "outcome",
                "provider", "pipeline", "context", "status", "conversation_state"):
        if values.get(key) is not None:
            labels[key] = display_id(values[key])
    return {**values, **redact_for(principal, labels, source=source)}


@tool("list_calls", capability="calls.read", args=ListCallsArgs, returns=CallsResult,
      summary="List recent calls filtered by inclusive timestamps, agent or outcome.")
async def list_calls(principal: Principal, args: ListCallsArgs):
    if args.caller_contains and not principal.has("calls.content"):
        raise ToolError("forbidden")
    _require_public_lookup(principal, agent=args.agent)
    store = await get_call_history_store_async()
    records = await store.list(start_date=args.since, end_date=args.until, context_name=args.agent,
                               caller_number=args.caller_contains, outcome=args.outcome, limit=args.limit,
                               include_details=False, normalize_time=True)
    return {"calls": [_routing_labels(principal, CallSummary.model_validate(record, from_attributes=True).model_dump(), vars(record))
                      for record in records]}


@tool("call_stats", capability="calls.read", args=StatsArgs, returns=StatsResult,
      summary="Count calls and calculate average duration in the selected time window and agent.")
async def call_stats(principal: Principal, args: StatsArgs):
    _require_public_lookup(principal, agent=args.agent)
    store = await get_call_history_store_async()
    until = datetime.now(timezone.utc)
    if args.period == "today":
        local = until.astimezone(_get_server_timezone())
        start = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0).astimezone(timezone.utc)
        window = {"period": "today"}
    else:
        start = until - timedelta(hours=args.window_hours)
        window = {"window_hours": args.window_hours}
    stats = await store.get_stats(start_date=start, end_date=until,
                                  context_name=args.agent, normalize_time=True, summary_only=True)
    outcomes = stats.get("outcomes", {})
    if args.period and "total_calls" not in stats:
        raise ToolError("unavailable")
    return {**window, "total": stats.get("total_calls", 0),
            "answered": stats.get("answered", 0), "answer_unknown": stats.get("answer_unknown", stats.get("total_calls", 0)),
            "completed": outcomes.get("completed", 0), "transferred": outcomes.get("transferred", 0),
            "failed": sum(outcomes.get(name, 0) for name in ("error", "abandoned", "failed")),
            "avg_duration_seconds": stats.get("avg_duration_seconds", 0)}


@tool("list_active_calls", capability="calls.read", args=Arguments, returns=ActiveResult,
      summary="Read the current active call count and sessions from the engine.")
async def list_active_calls(principal: Principal, args: Arguments):
    stats = await _fetch_ai_engine_sessions_stats()
    if stats is None or stats.get("error") or not isinstance(stats.get("active_calls"), int):
        return {"available": False}
    return {"available": True, "active_calls": stats["active_calls"],
            "sessions": [_routing_labels(principal, Session.model_validate(item).model_dump(), item)
                         for item in stats.get("sessions", [])]}


@tool("get_call", capability="calls.read", args=GetCallArgs, returns=CallResult,
      summary="Read a call by call ID. Transcript messages require calls.content.")
async def get_call(principal: Principal, args: GetCallArgs):
    if not principal.has("calls.content") and args.model_fields_set & {"turns_from", "turns_limit"}:
        raise ToolError("forbidden")
    _require_public_lookup(principal, call_ids=(args.call_id,))
    store = await get_call_history_store_async()
    record = await store.get_by_call_id(args.call_id)
    if record is None:
        return {"found": False}
    data = _routing_labels(principal, CallSummary.model_validate(record, from_attributes=True).model_dump(), vars(record))
    if principal.has("calls.content"):
        messages = [
            msg for msg in record.conversation_history or []
            if isinstance(msg, dict) and msg.get("role") in ("user", "assistant")
            and isinstance(msg.get("content"), str)
        ]
        total = len(messages)
        start = max(0, total-args.turns_limit) if args.turns_from is None else min(total, args.turns_from)
        stop = min(start + args.turns_limit, total)
        data.update(turns_from=start, turns_total=total, next_turn=stop if stop < total else None)
        page = messages[start:stop]
        content = [{"role": msg["role"], "content": msg["content"]} for msg in page]
        data["conversation_history"] = [
            {**safe, "at_ms": _message_offset_ms(msg.get("timestamp"), record.start_time)}
            for safe, msg in zip(redact_for(principal, content, source=vars(record)), page)
        ]
    return {"found": True, "call": data}


@tool("get_call_stages", capability="calls.read", args=CallArgs, returns=StagesResult,
      summary="Explain the recorded call stages and the evidence that was missing.")
async def get_call_stages(principal: Principal, args: CallArgs):
    _require_public_lookup(principal, call_ids=(args.call_id,))
    store = await get_call_history_store_async()
    record = await store.get_by_call_id(args.call_id)
    if record is None:
        return {"found": False}
    data = vars(record)
    return {"found": True, "stages": [asdict(stage) for stage in compute_stages(data)], "explain": explain(data)}


async def call_setting_review(principal, call_id):
    """Return only a server-derived review target for a directly authorized operator."""
    from assistant.registry import direct_admin
    from assistant.review_setting import review_setting

    if not direct_admin(principal) or getattr(principal, "on_behalf_of", None) or not principal.has("config.approve"):
        return None
    _require_public_lookup(principal, call_ids=(call_id,))
    store = await get_call_history_store_async()
    record = await store.get_by_call_id(call_id)
    if record is None:
        return None
    data = vars(record)
    return review_setting(data, compute_stages(data))


@tool("compare_calls", capability="calls.read", args=CompareArgs, returns=CompareResult,
      summary="Compare call settings and stages with a selected call or the agent's last successful call.")
async def compare_calls(principal: Principal, args: CompareArgs):
    _require_public_lookup(principal, call_ids=(args.call_id, args.other))
    store = await get_call_history_store_async()
    record = await store.get_by_call_id(args.call_id)
    if record is None:
        return {"found": False}
    if args.other == "last_good":
        previous = await store.previous_successful_call(record)
        if previous is None:
            return {"found": False}
        other, basis = previous
    else:
        other = await store.get_by_call_id(args.other)
        if other is None:
            return {"found": False}
        basis = "selected call"
    differences = []
    for field in ("provider_name", "pipeline_name", "voice", "routing_method", "outcome"):
        before, after = getattr(other, field), getattr(record, field)
        if before != after:
            differences.append({"field": field, "other": before, "this": after})
    for before, after in zip(compute_stages(vars(other)), compute_stages(vars(record))):
        if before.status != after.status:
            differences.append({"field": after.name, "other": before.status, "this": after.status})

    revisions = []
    revisions_available = None
    if principal.has("config.read") and other.start_time and record.start_time:
        first, last = sorted(_utc(ts) for ts in (other.start_time, record.start_time))
        def read_revisions():
            return RevisionStore(read_only=True).committed_between(first, last, record.context_name)
        try:
            entries = await asyncio.to_thread(read_revisions)
        except JournalNotReady:
            revisions_available = False
        else:
            revisions_available = True
            revisions = [RevisionRef(rev=item.rev, ts=item.ts) for item in entries]
    reference = other.call_id
    if not direct_admin(principal):
        reference = call_reference(reference)
        for item in differences:
            for key in ("this", "other"):
                if item[key] is not None:
                    item[key] = display_id(item[key])
        sanitized = redact_for(principal, {"reference": reference, "differences": differences},
                               source=[vars(record), vars(other)])
        reference, differences = sanitized["reference"], sanitized["differences"]
    return {"found": True, "other_call_id": reference, "basis": basis,
            "differences": differences, "revisions_between": revisions, "revisions_available": revisions_available}


def _utc(ts):
    return ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _read_call_events(principal, record, limit):
    """Follow explicit channel/bridge associations. Never correlate by message substring."""
    if not record.start_time:
        return {"found": True, "available": False}
    start = _utc(record.start_time)
    end = _utc(record.end_time) if record.end_time else start + timedelta(seconds=max(0, record.duration_seconds))
    try:
        raw, _, _ = _read_container_logs_sync(
            "ai_engine", since=int(start.timestamp()) - 15, until=int(end.timestamp()) + 16, tail=4000)
    except Exception:
        return {"found": True, "available": False}
    parsed = []
    channels, bridges = {record.call_id}, set()
    foreign_channels, foreign_bridges = set(), set()
    for line in raw[-2_000_000:].decode("utf-8", errors="replace").splitlines():
        try:
            item = parse_log_line(line)
        except (AttributeError, ValueError, TypeError, RecursionError):
            # Old and third-party loggers can emit non-string event fields.
            continue
        if not item:
            continue
        event, fields = item
        ids = set(_extract_ids_from_kv(fields))
        ids.update(event.meta[key] for key in ("ari_channel_id", "external_media_id")
                   if isinstance((event.meta or {}).get(key), str) and event.meta[key])
        bridge = fields.get("bridge_id")
        owner = fields.get("call_id")
        anchored = owner == record.call_id or (not owner and record.call_id in ids)
        if anchored or owner:
            known_channels, known_bridges = ((channels, bridges) if anchored else (foreign_channels, foreign_bridges))
            known_channels.update(ids)
            if bridge:
                known_bridges.add(bridge)
        parsed.append((event, owner, ids, bridge, anchored))
    channels -= foreign_channels
    bridges -= foreign_bridges
    matched = [event for event, owner, ids, bridge, anchored in parsed
               if anchored or (not owner and not (ids & foreign_channels)
                               and (ids & channels or bridge in bridges))]
    events = []
    for event in matched[-limit:]:
        try:
            source = json.loads(event.raw)
        except (ValueError, RecursionError):
            source = event.raw
        message = redact_for(principal, event.msg, source=source)
        events.append(Event(ts=event.ts, level=event.level, category=event.category, message=message))
    return {"found": True, "available": True, "events": events}


@tool("get_call_logs", capability="calls.content", args=LogsArgs, returns=LogsResult,
      summary="Read a bounded set of recent log events correlated to this call, channel or bridge.")
async def get_call_logs(principal: Principal, args: LogsArgs):
    _require_public_lookup(principal, call_ids=(args.call_id,))
    store = await get_call_history_store_async()
    record = await store.get_by_call_id(args.call_id)
    if record is None:
        return {"found": False}
    return await asyncio.to_thread(_read_call_events, principal, record, args.limit)


@tool("latency_by_stack", capability="calls.read", args=WindowArgs, returns=LatencyResult,
      summary="Calculate median and p95 observed turn latency by stack over the selected window.")
async def latency_by_stack(principal: Principal, args: WindowArgs):
    store = await get_call_history_store_async()
    until = datetime.now(timezone.utc)
    since = until - timedelta(hours=args.window_hours)
    stacks = await store.latency_by_stack(since_ts=since.timestamp(), until_ts=until.timestamp())
    if not direct_admin(principal):
        stacks = [{**row, "stack": display_id(row["stack"])} for row in stacks]
    return {"window_hours": args.window_hours, "stacks": stacks}
