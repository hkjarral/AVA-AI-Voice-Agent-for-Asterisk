"""
Call History API endpoints (Milestone 21).

Provides REST API for viewing, searching, and managing call history records.
"""

from services.route_policy import cap, policy
from services.viewer_projection import display_id, call_reference
import asyncio
import csv
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import stat
import tempfile
from contextlib import contextmanager
import sys
import wave
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from services.principal import Principal, get_principal
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from zoneinfo import ZoneInfo

import settings

# Add project root to path for imports
project_root = os.environ.get("PROJECT_ROOT", "/app/project")
if project_root not in sys.path:
    sys.path.insert(0, project_root)

logger = logging.getLogger(__name__)

from api.call_notes import router as notes_router

router = APIRouter()
router.include_router(notes_router)


def _get_server_timezone():
    tz_name = (os.getenv("TZ") or "").strip() or "UTC"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return timezone.utc


_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _csv_safe_cell(value: Any) -> Any:
    """Prevent spreadsheet applications from evaluating untrusted CSV cells."""
    if isinstance(value, str):
        starts_with_control = value.startswith(("\t", "\r", "\n"))
        starts_with_formula = value.lstrip().startswith(("=", "+", "-", "@"))
        if starts_with_control or starts_with_formula:
            return f"'{value}"
    return value


def _parse_datetime_param(value: Optional[str], *, end_of_day_if_date_only: bool) -> Optional[datetime]:
    """
    Parse query datetime params.

    Supports either:
      - Date-only: YYYY-MM-DD (interpreted in server TZ, converted to UTC)
      - ISO datetime: with optional timezone offset/Z

    Returns a timezone-aware UTC datetime suitable for comparing to stored UTC timestamps.
    """
    if not value:
        return None
    value = value.strip()
    if not value:
        return None

    server_tz = _get_server_timezone()

    if _DATE_ONLY_RE.match(value):
        year, month, day = (int(p) for p in value.split("-"))
        if end_of_day_if_date_only:
            dt = datetime(year, month, day, 23, 59, 59, 999999, tzinfo=server_tz)
        else:
            dt = datetime(year, month, day, 0, 0, 0, tzinfo=server_tz)
        return dt.astimezone(timezone.utc)

    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid datetime format: {value}")

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=server_tz)
    return dt.astimezone(timezone.utc)


class CallRecordSummaryResponse(BaseModel):
    """Summary response model for list views (excludes transcript/tool payloads)."""
    id: str
    call_id: str
    caller_number: Optional[str] = None
    caller_name: Optional[str] = None
    called_number: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    duration_seconds: float = 0.0
    provider_name: str = "unknown"
    pipeline_name: Optional[str] = None
    context_name: Optional[str] = None
    routing_method: Optional[str] = None  # 'ai_agent' | 'ai_context' | 'default' | None
    # Additive v7 aliases (do not replace context_name/routing_method):
    # agent_slug mirrors the resolved agent (context_name) whenever the call was
    # routed to one -- ai_agent, ai_context or default routing -- and is null for
    # unknown/None routing. routing_method still tells you *how* it was selected.
    # agent_name is a best-effort display-name lookup, null if agents.db is
    # unavailable or the slug has no matching agent.
    agent_slug: Optional[str] = None
    agent_name: Optional[str] = None
    outcome: str = "completed"
    error_message: Optional[str] = None
    avg_turn_latency_ms: float = 0.0
    total_turns: int = 0
    barge_in_count: int = 0
    created_at: Optional[str] = None
    external_platform: Optional[str] = None
    external_call_id: Optional[str] = None
    external_direction: Optional[str] = None
    external_disposition: Optional[str] = None
    # Call history page additions (8.0). Measures are null when not recorded.
    ended_by: Optional[Literal["agent", "caller", "unknown"]] = None
    median_latency_ms: Optional[float] = None
    turns: Optional[int] = None
    interruptions: Optional[int] = None
    has_transcript: Optional[bool] = None
    has_recording: Optional[bool] = None
    match_in: Optional[List[Literal["transcript", "notes"]]] = None


class CallRecordResponse(BaseModel):
    """Response model for a call record."""
    id: str
    call_id: str
    caller_number: Optional[str] = None
    caller_name: Optional[str] = None
    called_number: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    duration_seconds: float = 0.0
    provider_name: str = "unknown"
    pipeline_name: Optional[str] = None
    pipeline_components: dict = Field(default_factory=dict)
    context_name: Optional[str] = None
    routing_method: Optional[str] = None  # 'ai_agent' | 'ai_context' | 'default' | None
    voice: Optional[str] = None  # Resolved session voice (v7.3.0; None = provider default)
    voice_source: Optional[str] = None  # 'override' | 'agent' | 'provider-default' | None
    # Additive v7 aliases (see CallRecordSummaryResponse for semantics).
    agent_slug: Optional[str] = None
    agent_name: Optional[str] = None
    conversation_history: list = Field(default_factory=list)
    outcome: str = "completed"
    transfer_destination: Optional[str] = None
    error_message: Optional[str] = None
    external_platform: Optional[str] = None
    external_call_id: Optional[str] = None
    external_direction: Optional[str] = None
    external_disposition: Optional[str] = None
    external_metadata: dict = Field(default_factory=dict)
    call_metadata: dict = Field(default_factory=dict)
    call_metadata_updates: list = Field(default_factory=list)
    tool_calls: list = Field(default_factory=list)
    pre_call_tool_calls: list = Field(default_factory=list)
    post_call_tool_calls: list = Field(default_factory=list)
    avg_turn_latency_ms: float = 0.0
    max_turn_latency_ms: float = 0.0
    total_turns: int = 0
    caller_audio_format: str = "ulaw"
    codec_alignment_ok: bool = True
    barge_in_count: int = 0
    diagnostics_snapshot: dict = Field(default_factory=dict)
    created_at: Optional[str] = None


class CallListResponse(BaseModel):
    """Response model for paginated call list."""
    calls: List[CallRecordSummaryResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class CallStatsResponse(BaseModel):
    """Response model for call statistics."""
    total_calls: int = 0
    avg_duration_seconds: float = 0.0
    max_duration_seconds: float = 0.0
    min_duration_seconds: float = 0.0
    total_duration_seconds: float = 0.0
    avg_latency_ms: float = 0.0
    total_turns: int = 0
    total_barge_ins: int = 0
    outcomes: dict = {}
    providers: dict = {}
    pipelines: dict = {}
    contexts: dict = {}
    calls_per_day: list = []
    top_callers: list = []
    calls_with_tools: int = 0
    top_tools: dict = {}
    active_calls: int = 0


class FilterOptionsResponse(BaseModel):
    """Response model for filter dropdown options."""
    providers: List[str] = []
    pipelines: List[str] = []
    contexts: List[str] = []
    outcomes: List[str] = []


class ToolRedactionPolicyResponse(BaseModel):
    """Safe Call History privacy status; never returns arbitrary environment data."""

    configured_mode: str = "strict"
    configured_value_valid: bool = True
    pending_restart: Optional[bool] = None
    modes: Dict[str, str] = Field(default_factory=dict)


class ProviderHealthStatus(BaseModel):
    """Health status for a single provider."""
    status: str
    total: int
    failures: int
    summary: str


class ProviderHealthResponse(BaseModel):
    """Response model for the /providers/health endpoint."""
    providers: Dict[str, ProviderHealthStatus]


def _utcnow():
    return datetime.now(timezone.utc)


def _get_call_history_store():
    """Get the call history store instance."""
    try:
        from src.core.call_history import get_call_history_store
        return get_call_history_store()
    except ImportError as e:
        logger.error(f"Failed to import call_history module: {e}")
        raise HTTPException(status_code=500, detail="Call history module not available")


def _configured_tool_redaction_policy() -> tuple[str, bool]:
    """Read and validate only the Call History tool-redaction setting from .env."""
    raw_value: Optional[str] = None
    try:
        from dotenv import dotenv_values

        values = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}
        value = (values or {}).get("CALL_HISTORY_TOOL_REDACTION_MODE")
        raw_value = str(value) if value is not None else None
    except Exception:
        raw_value = None

    from src.tools.execution_history import (
        CALL_HISTORY_TOOL_REDACTION_MODES,
        normalize_call_history_tool_redaction_mode,
    )

    normalized = normalize_call_history_tool_redaction_mode(raw_value)
    candidate = str(raw_value or "").strip().lower()
    valid = not candidate or candidate in CALL_HISTORY_TOOL_REDACTION_MODES
    return normalized, valid


def _normalize_tool_calls(tool_calls: list) -> list:
    """Normalize tool call records for UI consumption (params as object when possible)."""
    normalized: list = []
    for item in (tool_calls or []):
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        params = entry.get("params")
        if isinstance(params, str):
            try:
                parsed = json.loads(params)
                entry["params"] = parsed
            except Exception:
                pass
        normalized.append(entry)
    return normalized


def _normalize_phase_tool_calls(entries: list, phase: str) -> list:
    """
    Normalize pre-call / post-call tool execution entries for UI consumption.

    Ensures every entry has a ``phase`` field set (older rows might omit it).
    Filters non-dict entries defensively. Does NOT mutate the input.
    """
    normalized: list = []
    for item in (entries or []):
        if not isinstance(item, dict):
            continue
        entry = dict(item)
        if not entry.get("phase"):
            entry["phase"] = phase
        normalized.append(entry)
    return normalized


def _agent_name_map() -> Dict[str, str]:
    """Best-effort {slug: display_name} from the operator agents.db.

    Never raises: a missing, locked, or unreadable agents.db (e.g. headless/YAML-only
    installs) just yields an empty map, so call-history responses still serve with
    agent_name=None. Build this once per request and pass it into the converters to
    avoid N+1 lookups."""
    try:
        from services.agent_writes import _agent_reader
        with _agent_reader() as db:
            return dict(db.execute("SELECT slug, display_name FROM agents")) if db is not None else {}
    except (ImportError, OSError, sqlite3.Error):
        # Expected best-effort failures: agents_store unavailable (ImportError),
        # the agents.db dir/file is missing or unreadable (OSError), or the DB is
        # locked/corrupt (sqlite3.Error). Genuine logic bugs still surface.
        return {}


def _resolve_agent(record, agent_names: Optional[Dict[str, str]]):
    """Compute the additive (agent_slug, agent_name) aliases for a record.

    These reflect the resolved agent whenever the call was routed to one, so
    integrations can consume the selected agent uniformly: agent_slug mirrors
    context_name (the resolved agent slug) for ai_agent, ai_context and default
    routing. routing_method remains the field that explains *how* the agent was
    selected. For unknown/None routing they stay None.

    agent_name is a best-effort display-name lookup keyed on the slug and is None
    when the agents DB is unavailable or has no matching slug."""
    routing_method = getattr(record, "routing_method", None)
    context_name = record.context_name
    if routing_method not in ("ai_agent", "ai_context", "default") or not context_name:
        return None, None
    agent_name = (agent_names or {}).get(context_name)
    return context_name, agent_name


from src.core.credential_fields import mask_business_data


def _record_to_response(record, agent_names: Optional[Dict[str, str]] = None) -> CallRecordResponse:
    """Convert a CallRecord to a response model."""
    agent_slug, agent_name = _resolve_agent(record, agent_names)
    diagnostics = dict(getattr(record, "diagnostics_snapshot", {}) or {})
    completion = diagnostics.get("conversation_completion") or {}
    if isinstance(completion, dict) and completion.get("id"):
        try:
            from src.core.handoff_journal import HandoffJournal
            current = HandoffJournal().get(completion["id"])
            if current and current.get("conversation_id") == diagnostics.get("conversation_id"):
                diagnostics["conversation_completion"] = current
        except Exception:
            pass  # Historical evidence remains available if the journal was archived.
    completion = diagnostics.get("conversation_completion")
    if isinstance(completion, dict):
        completion = dict(completion)
        from src.tools.telephony.completion import executable_route, valid_key
        eligible_request = (completion.get("result") == "ineligible"
                            and valid_key(completion.get("requested_next_step"))
                            and executable_route(completion.get("route")))
        if not eligible_request and (completion.get("requested_next_step") not in ("hangup", completion.get("next_step")) or completion.get("result") == "unavailable"):
            completion["requested_next_step"] = "<invalid>"
        diagnostics["conversation_completion"] = completion
    return CallRecordResponse(
        id=record.id,
        call_id=record.call_id,
        caller_number=record.caller_number,
        caller_name=record.caller_name,
        called_number=getattr(record, "called_number", None),
        start_time=record.start_time.isoformat() if record.start_time else None,
        end_time=record.end_time.isoformat() if record.end_time else None,
        duration_seconds=record.duration_seconds,
        provider_name=record.provider_name,
        pipeline_name=record.pipeline_name,
        pipeline_components=record.pipeline_components or {},
        context_name=record.context_name,
        routing_method=getattr(record, "routing_method", None),
        voice=getattr(record, "voice", None),
        voice_source=getattr(record, "voice_source", None),
        agent_slug=agent_slug,
        agent_name=agent_name,
        conversation_history=record.conversation_history or [],
        outcome=record.outcome,
        transfer_destination=record.transfer_destination,
        error_message=record.error_message,
        external_platform=getattr(record, "external_platform", None),
        external_call_id=getattr(record, "external_call_id", None),
        external_direction=getattr(record, "external_direction", None),
        external_disposition=getattr(record, "external_disposition", None),
        external_metadata=mask_business_data(getattr(record, "external_metadata", {}) or {}),
        call_metadata=mask_business_data(getattr(record, "call_metadata", {}) or {}),
        call_metadata_updates=mask_business_data(getattr(record, "call_metadata_updates", []) or []),
        tool_calls=_normalize_tool_calls(record.tool_calls or []),
        pre_call_tool_calls=_normalize_phase_tool_calls(
            getattr(record, "pre_call_tool_calls", None) or [], "pre_call"
        ),
        post_call_tool_calls=_normalize_phase_tool_calls(
            getattr(record, "post_call_tool_calls", None) or [], "post_call"
        ),
        avg_turn_latency_ms=record.avg_turn_latency_ms,
        max_turn_latency_ms=record.max_turn_latency_ms,
        total_turns=record.total_turns,
        caller_audio_format=record.caller_audio_format,
        codec_alignment_ok=record.codec_alignment_ok,
        barge_in_count=record.barge_in_count,
        diagnostics_snapshot=diagnostics,
        created_at=record.created_at.isoformat() if record.created_at else None,
    )


def _record_to_summary_response(record, agent_names: Optional[Dict[str, str]] = None) -> CallRecordSummaryResponse:
    """Convert a CallRecord to a summary response model."""
    agent_slug, agent_name = _resolve_agent(record, agent_names)
    return CallRecordSummaryResponse(
        id=record.id,
        call_id=record.call_id,
        caller_number=record.caller_number,
        caller_name=record.caller_name,
        called_number=getattr(record, "called_number", None),
        start_time=record.start_time.isoformat() if record.start_time else None,
        end_time=record.end_time.isoformat() if record.end_time else None,
        duration_seconds=record.duration_seconds,
        provider_name=record.provider_name,
        pipeline_name=record.pipeline_name,
        context_name=record.context_name,
        routing_method=getattr(record, "routing_method", None),
        agent_slug=agent_slug,
        agent_name=agent_name,
        outcome=record.outcome,
        error_message=record.error_message,
        external_platform=getattr(record, "external_platform", None),
        external_call_id=getattr(record, "external_call_id", None),
        external_direction=getattr(record, "external_direction", None),
        external_disposition=getattr(record, "external_disposition", None),
        avg_turn_latency_ms=record.avg_turn_latency_ms,
        total_turns=record.total_turns,
        barge_in_count=record.barge_in_count,
        created_at=record.created_at.isoformat() if record.created_at else None,
    )


_VIEWER_CALL_FIELDS = {
    "id", "call_id", "caller_number", "caller_name", "called_number", "start_time", "end_time", "duration_seconds",
    "provider_name", "pipeline_name", "context_name", "routing_method", "agent_slug", "agent_name",
    "outcome", "avg_turn_latency_ms", "total_turns", "barge_in_count", "created_at",
}


def _public_call(principal, record, names, *, detail=False):
    from assistant.redaction import redact_for

    # Project first: diagnostic payloads can contain arbitrary caller or provider text.
    data = _record_to_summary_response(record, names).model_dump(include=_VIEWER_CALL_FIELDS)
    for field in ("provider_name", "pipeline_name", "context_name", "agent_slug", "routing_method", "outcome"):
        if data.get(field) is not None:
            data[field] = display_id(data[field])
    data["id"] = call_reference(data["id"])
    data["call_id"] = call_reference(data["call_id"])
    data["agent_name"] = data.get("agent_slug")
    if detail and principal.has("calls.content"):
        # Turn timing (ms from call start) is not personal data; the page seeks the recording from it.
        data["conversation_history"] = [
            {"role": msg["role"], "content": msg["content"],
             **({"at_ms": msg["at_ms"]} if type(msg.get("at_ms")) in (int, float) else {})}
            for msg in record.conversation_history or []
            if isinstance(msg, dict) and msg.get("role") in ("user", "assistant") and isinstance(msg.get("content"), str)
        ]
    safe = redact_for(principal, data, source=vars(record))
    if principal.has("calls.content"):
        safe["caller_name"] = record.caller_name  # Content access sees the name; others keep the identity mask.
    return safe


def _require_filter_grants(principal, filters):
    if not principal.is_admin:
        labels = [filters.get(key) for key in ("provider_name", "pipeline_name", "context_name")]
        for key in ("outcome", "exclude_outcome"):
            labels.extend(item.strip() for item in (filters.get(key) or "").split(","))
        if any(label and display_id(label, None) is None for label in labels):
            raise HTTPException(403, "Use a public routing identifier to filter calls.")
    if not principal.has("calls.content") and any(filters.get(key) for key in (
        "caller_number", "caller_name", "transcript_search", "call_metadata_key", "call_metadata_value",
    )):
        raise HTTPException(403, "Caller identity, transcript and metadata filters require call content access.")


@router.get("/providers/cost-estimate")
@policy(cap("config.read"))
async def get_providers_cost_estimate(
    period: Literal["all", "today", "7d", "30d"] = "all",
    tab: Literal["full", "modular"] = "full",
):
    """Narrow cost estimate. No dated rate table ships yet, so every provider is `no_rate`."""
    return await asyncio.to_thread(_cost_estimate, tab)


def _cost_estimate(tab: str) -> dict:
    from api.config import _read_merged_config_dict
    from src.config.provider_instances import is_full_agent_provider, is_modular_provider_key

    body = {"rate_table_date": None, "currency": "USD", "total_estimate": None, "providers": None}
    try:
        configured = _read_merged_config_dict().get("providers") or {}
    except Exception:
        logger.debug("Provider configuration unavailable for cost estimate", exc_info=True)
        return body
    units = {"_stt": "minute", "_llm": "token", "_tts": "character"}
    rows = []
    for key, block in configured.items():
        if isinstance(block, dict) and block.get("enabled") is False:
            continue
        if tab == "modular" and is_modular_provider_key(key):
            unit = units[key[-4:]]
        elif tab == "full" and is_full_agent_provider(key, block):
            unit = "minute"
        else:
            continue
        rows.append({"provider": key, "unit": unit, "rate": None, "rate_source": None,
                     "total": None, "status": "no_rate"})
    body["providers"] = rows
    return body


@router.get("/providers/health", response_model=ProviderHealthResponse)
@policy(cap("config.read"))
async def get_providers_health(principal: Principal = Depends(get_principal)):
    """
    Aggregate call outcomes per provider from the last 24 hours.

    Returns a map of provider name -> health status.
    Status values: healthy, degraded, error, no_data.
    """
    store = await asyncio.to_thread(_get_call_history_store)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)

    provider_stats: dict[str, dict] = {}
    page_size = 1000
    offset = 0
    while True:
        records = await store.list(
            limit=page_size,
            offset=offset,
            start_date=cutoff,
            include_details=False,
        )
        if not records:
            break
        for r in records:
            # Normalize to lowercase so backend keys match frontend YAML config keys
            name = (r.provider_name or "unknown").lower()
            if not principal.is_admin:
                name = display_id(name)
            if name not in provider_stats:
                provider_stats[name] = {"total": 0, "succeeded": 0, "failed": 0}
            provider_stats[name]["total"] += 1
            # no_input_timeout is an expected policy outcome, not a provider failure.
            # Valid values: completed, transferred, error, abandoned, no_input_timeout.
            if r.outcome in ("error", "abandoned"):
                provider_stats[name]["failed"] += 1
            else:
                provider_stats[name]["succeeded"] += 1
        if len(records) < page_size:
            break
        offset += page_size

    result: dict[str, ProviderHealthStatus] = {}
    for name, stats in provider_stats.items():
        total = stats["total"]
        succeeded = stats["succeeded"]
        failed = stats["failed"]
        if total == 0:
            status = "no_data"
        elif failed == 0:
            status = "healthy"
        elif failed / total < 0.3:
            status = "degraded"
        else:
            status = "error"
        result[name] = ProviderHealthStatus(
            status=status,
            total=total,
            failures=failed,
            summary=f"{succeeded}/{total} calls succeeded in last 24h",
        )

    return ProviderHealthResponse(providers=result)


def call_history_filters(
    start_date: Optional[str] = Query(None, description="Filter by start date (ISO format)"),
    end_date: Optional[str] = Query(None, description="Filter by end date (ISO format)"),
    caller_number: Optional[str] = Query(None, description="Filter by caller number (partial match)"),
    caller_name: Optional[str] = Query(None, description="Filter by caller name (partial match)"),
    provider_name: Optional[str] = Query(None, description="Filter by provider"),
    pipeline_name: Optional[str] = Query(None, description="Filter by pipeline"),
    context_name: Optional[str] = Query(None, description="Filter by context"),
    outcome: Optional[str] = Query(None, max_length=512, description="Keep only these outcomes (comma-separated)"),
    exclude_outcome: Optional[str] = Query(None, max_length=512, description="Hide these outcomes (comma-separated)"),
    has_tool_calls: Optional[bool] = Query(None, description="Filter calls with tool executions"),
    min_duration: Optional[float] = Query(None, description="Minimum duration in seconds"),
    max_duration: Optional[float] = Query(None, description="Maximum duration in seconds"),
    transcript_search: Optional[str] = Query(None, min_length=1, max_length=256, description="Search within conversation transcripts (case-insensitive substring match)"),
    call_metadata_key: Optional[str] = Query(None, max_length=64, description="Exact call metadata field name"),
    call_metadata_value: Optional[str] = Query(None, max_length=1024, description="Exact call metadata value"),
) -> Dict[str, Any]:
    """Shared call-history filters, so the list, the stats and the exports always agree.

    Returns keyword arguments for CallHistoryStore.list/count/get_stats.
    """
    if (call_metadata_key is None) != (call_metadata_value is None):
        raise HTTPException(status_code=422, detail="call_metadata_key and call_metadata_value must be provided together")
    if call_metadata_key is not None:
        from src.core.call_metadata import CallMetadataValidationError, validate_call_metadata_key

        try:
            call_metadata_key = validate_call_metadata_key(call_metadata_key)
        except CallMetadataValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "start_date": _parse_datetime_param(start_date, end_of_day_if_date_only=False),
        "end_date": _parse_datetime_param(end_date, end_of_day_if_date_only=True),
        "caller_number": caller_number,
        "caller_name": caller_name,
        "provider_name": provider_name,
        "pipeline_name": pipeline_name,
        "context_name": context_name,
        "outcome": outcome,
        "exclude_outcome": exclude_outcome,
        "has_tool_calls": has_tool_calls,
        "min_duration": min_duration,
        "max_duration": max_duration,
        "transcript_search": transcript_search,
        "call_metadata_key": call_metadata_key,
        "call_metadata_value": call_metadata_value,
    }


def _call_window(filters, period=None, now=None):
    """The one window rule for the call list and its summaries.

    Explicit start_date/end_date are used exactly as given (both inclusive). A period only
    supplies the start when the request names no bound, so equal bounds always mean equal calls.
    """
    if period is None or filters["start_date"] is not None or filters["end_date"] is not None:
        return filters
    from services.call_history_summary import window

    since = window(period, now or _utcnow())[0]
    return filters if since is None else {**filters, "start_date": since}


@router.get("/calls", response_model=CallListResponse)
@policy(cap("calls.read"))
async def list_calls(
    principal: Principal = Depends(get_principal),
    page: int = Query(1, ge=1, description="Page number"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    order_by: str = Query("start_time", description="Column to order by"),
    order_dir: str = Query("DESC", description="Order direction (ASC/DESC)"),
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """
    List call history records with pagination and filtering.
    """
    _require_filter_grants(principal, filters)
    filters = _call_window(filters)
    if not principal.has("calls.content") and order_by in ("caller_name", "caller_number", "called_number"):
        raise HTTPException(403, "Sorting by caller identity requires call content access.")

    store = await asyncio.to_thread(_get_call_history_store)
    # Get total count (with all filters for accurate pagination)
    total = await store.count(**filters)

    # Get paginated records
    offset = (page - 1) * page_size
    records = await store.list(
        limit=page_size,
        offset=offset,
        order_by=order_by,
        order_dir=order_dir,
        include_details=False,
        **filters,
    )

    total_pages = (total + page_size - 1) // page_size if total > 0 else 1

    agent_names = await asyncio.to_thread(_agent_name_map) if principal.is_admin else {}
    additions = await _row_additions(store, records, filters.get("transcript_search"))
    if not principal.is_admin:
        return JSONResponse({"calls": [{**_public_call(principal, r, agent_names), **additions[r.id]} for r in records],
                             "total": total, "page": page, "page_size": page_size, "total_pages": total_pages})
    return CallListResponse(
        calls=[_record_to_summary_response(r, agent_names).model_copy(update=additions[r.id]) for r in records],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


@router.get("/calls/stats", response_model=CallStatsResponse)
@policy(cap("calls.read"))
async def get_call_stats(
    principal: Principal = Depends(get_principal),
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """
    Get aggregate statistics for the dashboard.

    Accepts the same filters as the call list so the summary cards describe
    exactly the calls the operator is looking at.
    """
    _require_filter_grants(principal, filters)
    store = await asyncio.to_thread(_get_call_history_store)
    stats = await store.get_stats(**filters)

    # Fetch active calls from ai_engine health endpoint (Milestone 21)
    active_calls = 0
    try:
        import aiohttp
        ai_engine_url = os.getenv("AI_ENGINE_HEALTH_URL", "http://localhost:15000")
        logger.info(f"Fetching active calls from {ai_engine_url}/sessions/stats")
        headers = {}
        health_token = (os.getenv("HEALTH_API_TOKEN") or "").strip()
        if health_token:
            headers["Authorization"] = f"Bearer {health_token}"
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{ai_engine_url}/sessions/stats",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=2),
            ) as resp:
                if resp.status == 200:
                    session_stats = await resp.json()
                    active_calls = session_stats.get("active_calls", 0)
                    logger.info(f"Active calls from ai_engine: {active_calls}")
                else:
                    logger.warning(f"ai_engine returned status {resp.status}")
    except Exception as e:
        logger.warning(f"Failed to fetch active calls from ai_engine: {e}")
    
    stats["active_calls"] = active_calls
    
    if not principal.is_admin:
        from assistant.redaction import redact_for
        stats = dict(stats)
        for key in ("providers", "pipelines", "contexts", "outcomes", "top_tools"):
            counts = {}
            for label, count in stats.get(key, {}).items():
                safe = display_id(label)
                counts[safe] = counts.get(safe, 0) + count
            stats[key] = counts
        stats["top_callers"] = [
            {"number": redact_for(principal, {"caller_number": item["number"]})["caller_number"], "count": item["count"]}
            for item in stats.get("top_callers", []) if isinstance(item, dict) and "number" in item and "count" in item
        ]
        stats = redact_for(principal, stats)
    return CallStatsResponse(**stats)


def _recorded_call_ids(call_ids) -> set:
    """One scan of the recording mount for a page of calls; ambiguity still counts as recorded."""
    wanted = [c for c in call_ids if re.fullmatch(r"[A-Za-z0-9_:-]+(?:\.[A-Za-z0-9_:-]+)*", c or "")]
    if not wanted or not _RECORDING_BASE.exists():
        return set()
    found = set()
    try:
        for pattern in ("*.*", "*/*/*/*.*"):
            for match in _RECORDING_BASE.glob(pattern):
                if match.suffix.lower() in _RECORDING_EXTENSIONS:
                    found.update(c for c in wanted if c in match.name and _has_exact_call_id(match.name, c))
    except OSError:
        return set()
    return found


async def _row_additions(store, records, search) -> Dict[str, dict]:
    from services.call_history_summary import row_additions
    from api.logs import _call_log_channel_id

    if not records:
        return {}
    read = getattr(store, "call_measures", None)  # Isolated test stores may not implement measures.
    measures = {row["id"]: row for row in await read([r.id for r in records], search=search)} if read else {}
    # List rows omit diagnostics, so recordings are matched by the history call identifier.
    recorded = await asyncio.to_thread(_recorded_call_ids, [_call_log_channel_id(r) for r in records])
    return {r.id: row_additions(measures.get(r.id), has_recording=_call_log_channel_id(r) in recorded,
                                searched=bool(search)) for r in records}


@router.get("/calls/summary")
@policy(cap("calls.read"))
async def get_call_summary(
    principal: Principal = Depends(get_principal),
    period: Literal["24h", "7d", "15d", "30d", "all"] = Query("all"),
    agent: Optional[str] = Query(None, max_length=256, description="Agent (context) name, or 'all'"),
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """Cards and bar chart for the Call history page; honours every list filter."""
    from services.call_history_summary import summarize

    if agent and agent != "all":
        filters = {**filters, "context_name": agent}
    _require_filter_grants(principal, filters)
    now = _utcnow()
    filters = _call_window(filters, period, now)
    store = await asyncio.to_thread(_get_call_history_store)
    rows = await store.call_measures(include_tools=True, **filters)
    result = await asyncio.to_thread(summarize, rows, period, now)
    if not principal.is_admin:
        for tool in result["tools"]["top"]:
            tool["name"] = display_id(tool["name"])
    return result


def _agent_issue_rows():
    """Configured agents with the Dashboard's issue projection count (None when config is unreadable)."""
    from services import dashboard

    roster = dashboard._roster()
    try:
        return [{"slug": row["slug"], "name": row["name"], "issues": len(row["issues"])}
                for row in dashboard.agent_catalog(roster, dashboard.effective_config())["rows"]]
    except Exception:
        return [{"slug": row["slug"], "name": row["name"], "issues": None}
                for row in dashboard.agent_catalog(roster, {"providers": {}, "pipelines": {}})["rows"]]


@router.get("/calls/summary/by-agent")
@policy(cap("calls.read"))
async def get_call_summary_by_agent(
    principal: Principal = Depends(get_principal),
    period: Literal["24h", "7d", "15d", "30d", "all"] = Query("all"),
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """Per-agent cards for the Agents page; same period and filters as the summary."""
    from services.call_history_summary import by_agent

    _require_filter_grants(principal, filters)
    filters = _call_window(filters, period, _utcnow())
    store = await asyncio.to_thread(_get_call_history_store)
    rows = await store.call_measures(**filters)
    try:
        agents = await asyncio.to_thread(_agent_issue_rows)
    except (OSError, sqlite3.Error):
        agents = []  # Roster unavailable: totals still describe the calls.
    result = by_agent(rows, agents, period)
    if not principal.is_admin:
        for row in result["agents"]:
            row["agent"] = display_id(row["agent"])
    return result


@router.get("/calls/summary/by-provider")
@policy(cap("calls.read"))
async def get_call_summary_by_provider(
    principal: Principal = Depends(get_principal),
    period: Literal["24h", "7d", "15d", "30d", "all"] = Query("all"),
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """Provider cards for the Providers page; same period and filters as the summary."""
    from assistant.redaction import redact_for
    from services.call_history_summary import by_provider

    _require_filter_grants(principal, filters)
    filters = _call_window(filters, period, _utcnow())
    store = await asyncio.to_thread(_get_call_history_store)
    result = by_provider(await store.call_measures(include_providers=True, **filters), period)
    for row in result["full_agents"]:
        if row["last_error"] is not None:
            row["last_error"] = redact_for(principal, {"error": row["last_error"]})["error"]
    if not principal.is_admin:
        for row in result["full_agents"] + result["modular"]:
            row["provider"] = display_id(row["provider"])
    return result


@router.get("/calls/filters", response_model=FilterOptionsResponse)
@policy(cap("calls.read"))
async def get_filter_options(principal: Principal = Depends(get_principal)):
    """
    Get distinct values for filter dropdowns.
    """
    store = await asyncio.to_thread(_get_call_history_store)
    
    providers = await store.get_distinct_values("provider_name")
    pipelines = await store.get_distinct_values("pipeline_name")
    contexts = await store.get_distinct_values("context_name")
    outcomes = await store.get_distinct_values("outcome")
    
    result = FilterOptionsResponse(
        providers=providers,
        pipelines=pipelines,
        contexts=contexts,
        outcomes=outcomes,
    )
    if principal.is_admin:
        return result
    return {key: sorted({display_id(label) for label in labels}) for key, labels in result.model_dump().items()}



@router.get("/calls/redaction-policy", response_model=ToolRedactionPolicyResponse)
async def get_tool_redaction_policy():
    """Return the configured tool-history privacy mode without exposing .env."""
    configured_mode, configured_value_valid = _configured_tool_redaction_policy()
    pending_restart: Optional[bool] = None
    try:
        from . import config as config_api

        env_status = await config_api.get_env_status()
        drift = (env_status.get("drift") or {}).get("ai_engine") or []
        pending_restart = "CALL_HISTORY_TOOL_REDACTION_MODE" in drift
    except Exception:
        # Docker/env drift inspection is best-effort. The configured policy is
        # still useful when container state cannot be inspected.
        pending_restart = None

    return ToolRedactionPolicyResponse(
        configured_mode=configured_mode,
        configured_value_valid=configured_value_valid,
        pending_restart=pending_restart,
        modes={
            "strict": "Redact credentials, caller data, free text, and routing details.",
            "show_routing": "Show destinations and extensions while redacting credentials and caller data.",
            "off": "Persist in-call tool diagnostics verbatim.",
        },
    )


@router.get("/calls/latency")
@policy(cap("calls.read"))
async def get_call_latency(hours: int = Query(24, ge=1, le=24 * 365), principal: Principal = Depends(get_principal)):
    store = await asyncio.to_thread(_get_call_history_store)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    result = {"window_hours": hours, "stacks": await store.latency_by_stack(since_ts=cutoff.timestamp())}
    if principal.is_admin:
        return result
    for stack in result["stacks"]:
        stack["stack"] = display_id(stack["stack"])
    return result


@router.get("/calls/{call_id}/stages")
@policy(cap("calls.read"))
async def get_call_stages(call_id: str):
    from src.core.call_stages import compute_stages, explain

    store = await asyncio.to_thread(_get_call_history_store)
    record = await store.get_by_call_id(call_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Call record not found")
    data = vars(record)
    return {"stages": [asdict(stage) for stage in compute_stages(data)], "explain": explain(data)}


@router.get("/calls/{call_id}/compare")
@policy(cap("calls.read"))
async def read_call_comparison(call_id: str, comparison: str = Query("last_good", alias="with", pattern="^last_good$"),
                               principal: Principal = Depends(get_principal)):
    return await compare_call(call_id, comparison, viewer=None if principal.is_admin else principal)


async def compare_call(call_id: str, comparison: str = "last_good", *, viewer: Principal | None = None):
    """Compare stored evidence, projecting viewer data before it leaves the handler."""
    from src.core.call_stages import compute_stages
    from services.revisions import RevisionStore

    store = await asyncio.to_thread(_get_call_history_store)
    record = await store.get_by_call_id(call_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Call record not found")
    previous = await store.previous_successful_call(record)
    if previous is None:
        return {"other_call_id": None, "basis": None, "differences": [], "revisions_between": []}
    other, basis = previous
    differences = []
    for field in ("provider_name", "pipeline_name", "voice", "routing_method", "outcome"):
        before, after = getattr(other, field), getattr(record, field)
        if before != after:
            differences.append({"field": field, "other": before, "this": after})
    for before, after in zip(compute_stages(vars(other)), compute_stages(vars(record))):
        if before.status != after.status:
            differences.append({"field": after.name, "other": before.status, "this": after.status})

    if viewer is not None:
        from assistant.redaction import redact_for
        from services.revisions import JournalNotReady
        revisions = []
        if viewer.has("config.read"):
            try:
                revisions = await asyncio.to_thread(RevisionStore(read_only=True).committed_between,
                                                    other.start_time, record.start_time, record.context_name)
            except JournalNotReady:
                pass
        for item in differences:
            for key in ("this", "other"):
                if item[key] is not None:
                    item[key] = display_id(item[key])
        return redact_for(viewer, {"other_call_id": call_reference(other.call_id), "basis": basis, "differences": differences,
                                      "revisions_between": [{"rev": rev.rev, "ts": rev.ts} for rev in revisions]},
                          source=[vars(record), vars(other)])
    def between():
        return RevisionStore().committed_between(other.start_time, record.start_time, record.context_name)

    revisions = await asyncio.to_thread(between)
    secret_fields = {change["path"] for rev in revisions for change in rev.changes
                     if any(change.get(key) == {"secret": True} for key in ("before", "after"))}
    differences.extend({"field": path, "this": "changed", "other": "changed"} for path in sorted(secret_fields))
    return {"other_call_id": other.call_id, "basis": basis, "differences": differences,
            "revisions_between": [{"rev": rev.rev, "ts": rev.ts, "summary": rev.summary} for rev in revisions]}


@router.get("/calls/{record_id}", response_model=CallRecordResponse)
@policy(cap("calls.read"))
async def get_call(record_id: str, principal: Principal = Depends(get_principal)):
    """
    Get a single call record by ID.
    """
    store = await asyncio.to_thread(_get_call_history_store)
    
    record = await store.get(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Call record not found")
    
    names = await asyncio.to_thread(_agent_name_map) if principal.is_admin else {}
    if not principal.is_admin:
        return JSONResponse(_public_call(principal, record, names, detail=True))
    return await asyncio.to_thread(_record_to_response, record, names)


@router.get("/calls/{record_id}/details")
@policy(cap("calls.read"))
async def get_call_details(record_id: str, principal: Principal = Depends(get_principal)):
    """One object for the Call history Details dialog."""
    from services.call_history_summary import details
    from api.logs import _call_log_channel_id

    store = await asyncio.to_thread(_get_call_history_store)
    record = await store.get(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Call record not found")
    context = await store.detail_context(record)
    content = principal.has("calls.content")
    recording = None
    if content:
        try:
            recording = await run_in_threadpool(_find_recording, _call_log_channel_id(record), record.start_time)
        except HTTPException:
            recording = None  # Unsafe or ambiguous files are not offered for playback.
    record_ref = record.id if principal.is_admin else call_reference(record.id)
    result = details(record, context, record_ref=record_ref, recording=recording, content=content)
    if not principal.is_admin:
        result["provider_or_pipeline"] = display_id(result["provider_or_pipeline"])
        for entry in result["timeline"]:
            if entry["tool"]:
                entry["tool"]["name"] = entry["label"] = display_id(entry["tool"]["name"])
    return result


@router.get("/calls/{record_id}/transcript")
@policy(cap("calls.content"))
async def get_call_transcript(record_id: str):
    """
    Get just the conversation history for a call.
    """
    store = await asyncio.to_thread(_get_call_history_store)
    
    record = await store.get(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Call record not found")
    
    return {
        "call_id": record.call_id,
        "conversation_history": record.conversation_history or [],
    }


# ---------------------------------------------------------------------------
# Call recording playback
# ---------------------------------------------------------------------------

_RECORDING_BASE = Path("/mnt/asterisk_recordings")
_MIN_VALID_WAV_SIZE = 44  # WAV header is 44 bytes; files <= header size have no audio
_RECORDING_EXTENSIONS = {".wav", ".ulaw", ".gsm"}


def _has_exact_call_id(filename: str, call_id: str) -> bool:
    """Match a whole identifier token, never a prefix or dotted suffix."""
    return bool(re.search(rf"(?<![A-Za-z0-9.]){re.escape(call_id)}(?![A-Za-z0-9.])", Path(filename).stem))


@contextmanager
def _open_recording(recording: Path):
    """Open beneath the trusted mount, refusing links in every component.

    Directory descriptors pin ancestors against rename/replacement races. The
    caller reads/stats this descriptor, never reopens the verified pathname.
    """
    fds = []
    try:
        parts = recording.relative_to(_RECORDING_BASE).parts
        if not parts or any(p in (".", "..") for p in parts):
            raise ValueError("Invalid recording path")
        fd = os.open(_RECORDING_BASE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(fd)
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(fd)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        fds.append(fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Not a regular recording")
        with os.fdopen(os.dup(fd), "rb") as source:
            yield source
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Recording file not found") from None
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail="Recording path is unavailable or unsafe") from None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _find_recording(call_id: str, start_time=None) -> Optional[Path]:
    """Search flat and YYYY/MM/DD layouts; never guess between recordings.

    Identical stems in the same directory are format variants (WAV, then ULAW,
    then GSM). Different stems/directories or duplicate case variants conflict.
    Date is not an ownership signal, so all supported directories are checked.
    """
    if not re.fullmatch(r"[A-Za-z0-9_:-]+(?:\.[A-Za-z0-9_:-]+)*", call_id or ""):
        raise HTTPException(status_code=409, detail="Call identifier cannot be matched safely")
    base = _RECORDING_BASE
    if not base.exists():
        return None
    candidates = []
    try:
        for pattern in (f"*{call_id}*.*", f"*/*/*/*{call_id}*.*"):
            for match in base.glob(pattern):
                if match.suffix.lower() not in _RECORDING_EXTENSIONS or not _has_exact_call_id(match.name, call_id):
                    continue
                with _open_recording(match):
                    pass
                candidates.append(match)
    except OSError:
        raise HTTPException(status_code=409, detail="Recording directory is unavailable") from None
    if not candidates:
        return None
    groups = {(p.parent, p.stem) for p in candidates}
    if len(groups) != 1 or len({p.suffix.lower() for p in candidates}) != len(candidates):
        raise HTTPException(status_code=409, detail="Multiple recordings match this call; resolve the ambiguity before playback")
    priority = {".wav": 0, ".ulaw": 1, ".gsm": 2}
    return min(candidates, key=lambda p: priority[p.suffix.lower()])


def _recording_empty(recording: Path, size: int) -> bool:
    return size == 0 or (recording.suffix.lower() == ".wav" and size <= _MIN_VALID_WAV_SIZE)


def _ulaw_recording_to_wav_bytes(recording: Path) -> bytes:
    """Wrap raw 8 kHz mu-law bytes in a browser-playable PCM WAV container."""
    import audioop

    ulaw_data = recording.read_bytes()
    pcm16 = audioop.ulaw2lin(ulaw_data, 2)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wavf:
        wavf.setnchannels(1)
        wavf.setsampwidth(2)
        wavf.setframerate(8000)
        wavf.writeframes(pcm16)
    return buf.getvalue()


def _wav_recording_requires_transcode(recording: Path) -> bool:
    """Decide whether a .wav/.WAV recording needs a sox transcode for browser playback.

    Decision is based on the WAV header (compression type), not filename
    case. Previously `.WAV` (uppercase) was unconditionally marked as
    transcode-required, which forced `sox` for what may be a perfectly
    standard PCM WAV — and failed with 415 in environments without
    `sox`. We now probe the actual content for both cases (Codex P2 on
    PR #396).
    """
    if recording.suffix.lower() != ".wav":
        return False
    try:
        with wave.open(str(recording), "rb") as wavf:
            return wavf.getcomptype() != "NONE"
    except (wave.Error, EOFError, OSError):
        # Not a parseable WAV header (truncated, non-PCM container,
        # corrupted) — needs sox to interpret whatever the file
        # actually contains.
        return True


def _transcode_recording_to_wav_bytes(recording: Path) -> bytes:
    sox = shutil.which("sox")
    if not sox:
        raise HTTPException(
            status_code=415,
            detail="Recording format requires sox for browser playback, but sox is not installed",
        )
    raw_timeout = os.getenv("AAVA_RECORDING_TRANSCODE_TIMEOUT_SEC", "120")
    try:
        timeout_sec = float(raw_timeout or "120")
        if timeout_sec <= 0:
            raise ValueError("must be > 0")
    except (TypeError, ValueError):
        # Don't let a typo'd env var (e.g. "120s" or empty string) escape
        # as a 500 — fall back to the documented default. CodeRabbit
        # quick-win on PR #396.
        logger.warning(
            "Invalid AAVA_RECORDING_TRANSCODE_TIMEOUT_SEC=%r; defaulting to 120s",
            raw_timeout,
        )
        timeout_sec = 120.0
    # SoX otherwise preserves GSM encoding inside the WAV container, which
    # browsers cannot decode. A seekable output also gets accurate WAV lengths.
    with tempfile.TemporaryDirectory(prefix="aava-recording-decode-") as directory:
        output = Path(directory) / "decoded.wav"
        try:
            result = subprocess.run(
                [sox, str(recording), "-e", "signed-integer", "-b", "16", str(output)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="Recording transcode timed out")

        if result.returncode != 0 or not output.is_file() or output.stat().st_size <= _MIN_VALID_WAV_SIZE:
            logger.warning("Failed to transcode recording for playback")
            raise HTTPException(status_code=422, detail="Recording file could not be decoded for playback")
        return output.read_bytes()



def _recording_response(recording: Path):
    suffix = recording.suffix.lower()
    if suffix == ".ulaw":
        try:
            wav_bytes = _ulaw_recording_to_wav_bytes(recording)
        except Exception as err:
            # Corrupt .ulaw should surface as a controlled client error,
            # not a 500. Mirrors the sox transcode-failure path
            # (CodeRabbit on PR #396).
            logger.warning("Failed to decode .ulaw recording for playback: %s", err)
            raise HTTPException(
                status_code=422,
                detail="Recording file could not be decoded for playback",
            ) from err
        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={"Content-Disposition": f'inline; filename="{recording.with_suffix(".wav").name}"'},
        )
    if suffix == ".gsm" or _wav_recording_requires_transcode(recording):
        return Response(
            content=_transcode_recording_to_wav_bytes(recording),
            media_type="audio/wav",
            headers={"Content-Disposition": f'inline; filename="{recording.with_suffix(".wav").name}"'},
        )
    return FileResponse(
        path=str(recording),
        media_type="audio/wav",
        filename=recording.name,
    )


class RecordingInfoResponse(BaseModel):
    has_recording: bool = False
    filename: Optional[str] = None
    # Kept null for clients that used the old field; never disclose host paths.
    file_path: Optional[str] = None
    file_size_bytes: int = 0
    duration_hint: Optional[str] = None


def _recording_info(call_id, start_time):
    recording = _find_recording(call_id, start_time)
    if not recording:
        return RecordingInfoResponse()
    with _open_recording(recording) as source:
        size = os.fstat(source.fileno()).st_size
    return RecordingInfoResponse(
        has_recording=True, filename=recording.name, file_size_bytes=size,
        duration_hint="empty" if _recording_empty(recording, size) else None,
    )


@router.get("/calls/{record_id}/recording", response_model=RecordingInfoResponse)
@policy(cap("calls.content"))
async def get_call_recording_info(record_id: str):
    store = await asyncio.to_thread(_get_call_history_store)
    record = await store.get(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Call record not found")
    from api.logs import _call_log_channel_id
    return await run_in_threadpool(_recording_info, _call_log_channel_id(record), record.start_time)


class _RecordingFileResponse(FileResponse):
    """Remove the private snapshot on success, disconnect, or response failure."""
    def __init__(self, directory, path, filename, download):
        self.directory = directory
        super().__init__(
            path, media_type="audio/wav", filename=filename,
            content_disposition_type="attachment" if download else "inline",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    async def __call__(self, scope, receive, send):
        try:
            # Do not hand a temporary path to a server's deferred pathsend.
            scope = dict(scope, extensions={k: v for k, v in scope.get("extensions", {}).items() if k != "http.response.pathsend"})
            await super().__call__(scope, receive, send)
        finally:
            self.directory.cleanup()


def _prepare_recording(call_id, start_time, download, *, expected_identity=None):
    recording = _find_recording(call_id, start_time)
    if not recording:
        raise HTTPException(status_code=404, detail="Recording file not found")
    directory = tempfile.TemporaryDirectory(prefix="aava-recording-")
    try:
        snapshot = Path(directory.name) / ("source" + recording.suffix.lower())
        with _open_recording(recording) as source, snapshot.open("wb") as dest:
            before = os.fstat(source.fileno())
            if expected_identity is not None:
                from services.call_feed_content import recording_identity
                if recording_identity(before) != expected_identity:
                    raise HTTPException(404, detail="Recording changed")
            if _recording_empty(recording, before.st_size):
                raise HTTPException(status_code=404, detail="Recording is empty (no audio captured)")
            # Bound per-request input and reject growing/actively written files.
            if before.st_size > 256 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="Recording is too large for browser access")
            remaining = before.st_size
            while remaining:
                chunk = source.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise HTTPException(status_code=409, detail="Recording changed; retry when recording is complete")
                dest.write(chunk)
                remaining -= len(chunk)
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise HTTPException(status_code=409, detail="Recording changed; retry when recording is complete")
        response = _recording_response(snapshot)
        if isinstance(response, Response) and not isinstance(response, FileResponse):
            snapshot = Path(directory.name) / "playback.wav"
            snapshot.write_bytes(response.body)
        return _RecordingFileResponse(directory, snapshot, recording.with_suffix(".wav").name, download)
    except BaseException:
        directory.cleanup()
        raise


async def _stream_call_recording(record_id: str, download: bool = False):
    store = await asyncio.to_thread(_get_call_history_store)
    record = await store.get(record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Call record not found")
    from api.logs import _call_log_channel_id
    return await run_in_threadpool(_prepare_recording, _call_log_channel_id(record), record.start_time, download)


@router.get("/calls/{record_id}/recording/audio")
@policy(cap("calls.content"))
async def stream_call_recording_audio(record_id: str):
    return await _stream_call_recording(record_id)


@router.get("/calls/{record_id}/recording.wav")
@policy(cap("calls.content"))
async def stream_call_recording(record_id: str):
    return await _stream_call_recording(record_id)


@router.get("/calls/{record_id}/recording/download")
@policy(cap("calls.content"))
async def download_call_recording(record_id: str):
    """Download the same browser-playable WAV representation as playback."""
    return await _stream_call_recording(record_id, download=True)


@router.delete("/calls/{record_id}")
async def delete_call(record_id: str):
    """
    Delete a single call record.
    """
    store = await asyncio.to_thread(_get_call_history_store)
    
    success = await store.delete(record_id)
    if not success:
        raise HTTPException(status_code=404, detail="Call record not found")
    
    return {"status": "deleted", "id": record_id}


@router.delete("/calls")
async def bulk_delete_calls(
    before_date: Optional[str] = Query(None, description="Delete records before this date (ISO format)"),
    older_than_days: Optional[int] = Query(None, ge=1, description="Delete records older than N days"),
):
    """
    Bulk delete call records by date.
    """
    if not before_date and not older_than_days:
        raise HTTPException(
            status_code=400, 
            detail="Must specify either before_date or older_than_days"
        )
    
    store = await asyncio.to_thread(_get_call_history_store)
    
    if older_than_days:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    else:
        cutoff = _parse_datetime_param(before_date, end_of_day_if_date_only=False)
        if cutoff is None:
            raise HTTPException(status_code=400, detail="Invalid before_date format")
    
    deleted = await store.delete_before(cutoff)
    
    return {"status": "deleted", "count": deleted, "before": cutoff.isoformat()}


@router.get("/calls/export/csv")
async def export_calls_csv(
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """
    Export call records as CSV with all filters matching the UI.
    """
    store = await asyncio.to_thread(_get_call_history_store)

    # Get all matching records (limit to 10000 for safety)
    records = await store.list(
        limit=10000,
        offset=0,
        include_details=True,
        **filters,
    )
    
    # Generate CSV
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Header
    writer.writerow([
        "ID", "Call ID", "Caller Number", "Caller Name",
        "Start Time", "End Time", "Duration (s)",
        "Provider", "Pipeline", "Context", "Outcome",
        "Transfer Destination", "Error Message",
        "Tool Calls", "Avg Latency (ms)", "Max Latency (ms)",
        "Total Turns", "Barge-ins", "Call Metadata"
    ])
    
    # Data rows
    for r in records:
        row = [
            r.id, r.call_id, r.caller_number or "", r.caller_name or "",
            r.start_time.isoformat() if r.start_time else "",
            r.end_time.isoformat() if r.end_time else "",
            round(r.duration_seconds, 2),
            r.provider_name, r.pipeline_name or "", r.context_name or "", r.outcome,
            r.transfer_destination or "", r.error_message or "",
            len(r.tool_calls), round(r.avg_turn_latency_ms, 2), round(r.max_turn_latency_ms, 2),
            r.total_turns, r.barge_in_count,
            json.dumps(mask_business_data(getattr(r, "call_metadata", {}) or {}), ensure_ascii=False, sort_keys=True),
        ]
        writer.writerow([_csv_safe_cell(value) for value in row])
    
    csv_content = output.getvalue()
    
    filename = f"call_history_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/calls/export/json")
async def export_calls_json(
    filters: Dict[str, Any] = Depends(call_history_filters),
):
    """
    Export call records as JSON with all filters matching the UI.
    """
    store = await asyncio.to_thread(_get_call_history_store)

    # Get all matching records (limit to 10000 for safety)
    records = await store.list(
        limit=10000,
        offset=0,
        include_details=True,
        **filters,
    )
    
    # Convert to JSON-serializable format
    agent_names = _agent_name_map()
    converted = await asyncio.to_thread(
        lambda: [_record_to_response(r, agent_names).model_dump() for r in records]
    )
    data = {
        "exported_at": datetime.now().isoformat(),
        "total_records": len(records),
        "records": converted
    }
    
    json_content = json.dumps(data, indent=2)
    
    filename = f"call_history_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    
    return Response(
        content=json_content,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/call-feed/recordings/{ticket}")
@policy(cap("calls.content"))
def play_feed_recording(ticket: str, principal: Principal = Depends(get_principal)):
    from services.call_feed_content import playback
    return playback(ticket, principal)
