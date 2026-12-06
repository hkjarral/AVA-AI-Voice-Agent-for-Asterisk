"""Call-scoped rendering shared by engine prompts, greetings and resolution snapshots."""
from datetime import datetime, timezone

from src.logging_config import get_logger

logger = get_logger(__name__)


def render_call_template(text, session, extra_substitutions=None, *, instant=None):
    """Apply template variable substitution to prompts and greetings.

    Available variables (with defaults if not available):
    - {caller_name}: Caller ID name (default: "there")
    - {caller_number}: Caller phone number/ANI (default: "unknown")
    - {caller_id}: Alias for {caller_number} (default: "unknown")
    - {call_id}: Unique call identifier (always available)
    - {context_name}: AI_CONTEXT from dialplan (default: "")
    - {call_direction}: "inbound" or "outbound" (default: "inbound")
    - {campaign_id}: Outbound campaign ID (default: "")
    - {lead_id}: Outbound lead/contact ID (default: "")
    - {current_date}: Today's date in ISO form, e.g. "2026-04-24"
    - {current_weekday}: Today's day-of-week, e.g. "Friday"
    - {current_time}: Current time HH:MM (24h)
    - {current_datetime_iso}: Current UTC datetime in ISO form
    - {today}: Human-readable date, e.g. "Friday, April 24, 2026"

    The date/time placeholders matter for any prompt that involves
    scheduling — without them, the LLM can't reliably map "tomorrow",
    "next Tuesday", "April 28", etc. Live test calls revealed real
    bugs from missing date context: local_hybrid passed time_min in
    2023 (model thought current year was 2023), and elevenlabs said
    "Tuesday April 27" when April 27, 2026 is actually a Monday.
    Pinning today's date in the prompt fixes both classes of error.

    Unknown placeholders are left as-is (safe fallback).
    Uses regex-based substitution to handle partial matches correctly.
    """
    if not text:
        return text

    import re

    # Single instant snapshot — derive both UTC and local from the same
    # base so the date/time placeholders can't disagree across day
    # boundaries (CodeRabbit minor finding: two separate datetime.now()
    # calls could see e.g. 23:59:59 UTC and 00:00:00 local on the same
    # rendering pass, producing inconsistent {today} vs
    # {current_datetime_iso} values).
    # Note on TZ: host TZ inside Docker is typically UTC; calendar TZ is
    # tool-scoped and can differ. Calendar tool surfaces its own TZ
    # explicitly via get_free_slots' calendar_timezone field, so the
    # model can resolve any cross-zone mismatch when it matters.
    _now_utc = instant.astimezone(timezone.utc) if instant is not None else datetime.now(timezone.utc)
    _now_local = instant if instant is not None else _now_utc.astimezone()

    caller_name = getattr(session, 'caller_name', None) or "there"
    if getattr(session, "external_platform", None) == "vicidial":
        # VICIdial commonly puts its opaque Y/V/M call code in SIP
        # CallerID(name). Hydration keeps a synthetic label for Call
        # History when no real CNAM exists, but neither value should be
        # spoken to the customer as their name.
        external_call_id = str(
            getattr(session, "external_call_id", None) or ""
        ).strip()
        synthetic_label = (
            f"VICIdial {getattr(session, 'caller_number', None)}"
            if getattr(session, "caller_number", None)
            else ""
        )
        if str(caller_name).strip() in {external_call_id, synthetic_label}:
            caller_name = "there"

    substitutions = {
        "caller_name": caller_name,
        "caller_number": getattr(session, 'caller_number', None) or "unknown",
        "caller_id": getattr(session, 'caller_number', None) or "unknown",
        "call_id": session.call_id,
        "context_name": getattr(session, 'context_name', None) or "",
        "call_direction": "outbound" if getattr(session, 'is_outbound', False) else "inbound",
        "campaign_id": getattr(session, 'outbound_campaign_id', None) or "",
        "lead_id": getattr(session, 'outbound_lead_id', None) or "",
        # Date/time placeholders — see docstring above for rationale.
        "current_date": _now_local.strftime("%Y-%m-%d"),
        "current_weekday": _now_local.strftime("%A"),
        "current_time": _now_local.strftime("%H:%M"),
        "current_datetime_iso": _now_utc.isoformat(timespec="seconds"),
        "today": _now_local.strftime("%A, %B %d, %Y"),
    }
    built_in_substitution_keys = set(substitutions)

    # Add pre-call tool results (Milestone 24 - CRM enrichment variables)
    pre_call_results = getattr(session, 'pre_call_results', None) or {}
    for key, value in pre_call_results.items():
        # Don't override built-in variables
        if key not in substitutions:
            substitutions[key] = str(value) if value else ""

    # Selected call metadata is the effective enrichment layer. It may
    # replace an initial pre-call value but never a built-in variable.
    call_metadata = getattr(session, 'call_metadata', None) or {}
    for key, value in call_metadata.items():
        if key not in built_in_substitution_keys:
            substitutions[key] = str(value) if value is not None else ""

    # Avoid awkward optional-enrichment output such as "from ," when a
    # lookup succeeds but does not return a mapped value. This deliberately
    # handles only a small phrase immediately preceding an empty pre-call
    # placeholder; unknown placeholders remain untouched.
    effective_enrichment = {**pre_call_results, **call_metadata}
    for key, value in effective_enrichment.items():
        if value not in (None, ""):
            continue
        escaped = re.escape(str(key))
        text = re.sub(
            rf"\s+(?:from|at|with|for)\s+\{{{escaped}\}}(?=\s*[,.;:!?]|$)",
            "",
            text,
            flags=re.IGNORECASE,
        )

    if isinstance(extra_substitutions, dict):
        for key, value in extra_substitutions.items():
            if value is None:
                continue
            substitutions[str(key)] = str(value)

    def replace_match(match):
        key = match.group(1)
        # Try exact match first
        if key in substitutions:
            return substitutions[key]
        # Convert dot notation to underscore (e.g., patient.name -> patient_name)
        underscore_key = key.replace('.', '_')
        if underscore_key in substitutions:
            return substitutions[underscore_key]
        return match.group(0)  # Leave unknown as-is

    try:
        # Match both {word} and {word.subword} patterns
        return re.sub(r'\{([\w.]+)\}', replace_match, text)
    except Exception as e:
        logger.debug(
            "Prompt template substitution failed, leaving unchanged",
            call_id=session.call_id,
            error=str(e),
        )
        return text
