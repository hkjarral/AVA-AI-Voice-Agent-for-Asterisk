"""Build the operator's daily digest from recorded calls and open follow-ups."""

from collections import Counter
from datetime import datetime, timezone
import json
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services import call_cards, call_notes, chat_authority, chat_report_events
from src.core.call_history import CALL_END_SECOND, ordinary_call_predicate


def _bounded_field(column):
    return f"CASE WHEN length(CAST({column} AS BLOB))<=65536 THEN {column} END"


def _observations(after, occurrence, tz):
    totals = Counter()
    hours = Counter()
    with chat_report_events._reader(chat_report_events._history_path()) as db:
        if db is None:
            return None
        columns = {row[1] for row in db.execute("PRAGMA table_info(call_records)")}
        diagnostic = _bounded_field("diagnostics_snapshot") if "diagnostics_snapshot" in columns else "NULL"
        tools = _bounded_field("tool_calls") if "tool_calls" in columns else "NULL"
        rows = db.execute(f"""SELECT {CALL_END_SECOND}, outcome, {diagnostic}, {tools}
            FROM call_records WHERE {ordinary_call_predicate(db)}
            AND {CALL_END_SECOND}>? AND {CALL_END_SECOND}<=?""", (after, occurrence))
        for ended, outcome, stages, calls in rows:
            try:
                observed = json.loads(stages) if stages else None
                actions = json.loads(calls) if calls else None
            except (ValueError, RecursionError):
                observed = actions = None
            totals[call_cards.classify({
                "outcome": outcome,
                "diagnostics_snapshot": observed,
                "tool_calls": actions,
            })] += 1
            hours[datetime.fromtimestamp(ended, tz).hour] += 1
    return totals, hours


def render(actor, after, occurrence, zone):
    if (
        actor.audience != "direct"
        or not actor.on_behalf_of.is_admin
        or not actor.has("calls.read")
        or not chat_report_events._history_enabled()
        or not chat_authority.current(actor)
    ):
        return None
    try:
        tz = ZoneInfo(zone)
        report = _observations(after, occurrence, tz)
        if report is None:
            return None
        totals, hours = report
        start = datetime.fromtimestamp(after, timezone.utc).astimezone(tz)
        end = datetime.fromtimestamp(occurrence, timezone.utc).astimezone(tz)
        count = totals.total()
        unit = "call" if count == 1 else "calls"
        detail = f"{totals['handled']} handled, {totals['missed']} missed, {totals['failed']} failed"
        if totals["unknown"]:
            detail += f", {totals['unknown']} unconfirmed"
        lines = [f"Call digest from {start:%b %d %H:%M} to {end:%b %d %H:%M %Z}.",
                 f"{count} {unit}. {detail}."]
        if hours:
            peak = min(hours, key=lambda h: (-hours[h], h))
            lines.append(f"Busiest hour began at {peak:02}:00.")
        if actor.has("calls.content"):
            work = call_notes.open_followups(actor, include_types=True)
            total = work["total"]
            if total == 1:
                lines.append("1 call has open follow-ups.")
            else:
                lines.append(f"{total} calls have open follow-ups.")
            if total:
                tasks = work["by_type"]["follow_up"]
                callbacks = work["by_type"]["call_back"]
                lines.append(f"{tasks} follow-up{'s' if tasks != 1 else ''} and "
                             f"{callbacks} call-back request{'s' if callbacks != 1 else ''} remain open.")
        lines.append("Open AVA Call History to review calls and follow-ups. Send /feed to change digest time.")
        if chat_authority.current(actor):
            return "\n".join(lines)
    except (OSError, sqlite3.Error, ValueError, ZoneInfoNotFoundError, call_notes.Forbidden):
        return None
    return None
