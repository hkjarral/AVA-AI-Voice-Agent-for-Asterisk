"""Measurements safe for delayed operator notices, captured at episode transitions."""

from math import isfinite
from statistics import median
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, ValidationError
from services import chat_alert_conditions as rules

Duration = Annotated[int, Field(strict=True, ge=0, le=604800)]


class Wait(rules.Strict):
    kind: Literal["wait"]
    reason: Literal[
        "queue",
        "ringing",
        "awaiting_acceptance",
        "awaiting_handoff",
        "no_destination_configured",
        "destination_offline",
        "destination_busy",
    ]
    seconds: Duration | None


class Line(rules.Strict):
    kind: Literal["line"]
    seconds: Duration


class Repeat(rules.Strict):
    kind: Literal["repeat"]
    count: rules.Count
    window_seconds: Annotated[int, Field(strict=True, ge=60, le=3600)]


class Volume(rules.Strict):
    kind: Literal["volume"]
    count: rules.Count
    baseline: Annotated[float, Field(ge=0, le=100000, allow_inf_nan=False)]
    days: Annotated[int, Field(strict=True, ge=3, le=30)]


class Verification(rules.Strict):
    kind: Literal["line_verification"]
    state: Literal["unverified", "working"]
    main: bool
    key: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


Facts = TypeAdapter(
    Annotated[Wait | Line | Repeat | Volume | Verification, Field(discriminator="kind")]
)
ALERT_TYPES = {
    "line_verification": "daily_all_is_well",
    "wait": "caller_waiting",
    "line": "phone_line_down",
    "repeat": "unusual_activity",
    "volume": "unusual_activity",
}

WAIT_REASONS = {
    "queue": "The caller was waiting in a phone-system queue",
    "ringing": "The transfer was ringing",
    "awaiting_acceptance": "The transfer was waiting for acceptance",
    "awaiting_handoff": "The transfer was waiting for handoff",
    "no_destination_configured": "The caller asked for a person. No live-agent destination was configured for this call",
    "destination_offline": "The caller asked for a person. The phone for the selected extension was offline",
    "destination_busy": "The caller asked for a person. The selected device reported that it was busy",
}


def capture(observation, result, phase, thresholds, now):
    evidence = observation.evidence
    duration = result.condition.duration_seconds
    seconds = (
        int(duration)
        if duration is not None and isfinite(duration) and 0 <= duration <= 604800
        else None
    )
    if (
        isinstance(evidence, rules.Waiter)
        and phase == "opened"
        and evidence.reason in WAIT_REASONS
    ):
        item = Wait(kind="wait", reason=evidence.reason, seconds=seconds)
    elif (
        observation.driver == "pjsip_registration"
        and isinstance(evidence, rules.Line)
        and seconds is not None
    ):
        item = Line(kind="line", seconds=seconds)
    elif (
        isinstance(evidence, rules.Activity)
        and evidence.mode == "repeat"
        and phase == "opened"
    ):
        start = max(evidence.period_start, now - thresholds.repeat_window)
        count = len(
            {c.id for c in evidence.calls if start <= c.at <= evidence.observed_at}
        )
        item = Repeat(
            kind="repeat", count=count, window_seconds=thresholds.repeat_window
        )
    elif (
        isinstance(evidence, rules.Activity)
        and evidence.basis == "save_receipt"
        and evidence.saved_count is not None
        and len(evidence.baseline) >= 3
    ):
        item = Volume(
            kind="volume",
            count=evidence.saved_count,
            baseline=float(median(evidence.baseline)),
            days=len(evidence.baseline),
        )
    else:
        return None
    return item.model_dump_json()


def read(raw, alert_kind, phase):
    if not isinstance(raw, str) or len(raw) > 256:
        return None
    try:
        item = Facts.validate_json(raw)
    except ValidationError:
        return None
    if item.kind == "line_verification":
        return (
            item.model_dump()
            if alert_kind == "daily_all_is_well" and phase == "notice"
            else None
        )
    if ALERT_TYPES[item.kind] != alert_kind or phase not in {"opened", "resolved"}:
        return None
    if phase == "resolved" and item.kind not in {"volume", "line"}:
        return None
    return item.model_dump()


def describe(raw, alert_kind, phase):
    import json

    if not isinstance(raw, dict):
        return ""
    facts = read(json.dumps(raw), alert_kind, phase)
    if not facts:
        return ""
    if facts["kind"] == "line_verification":
        return ""
    if facts["kind"] == "wait":
        duration = (
            f" for {facts['seconds']} seconds" if facts["seconds"] is not None else ""
        )
        return WAIT_REASONS[facts["reason"]] + duration + ". "
    if facts["kind"] == "line":
        if phase == "resolved":
            return f"During continuous monitoring, {facts['seconds']} seconds elapsed from the first observed phone-line check failure in the last failed-check interval to the first observed recovery. Calls that never reached the phone system cannot be counted. "

        return f"The outgoing phone-line check had been failing for {facts['seconds']} seconds at this check. Calls that never reached the phone system cannot be counted. "
    if facts["kind"] == "repeat":
        return f"One number appeared in at least {facts['count']} distinct saved calls in {facts['window_seconds']} seconds. "
    return f"AVA saved {facts['count']} calls in the last closed hour. The median for that hour across {facts['days']} comparable days was {facts['baseline']:g}. "
