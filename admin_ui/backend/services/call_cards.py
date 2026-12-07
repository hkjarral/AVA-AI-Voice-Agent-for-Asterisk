"""Bounded, permission-aware cards for completed ordinary calls.

classify returns handled (including PBX handoffs), missed (abandonment or
no-input timeout), failed (an observed failure or recorded error), or unknown.
The classification is independent of any optional model summary.
"""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from enum import StrEnum
import json
import math
import re
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from assistant.redaction import redact_for
from services import call_summary, chat_authority
from services.admin_state import AdminStateError
from services.chat_style import format_duration, format_phone, format_time, zone_label
from services.chat_report_events import _has_content, _history_enabled, _history_path, _reader
from services.viewer_projection import display_id
from src.core.admin_request_auth import MAX_BODY as ENGINE_REQUEST_BYTES
from src.core.call_history import ordinary_call_predicate
from src.core.call_stages import compute_stages

_STAGES = {
    "reached": "setting up the call",
    "greeting": "playing the greeting",
    "caller_audio": "receiving caller audio",
    "speech_recognised": "recognising speech",
    "reply_generated": "generating a reply",
    "reply_spoken": "playing a reply",
    "transfer": "transferring the call",
}
_STRUCTURED = (
    "conversation_history",
    "diagnostics_snapshot",
    "call_metadata",
    "call_metadata_updates",
    "external_metadata",
    "tool_calls",
    "pre_call_tool_calls",
    "post_call_tool_calls",
)
_PRIVATE = (
    *_STRUCTURED,
    "error_message",
    "called_number",
    "caller_name",
    "caller_number",
    "transfer_destination",
)
_BUDGET = 65536
CONTENT_BYTES = 512 * 1024  # Shared by transcript pages and the bounded model-source read.


OUTCOME_LABEL = "Recorded outcome"
SUMMARY_LABEL = "AI summary"
CARD_EXPLANATION = "AVA records the call outcome, and AI writes the summary from the conversation."


class Guidance(StrEnum):
    """Operator-facing fallback strings for missing call-card facts and content."""
    TIME = "AVA has no usable start time. Open Call History to check the call."
    DURATION = "AVA has no usable duration. Open Call History to check the call."
    AGENT = "AVA has no verified agent name. Open Call History to check the call."
    OUTCOME = "AVA has no recorded outcome it can verify. Open Call History to review the call."
    FAILURE = "AVA recorded a call error without a failing step. Open Call History to see the call details."
    TRANSFER = "AVA requested a transfer but the phone system did not confirm the handoff. Open Call History for details."
    NO_MODEL = "Add an assistant model in AVA, Providers, to get a summary on each card."
    FILTERED = "No summary text remained after AVA checked the wording. Tap Full summary and transcript."
    MODEL_ERROR = "Summary could not be written. Tap Full summary and transcript."
    SILENT = "No conversation took place."
    TRANSCRIPT = "AVA saved no transcript for this call. Open Call History to check the recording."
    MODEL_LIMIT = "This conversation is too long for a card summary. Tap Full summary and transcript to read it."
    CONTENT_LIMIT = "The stored call content exceeds the chat limit or could not be read. Open Call History in AVA."



def _can_read(viewer):
    return viewer.audience in ("direct", "counts", "call_content") and viewer.has("calls.read")


def _map(value):
    return value if isinstance(value, dict) else {}


def _verdict(record):
    stages = {s.name: s for s in compute_stages(record)}
    outcome = record.get("outcome")
    failure = next((s for s in stages.values() if s.status == "failed" and s.name != "tools"), None)
    if failure:
        action = (
            "connecting to the provider"
            if failure.detail.startswith("provider setup:")
            else _STAGES[failure.name]
        )
        return "failed", f"Failed while {action}. Open Call History to check the failing step."
    if outcome in ("error", "failed"):
        return "failed", Guidance.FAILURE
    transfer = stages["transfer"]
    if transfer.detail == "answered":
        return "handled", "transfer_answered"
    tools = record.get("tool_calls")
    if isinstance(tools, list) and any(
        isinstance(t, dict)
        and t.get("name") == "leave_voicemail"
        and t.get("action") == "voicemail_completed"
        and t.get("status") == "success"
        for t in tools
    ):
        return "handled", "Sent to voicemail"
    if outcome == "transferred" and transfer.detail in (
        "transfer requested",
        "PBX confirmation missing",
    ):
        return "unknown", Guidance.TRANSFER
    if transfer.detail == "handed to the PBX, answer not verified" or outcome == "transferred":
        return "handled", "transfer_unconfirmed"
    category = {"completed": "handled", "abandoned": "missed", "no_input_timeout": "missed"}.get(
        outcome, "unknown"
    )
    release = stages["hangup"].detail
    if release.startswith("AVA ended the call"):
        return category, "AVA ended the call"
    if release.startswith("ended from the caller's side or by the PBX"):
        hangup = _map(_map(_map(record.get("diagnostics_snapshot")).get("stage_events")).get("hangup"))
        if hangup.get("during_greeting") is True and hangup.get("source") == "asterisk":
            return category, "The call ended during the greeting (from the caller’s side or the phone system)"
        return category, "The call ended from the caller’s side or the phone system"
    if transfer.detail == "transfer requested":
        return category, Guidance.TRANSFER
    return category, {
        "completed": "Handled",
        "abandoned": "The call ended before a conversation was recorded",
        "no_input_timeout": "No response before the timeout",
    }.get(outcome, Guidance.OUTCOME)


def classify(call):
    """Shared feed/digest filter over a saved CallRecord dict or read_call projection."""
    if "_classification" in call:
        return call["_classification"]
    return _verdict(call)[0]


def _safe_field(viewer, value, source, pattern):
    if (
        not isinstance(value, str)
        or not re.fullmatch(pattern, value)
        or value.lower() in ("unknown", "anonymous")
    ):
        return None
    # Treat caller_name as a deliberately granted field; other private fields
    # and embedded credentials still redact this value if it reflects a secret.
    if redact_for(viewer, value, source=source) != value:
        return None
    return value


def spoken_turns(history):
    if not isinstance(history, list):
        return []
    return [
        turn for turn in history
        if isinstance(turn, dict)
        and turn.get("role") in ("user", "assistant")
        and isinstance(turn.get("content"), str)
        and turn["content"].strip()
    ]


def _empty_summary(record):
    # A missing transcript alone cannot prove silence on older or non-transcribing calls.
    block = _map(_map(record.get("diagnostics_snapshot")).get("stage_events"))
    events = _map(block.get("events"))
    heard_speech = "user_transcript_first_final" in events or bool(record.get("total_turns"))
    if block.get("pre_registration") is True or (
        record.get("outcome") == "no_input_timeout" and not heard_speech
    ):
        return Guidance.SILENT
    return Guidance.TRANSCRIPT


def _tool_warning(record, viewer):
    block = _map(_map(record.get("diagnostics_snapshot")).get("stage_events"))
    rows = block.get("tools") if block.get("v") == 1 else None
    failed = [r for r in rows if _map(r).get("status") == "failed"] if isinstance(rows, list) else []
    if not failed:
        # Older calls may only have the terminal execution-history records.
        history = record.get("tool_calls")
        if isinstance(history, list):
            failed = [r for r in history if _map(r).get("status") in ("failed", "error", "failure")]
    if not failed:
        return None
    candidates = dict.fromkeys(display_id(r.get("name"), None) for r in failed)
    candidates = [name for name in candidates if name and name != "unknown"][:3]
    safe = redact_for(viewer, candidates, source=record)
    names = [" ".join(re.split(r"[._-]+", name)) for name, checked in zip(candidates, safe) if checked == name]
    label = "One tool did not work during the call" if len(failed) == 1 else "Some tools did not work during the call"
    detail = ": " + ", ".join(names[:3]) if names else ""
    return f"{label}{detail}. Open Call History for details."


NAME_PATTERN = r"[^\W\d_](?:[^\W\d_]|[ .’'-]){0,63}"
NUMBER_PATTERN = r"\+?[0-9][0-9 ()-]{0,30}"


def caller_parts(record, viewer):
    """The caller's checked name and number, each None when absent or not permitted."""
    if not _has_content(viewer):
        return None, None
    source = {k: v for k, v in record.items() if k in _PRIVATE and k != "caller_name"}
    name = _safe_field(viewer, record.get("caller_name"), source, NAME_PATTERN)
    number = _safe_field(viewer, record.get("caller_number"), source, NUMBER_PATTERN)
    return name, number


def caller_label(record, viewer):
    return " · ".join(v for v in caller_parts(record, viewer) if v)


def _private_projection(record, viewer):
    source = {k: v for k, v in record.items() if k in _PRIVATE and k != "caller_name"}
    destination = _safe_field(
        viewer, record.get("transfer_destination"), source, r"[\w+][\w .+-]{0,47}"
    )
    obs = _map(_map(_map(record.get("diagnostics_snapshot")).get("stage_events")).get("transfer"))
    if obs and obs.get("attempt") != 1:
        destination = None
    # Redact against the complete bounded source before applying the engine request size limit.
    # A model receives no additional identity/phone privileges from the operator's grant.
    model_view = replace(viewer, capabilities=viewer.capabilities - {"calls.content"})
    turns = spoken_turns(record.get("conversation_history"))
    safe = redact_for(model_view, [turn["content"] for turn in turns], source=record)
    lines = [f"{turn['role']}: {text}" for turn, text in zip(turns, safe)]
    transcript = "\n".join(lines)
    name, number = caller_parts(record, viewer)
    return {
        "caller": " · ".join(v for v in (name, number) if v),
        "caller_name": name,
        "caller_number": number,
        "called_number": _safe_field(viewer, record.get("called_number"), source, NUMBER_PATTERN),
        "destination": destination,
        "transcript": transcript,
        "empty_summary": _empty_summary(record),
        "tool_warning": _tool_warning(record, viewer),
    }


def _project(record, viewer, *, private_ok=True):
    category, wording = _verdict(record)
    projected = {
        "_classification": category,
        "wording": wording,
        "start_time": record.get("start_time"),
        "duration_seconds": record.get("duration_seconds"),
        "agent": display_id(record.get("context_name"), Guidance.AGENT),
    }
    if _has_content(viewer) and private_ok:
        projected.update(_private_projection(record, viewer))
    return projected


def _bounded_private(db, columns, reference, *, max_bytes=_BUDGET):
    names = [key for key in _PRIVATE if key in columns]
    if not names:
        return {}
    size = "+".join(f"coalesce(length(CAST({key} AS BLOB)),0)" for key in names)
    row = db.execute(
        f"SELECT {','.join(names)} FROM call_records WHERE id=? AND {size}<=?", (reference, max_bytes)
    ).fetchone()
    if not row:
        return None
    result = dict(row)
    for name in _STRUCTURED:
        value = result.get(name)
        if isinstance(value, str):
            try:
                result[name] = json.loads(value)
            except (ValueError, RecursionError):
                return None
        elif value is not None:
            return None
    return result


def read_call(reference, viewer, *, include_content=True):
    """Read at most one finished ordinary history row by its durable internal id."""
    if (
        not _can_read(viewer)
        or not _history_enabled()
        or not isinstance(reference, str)
        or not 1 <= len(reference) <= 128
    ):
        return None
    try:
        with _reader(_history_path()) as db:
            if db is None:
                return None
            db.execute("BEGIN")
            columns = {r[1] for r in db.execute("PRAGMA table_info(call_records)")}
            if not {"id", "end_time"} <= columns:
                return None
            select = ["1 AS present"]
            for key, limit in (
                ("start_time", 64),
                ("outcome", 32),
                ("context_name", 64),
                ("duration_seconds", 32),
                ("total_turns", 32),
                ("diagnostics_snapshot", _BUDGET),
                ("external_metadata", _BUDGET),
                ("tool_calls", _BUDGET),
            ):
                if key in columns:
                    select.append(
                        f"CASE WHEN length(CAST({key} AS BLOB))<={limit} THEN {key} END AS {key}"
                    )
            row = db.execute(
                f"SELECT {','.join(select)} FROM call_records WHERE id=? AND end_time IS NOT NULL AND {ordinary_call_predicate(db)} LIMIT 1",
                (reference,),
            ).fetchone()
            if row is None:
                return None
            record = dict(row)
            for key in ("diagnostics_snapshot", "external_metadata", "tool_calls"):
                if isinstance(record.get(key), str):
                    try:
                        record[key] = json.loads(record[key])
                    except (ValueError, RecursionError):
                        record[key] = None
            private = (
                _bounded_private(db, columns, reference, max_bytes=CONTENT_BYTES)
                if include_content and _has_content(viewer)
                else None
            )
            if private:
                record.update(private)
            return _project(record, viewer, private_ok=private is not None)
    except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
        return None


def read_classification(reference, viewer):
    """Evaluate the feed filter without reading caller identity or transcript columns."""
    row = read_call(reference, viewer, include_content=False)
    return classify(row) if row is not None else None


def _time(value, zone):
    """The chat style's time in the business zone (D137); the zone is named only when none is set."""
    from services import business_profile
    from services.chat_subscriptions import _zone

    try:
        tz, _, fallback = business_profile.report_zone()
    except (ValueError, OSError, AdminStateError):
        tz, fallback = None, True
    try:
        if fallback:
            tz = ZoneInfo(str(zone or _zone()))  # No business zone: the zone the caller passed, else the server's.
    except (ValueError, ZoneInfoNotFoundError):
        return Guidance.TIME
    now = datetime.now(timezone.utc)
    shown = format_time(value, tz, now=now) if isinstance(value, (str, datetime)) else ""
    if not shown:
        return Guidance.TIME
    return f"{shown} ({zone_label(tz, now)})" if fallback else shown


def _duration(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 31_536_000:
        return Guidance.DURATION
    return format_duration(value)


def build_card(call, viewer, *, zone=None, summary=None, fields=None):
    """Create the existing native Card wire format. Callers supply a fresh chat principal.

    ``fields`` is the person's chosen card fields (None: today's defaults). The audience
    ceiling applies first: a counts audience gets totals and private fields need content access.
    """
    from services.chat_call_feed import DEFAULT_CARD_FIELDS

    if not call or not _can_read(viewer):
        return None
    if viewer.audience == "counts":
        return {"kind": "call_feed", "fields": [["Calls", "1 call"]], "buttons": []}
    chosen = set(DEFAULT_CARD_FIELDS if fields is None else fields)
    content = _has_content(viewer)
    item = call if "_classification" in call else _project(call, viewer)
    outcome = item["wording"]
    target = item.get("destination") if content and "transfer_destination" in chosen else None
    transferred = outcome in ("transfer_answered", "transfer_unconfirmed")
    if transferred:
        handoff = "Transferred" + (f" to {target}" if target else "")
        outcome = handoff + (
            " and answered"
            if outcome == "transfer_answered"
            else "; AVA could not confirm it was answered"
        )
    heading = {"missed": "◌ Missed call", "failed": "⚠ Failed call"}.get(
        item["_classification"], "Call finished"
    )
    fields = [["Call", heading]]
    if "time" in chosen:
        fields.append(["Time", _time(item["start_time"], zone)])
    if content:
        parts = [item["caller_name"] if key == "caller_name" else format_phone(item[key], full=True)
                 for key in ("caller_name", "caller_number") if key in chosen and item.get(key)]
        caller = " · ".join(part for part in parts if part)
        if caller:
            fields.append(["Caller", f"*{caller}*"])  # The card's one bold label.
        if "called_number" in chosen and item.get("called_number"):
            fields.append(["Called number", format_phone(item["called_number"], full=True) or item["called_number"]])
    if "agent" in chosen:
        fields.append(["Agent", item["agent"]])
    if "duration" in chosen:
        fields.append(["Duration", _duration(item["duration_seconds"])])
    if "outcome" in chosen:
        fields.append([OUTCOME_LABEL, outcome])
    elif transferred and target:
        fields.append(["Transferred to", target])
    if content:
        if "tool_warning" in chosen and item.get("tool_warning"):
            fields.append(["Tool", item["tool_warning"]])
        if "summary" in chosen:
            fallback = item.get("empty_summary", Guidance.CONTENT_LIMIT)
            fields.append([SUMMARY_LABEL, summary or (Guidance.NO_MODEL if item.get("transcript") else fallback)])
    return {"kind": "call_feed", "fields": fields, "buttons": []}


async def summarize_call(call, viewer):
    """Summarize the redacted conversation using the configured assistant and its existing limits."""
    from assistant import runtime

    if not call or not _can_read(viewer) or not _has_content(viewer) or not viewer.on_behalf_of:
        return None
    slot = None
    try:
        item = call if "_classification" in call else await asyncio.to_thread(_project, call, viewer)
        if not item.get("transcript"):
            return item.get("empty_summary", Guidance.CONTENT_LIMIT)
        settings = await asyncio.to_thread(runtime.settings)
        if not settings.get("enabled"):
            return Guidance.NO_MODEL
        body = {
            "provider": settings["provider"],
            "max_tokens": 180,
            "tools": [],
            "messages": [
                {"role": "system", "content": call_summary.PROMPT},
                {"role": "user", "content": item["transcript"]},
            ],
        }
        # Match the signed engine request encoding. Never conceal omitted turns in a card summary.
        request_size = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if request_size > ENGINE_REQUEST_BYTES:
            return Guidance.MODEL_LIMIT
        limits = runtime.AskLimits()
        acquire = asyncio.create_task(asyncio.to_thread(limits.acquire, viewer.on_behalf_of.id))
        try:
            slot = await asyncio.shield(acquire)
        except asyncio.CancelledError:
            slot = await acquire
            raise
        if not await asyncio.to_thread(chat_authority.current, viewer):
            return None
        async with asyncio.timeout(6):
            response = runtime._Completion.model_validate(await runtime._complete(body))
        if response.provider == settings["provider"] and not response.message.tool_calls:
            if response.message.content and response.message.content.strip():
                return call_summary.display_summary(response.message.content, viewer) or Guidance.FILTERED
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        runtime.Limited,
        runtime.CompletionUnavailable,
        runtime.AdminStateError,
        httpx.HTTPError,
        TimeoutError,
    ):
        pass
    finally:
        if slot is not None:
            await runtime._release(limits, slot)
    return Guidance.MODEL_ERROR
