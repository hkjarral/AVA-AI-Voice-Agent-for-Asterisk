"""Deterministic, permission-aware one-shot outcomes from the exact attempt record."""

import json
import math
import re
import sqlite3
import time
from urllib.parse import quote

from src.core import oneshot_jobs as jobs
from services.principal import Principal

_now = time.time
_TERMINAL = {"finished", "failed", "cancelled", "expired", "dispatch_unknown"}
_OUTCOMES = {
    "busy": "Busy",
    "no_answer": "No answer",
    "no_route": "Bad route",
    "unknown": "Unknown",
    "completed": "Completed",
    "failed": "Failed",
    "cancelled": "Cancelled",
    "hangup": "Call ended",
    "timeout": "Timed out",
    "admission_refused": "Admission refused",
}
_RECORD_OUTCOMES = {
    "completed": "Completed",
    "transferred": "Transferred",
    "error": "Failed",
    "abandoned": "Abandoned",
    "no_input_timeout": "No response",
}


def _can_view(actor, row):
    from services.chat_authority import ChatPrincipal

    if isinstance(actor, ChatPrincipal):
        from services.chat_actions import direct

        return direct(actor) and actor.on_behalf_of.id == row["account_id"] and actor.has("calls.read")
    return (
        isinstance(actor, Principal) and actor.kind == "user" and actor.is_admin and actor.has("calls.read")
    )


def _history(attempt_id):
    if not isinstance(attempt_id, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt_id):
        return None
    # No contact/number search: the Asterisk primary channel is the attempt ID.
    with jobs._database() as db:
        columns = {item[1] for item in db.execute("PRAGMA table_info(call_records)")}
        diagnostic = "CASE WHEN length(diagnostics_snapshot)<=65536 THEN diagnostics_snapshot END" if "diagnostics_snapshot" in columns else "NULL"
        identity = "call_id=?"
        params = [attempt_id]
        if "diagnostics_snapshot" in columns:
            identity += """ OR CASE WHEN length(diagnostics_snapshot)<=65536 AND json_valid(diagnostics_snapshot)
                THEN json_extract(diagnostics_snapshot,'$.caller_channel_id')=?
                 AND call_id=? || ':' || json_extract(diagnostics_snapshot,'$.conversation_id')
                 AND length(json_extract(diagnostics_snapshot,'$.conversation_id'))=32
                 AND json_extract(diagnostics_snapshot,'$.conversation_id') NOT GLOB '*[^0-9a-f]*'
                ELSE 0 END"""
            params.extend([attempt_id, attempt_id])
        rows = db.execute(
            f"""SELECT id,duration_seconds,outcome,{diagnostic} AS diagnostics_snapshot,
            CASE WHEN length(conversation_history)<=524288 THEN conversation_history END AS conversation_history,
            CASE WHEN length(tool_calls)<=131072 THEN tool_calls END AS tool_calls
            FROM call_records WHERE ({identity}) LIMIT 2""",
            params,
        ).fetchall()
        if len(rows) != 1:
            return None
        row = dict(rows[0])
        for key in ("conversation_history", "tool_calls"):
            parsed = json.loads(row[key] or "[]")
            row[key] = parsed if isinstance(parsed, list) else []
        return row


def _details(record_id):
    if not isinstance(record_id, str) or not re.fullmatch(r"[a-fA-F0-9-]{36}", record_id):
        return None
    path = "/history?id=" + quote(record_id, safe="")
    from services.call_feed_content import _base_url

    base = _base_url()
    return base + path if base else path


def _expires_at_delivery(row, envelope):
    if _now() >= row["created"] + jobs.PRIVATE_TTL:
        envelope["card"]["fields"] = [
            envelope["card"]["fields"][0],
            ["Privacy", "Private call details expired after seven days."],
        ]
    fields = envelope["card"]["fields"]
    # Telegram counts UTF-16 units, including both halves of emoji. Keep the
    # complete factual card within the native text limit without splitting it.
    def units():
        return len("\n".join(f"{label}: {value}" for label, value in fields).encode("utf-16-le")) // 2
    for label in ("AVA after greeting", "Last recipient response", "Tools actually used"):
        if units() <= 3600:
            break
        for pair in fields:
            if pair[0] == label:
                while len(pair[1]) > 1 and units() > 3600:
                    pair[1] = pair[1][:-1]
    return envelope


def result_card(job_id, actor):
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return None
    try:
        row = jobs.get(job_id)
        if not row or not _can_view(actor, row) or row["state"] not in _TERMINAL:
            return None
        outcome = "unknown" if row["state"] == "dispatch_unknown" else (row["outcome"] if row["outcome"] in _OUTCOMES else row["state"])
        fields = [["Recorded outcome", outcome]]
        envelope = {"kind": "card", "card": {"kind": "action_result", "fields": fields, "buttons": []}}
        if _now() >= row["created"] + jobs.PRIVATE_TTL or not row["content"]:
            fields.append(["Privacy", "Private call details expired after seven days."])
            return _expires_at_delivery(row, envelope)
        if not actor.has("calls.content"):
            fields.append(["Details", "Call content permission is required to read private call details."])
            return _expires_at_delivery(row, envelope)
        content = row["content"]
        from assistant.redaction import redact_for

        safe = redact_for(
            actor,
            {
                "destination_number": content["number"],
                "recipient_name": content["recipient"],
                "approved_update": content["message"],
            },
            source=content,
        )
        fields.extend(
            [
                ["Destination", str(safe["destination_number"])],
                ["Approved update", str(safe["approved_update"])],
            ]
        )
        if safe["recipient_name"]:
            fields.append(["Recipient", str(safe["recipient_name"])])
        try:
            record = _history(row["attempt_id"])
        except (sqlite3.Error, ValueError, TypeError):
            record = None
        answered = row.get("answered")
        fields.append(["Answered", "Yes" if type(answered) in {int, float} and answered > 0 else "Unknown"])
        fields.append(["Message spoken", "Not verified"])
        fields.append(["PBX status", "Not recorded"])
        if not record:
            fields.extend([["AVA after greeting", "No transcript recorded."], ["Duration", "Not recorded"]])
            return _expires_at_delivery(row, envelope)
        try:
            diagnostic = json.loads(record.get("diagnostics_snapshot") or "{}")
            observation = diagnostic.get("stage_events", {}).get("hangup", {}) or {}
            cause = observation.get("cause")
            if observation.get("cause_source", observation.get("source")) == "asterisk" and isinstance(cause, str) and re.fullmatch(r"[0-9]{1,3}", cause):
                fields.append(["PBX cause", cause])
        except (ValueError, AttributeError, TypeError):
            pass
        recorded_outcome = record["outcome"]
        if recorded_outcome in _RECORD_OUTCOMES:
            if row["state"] == "finished":
                fields[0][1] = recorded_outcome
            else:
                fields.append(["Call record outcome", recorded_outcome])
        transcript = record["conversation_history"]
        turns = [turn["content"] for turn in transcript
                 if isinstance(turn, dict) and turn.get("role") == "assistant"
                 and isinstance(turn.get("content"), str) and turn["content"].strip()]
        # The first AVA turn owns the greeting. Only remove an exact known prefix;
        # otherwise omit that turn rather than guessing where a greeting ends.
        after = turns[1:]
        if turns and turns[0].startswith(content["greeting"]):
            remainder = turns[0][len(content["greeting"]):].strip()
            if remainder:
                after = [remainder, *after]
        excerpt = "\n".join(after)
        if excerpt:
            excerpt = redact_for(actor, {"transcript": excerpt}, source=excerpt)["transcript"]
            excerpt = str(excerpt)[:700]
        else:
            excerpt = "No post-greeting AVA text recorded." if transcript else "No transcript recorded."
        fields.append(["AVA after greeting", excerpt])
        duration = record["duration_seconds"]
        fields.append(
            [
                "Duration",
                (
                    f"{duration:g} seconds"
                    if type(duration) in {int, float} and math.isfinite(duration) and duration >= 0
                    else "Not recorded"
                ),
            ]
        )
        responses = [
            turn.get("content")
            for turn in transcript
            if isinstance(turn, dict)
            and turn.get("role") == "user"
            and isinstance(turn.get("content"), str)
            and turn["content"].strip()
        ]
        if responses:
            response = redact_for(actor, {"transcript": responses[-1]}, source=responses[-1])["transcript"]
            fields.append(["Last recipient response", str(response)[:700]])
        from services.viewer_projection import display_id

        used = sorted(
            {
                display_id(tool["name"], "Unrecognized tool")
                for tool in record["tool_calls"]
                if isinstance(tool, dict) and isinstance(tool.get("name"), str)
            }
        )
        fields.append(["Tools actually used", ", ".join(used[:16])[:300] if used else "None recorded"])
        details = _details(record["id"])
        if details and len(details) <= 512:
            fields.append(["Call details", details])
        fields.append(["Answer evidence", "An answered record does not prove a person answered."])
        return _expires_at_delivery(row, envelope)
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        return None


def recent(actor, limit=20):
    if (
        not isinstance(actor, Principal)
        or actor.kind != "user"
        or not actor.is_admin
        or not actor.has("calls.read")
    ):
        return []
    if not jobs._path().is_file():
        return None
    try:
        with jobs._database() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    """SELECT job_id,state,outcome,created FROM chat_oneshot_jobs
                       WHERE attempt_id IS NOT NULL ORDER BY created DESC,job_id LIMIT ?""",
                    (min(max(limit, 1), 20),),
                )
            ]
        for row in rows:
            row["outcome"] = row["outcome"] if row["outcome"] in _OUTCOMES else "unknown"
            if row["state"] not in _TERMINAL | {"draft", "approved", "dispatching", "running"}:
                row["state"] = "unknown"
            row["result"] = result_card(row["job_id"], actor)
        return rows
    except sqlite3.OperationalError as exc:
        return [] if "no such table: chat_oneshot_jobs" in str(exc) else None
    except (sqlite3.Error, ValueError):
        return None
