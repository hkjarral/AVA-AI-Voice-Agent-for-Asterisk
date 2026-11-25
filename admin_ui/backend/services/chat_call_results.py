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
        rows = db.execute(
            """SELECT id,duration_seconds,outcome,
            CASE WHEN length(conversation_history)<=524288 THEN conversation_history END AS conversation_history,
            CASE WHEN length(tool_calls)<=131072 THEN tool_calls END AS tool_calls
            FROM call_records WHERE call_id=? LIMIT 2""",
            (attempt_id,),
        ).fetchall()
        if len(rows) != 1:
            return None
        row = dict(rows[0])
        for key in ("conversation_history", "tool_calls"):
            parsed = json.loads(row[key] or "[]")
            row[key] = parsed if isinstance(parsed, list) else []
        return row


def _normal(text):
    return " ".join(text.casefold().split()) if isinstance(text, str) else ""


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
    return envelope


def result_card(job_id, actor):
    if not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return None
    try:
        row = jobs.get(job_id)
        if not row or not _can_view(actor, row) or row["state"] not in _TERMINAL:
            return None
        outcome = (
            "Unknown"
            if row["state"] == "dispatch_unknown"
            else _OUTCOMES.get(
                row["outcome"],
                {"expired": "Expired", "cancelled": "Cancelled", "failed": "Failed"}.get(
                    row["state"], "Unknown"
                ),
            )
        )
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
        if not record:
            fields.extend(
                [
                    ["Delivery", "Update delivery is unconfirmed. No matching call record is available."],
                    ["Duration", "Not recorded"],
                ]
            )
            return _expires_at_delivery(row, envelope)
        if record["outcome"] in _RECORD_OUTCOMES:
            if row["state"] == "finished":
                fields[0][1] = _RECORD_OUTCOMES[record["outcome"]]
            else:
                fields.append(["Call record outcome", _RECORD_OUTCOMES[record["outcome"]]])
        transcript = record["conversation_history"]
        assistant = " ".join(
            _normal(turn.get("content"))
            for turn in transcript
            if isinstance(turn, dict) and turn.get("role") == "assistant"
        )
        approved = _normal(content["message"])
        fields.append(
            [
                "Delivery",
                (
                    "Update delivered"
                    if approved and approved in assistant
                    else "Update delivery is unconfirmed by the assistant transcript."
                ),
            ]
        )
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
        fields.append(["Tools actually used", ", ".join(used[:16]) if used else "None recorded"])
        details = _details(record["id"])
        if details:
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
