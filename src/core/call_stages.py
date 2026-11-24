"""Explain a call from its persisted observations, independently of runtime and logs."""

from dataclasses import dataclass
import json
from typing import Literal


Status = Literal["ok", "failed", "not_reached", "not_applicable", "unknown"]
_FIRST = {
    "reached": ("session_registered", "session registered"),
    "greeting": ("greeting_audio_first_sent", "first greeting audio sent"),
    "caller_audio": ("caller_frame_first_received", "validated caller frame received"),
    "speech_recognised": ("user_transcript_first_final", "final user transcript received"),
    "reply_generated": ("model_output_first", "first model reply observed"),
    "reply_spoken": ("reply_audio_first_sent", "first reply audio sent"),
}
STAGES = (*_FIRST, "tools", "transfer", "hangup")
_SOURCES = {"engine", "asterisk", "provider"}
_ERROR_CLASSES = {"authentication", "timeout", "media_timeout", "transport_error", "provider_error"}
_NEXT_STEP = {
    "reached": "Check the dialplan destination and run the Asterisk connection check.",
    "greeting": "Check the provider connection and the greeting audio transport.",
    "caller_audio": "Check the inbound media transport and confirm the caller sent audio.",
    "speech_recognised": "Check the speech provider and its input audio settings.",
    "reply_generated": "Check the model provider connection and response timeout.",
    "reply_spoken": "Check speech synthesis and the outbound media transport.",
    "tools": "Inspect the failed tool invocation and its configured destination.",
    "transfer": "Check the PBX transfer destination and its acceptance or answer event.",
}


@dataclass(frozen=True)
class Stage:
    name: str
    status: Status
    source: str | None = None
    detail: str = ""
    at_ms: int | None = None


def _decode(value):
    if isinstance(value, str):
        if len(value) > 2_000_000:
            return None
        depth = 0
        quoted = escaped = False
        for char in value:
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char in "{[":
                depth += 1
                if depth > 64:
                    return None
            elif char in "}]":
                depth -= 1
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _observation(row, time_field="at_ms"):
    row = _mapping(row)
    at = row.get(time_field)
    return (isinstance(row.get("source"), str) and row["source"] in _SOURCES
            and type(at) is int and at >= 0)


def _observed(name, status, row, detail, time_field="at_ms"):
    return Stage(name, status, row["source"], detail, row[time_field])


def _unknown(name, detail="no recorded observation"):
    return Stage(name, "unknown", detail=detail)


def _legacy_stages(record):
    stages = {name: _unknown(name) for name in STAGES}
    if record.get("error_message") == "Call ended before session registration":
        stages["reached"] = _unknown("reached", "recorded before the call was fully set up")
    elif record.get("call_id") and record.get("start_time") and (
        record.get("provider_name") or record.get("context_name") or record.get("outcome")
    ):
        stages["reached"] = Stage("reached", "ok", "engine", "normal session record")

    metadata = _mapping(_decode(record.get("external_metadata")))
    events = metadata.get("events")
    tools = _decode(record.get("tool_calls"))
    if isinstance(events, list) and any(
        _mapping(e).get("operation") == "transfer" and e.get("success") is True for e in events
    ):
        stages["transfer"] = Stage("transfer", "ok", "asterisk", "handed to the PBX, answer not verified")
    elif isinstance(tools, list) and any("transfer" in str(_mapping(t).get("name", "")).lower() for t in tools):
        stages["transfer"] = Stage("transfer", "unknown", "engine", "transfer requested")
    return list(stages.values())


def _tools(block, complete):
    rows = block.get("tools")
    if not isinstance(rows, list):
        return _unknown("tools")
    finished = []
    for row in rows:
        if _observation(row, "end_ms"):
            if row.get("status") == "failed":
                return _observed("tools", "failed", row, "tool invocation failed", "end_ms")
            if row.get("status") in ("ok", "skipped", "pending"):
                finished.append(row)
    if block.get("tools_truncated") or len(finished) != len(rows):
        return _unknown("tools", "tool history incomplete")
    if finished:
        detail = "recorded tool invocations completed"
        if any(row["status"] == "pending" for row in finished):
            detail = "tool returned pending or requested confirmation"
        elif any(row["status"] == "skipped" for row in finished):
            detail = "tool invocation skipped"
        return _observed("tools", "ok", finished[0], detail, "end_ms")
    if complete:
        return Stage("tools", "not_applicable", "engine", "no tool invocations recorded")
    return _unknown("tools")


def _transfer(block, complete):
    row = block.get("transfer")
    if row is None and "transfer" in block and complete:
        return Stage("transfer", "not_applicable", "engine", "no transfer attempted")
    if not _observation(row):
        return _unknown("transfer")
    outcomes = {
        "requested": ("unknown", "transfer requested"),
        "pbx_accepted": ("ok", "handed to the PBX, answer not verified"),
        "answered": ("ok", "answered"),
        "failed": ("failed", "transfer failed"),
    }
    state = row.get("state")
    if not isinstance(state, str) or state not in outcomes:
        return _unknown("transfer")
    if state in ("pbx_accepted", "answered") and row["source"] != "asterisk":
        return _unknown("transfer", "PBX confirmation missing")
    status, detail = outcomes[state]
    return _observed("transfer", status, row, detail)


def _hangup(block):
    row = block.get("hangup")
    if not _observation(row):
        return _unknown("hangup")
    cause = str(row.get("cause", ""))
    if not (cause.isascii() and cause.isdigit() and len(cause) <= 3):
        cause = "unknown"
    side = row.get("side")
    if side == "remote" and row["source"] == "asterisk":
        return _observed("hangup", "ok", row, f"ended from the caller's side or by the PBX, not by AVA (cause {cause})")
    if side == "ava" and row["source"] == "engine":
        return _observed("hangup", "ok", row, f"AVA ended the call (cause {cause})")
    # Older recorded observations retain the labels and statuses they had.
    if side not in ("caller", "agent", "pbx"):
        return _observed("hangup", "unknown", row, "hangup side unknown")
    return _observed("hangup", "ok", row, f"{side} ended the call (cause {cause})")


def _compute_observations(record):
    record = _mapping(record)
    raw = record.get("diagnostics_snapshot")
    snapshot = _decode(raw)
    if raw is None or isinstance(snapshot, dict) and "stage_events" not in snapshot:
        return _legacy_stages(record), True
    block = _mapping(_mapping(snapshot).get("stage_events"))
    events = block.get("events")
    if block.get("v") != 1 or not isinstance(events, dict):
        return [_unknown(name, "unsupported or incomplete recording") for name in STAGES], False

    if block.get("pre_registration") is True and not events:
        return [_unknown(name, "call ended before session registration") for name in STAGES], False
    errors = _mapping(block.get("errors"))
    hangup = _hangup(block)
    # A hangup identifies who ended a call. It cannot establish that a file
    # greeting was silent or that a media path had complete stage coverage.
    earlier = None
    result = []
    for name, (event, detail) in _FIRST.items():
        obs = events.get(event)
        error = errors.get(name)
        setup = False
        if name == "greeting" and not _observation(error):
            error = errors.get("provider_setup")
            setup = _observation(error)
        later = tuple(_FIRST)[len(result) + 1:]
        later_observed = any(_observation(events.get(_FIRST[key][0])) for key in later)
        if _observation(obs):
            if (name in ("greeting", "reply_spoken") and obs["source"] == "asterisk"
                    and obs.get("detail") == "file_playback_started"):
                detail = "Asterisk started the greeting file" if name == "greeting" else "Asterisk started the reply file"
            stage = _observed(name, "ok", obs, detail)
        elif later_observed:
            stage = _unknown(name, "later stage observed without this event")
        elif earlier:
            stage = Stage(name, "not_reached", earlier.source, earlier.detail, earlier.at_ms)
        elif _observation(error) and isinstance(error.get("error_class"), str):
            label = "provider setup" if setup else name.replace("_", " ")
            category = error["error_class"] if error["error_class"] in _ERROR_CLASSES else "error"
            stage = _observed(name, "failed", error, f"{label}: {category}")
            earlier = stage
        else:
            stage = _unknown(name)
        result.append(stage)

    complete = all(s.status == "ok" for s in result) and hangup.status == "ok"
    tools = _tools(block, complete)
    transfer = _transfer(block, complete)
    for optional in (tools, transfer):
        if earlier and (optional.status == "not_applicable" or
                        optional.status == "unknown" and optional.source is None):
            optional = Stage(optional.name, "not_reached", earlier.source, earlier.detail, earlier.at_ms)
        if optional.status == "failed":
            earlier = optional
        result.append(optional)
    result.append(hangup)
    return result, False


def _compute(record):
    try:
        return _compute_observations(record)
    except Exception:
        # A malformed or newer persisted record must never break the operator view.
        return [_unknown(name, "unsupported or incomplete recording") for name in STAGES], False


def compute_stages(record: dict) -> list[Stage]:
    return _compute(record)[0]


def explain(record: dict) -> dict:
    stages, legacy = _compute(record)
    failure = next((s for s in stages if s.status == "failed"), None)
    unknown = [s.name for s in stages[:-1] if s.status == "unknown"]
    if failure:
        if "authentication" in failure.detail.lower() or "401" in failure.detail:
            next_step = "Verify the configured provider key and run its connection check."
        else:
            next_step = _NEXT_STEP[failure.name]
    elif unknown:
        next_step = "Insufficient evidence for " + ", ".join(unknown) + "."
        if "reached" in unknown:
            next_step += " " + _NEXT_STEP["reached"]
    elif any(s.status == "not_reached" for s in stages):
        next_step = "Review the hangup observation and the last stage the call reached."
    elif stages[-1].status == "unknown":
        next_step = "Review the hangup event to identify who ended the call."
    else:
        next_step = "The recorded stages completed."
    return {
        "failing_stage": failure.name if failure else None,
        "evidence": [f"{s.name} ({s.source}): {s.detail}" for s in stages
                     if s.source and s.status in ("ok", "failed", "unknown")],
        "not_observed": [s.name for s in stages if s.status in ("unknown", "not_reached")],
        "next_step": next_step,
        "legacy": legacy,
    }


def comparison_basis(record: dict) -> str | None:
    """Require an observed reply or an actual legacy exchange in a completed call."""
    if record.get("outcome") != "completed":
        return None
    stages, legacy = _compute(record)
    if any(stage.status == "failed" for stage in stages):
        return None
    if not legacy:
        return "8.0 evidence" if next(s for s in stages if s.name == "reply_spoken").status == "ok" else None
    messages = _decode(record.get("conversation_history"))
    heard_user = False
    for item in messages if isinstance(messages, list) else ():
        msg = _mapping(item)
        if not isinstance(msg.get("content"), str) or not msg["content"].strip():
            continue
        if msg.get("role") == "user":
            heard_user = True
        elif heard_user and msg.get("role") == "assistant":
            return "legacy record"
    return None
