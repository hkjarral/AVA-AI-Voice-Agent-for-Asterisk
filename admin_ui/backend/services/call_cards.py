"""Bounded, permission-aware cards for completed ordinary calls.

classify returns handled (including PBX handoffs), missed (abandonment or
no-input timeout), failed (an observed failure or recorded error), or unknown.
The classification is independent of any optional model summary.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from assistant.redaction import redact_for
from services.chat_report_events import _has_content, _history_enabled, _history_path, _reader
from services.viewer_projection import display_id
from src.core.call_history import ordinary_call_predicate
from src.core.call_stages import compute_stages

_STAGES = {
    "reached": "setting up the call",
    "greeting": "playing the greeting",
    "caller_audio": "receiving caller audio",
    "speech_recognised": "recognising speech",
    "reply_generated": "generating a reply",
    "reply_spoken": "playing a reply",
    "tools": "running a tool",
    "transfer": "transferring the call",
}
# Summaries may describe caller topics only. Neither transcripts nor free-form
# model text can set or contradict the recorded outcome on this card.
_TOPICS = {
    "appointments": r"appointments?|bookings?|reschedule",
    "opening hours": r"hours|opening times?",
    "billing": r"bill(?:s|ing)?|payments?|invoices?|refunds?",
    "prices": r"prices?|pricing|quotes?",
    "orders": r"orders?|purchases?",
    "delivery": r"deliver(?:y|ies)|shipping|shipments?",
    "availability": r"availability|in stock",
    "location": r"location|directions?|address",
    "technical support": r"technical support|troubleshoot(?:ing)?",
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
_OFF = "Summary unavailable: no assistant model is set up."


def _can_read(viewer):
    return viewer.audience in ("direct", "counts", "call_content") and viewer.has("calls.read")


def _map(value):
    return value if isinstance(value, dict) else {}


def _verdict(record):
    stages = {s.name: s for s in compute_stages(record)}
    outcome = record.get("outcome")
    failure = next((s for s in stages.values() if s.status == "failed"), None)
    if failure:
        action = (
            "connecting to the provider"
            if failure.detail.startswith("provider setup:")
            else _STAGES[failure.name]
        )
        return "failed", f"Failed while {action}"
    if outcome in ("error", "failed"):
        return "failed", "Failed; stage unconfirmed"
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
        return "unknown", "Transfer requested; handoff unconfirmed"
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
        return category, "Transfer requested; handoff unconfirmed"
    return category, {
        "completed": "Handled",
        "abandoned": "The call ended before a conversation was recorded",
        "no_input_timeout": "No response before the timeout",
    }.get(outcome, "Outcome unconfirmed")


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


def _private_projection(record, viewer):
    source = {k: v for k, v in record.items() if k in _PRIVATE and k != "caller_name"}
    name = _safe_field(
        viewer, record.get("caller_name"), source, r"[^\W\d_](?:[^\W\d_]|[ .’'-]){0,63}"
    )
    number = _safe_field(viewer, record.get("caller_number"), source, r"\+?[0-9][0-9 ()-]{0,30}")
    destination = _safe_field(
        viewer, record.get("transfer_destination"), source, r"[\w+][\w .+-]{0,47}"
    )
    obs = _map(_map(_map(record.get("diagnostics_snapshot")).get("stage_events")).get("transfer"))
    if obs and obs.get("attempt") != 1:
        destination = None
    turns = record.get("conversation_history")
    topics = []
    if isinstance(turns, list):
        utterances = [
            t["content"]
            for t in turns[:120]
            if isinstance(t, dict) and t.get("role") == "user" and isinstance(t.get("content"), str)
        ]
        # Keep the entire source for redaction of reflected private values.
        safe = redact_for(viewer, " ".join(utterances)[:8192], source=record)
        topics = [
            topic
            for topic, pattern in _TOPICS.items()
            if re.search(r"\b(?:" + pattern + r")\b", safe, re.I)
        ]
    return {
        "caller": " · ".join(v for v in (name, number) if v),
        "destination": destination,
        "topics": topics,
    }


def _project(record, viewer, *, private_ok=True):
    category, wording = _verdict(record)
    projected = {
        "_classification": category,
        "wording": wording,
        "start_time": record.get("start_time"),
        "duration_seconds": record.get("duration_seconds"),
        "agent": display_id(record.get("context_name"), "Unconfirmed"),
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
                _bounded_private(db, columns, reference)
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
    from services.chat_subscriptions import _zone

    try:
        stamp = datetime.fromisoformat(value)
        stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(ZoneInfo(str(zone or _zone()))).strftime("%Y-%m-%d %H:%M %Z")
    except (ValueError, TypeError, ZoneInfoNotFoundError, OverflowError):
        return "Unconfirmed"


def _duration(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 31_536_000:
        return "Unconfirmed"
    minutes, seconds = divmod(int(value + 0.5), 60)
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


@dataclass(frozen=True)
class _Summary:
    topics: tuple[str, ...] = ()


def build_card(call, viewer, *, zone=None, summary=None):
    """Create the existing native Card wire format. Callers supply a fresh chat principal."""
    if not call or not _can_read(viewer):
        return None
    if viewer.audience == "counts":
        return {"kind": "call_feed", "fields": [["Calls", "1 call"]], "buttons": []}
    item = call if "_classification" in call else _project(call, viewer)
    outcome = item["wording"]
    if outcome in ("transfer_answered", "transfer_unconfirmed"):
        target = item.get("destination") if _has_content(viewer) else None
        handoff = "Transferred" + (f" to {target}" if target else "")
        outcome = handoff + (
            " and answered"
            if outcome == "transfer_answered"
            else "; AVA could not confirm it was answered"
        )
    heading = {"missed": "◌ Missed call", "failed": "⚠ Failed call"}.get(
        item["_classification"], "Call finished"
    )
    fields = [["Call", heading], ["Time", _time(item["start_time"], zone)]]
    if _has_content(viewer) and item.get("caller"):
        fields.append(["Caller", item["caller"]])
    fields.extend(
        [
            ["Agent", item["agent"]],
            ["Duration", _duration(item["duration_seconds"])],
            ["Outcome", outcome],
        ]
    )
    if _has_content(viewer):
        topics = summary.topics if isinstance(summary, _Summary) else ()
        lines = [
            f"The caller mentioned {t}."
            for t in topics[:2]
            if t in _TOPICS and t in item.get("topics", ())
        ]
        fields.append(
            ["Summary", "\n".join(lines) or (_OFF if summary is None else "Summary unavailable.")]
        )
    return {"kind": "call_feed", "fields": fields, "buttons": []}


async def summarize_call(call, viewer):
    """Optional one-shot configured model selection from observed redacted caller topics."""
    from assistant import runtime

    if not call or not _can_read(viewer) or not _has_content(viewer) or not viewer.on_behalf_of:
        return None
    slot = None
    try:
        settings = await asyncio.to_thread(runtime.settings)
        if not settings.get("enabled"):
            return None
        item = (
            call if "_classification" in call else await asyncio.to_thread(_project, call, viewer)
        )
        topics = [topic for topic in item.get("topics", ()) if topic in _TOPICS]
        if not topics:
            return _Summary()
        limits = runtime.AskLimits()
        acquire = asyncio.create_task(asyncio.to_thread(limits.acquire, viewer.on_behalf_of.id))
        try:
            slot = await asyncio.shield(acquire)
        except asyncio.CancelledError:
            slot = await acquire
            raise
        body = {
            "provider": settings["provider"],
            "max_tokens": 16,
            "tools": [],
            "messages": [
                {
                    "role": "system",
                    "content": "Select up to two distinct topics for a short call summary. Return only their numbers separated by commas.",
                },
                {
                    "role": "user",
                    "content": "\n".join(f"{i}. {t}" for i, t in enumerate(topics, 1)),
                },
            ],
        }
        async with asyncio.timeout(6):
            response = runtime._Completion.model_validate(await runtime._complete(body))
        choice = (response.message.content or "").strip()
        if (
            response.provider == settings["provider"]
            and not response.message.tool_calls
            and re.fullmatch(r"[1-9](?:,\s*[1-9])?", choice)
        ):
            picks = [int(n) for n in choice.split(",")]
            if max(picks) <= len(topics) and len(set(picks)) == len(picks):
                return _Summary(tuple(topics[n - 1] for n in picks))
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
    return _Summary()
