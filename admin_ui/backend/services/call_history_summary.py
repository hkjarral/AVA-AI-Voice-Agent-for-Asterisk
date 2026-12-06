"""Call history page aggregates: period buckets, quality medians, top tools and the Details object."""
from datetime import datetime, timedelta, timezone
import math
import statistics

from agents_store import slugify
from services.dashboard import _outcome

PERIODS = ("24h", "7d", "15d", "30d", "all")
OUTCOMES = ("completed", "transferred", "abandoned", "no_response", "failed", "other")
EXCLUDED_TOOLS = ("hangup_call",)
WEEKLY_CAP = 52
COMPARISON_MIN = 10
COMPARISON_AGAINST = "median of this agent's last 50 completed calls"
_STAGE_LABELS = {
    "session_registered": "Call reached AVA",
    "greeting_audio_first_sent": "Greeting played",
    "caller_frame_first_received": "Caller audio received",
    "user_transcript_first_final": "Caller speech recognised",
    "model_output_first": "Reply generated",
    "reply_audio_first_sent": "Reply spoken",
}
_NOTE_LABELS = {"note": "Note", "follow_up": "Follow-up", "call_back": "Call back"}


def outcome(value):
    mapped = _outcome(value)
    return "other" if mapped == "unknown" else mapped


def ended_by(side):
    """Stage hangup evidence: AVA's own release is the agent; a remote release is the caller's side."""
    if side in ("ava", "agent"):
        return "agent"
    if side in ("remote", "caller"):
        return "caller"
    return "unknown"


def turns(row):
    value = row.get("total_turns")
    return value if type(value) is int and value > 0 else None


def interruptions(row):
    value = row.get("barge_in_count")
    return value if type(value) is int and value >= 0 else None


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def window(period, now):
    """Return (since, bucket kind, bucket starts). ``since`` is None for all time."""
    now = now.astimezone(timezone.utc)
    if period == "24h":
        last = now.replace(minute=0, second=0, microsecond=0)
        starts = [last - timedelta(hours=23 - n) for n in range(24)]
        return starts[0], "hour", starts
    if period in ("7d", "15d", "30d"):
        days = int(period[:-1])
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        starts = [today - timedelta(days=days - 1 - n) for n in range(days)]
        return starts[0], "day", starts
    week = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    return None, "week", [week - timedelta(weeks=WEEKLY_CAP - 1 - n) for n in range(WEEKLY_CAP)]


def _start(row):
    try:
        return datetime.fromisoformat(row["start_utc"])
    except (TypeError, ValueError, KeyError):
        return None


def _tool_entries(tool_calls):
    return [entry for entry in tool_calls if isinstance(entry, dict)] if isinstance(tool_calls, list) else []


def _tool_ok(entry):
    return str(entry.get("status") or "").lower() in ("success", "ok")


def summarize(rows, period, now):
    import json

    since, kind, starts = window(period, now)
    counts = [0] * len(starts)
    step = {"hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(weeks=1)}[kind]
    for row in rows:
        start = _start(row)
        if start is None or start < starts[0]:
            continue
        index = int((start - starts[0]) // step)
        if index < len(counts):
            counts[index] += 1

    outcomes = dict.fromkeys(OUTCOMES, 0)
    hangups = {"agent": 0, "caller": 0, "unknown": 0}
    tools, calls_with_tools = {}, 0
    for row in rows:
        outcomes[outcome(row.get("outcome"))] += 1
        hangups[ended_by(row.get("hangup_side"))] += 1
        try:
            entries = _tool_entries(json.loads(row.get("tool_calls") or "[]"))
        except (TypeError, ValueError):
            entries = []
        names = [str(e.get("name") or "unknown") for e in entries]
        if any(name not in EXCLUDED_TOOLS for name in names):
            calls_with_tools += 1
        for name, entry in zip(names, entries):
            if name in EXCLUDED_TOOLS:
                continue
            item = tools.setdefault(name, {"name": name, "count": 0, "ok": 0, "failed": 0})
            item["count"] += 1
            item["ok" if _tool_ok(entry) else "failed"] += 1

    measured = [row for row in rows if row.get("median_latency_ms") is not None]
    return {
        "period": period,
        "generated_at": now.astimezone(timezone.utc).isoformat(),
        "total": {"count": len(rows), "bucket": kind,
                  "buckets": [{"start": s.isoformat(), "count": c} for s, c in zip(starts, counts)]},
        "outcomes": outcomes,
        "quality": {
            "agent_hangups": hangups["agent"], "caller_hangups": hangups["caller"],
            "unknown_hangups": hangups["unknown"],
            "median_turns": _median(turns(r) for r in measured),
            "median_latency_ms": _median(r["median_latency_ms"] for r in measured),
            "median_interruptions": _median(interruptions(r) for r in rows),
            "measured_calls": len(measured),
        },
        "tools": {"top": sorted(tools.values(), key=lambda t: (-t["count"], t["name"]))[:3],
                  "calls_with_tools": calls_with_tools, "excluded": list(EXCLUDED_TOOLS)},
    }


def _duration(row):
    value = row.get("duration_seconds")
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def by_agent(rows, catalog_rows, period):
    """One row per configured agent; calls whose agent is no longer configured count only in totals.

    A call matches its agent by exact slug, else by slugified context name (pre-7.0 raw
    context keys), else by unique display name.
    """
    slugs = {agent["slug"] for agent in catalog_rows}
    names = {}
    for agent in catalog_rows:
        key = str(agent.get("name") or "").casefold()
        if key:
            names[key] = agent["slug"] if key not in names else None

    def agent_of(context):
        if context in slugs or not isinstance(context, str) or not context:
            return context
        slug = slugify(context)
        return slug if slug in slugs else names.get(context.casefold())

    grouped = {}
    for row in rows:
        grouped.setdefault(agent_of(row.get("context_name")), []).append(row)

    def measures(calls):
        return {"median_duration_s": _median(_duration(r) for r in calls),
                "median_latency_ms": _median(r.get("median_latency_ms") for r in calls)}

    agents = []
    for agent in catalog_rows:
        calls = grouped.get(agent["slug"], [])
        agents.append({"agent": agent["slug"], "calls": len(calls),
                       "transfers": sum(outcome(r.get("outcome")) == "transferred" for r in calls),
                       "abandoned": sum(outcome(r.get("outcome")) == "abandoned" for r in calls),
                       **measures(calls),
                       "measured_calls": sum(r.get("median_latency_ms") is not None for r in calls),
                       "issues": agent["issues"]})
    return {"period": period, "agents": agents,
            "totals": {"calls": len(rows), "transfers": sum(outcome(r.get("outcome")) == "transferred" for r in rows),
                       **measures(rows)}}


PROVIDER_STAGES = {"stt": "speech recognised", "llm": "first reply token", "tts": "first audio"}
# Each stage is the gap between the event that hands work to it and the event it produces.
_STAGE_EVENTS = {"stt": ("caller_frame_first_received", "user_transcript_first_final"),
                 "llm": ("user_transcript_first_final", "model_output_first"),
                 "tts": ("model_output_first", "reply_audio_first_sent")}


def _stage_ms(row, kind):
    start, end = (row.get(f"{event}_ms") for event in _STAGE_EVENTS[kind])
    if type(start) is not int or type(end) is not int or end < start:
        return None
    return end - start


def _components(row):
    import json

    try:
        value = json.loads(row.get("pipeline_components") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def by_provider(rows, period):
    """Provider cards: full agents by first-reply latency, modular providers by their pipeline stage."""
    full, modular = {}, {}
    for row in sorted(rows, key=lambda r: r.get("start_utc") or ""):
        if row.get("pipeline_name"):
            components = _components(row)
            for kind in PROVIDER_STAGES:
                name = components.get(kind)
                if isinstance(name, str) and name:
                    modular.setdefault((name, kind), []).append(_stage_ms(row, kind))
            continue
        item = full.setdefault(row.get("provider_name") or "unknown", {"calls": [], "last_error": None})
        item["calls"].append(row)
        if outcome(row.get("outcome")) == "failed":
            item["last_error"] = row.get("error_message") or None  # Rows are oldest first: the last one wins.
    return {
        "period": period,
        "full_agents": sorted(({"provider": name, "calls": len(item["calls"]),
                                "median_first_reply_ms": _median(r.get("median_latency_ms") for r in item["calls"]),
                                "measured_calls": sum(r.get("median_latency_ms") is not None for r in item["calls"]),
                                "failed_calls": sum(outcome(r.get("outcome")) == "failed" for r in item["calls"]),
                                "last_error": item["last_error"]} for name, item in full.items()),
                               key=lambda p: (-p["calls"], p["provider"])),
        "modular": sorted(({"provider": name, "kind": kind, "calls": len(values), "median_stage_ms": _median(values),
                            "measured_calls": sum(v is not None for v in values)}
                           for (name, kind), values in modular.items()),
                          key=lambda p: (list(PROVIDER_STAGES).index(p["kind"]), -p["calls"], p["provider"])),
        "stages": dict(PROVIDER_STAGES),
    }


def row_additions(measures, *, has_recording=None, searched=False):
    """Fields added to each Call history list row."""
    if measures is None:
        return {"ended_by": "unknown", "median_latency_ms": None, "turns": None, "interruptions": None,
                "has_transcript": None, "has_recording": has_recording, "match_in": []}
    match_in = []
    if searched:
        match_in = [label for label, key in (("transcript", "transcript_match"), ("notes", "notes_match"))
                    if measures.get(key)]
    return {
        "ended_by": ended_by(measures.get("hangup_side")),
        "median_latency_ms": measures.get("median_latency_ms"),
        "turns": turns(measures),
        "interruptions": interruptions(measures),
        "has_transcript": bool(measures.get("has_transcript")),
        "has_recording": has_recording,
        "match_in": match_in,
    }


def _comparison(own, baseline):
    if len(baseline) < COMPARISON_MIN:
        return {"available": False, "against": None, "latency_delta_ms": None, "turns_delta": None}
    measured = [row for row in baseline if row.get("median_latency_ms") is not None]
    latency, count = _median(r["median_latency_ms"] for r in measured), _median(turns(r) for r in measured)
    own_latency, own_turns = (own or {}).get("median_latency_ms"), turns(own or {})
    return {"available": True, "against": COMPARISON_AGAINST,
            "latency_delta_ms": own_latency - latency if None not in (own_latency, latency) else None,
            "turns_delta": own_turns - count if None not in (own_turns, count) else None}


def _first_scalar(params):
    if isinstance(params, dict):
        for value in params.values():
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                return value
    return None


def _timeline(record, notes, content):
    stage_block = (record.diagnostics_snapshot or {}).get("stage_events") if isinstance(record.diagnostics_snapshot, dict) else None
    stage_block = stage_block if isinstance(stage_block, dict) else {}
    entries = []
    events = stage_block.get("events") if isinstance(stage_block.get("events"), dict) else {}
    for name, label in _STAGE_LABELS.items():
        row = events.get(name)
        if isinstance(row, dict) and type(row.get("at_ms")) is int:
            entries.append({"at_ms": row["at_ms"], "kind": "stage", "label": label, "status": "ok",
                            "duration_ms": None, "tool": None})
    hangup = stage_block.get("hangup")
    if isinstance(hangup, dict) and type(hangup.get("at_ms")) is int:
        who = {"agent": "AVA ended the call", "caller": "Caller ended the call"}.get(
            ended_by(hangup.get("side")), "Call ended")
        entries.append({"at_ms": hangup["at_ms"], "kind": "stage", "label": who, "status": "info",
                        "duration_ms": None, "tool": None})
    timings = {row.get("invocation_id"): row for row in stage_block.get("tools") or [] if isinstance(row, dict)}
    for entry in _tool_entries(record.tool_calls):
        timing = timings.get(entry.get("tool_call_id")) or {}
        start, end = timing.get("start_ms"), timing.get("end_ms")
        duration = entry.get("duration_ms")
        if type(start) is int and type(end) is int:
            duration = end - start
        tool = {"name": str(entry.get("name") or "unknown"), "argument": None, "request": None,
                "response": None, "error": None}
        if content:
            # Values were redacted by the configured policy when the call was recorded.
            tool.update(argument=_first_scalar(entry.get("params")), request=entry.get("params"),
                        response=entry.get("result"), error=entry.get("error"))
        entries.append({"at_ms": start if type(start) is int else None, "kind": "tool", "label": tool["name"],
                        "status": "ok" if _tool_ok(entry) else "failed",
                        "duration_ms": duration if isinstance(duration, (int, float)) else None, "tool": tool})
    origin = record.start_time
    if origin is not None and origin.tzinfo is None:
        origin = origin.replace(tzinfo=timezone.utc)
    for note in notes:
        at = None
        try:
            at = max(0, int((datetime.fromisoformat(note["created_at"]) - origin).total_seconds() * 1000))
        except (TypeError, ValueError, KeyError):
            pass
        entries.append({"at_ms": at, "kind": "note", "label": _NOTE_LABELS.get(note.get("kind"), "Note"),
                        "status": "info", "duration_ms": None, "tool": None})
    # Untimed entries keep their recorded order after the timed ones.
    return sorted(entries, key=lambda e: (e["at_ms"] is None, e["at_ms"] or 0))


def details(record, context, *, record_ref, recording, content):
    own = context.get("measures")
    duration = record.duration_seconds if isinstance(record.duration_seconds, (int, float)) else None
    return {
        "outcome": outcome(record.outcome),
        "outcome_reason": record.error_message if content else None,
        "duration_s": duration,
        "ended_by": ended_by((own or {}).get("hangup_side")),
        "turns": turns(own or {}),
        "median_latency_ms": (own or {}).get("median_latency_ms"),
        "interruptions": interruptions(own or {}),
        "provider_or_pipeline": record.pipeline_name or record.provider_name,
        "timeline": _timeline(record, context.get("notes") or [], content),
        "comparison": _comparison(own, context.get("baseline") or []),
        "recording": {"available": bool(recording), "url": f"/api/calls/{record_ref}/recording/audio" if content else None,
                      "duration_s": duration if recording else None},
        "transcript": {"available": bool(record.conversation_history),
                       "url": f"/api/calls/{record_ref}/transcript" if content else None},
    }
