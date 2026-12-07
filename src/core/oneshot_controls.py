"""Transactional calling limits shared by Core admission and the Admin editor."""
from datetime import datetime
import re
import sqlite3
from zoneinfo import ZoneInfo

DEFAULT_DAILY_CAP = 5
DEFAULT_RING_SECONDS = 25
DEFAULT_CONNECTED_SECONDS = 180
BOUNDS = {"daily_cap": (1, 50), "ring_timeout_seconds": (5, 60), "connected_cap_seconds": (15, 600)}
SETUP_STEPS = ("Calling hours are not configured. 1. Open AVA Bot → Calling. "
               "2. Confirm the time zone and set calling hours. 3. Save, then request the call again.")


class CallingRefused(ValueError):
    pass


def number_key(number):
    from src.core.oneshot_content import normalize_number
    return normalize_number(number).lstrip("+")


def create_tables(db, *, timezone_name="UTC"):
    ZoneInfo(timezone_name)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_calling_settings'").fetchone():
        known = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"chat_calling_dnc", "chat_calling_caps", "chat_calling_usage"} <= known:
            raise CallingRefused("Calling controls are incomplete. Restore the calling control database before requesting a call.")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_calling_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), timezone TEXT NOT NULL,
        window_start TEXT, window_end TEXT, daily_cap INTEGER NOT NULL DEFAULT 5,
        ring_timeout_seconds INTEGER NOT NULL DEFAULT 25,
        connected_cap_seconds INTEGER NOT NULL DEFAULT 180, version INTEGER NOT NULL DEFAULT 1,
        outbound_agent_slug TEXT)""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(chat_calling_settings)")}
    if "outbound_agent_slug" not in columns:
        db.execute("ALTER TABLE chat_calling_settings ADD COLUMN outbound_agent_slug TEXT")
    db.execute("INSERT OR IGNORE INTO chat_calling_settings(id,timezone) VALUES(1,?)", (timezone_name,))
    db.execute("CREATE TABLE IF NOT EXISTS chat_calling_dnc(number TEXT PRIMARY KEY, added TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS chat_calling_caps(account_id TEXT PRIMARY KEY, daily_cap INTEGER NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_calling_usage(account_id TEXT NOT NULL,
        day TEXT NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(account_id,day))""")


def validate_settings(values):
    ZoneInfo(values["timezone"])
    for field, (minimum, maximum) in BOUNDS.items():
        if type(values[field]) is not int or not minimum <= values[field] <= maximum:
            raise ValueError(f"{field} must be between {minimum} and {maximum}.")
    start, end = values.get("window_start"), values.get("window_end")
    if start is None and end is None:
        return
    if any(not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) for value in (start, end)):
        raise ValueError("Choose both calling hours in HH:MM form.")
    if start == end:
        raise ValueError("Calling hours must have different start and end times.")


def read_in(db):
    row = db.execute("SELECT * FROM chat_calling_settings WHERE id=1").fetchone()
    if row is None:
        raise CallingRefused("Calling controls are unavailable. Open AVA Bot → Calling and refresh before requesting a call.")
    names = ("id", "timezone", "window_start", "window_end", "daily_cap", "ring_timeout_seconds", "connected_cap_seconds", "version", "outbound_agent_slug")
    values = dict(zip(names, row))
    validate_settings(values)
    return values


def check_in(db, account_id, number, now, *, expected_agent_slug=None):
    """Validate and charge admission inside the caller's existing write transaction.

    The caller must bind this charge to a unique attempt in that transaction.
    Rolling back the attempted admission rolls back its usage too.
    """
    try:
        if not db.in_transaction or not isinstance(account_id, str) or not account_id or not isinstance(now, datetime) or now.tzinfo is None:
            raise ValueError("Trusted account and aware clock required")
        key = number_key(number)
        config = read_in(db)
        if not config.get("outbound_agent_slug"):
            raise CallingRefused("No outbound agent is selected. 1. Open AVA Bot → Calling. 2. Select an eligible outbound agent. 3. Save, then request the call again.")
        if expected_agent_slug is not None and config["outbound_agent_slug"] != expected_agent_slug:
            raise CallingRefused("The selected outbound agent changed. Request a fresh call review.")
        if db.execute("SELECT 1 FROM chat_calling_dnc WHERE number=?", (key,)).fetchone():
            raise CallingRefused("This number is on the system do-not-call list. No call was placed.")
        if config["window_start"] is None or config["window_end"] is None:
            raise CallingRefused(SETUP_STEPS)
        local = now.astimezone(ZoneInfo(config["timezone"]))
        clock = local.strftime("%H:%M")
        start, end = config["window_start"], config["window_end"]
        allowed = start <= clock < end if start < end else clock >= start or clock < end
        if not allowed:
            raise CallingRefused("This request is outside configured calling hours. No call was placed.")
        override = db.execute("SELECT daily_cap FROM chat_calling_caps WHERE account_id=?", (account_id,)).fetchone()
        cap = override[0] if override else config["daily_cap"]
        if type(cap) is not int or not BOUNDS["daily_cap"][0] <= cap <= BOUNDS["daily_cap"][1]:
            raise ValueError("Invalid account limit")
        day = local.date().isoformat()
        usage = db.execute("SELECT used FROM chat_calling_usage WHERE account_id=? AND day=?", (account_id, day)).fetchone()
        used = usage[0] if usage else 0
        if type(used) is not int or used < 0:
            raise ValueError("Invalid usage")
        if used >= cap:
            raise CallingRefused("This account has reached its daily calling cap. No call was placed.")
        db.execute("""INSERT INTO chat_calling_usage VALUES(?,?,1)
            ON CONFLICT(account_id,day) DO UPDATE SET used=used+1""", (account_id, day))
        return {"number": number, "timezone": config["timezone"],
                "outbound_agent_slug": config["outbound_agent_slug"],
                "ring_timeout_seconds": config["ring_timeout_seconds"],
                "connected_cap_seconds": config["connected_cap_seconds"]}
    except CallingRefused:
        raise
    except (sqlite3.Error, ValueError, TypeError, KeyError):
        raise CallingRefused("Calling controls are unavailable. Open AVA Bot → Calling and refresh before requesting a call.") from None
