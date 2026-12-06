"""Agent primitives: a bounded call-history query, projected log search and engine metrics.

query_calls reads call_history.db through its own read-only connections, in a
two-worker pool with at most four queued scans, and interrupts any scan after two
seconds. A partial scan says so in `coverage`; it is never a total.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time as day_start, timedelta, timezone
import json
import math
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
from typing import Annotated, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from assistant.dispatcher import ToolError, note_taint
from assistant.registry import direct_admin, tool
from services.viewer_projection import call_reference, display_id
from src.core.call_history import _utc_stamp, ordinary_call_predicate

Identifier = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\s\x00-\x1f\x7f][^\x00-\x1f\x7f]*$")]
Outcome = Literal["completed", "transferred", "error", "abandoned", "no_input_timeout", "failed"]

ROW_CAP = 200
GROUP_CAP = 200
TURN_CAP = 20_000
STAGE_CAP = 500
DEADLINE_S = 2.0
WORKERS, QUEUED = 2, 4


# ---- Execution: two read-only connections, two workers, four queued scans ----

class _Pool:
    def __init__(self, size):
        self._size, self._idle = size, queue.LifoQueue()

    def acquire(self, path):
        while True:
            try:
                owner, conn = self._idle.get_nowait()
            except queue.Empty:
                break
            if owner == path:
                return conn
            conn.close()
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.create_function("call_utc", 1, _utc_stamp, deterministic=True)
        conn.create_function("trunk_of", 1, _trunk_of, deterministic=True)
        return conn

    def release(self, path, conn, healthy):
        conn.set_progress_handler(None, 0)
        if healthy and self._idle.qsize() < self._size:
            self._idle.put((path, conn))
        else:
            conn.close()  # An interrupted worker's connection is closed, never reused.


_POOL = _Pool(WORKERS)
_EXECUTOR = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="query-calls")
_INFLIGHT = {"scans": 0}
_INFLIGHT_LOCK = threading.Lock()


def _trunk_of(raw):
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        return None
    trunk = value.get("trunk") if isinstance(value, dict) else None
    return trunk if isinstance(trunk, str) and trunk else None


async def _run_bounded(function, *args):
    with _INFLIGHT_LOCK:
        if _INFLIGHT["scans"] >= WORKERS + QUEUED:
            return None
        _INFLIGHT["scans"] += 1
    cancel = threading.Event()
    try:
        return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, function, *args, cancel)
    except asyncio.CancelledError:
        cancel.set()  # The worker's progress handler interrupts its query and closes the connection.
        raise
    finally:
        with _INFLIGHT_LOCK:
            _INFLIGHT["scans"] -= 1


# ---- query_calls ----

Period = Literal["today", "yesterday", "this_week", "last_week", "this_month", "last_month", "all"]
GroupBy = Literal["agent", "provider", "pipeline", "outcome", "routing_method", "trunk", "day"]
Metric = Literal["count", "duration", "latency", "abandoned", "failing_stage"]


class QueryCallsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    period: Period | None = Field(None, description="Calendar period in the business time zone, else the server's "
                                  "(coverage.tz_fallback; then say once that times are server time). Default today.")
    from_: AwareDatetime | None = Field(None, alias="from", description="Explicit start, inclusive.")
    to: AwareDatetime | None = Field(None, description="Explicit end, exclusive.")
    last_minutes: int | None = Field(None, ge=1, le=10080, description="Use this for the last N minutes or hours "
                                     "(last 2 hours = 120) instead of period or from/to; the result states the window.")
    agent: Identifier | None = Field(None, description="Agent slug or display name, or context:<name>.")
    provider: Identifier | None = None
    pipeline: Identifier | None = None
    outcome: Outcome | None = None
    routing_method: Identifier | None = None
    trunk: Identifier | None = Field(None, description="call_metadata trunk, or unknown.")
    min_duration: float | None = Field(None, ge=0)
    max_duration: float | None = Field(None, ge=0)
    caller_contains: str | None = Field(None, min_length=3, max_length=40, pattern=r"^[0-9+(). -]*[0-9][0-9+(). -]*$",
                                        description="Digits of a caller number. Requires calls.content.")
    group_by: GroupBy | None = None
    metrics: list[Metric] = Field(default_factory=lambda: ["count"], min_length=1, max_length=5)
    include_calls: bool = Field(False, description="Return matched call rows, newest first.")
    include_caller: bool = Field(False, description="Add caller number and name to rows. Requires calls.content.")
    limit: int = Field(20, ge=1, le=ROW_CAP)

    @model_validator(mode="after")
    def coherent(self):
        if self.period and (self.from_ or self.to):
            raise ValueError("Choose a period or explicit bounds")
        if self.last_minutes and (self.period or self.from_ or self.to):
            raise ValueError("Choose last_minutes or a period or bounds")
        if self.from_ and self.to and self.from_ >= self.to:
            raise ValueError("Reversed time range")
        if len(set(self.metrics)) != len(self.metrics):
            raise ValueError("Repeated metric")
        return self


class Measures(BaseModel):
    calls: int
    duration_avg_s: float | None = None
    duration_p50_s: float | None = None
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    latency_turns: int | None = None
    abandoned: int | None = None
    abandon_rate: float | None = None
    failing_stages: dict[str, int] | None = None


class Group(Measures):
    group: str  # Not "key": the shared secret heuristics treat that name as a credential.


class CallRow(BaseModel):
    call_id: str
    start_time: str | None
    agent: str
    provider: str | None
    pipeline: str | None
    outcome: str | None
    routing_method: str | None
    trunk: str
    duration_seconds: float | None
    caller_number: str | None = Field(None, exclude_if=lambda v: v is None)
    caller_name: str | None = Field(None, exclude_if=lambda v: v is None)


class PeriodResolved(BaseModel):
    label: str
    start: str | None
    end: str | None


class Coverage(BaseModel):
    scanned: int
    matched: int
    complete: bool
    denominator: int
    period_resolved: PeriodResolved
    tz: str
    tz_fallback: bool
    trunk_unknown: int
    turns_capped: bool = False
    calls_without_turns: int | None = None
    groups_capped: bool = False


class Window(BaseModel):
    since: str
    until: str


class QueryCallsResult(BaseModel):
    status: Literal["ok", "busy", "unavailable"]
    window: Window | None = Field(None, exclude_if=lambda v: v is None)
    totals: Measures | None = None
    groups: list[Group] = Field(default_factory=list)
    calls: list[CallRow] = Field(default_factory=list)
    coverage: Coverage | None = None
    refused: dict[str, str] = Field(default_factory=dict)


def _business_tz():
    from services import business_profile

    return business_profile.report_zone()


def resolve_period(args, tz, now=None):
    """Calendar boundaries in the business time zone, as UTC instants (end exclusive)."""
    if args.last_minutes:
        until = now or datetime.now(timezone.utc)
        return "last_minutes", until - timedelta(minutes=args.last_minutes), until
    if args.from_ or args.to:
        return "explicit", args.from_, args.to
    label = args.period or "today"
    today = (now or datetime.now(timezone.utc)).astimezone(tz).date()

    def midnight(day: date):
        return datetime.combine(day, day_start.min, tzinfo=tz)

    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    previous_month = (month - timedelta(days=1)).replace(day=1)
    start, end = {
        "today": (midnight(today), None), "yesterday": (midnight(today - timedelta(days=1)), midnight(today)),
        "this_week": (midnight(week), None), "last_week": (midnight(week - timedelta(days=7)), midnight(week)),
        "this_month": (midnight(month), None), "last_month": (midnight(previous_month), midnight(month)),
        "all": (None, None),
    }[label]
    return label, start, end


def _percentile(values, fraction):
    """Nearest-rank percentile."""
    if not values:
        return None
    ordered = sorted(values)
    return float(ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))])


def _agent_resolver(names):
    from services.call_history_summary import slugify

    folded = {}
    for slug, display in names.items():
        key = str(display or "").casefold()
        if key:
            folded[key] = slug if key not in folded else None

    def resolve(context):
        if not isinstance(context, str) or not context:
            return "unassigned"
        if context in names:
            return context
        if slugify(context) in names:
            return slugify(context)
        return folded.get(context.casefold()) or "context:" + context
    return resolve


def _digits(value):
    return re.sub(r"[^0-9]", "", value or "")


def _scan(conn, plan, expired):
    """One streaming pass over the period's ordinary calls, then bounded turn rows for the matches."""
    rows, scanned, complete, healthy = [], 0, True, True
    try:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(call_records)")}
        wanted = ["id", "call_id", "start_time", "duration_seconds", "provider_name", "pipeline_name",
                  "context_name", "routing_method", "outcome", "call_metadata", "caller_number", "caller_name"]
        if plan["heavy"]:
            wanted += ["diagnostics_snapshot", "tool_calls", "external_metadata", "error_message"]
        select = ", ".join(c if c in columns else f"NULL AS {c}" for c in wanted)
        where, params = [ordinary_call_predicate(conn)], []
        for bound, op, pad in ((plan["start"], ">=", -1), (plan["end"], "<", 2)):
            if bound is not None:
                # A date fence keeps the start-time index; the UTC comparison is exact across offsets.
                where += ["start_time >= ?" if pad < 0 else "start_time < ?", f"call_utc(start_time) {op} ?"]
                params += [(bound + timedelta(days=pad)).date().isoformat(), bound.isoformat(timespec="microseconds")]
        cursor = conn.execute(f"SELECT {select}, call_utc(start_time) AS start_utc, trunk_of(call_metadata) AS trunk "
                              f"FROM call_records WHERE {' AND '.join(where)} ORDER BY start_time DESC, id DESC", params)
        for record in cursor:
            if expired():
                complete = False
                break
            scanned += 1
            row = dict(record)
            row["agent"] = plan["resolve"](row["context_name"])
            row["trunk"] = row["trunk"] or "unknown"
            if plan["match"](row):
                rows.append(row)
    except sqlite3.OperationalError as exc:
        if "interrupt" not in str(exc).lower():
            raise
        complete = healthy = False

    turns, capped = {}, False
    if plan["latency"] and rows and complete:
        try:
            ids, taken = [row["call_id"] for row in rows if row["call_id"]], 0
            for offset in range(0, len(ids), 500):
                batch = ids[offset:offset + 500]
                marks = ",".join("?" for _ in batch)
                for call_id, total in conn.execute(
                        f"SELECT call_id, total_ms FROM call_turns WHERE call_id IN ({marks}) LIMIT ?",
                        (*batch, TURN_CAP - taken + 1)):
                    if taken >= TURN_CAP:
                        capped = True
                        break
                    if type(total) in (int, float):
                        turns.setdefault(call_id, []).append(float(total))
                        taken += 1
                if capped:
                    break
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():  # Histories older than per-turn rows have none.
                if "interrupt" not in str(exc).lower():
                    raise
                complete = healthy = False
    return rows, scanned, complete, healthy, turns, capped


def _measures(rows, metrics, turns, stage_ok):
    from services.call_cards import classify
    from src.core.call_stages import explain

    result = {"calls": len(rows)}
    if "duration" in metrics:
        values = [r["duration_seconds"] for r in rows if type(r["duration_seconds"]) in (int, float)]
        result["duration_avg_s"] = round(sum(values) / len(values), 3) if values else None
        result["duration_p50_s"] = _percentile(values, 0.5)
    if "latency" in metrics:
        values = [ms for r in rows for ms in turns.get(r["call_id"], ())]  # Each turn weighs once.
        result.update(latency_p50_ms=_percentile(values, 0.5), latency_p95_ms=_percentile(values, 0.95),
                      latency_turns=len(values))
    if "abandoned" in metrics:
        missed = sum(classify(_card_record(r)) == "missed" for r in rows)
        result.update(abandoned=missed, abandon_rate=round(missed / len(rows), 4) if rows else None)
    if "failing_stage" in metrics and stage_ok:
        stages = Counter(explain(_card_record(r))["failing_stage"] or "none" for r in rows)
        result["failing_stages"] = dict(sorted(stages.items()))
    return result


def _card_record(row):
    record = dict(row)
    try:
        record["tool_calls"] = json.loads(row["tool_calls"]) if isinstance(row.get("tool_calls"), str) else row.get("tool_calls")
    except (ValueError, RecursionError):
        record["tool_calls"] = None
    record["start_time"] = row.get("start_utc") or row.get("start_time")
    return record


def _label(value, admin):
    if value is None:
        return None
    return value if admin else display_id(value)


def _public_agent(agent, admin):
    if admin or agent == "unassigned":
        return agent
    if agent.startswith("context:"):
        return "context:" + display_id(agent[8:])
    return display_id(agent)


def _execute(path, plan, cancel):
    """Worker: scan within the deadline, then aggregate the matched rows off the event loop."""
    deadline = time.monotonic() + DEADLINE_S
    expired = lambda: cancel.is_set() or time.monotonic() > deadline  # noqa: E731
    conn = _POOL.acquire(path)
    healthy = False
    try:
        conn.set_progress_handler(lambda: int(expired()), 1000)
        rows, scanned, complete, healthy, turns, capped = _scan(conn, plan, expired)
    finally:
        _POOL.release(path, conn, healthy and not expired())
    args, admin, tz = plan["args"], plan["admin"], plan["tz"]
    stage_ok = len(rows) <= STAGE_CAP

    def key_of(row):
        if args.group_by == "day":
            stamp = row.get("start_utc")
            return datetime.fromisoformat(stamp).astimezone(tz).date().isoformat() if stamp else "unknown"
        if args.group_by == "agent":
            return _public_agent(row["agent"], admin)
        value = {"provider": row["provider_name"], "pipeline": row["pipeline_name"], "outcome": row["outcome"],
                 "routing_method": row["routing_method"], "trunk": row["trunk"]}[args.group_by]
        return "none" if value is None else _label(value, admin)

    buckets = {}
    if args.group_by:
        for row in rows:
            buckets.setdefault(key_of(row), []).append(row)
    ordered = sorted(buckets.items(), key=lambda item: (-len(item[1]), item[0]))[:GROUP_CAP]
    groups = [{"group": key, **_measures(members, args.metrics, turns, stage_ok)} for key, members in ordered]
    calls = []
    for row in rows[:args.limit] if args.include_calls else ():
        item = {"call_id": row["call_id"] if admin else call_reference(row["call_id"]),
                "start_time": row.get("start_utc"), "agent": _public_agent(row["agent"], admin),
                "provider": _label(row["provider_name"], admin), "pipeline": _label(row["pipeline_name"], admin),
                "outcome": row["outcome"], "routing_method": _label(row["routing_method"], admin),
                "trunk": row["trunk"] if admin or row["trunk"] == "unknown" else display_id(row["trunk"]),
                "duration_seconds": row["duration_seconds"]}
        if args.include_caller:
            item.update(caller_number=row["caller_number"], caller_name=row["caller_name"])
        calls.append(item)
    coverage = {
        "scanned": scanned, "matched": len(rows), "complete": complete and not cancel.is_set(),
        "denominator": len(rows), "trunk_unknown": sum(r["trunk"] == "unknown" for r in rows),
        "turns_capped": capped, "groups_capped": len(buckets) > GROUP_CAP,
        "calls_without_turns": sum(not turns.get(r["call_id"]) for r in rows) if plan["latency"] else None,
    }
    refused = {}
    if "failing_stage" in args.metrics and not stage_ok:
        refused["failing_stage"] = f"More than {STAGE_CAP} calls matched. Narrow the period or filters."
    return {"totals": _measures(rows, args.metrics, turns, stage_ok), "groups": groups, "calls": calls,
            "coverage": coverage, "refused": refused}


@tool("query_calls", capability="calls.read", args=QueryCallsArgs, returns=QueryCallsResult,
      summary="Count and measure calls by period, agent, provider, pipeline, outcome, routing or trunk, with optional grouping. coverage says what was scanned; a partial result is never a total.")
async def query_calls(principal, args: QueryCallsArgs):
    from api.calls import _agent_name_map

    if (args.caller_contains or args.include_caller) and not principal.has("calls.content"):
        raise ToolError("forbidden")
    admin = direct_admin(principal)
    labels = [args.provider, args.pipeline, args.routing_method, args.trunk]
    if not admin and any(v is not None and v != "unknown" and display_id(v, None) is None for v in labels):
        raise ToolError("forbidden")  # Viewers filter by public routing identifiers only.
    path = Path(os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db"))
    if not path.is_file():
        return {"status": "unavailable"}
    tz, tz_name, tz_fallback = await asyncio.to_thread(_business_tz)
    label, start, end = resolve_period(args, tz)
    resolve = _agent_resolver(await asyncio.to_thread(_agent_name_map))
    target = None
    if args.agent:
        target = args.agent if args.agent.startswith("context:") else resolve(args.agent)
    digits = _digits(args.caller_contains)

    def match(row):
        return ((target is None or row["agent"] == target)
                and (args.provider is None or row["provider_name"] == args.provider)
                and (args.pipeline is None or row["pipeline_name"] == args.pipeline)
                and (args.outcome is None or row["outcome"] == args.outcome)
                and (args.routing_method is None or row["routing_method"] == args.routing_method)
                and (args.trunk is None or row["trunk"] == args.trunk)
                and (args.min_duration is None or (row["duration_seconds"] or 0) >= args.min_duration)
                and (args.max_duration is None or (row["duration_seconds"] or 0) <= args.max_duration)
                and (not digits or digits in _digits(row["caller_number"])))

    plan = {"start": start and start.astimezone(timezone.utc), "end": end and end.astimezone(timezone.utc),
            "heavy": bool({"abandoned", "failing_stage"} & set(args.metrics)), "latency": "latency" in args.metrics,
            "match": match, "resolve": resolve, "tz": tz, "args": args, "admin": admin}
    try:
        result = await _run_bounded(_execute, path, plan)
    except sqlite3.Error:
        return {"status": "unavailable"}
    if result is None:
        return {"status": "busy"}
    if args.include_caller and result["calls"]:
        note_taint()
    result["coverage"].update(
        period_resolved={"label": label, "start": start.isoformat() if start else None,
                         "end": end.isoformat() if end else None},
        tz=tz_name, tz_fallback=tz_fallback)
    if args.last_minutes:
        result["window"] = {"since": start.isoformat(), "until": end.isoformat()}
    return {"status": "ok", **result}


# ---- search_logs ----

_TOKEN = re.compile(r"[\w.:/@+-]{1,128}")
Level = Literal["debug", "info", "warning", "error", "critical"]


class SearchLogsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    container: Literal["ai_engine", "local_ai_server", "admin_ui"] = "ai_engine"
    projection: Literal["diagnostic", "full"] = Field(
        "diagnostic", description="diagnostic omits message text; full adds redacted messages and requires calls.content.")
    levels: list[Level] | None = Field(None, max_length=5)
    q: str | None = Field(None, min_length=1, max_length=200,
                          description="Substring; diagnostic matches projected fields only.")
    since: AwareDatetime | None = Field(None, description="Default 15 minutes ago.")
    until: AwareDatetime | None = None
    last_minutes: int | None = Field(None, ge=1, le=10080, description="Use this for the last N minutes or hours "
                                     "(last 2 hours = 120) instead of since/until; the result states the window.")
    call_id: Identifier | None = None
    limit: int = Field(50, ge=1, le=200)

    @model_validator(mode="after")
    def one_window(self):
        if self.last_minutes and (self.since or self.until):
            raise ValueError("Choose last_minutes or since/until")
        return self


class LogEvent(BaseModel):
    ts: datetime | None
    level: str
    logger: str | None
    event: str | None
    call_id: str | None
    channel_id: str | None
    error_class: str | None
    provider: str | None
    stage: str | None
    message: str | None = Field(None, exclude_if=lambda v: v is None)


class SearchLogsResult(BaseModel):
    available: bool
    window: Window | None = Field(None, exclude_if=lambda v: v is None)
    projection: str
    events: list[LogEvent] = Field(default_factory=list)
    matched: int = 0
    truncated: bool = False


def _token(value):
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def _diagnostic(event, fields, admin):
    meta = {**fields, **(event.meta or {})}

    def ident(value):
        value = _token(value)
        return value if value is None or admin else call_reference(value)
    return {"ts": event.ts, "level": event.level, "logger": _token(event.component), "event": _token(event.category),
            "call_id": ident(event.call_id), "channel_id": ident(meta.get("channel_id") or meta.get("ari_channel_id")),
            "error_class": _token(meta.get("error_class") or meta.get("error_type") or meta.get("exc_type")),
            "provider": _label(_token(event.provider), admin), "stage": _token(meta.get("stage"))}


def _read_events(args, admin, full):
    from api.log_events import parse_log_line, should_hide_payload
    from api.logs import _read_container_logs_sync

    until = args.until or datetime.now(timezone.utc)
    since = args.since or until - timedelta(minutes=args.last_minutes or 15)
    try:
        raw, _, _ = _read_container_logs_sync(args.container, since=int(since.timestamp()),
                                              until=int(until.timestamp()) + 1, tail=4000)
    except Exception:
        return None
    needle = args.q.casefold() if args.q else None
    levels = set(args.levels or ())
    found = []
    for line in raw[-2_000_000:].decode("utf-8", errors="replace").splitlines():
        try:
            parsed = parse_log_line(line)
        except (AttributeError, ValueError, TypeError, RecursionError):
            continue
        if not parsed:
            continue
        event, fields = parsed
        if levels and event.level not in levels:
            continue
        if args.call_id is not None:
            ids = {event.call_id, *(v for k, v in {**fields, **(event.meta or {})}.items() if k in (
                "call_id", "channel_id", "ari_channel_id", "caller_channel_id"))}
            if args.call_id not in ids:
                continue
        if full and should_hide_payload(event):
            continue
        row = _diagnostic(event, fields, admin)
        if needle:
            haystack = " ".join(str(v) for k, v in row.items() if k != "ts" and v)
            if full:
                haystack += " " + (event.msg or "")
            if needle not in haystack.casefold():
                continue
        if full:
            row["message"] = event.msg or ""
        found.append(row)
    return found


@tool("search_logs", capability="config.read", args=SearchLogsArgs, returns=SearchLogsResult,
      summary="Search recent container log events. diagnostic returns structured fields without message text; full adds redacted messages and requires calls.content in a direct conversation.")
async def search_logs(principal, args: SearchLogsArgs):
    full = args.projection == "full"
    audience = getattr(principal, "audience", None) or "direct"
    if audience not in ("direct", "call_content") or (full and (audience != "direct" or not principal.has("calls.content"))):
        raise ToolError("forbidden")
    admin = direct_admin(principal)
    if not admin and args.call_id is not None and args.call_id != call_reference(args.call_id):
        raise ToolError("bad_args")  # Not a call id (or a card token from another chat): never a permission refusal.
    if args.last_minutes:
        # One absolute window, computed here and stated in the result.
        until = datetime.now(timezone.utc)
        args = args.model_copy(update={"since": until - timedelta(minutes=args.last_minutes), "until": until})
    window = {"window": {"since": args.since.isoformat(), "until": args.until.isoformat()}} if args.last_minutes else {}
    found = await asyncio.to_thread(_read_events, args, admin, full)
    if found is None:
        return {"available": False, "projection": args.projection, **window}
    if full and found:
        note_taint()
    return {"available": True, "projection": args.projection, "events": found[-args.limit:],
            "matched": len(found), "truncated": len(found) > args.limit, **window}


# ---- query_metrics ----

class MetricsSource(Protocol):
    """services.metrics_sampler, when installed, exposes ALLOWLIST and read(names, window_s)."""

    def read(self, names: list[str], window_s: int) -> list[dict] | None: ...


DEFAULT_ALLOWLIST = (
    "ai_agent_turn_response_seconds", "ai_agent_stt_to_tts_seconds", "ai_agent_stream_first_frame_seconds",
    "ai_agent_streaming_active", "ai_agent_streaming_fallbacks_total", "ai_agent_streaming_jitter_buffer_depth",
    "ai_agent_stream_underflow_events_total", "ai_agent_streaming_keepalive_timeouts_total",
    "ai_agent_vad_frames_total", "ai_agent_vad_confidence", "ai_agent_vad_adaptive_threshold",
    "ai_agent_barge_in_events_total", "ai_agent_barge_in_reaction_seconds", "ai_agent_no_input_events_total",
    "ai_agent_openai_measured_output_sample_rate_hz", "ai_agent_deepgram_output_sample_rate_hz",
    "ai_agent_google_live_active_sessions", "ai_agent_audiosocket_active_connections",
    "ai_agent_call_duration_seconds", "ai_agent_mcp_tool_latency_seconds",
)


class InMemoryMetricsSource:
    """A fixed series list for tests and offline use. Each item: {metric, labels, current, delta, samples, stale}."""

    def __init__(self, series, allowlist=DEFAULT_ALLOWLIST):
        self.series, self.ALLOWLIST = list(series), tuple(allowlist)

    def read(self, names, window_s):
        return [dict(item) for item in self.series if item["metric"] in names]


_SOURCE: dict = {"source": None}  # An explicitly installed source (tests, offline use).


def metrics_source():
    if _SOURCE["source"] is not None:
        return _SOURCE["source"]
    try:
        from services import metrics_sampler  # The Core engine-metrics sampler, when present.
    except ImportError:
        return None
    return metrics_sampler


class MetricsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[Annotated[str, Field(pattern=r"^ai_agent_[a-z0-9_]{1,80}$")]] = Field(min_length=1, max_length=20)
    window_s: int = Field(60, ge=5, le=300)


class Series(BaseModel):
    metric: str
    labels: dict[str, str]
    current: float | None
    delta: float | None
    samples: int
    stale: bool


class MetricsResult(BaseModel):
    available: bool
    window_s: int
    series: list[Series] = Field(default_factory=list)
    refused: list[str] = Field(default_factory=list)
    allowlist: list[str] = Field(default_factory=list)


@tool("query_metrics", capability="config.read", args=MetricsArgs, returns=MetricsResult,
      summary="Read current values and windowed deltas of allowlisted engine metrics (turn latency, streaming, VAD, barge-in, sample rates).")
async def query_metrics(principal, args: MetricsArgs):
    source = metrics_source()
    allowlist = tuple(getattr(source, "ALLOWLIST", DEFAULT_ALLOWLIST))
    wanted = [name for name in dict.fromkeys(args.names) if name in allowlist]
    refused = [name for name in dict.fromkeys(args.names) if name not in allowlist]
    extra = {"refused": refused, "allowlist": sorted(allowlist)} if refused else {}
    rows = await asyncio.to_thread(source.read, wanted, args.window_s) if source is not None and wanted else None
    if rows is None:
        return {"available": False, "window_s": args.window_s, **extra}
    admin = direct_admin(principal)
    series = [{**row, "labels": {key: (value if admin else display_id(value))
                                 for key, value in (row.get("labels") or {}).items()}}
              for row in rows if row.get("metric") in wanted]
    return {"available": True, "window_s": args.window_s, "series": series, **extra}
