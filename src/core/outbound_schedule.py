"""Shared normalization helpers for outbound campaign schedules."""

import re
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo


def normalize_outbound_daily_window(value: Any, default: str) -> Optional[str]:
    """Normalize legacy H:MM values while rejecting invalid clock times."""
    raw = str(value or default).strip()
    match = re.fullmatch(r"(\d{1,2}):([0-5]\d)", raw)
    if not match:
        return None
    hour = int(match.group(1))
    if hour > 23:
        return None
    return f"{hour:02d}:{match.group(2)}"


def _parse_utc(raw: Any) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _daily_contains(start_t: int, end_t: int, now_t: int) -> bool:
    # Same rule as the engine scheduler: equal values mean a 24-hour window,
    # the end minute is inclusive, and start > end crosses midnight.
    if start_t == end_t:
        return True
    if end_t > start_t:
        return start_t <= now_t <= end_t
    return now_t >= start_t or now_t <= end_t


def campaign_window_state(campaign: Dict[str, Any], now_utc: datetime) -> Dict[str, Any]:
    """Read-only view of a campaign's calling window at ``now_utc``.

    Mirrors ``Engine._outbound_campaign_in_window`` (run bounds plus a
    timezone-aware daily window) and adds the remaining open minutes and the
    next opening, for display only. Invalid schedule data reads as closed.
    """
    start_s = normalize_outbound_daily_window(campaign.get("daily_window_start_local"), "09:00")
    end_s = normalize_outbound_daily_window(campaign.get("daily_window_end_local"), "17:00")
    state: Dict[str, Any] = {
        "window": f"{start_s or '?'}–{end_s or '?'}",
        "in_window": False,
        "remaining_minutes": 0,
        "next_start_utc": None,
    }
    try:
        tz = ZoneInfo(str(campaign.get("timezone") or "UTC").strip() or "UTC")
        run_start = _parse_utc(campaign.get("run_start_at_utc"))
        run_end = _parse_utc(campaign.get("run_end_at_utc"))
    except Exception:
        return state
    if start_s is None or end_s is None or (run_start and run_end and run_start > run_end):
        return state
    now = now_utc.astimezone(timezone.utc)
    start_t = int(start_s[:2]) * 60 + int(start_s[3:])
    end_t = int(end_s[:2]) * 60 + int(end_s[3:])

    def minute_of(moment: datetime) -> int:
        local = moment.astimezone(tz)
        return local.hour * 60 + local.minute

    in_run = not (run_start and now < run_start) and not (run_end and now > run_end)
    if in_run and _daily_contains(start_t, end_t, minute_of(now)):
        now_t = minute_of(now)
        remaining: Optional[int] = None
        if start_t != end_t:
            remaining = (end_t - now_t) % 1440
        if run_end is not None:
            run_left = int((run_end - now).total_seconds() // 60)
            remaining = run_left if remaining is None else min(remaining, run_left)
        state.update(in_window=True, remaining_minutes=remaining)
        return state

    base = max(now, run_start) if run_start else now
    if _daily_contains(start_t, end_t, minute_of(base)):
        candidate: Optional[datetime] = base
    else:
        candidate = None
        local_base = base.astimezone(tz)
        for offset in range(0, 3):
            day = local_base.date() + timedelta(days=offset)
            opening = datetime.combine(day, dt_time(start_t // 60, start_t % 60), tz).astimezone(timezone.utc)
            if opening > base:
                candidate = opening
                break
    if candidate is not None and not (run_end and candidate > run_end):
        state["next_start_utc"] = candidate.isoformat()
    return state
