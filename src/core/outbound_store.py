"""
Outbound campaign dialer persistence (SQLite).

This module intentionally mirrors the Call History persistence style:
- SQLite WAL mode + busy_timeout
- Thread lock around short transactions
- Async facade via run_in_executor to avoid blocking the asyncio loop

MVP scope:
- Campaigns / leads / attempts tables
- Atomic lead leasing (transaction-based; no dependency on RETURNING support)
- Import helpers for Admin UI (skip_existing default)
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import sqlite3
import threading
import time
import unicodedata
import uuid
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import structlog

from .outbound_config import validate_voicemail_recording

logger = structlog.get_logger(__name__)

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore


# "Needs attention" (Call scheduling): failed leads, and leads the consent gate
# canceled. Expects alias ``l``. Keep in step with the B7 contract.
LEAD_ATTENTION_SQL = (
    "(l.state = 'failed' OR (l.state = 'canceled'"
    " AND l.last_outcome IN ('consent_denied','consent_timeout')))"
)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _as_str(value: Any) -> str:
    return "" if value is None else str(value)


def _normalize_agent_routing_method(value: Any, default: str = "ai_agent") -> str:
    method = _as_str(value).strip().lower()
    if method in {"ai_agent", "ai_context"}:
        return method
    return default


def _is_safe_legacy_agent_selector(value: str) -> bool:
    """Allow historical display-name selectors while rejecting control characters."""
    return (
        bool(value)
        and len(value) <= 200
        and not any(unicodedata.category(char) == "Cc" for char in value)
    )


def _safe_json_loads(raw: str) -> Dict[str, Any]:
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
        return {}
    except Exception:
        return {}


_NON_DIAL_CHAR_RE = re.compile(r"[^0-9+*#]+")


def _normalize_phone_number(raw: str) -> str:
    """
    Normalize a phone number for storage.

    Accepts common user formats:
      - +15551234567 (E.164)
      - 15551234567
      - 2765 (internal extension)
      - (555) 123-4567, 555-123-4567, etc.

    We store:
      - "+<digits>" when a leading '+' is present
      - "<digits>" otherwise
    """
    s = (raw or "").strip()
    if not s:
        raise ValueError("Missing phone_number")
    # Reject alphabets and unsafe characters early. We intentionally avoid enforcing E.164 or digit-length
    # rules because trunk routing/formatting varies internationally and by PBX configuration.
    #
    # Allowed (after stripping formatting): digits plus optional leading '+', and '*'/'#'
    # (useful for lab testing / feature codes).
    if re.search(r"[A-Za-z]", s):
        raise ValueError("Invalid phone_number (letters not allowed)")
    if re.search(r"[^0-9+*#() ./-]", s):
        raise ValueError("Invalid phone_number (contains unsupported characters)")
    s = _NON_DIAL_CHAR_RE.sub("", s)
    if not s:
        raise ValueError("Invalid phone_number (no dialable characters)")

    has_plus = s.startswith("+")
    core = s[1:] if has_plus else s
    if not core:
        raise ValueError("Invalid phone_number (missing digits)")
    if not re.fullmatch(r"[0-9*#]+", core):
        raise ValueError("Invalid phone_number (contains invalid characters)")
    if not re.search(r"[0-9]", core):
        raise ValueError("Invalid phone_number (must include at least one digit)")

    # Keep '+' only if it was leading; remove any other '+' via regex above.
    return f"+{core}" if has_plus else core


def _normalize_header_key(raw: str) -> str:
    return (raw or "").strip().lower().replace(" ", "_")


def _optional_timezone_or_error(raw: Optional[str]) -> Optional[str]:
    tz = (raw or "").strip()
    if not tz:
        return None
    return _validate_iana_timezone_name(tz)


def _validate_iana_timezone_name(tz_name: str) -> str:
    """
    Enforce IANA timezone names like 'America/Phoenix' (not 'Phoenix').
    """
    tz_name = (tz_name or "").strip()
    if not tz_name:
        raise ValueError("timezone is required")
    if tz_name.upper() == "UTC":
        return "UTC"
    if ZoneInfo is None:
        # Should not happen in our container images, but avoid hard failure.
        return tz_name
    try:
        ZoneInfo(tz_name)
    except Exception:
        raise ValueError(f"Invalid timezone '{tz_name}'. Use an IANA timezone like 'America/Phoenix' or 'UTC'.")
    return tz_name


@dataclass(frozen=True)
class ImportErrorRow:
    row_number: int
    phone_number: str
    error_reason: str


@dataclass(frozen=True)
class ImportWarningRow:
    row_number: int
    phone_number: str
    warning_reason: str


# Give schema migration up to three 10-second lock waits before disabling it.
_SCHEMA_INIT_ATTEMPTS = 3
_SCHEMA_INIT_BUSY_TIMEOUT_MS = 10_000
_SCHEMA_INIT_RETRY_DELAY_SECONDS = 0.1


class OutboundStore:
    _CREATE_TABLES_SQL = [
        """
        CREATE TABLE IF NOT EXISTS outbound_campaigns (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft', -- draft|running|paused|stopped|archived
            timezone TEXT NOT NULL DEFAULT 'UTC',
            run_start_at_utc TEXT,
            run_end_at_utc TEXT,
            daily_window_start_local TEXT NOT NULL DEFAULT '09:00',
            daily_window_end_local TEXT NOT NULL DEFAULT '17:00',
            max_concurrent INTEGER NOT NULL DEFAULT 1,
            min_interval_seconds_between_calls INTEGER NOT NULL DEFAULT 5,
            default_context TEXT NOT NULL DEFAULT 'default',
            agent_routing_method TEXT NOT NULL DEFAULT 'ai_agent',
            voicemail_drop_enabled INTEGER NOT NULL DEFAULT 1,
            voicemail_drop_mode TEXT NOT NULL DEFAULT 'upload', -- upload|tts
            voicemail_drop_text TEXT,
            voicemail_drop_media_uri TEXT,
            consent_enabled INTEGER NOT NULL DEFAULT 0,
            consent_media_uri TEXT,
            consent_timeout_seconds INTEGER NOT NULL DEFAULT 5,
            amd_options_json TEXT NOT NULL DEFAULT '{}',
            created_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_outbound_campaigns_status ON outbound_campaigns(status)",
        """
        CREATE TABLE IF NOT EXISTS outbound_leads (
            id TEXT PRIMARY KEY,
            campaign_id TEXT NOT NULL,
            name TEXT,
            phone_number TEXT NOT NULL,
            lead_timezone TEXT,
            context_override TEXT,
            agent_routing_method TEXT NOT NULL DEFAULT 'ai_agent',
            caller_id_override TEXT,
            custom_vars_json TEXT NOT NULL DEFAULT '{}',
            state TEXT NOT NULL DEFAULT 'pending', -- pending|leased|dialing|amd_pending|in_progress|completed|failed|canceled
            attempt_count INTEGER NOT NULL DEFAULT 0,
            last_outcome TEXT,
            last_attempt_at_utc TEXT,
            leased_until_utc TEXT,
            created_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            UNIQUE(campaign_id, phone_number)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_outbound_leads_campaign_state ON outbound_leads(campaign_id, state)",
        "CREATE INDEX IF NOT EXISTS idx_outbound_leads_campaign_phone ON outbound_leads(campaign_id, phone_number)",
        """
        CREATE TABLE IF NOT EXISTS outbound_attempts (
            id TEXT PRIMARY KEY,
            campaign_id TEXT NOT NULL,
            lead_id TEXT NOT NULL,
            started_at_utc TEXT NOT NULL,
            ended_at_utc TEXT,
            duration_seconds INTEGER,
            ari_channel_id TEXT,
            outcome TEXT,
            amd_status TEXT,
            amd_cause TEXT,
            consent_dtmf TEXT,
            consent_result TEXT,
            context TEXT,
            agent_routing_method TEXT,
            action_owner TEXT,
            provider TEXT,
            call_history_call_id TEXT,
            error_message TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_outbound_attempts_campaign_started ON outbound_attempts(campaign_id, started_at_utc)",
        "CREATE INDEX IF NOT EXISTS idx_outbound_attempts_lead_started ON outbound_attempts(lead_id, started_at_utc)",
    ]

    def __init__(self, db_path: Optional[str] = None):
        # Absolute default so the outbound tables land in the same file as call history
        # regardless of CWD (matches CallHistoryStore's default) — see MED-C1.
        self._db_path = db_path or os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db")
        self._configured_enabled = str(os.getenv("CALL_HISTORY_ENABLED", "true")).strip().lower() not in ("0", "false", "no")
        self._enabled = self._configured_enabled
        self._lock = threading.Lock()
        self._initialized = False

        if self._enabled:
            self._init_db()

    def _init_db(self) -> None:
        if self._initialized or not self._configured_enabled:
            return
        try:
            db_dir = os.path.dirname(self._db_path)
            if db_dir:
                Path(db_dir).mkdir(parents=True, exist_ok=True)
            with self._lock:
                if self._initialized:
                    return
                self._enabled = False
                for attempt in range(_SCHEMA_INIT_ATTEMPTS):
                    try:
                        conn = self._get_connection()
                        try:
                            conn.execute(f"PRAGMA busy_timeout={_SCHEMA_INIT_BUSY_TIMEOUT_MS}")
                            cur = conn.cursor()
                            for stmt in self._CREATE_TABLES_SQL:
                                cur.execute(stmt)
                            from .oneshot_jobs import create_tables as create_oneshot_jobs
                            create_oneshot_jobs(conn)
                            self._ensure_schema_sync(conn)
                            conn.commit()
                            self._initialized = True
                            self._enabled = True
                            logger.info("Outbound dialer tables initialized", db_path=self._db_path)
                            return
                        finally:
                            conn.close()
                    except sqlite3.OperationalError as exc:
                        locked = getattr(exc, "sqlite_errorcode", None) in {
                            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                        } or "locked" in str(exc).lower()
                        if not locked or attempt + 1 >= _SCHEMA_INIT_ATTEMPTS:
                            raise
                        time.sleep(_SCHEMA_INIT_RETRY_DELAY_SECONDS)
        except Exception as exc:
            logger.error("Failed to initialize outbound tables", error=str(exc), exc_info=True)
            # A newer cached retry may have succeeded while failure logging
            # yielded. Publish failure under the same readiness lock.
            with self._lock:
                if not self._initialized:
                    self._enabled = False

    def _ensure_schema_sync(self, conn: sqlite3.Connection) -> None:
        """
        Best-effort schema migrations for existing installs.

        SQLite has limited ALTER TABLE support; we add new columns when missing.
        """
        try:
            cur = conn.cursor()

            def _cols(table: str) -> set[str]:
                rows = cur.execute(f"PRAGMA table_info({table})").fetchall()
                return {str(r[1]) for r in rows}  # (cid, name, type, notnull, dflt_value, pk)

            # outbound_campaigns
            ccols = _cols("outbound_campaigns")
            if "voicemail_drop_enabled" not in ccols:
                cur.execute("ALTER TABLE outbound_campaigns ADD COLUMN voicemail_drop_enabled INTEGER NOT NULL DEFAULT 1")
            if "consent_enabled" not in ccols:
                cur.execute("ALTER TABLE outbound_campaigns ADD COLUMN consent_enabled INTEGER NOT NULL DEFAULT 0")
            if "consent_media_uri" not in ccols:
                cur.execute("ALTER TABLE outbound_campaigns ADD COLUMN consent_media_uri TEXT")
            if "consent_timeout_seconds" not in ccols:
                cur.execute("ALTER TABLE outbound_campaigns ADD COLUMN consent_timeout_seconds INTEGER NOT NULL DEFAULT 5")
            if "agent_routing_method" not in ccols:
                # Rows that predate AI_AGENT were authored as AI_CONTEXT selectors.
                cur.execute(
                    "ALTER TABLE outbound_campaigns ADD COLUMN agent_routing_method "
                    "TEXT NOT NULL DEFAULT 'ai_context'"
                )

            # outbound_leads
            lcols = _cols("outbound_leads")
            if "name" not in lcols:
                cur.execute("ALTER TABLE outbound_leads ADD COLUMN name TEXT")
            if "agent_routing_method" not in lcols:
                cur.execute(
                    "ALTER TABLE outbound_leads ADD COLUMN agent_routing_method "
                    "TEXT NOT NULL DEFAULT 'ai_context'"
                )

            # outbound_attempts
            acols = _cols("outbound_attempts")
            if "duration_seconds" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN duration_seconds INTEGER")
            if "consent_dtmf" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN consent_dtmf TEXT")
            if "consent_result" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN consent_result TEXT")
            if "context" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN context TEXT")
            if "agent_routing_method" not in acols:
                cur.execute("SAVEPOINT outbound_attempt_routing_snapshot")
                try:
                    cur.execute("ALTER TABLE outbound_attempts ADD COLUMN agent_routing_method TEXT")
                    if (
                        {"ended_at_utc", "lead_id", "campaign_id"}.issubset(acols)
                        and {"context_override", "campaign_id"}.issubset(lcols)
                    ):
                        # Backfill unfinished attempts from the routing in effect at
                        # migration time so later campaign edits cannot rebind them.
                        cur.execute(
                            """
                            UPDATE outbound_attempts
                            SET agent_routing_method = (
                                SELECT
                                    CASE
                                        WHEN LOWER(TRIM(COALESCE(
                                            CASE
                                                WHEN TRIM(COALESCE(l.context_override, '')) != ''
                                                THEN l.agent_routing_method
                                                ELSE c.agent_routing_method
                                            END,
                                            ''
                                        ))) IN ('ai_agent', 'ai_context')
                                        THEN LOWER(TRIM(
                                            CASE
                                                WHEN TRIM(COALESCE(l.context_override, '')) != ''
                                                THEN l.agent_routing_method
                                                ELSE c.agent_routing_method
                                            END
                                        ))
                                        ELSE 'ai_context'
                                    END
                                FROM outbound_leads l
                                JOIN outbound_campaigns c ON c.id = l.campaign_id
                                WHERE l.id = outbound_attempts.lead_id
                                  AND c.id = outbound_attempts.campaign_id
                                LIMIT 1
                            )
                            WHERE ended_at_utc IS NULL
                              AND agent_routing_method IS NULL
                            """
                        )
                except Exception:
                    cur.execute("ROLLBACK TO SAVEPOINT outbound_attempt_routing_snapshot")
                    cur.execute("RELEASE SAVEPOINT outbound_attempt_routing_snapshot")
                    raise
                else:
                    cur.execute("RELEASE SAVEPOINT outbound_attempt_routing_snapshot")
            if "action_owner" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN action_owner TEXT")
            if "provider" not in acols:
                cur.execute("ALTER TABLE outbound_attempts ADD COLUMN provider TEXT")
        except Exception:
            # The snapshot column is required by every new attempt INSERT.
            # Do not cache a ready store after its atomic migration rolled back.
            columns = {row[1] for row in conn.execute("PRAGMA table_info(outbound_attempts)")}
            if not {"agent_routing_method", "action_owner"}.issubset(columns):
                raise
            logger.debug("Outbound schema migration failed (non-fatal)", exc_info=True)

        # Build this only after legacy databases acquire action_owner. Let an
        # index failure reach the bounded initialization retry/readiness gate.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_outbound_attempts_action_owner_id "
            "ON outbound_attempts(id) WHERE action_owner IS NOT NULL"
        )

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    async def _run(self, fn):
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, fn)

    # ---------------------------------------------------------------------
    # Campaigns
    # ---------------------------------------------------------------------

    async def create_campaign(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled (CALL_HISTORY_ENABLED=false)")

        def _sync():
            now = _utcnow_iso()
            campaign_id = str(uuid.uuid4())
            name = _as_str(payload.get("name")).strip() or "Untitled Campaign"
            timezone_name = _validate_iana_timezone_name(_as_str(payload.get("timezone")).strip() or "UTC")
            daily_start = _as_str(payload.get("daily_window_start_local")).strip() or "09:00"
            daily_end = _as_str(payload.get("daily_window_end_local")).strip() or "17:00"
            max_concurrent = max(1, min(5, _as_int(payload.get("max_concurrent"), 1)))
            min_interval = max(0, _as_int(payload.get("min_interval_seconds_between_calls"), 5))
            default_context = _as_str(payload.get("default_context")).strip() or "default"
            agent_routing_method = _normalize_agent_routing_method(
                payload.get("agent_routing_method"), "ai_agent"
            )
            vm_enabled = 1 if bool(payload.get("voicemail_drop_enabled", True)) else 0
            vm_mode = _as_str(payload.get("voicemail_drop_mode")).strip() or "upload"
            vm_text = _as_str(payload.get("voicemail_drop_text")).strip() or None
            vm_uri = _as_str(payload.get("voicemail_drop_media_uri")).strip() or None
            consent_enabled = 1 if bool(payload.get("consent_enabled", False)) else 0
            consent_uri = _as_str(payload.get("consent_media_uri")).strip() or None
            consent_timeout = max(1, min(30, _as_int(payload.get("consent_timeout_seconds"), 5)))
            amd_opts = payload.get("amd_options") if isinstance(payload.get("amd_options"), dict) else {}

            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute(
                        """
                        INSERT INTO outbound_campaigns (
                            id, name, status, timezone, run_start_at_utc, run_end_at_utc,
                            daily_window_start_local, daily_window_end_local,
                            max_concurrent, min_interval_seconds_between_calls,
                            default_context, agent_routing_method,
                            voicemail_drop_enabled, voicemail_drop_mode, voicemail_drop_text,
                            voicemail_drop_media_uri,
                            consent_enabled, consent_media_uri, consent_timeout_seconds,
                            amd_options_json,
                            created_at_utc, updated_at_utc
                        ) VALUES (
                            ?, ?, ?, ?, ?, ?,
                            ?, ?,
                            ?, ?,
                            ?, ?,
                            ?, ?, ?,
                            ?,
                            ?, ?, ?,
                            ?,
                            ?, ?
                        )
                        """,
                        (
                            campaign_id,
                            name,
                            "draft",
                            timezone_name,
                            payload.get("run_start_at_utc"),
                            payload.get("run_end_at_utc"),
                            daily_start,
                            daily_end,
                            max_concurrent,
                            min_interval,
                            default_context,
                            agent_routing_method,
                            vm_enabled,
                            vm_mode,
                            vm_text,
                            vm_uri,
                            consent_enabled,
                            consent_uri,
                            consent_timeout,
                            json.dumps(amd_opts or {}),
                            now,
                            now,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
            return self.get_campaign_sync(campaign_id)

        return await self._run(_sync)

    def get_campaign_sync(self, campaign_id: str) -> Dict[str, Any]:
        with self._lock:
            conn = self._get_connection()
            try:
                row = conn.execute("SELECT * FROM outbound_campaigns WHERE id = ?", (campaign_id,)).fetchone()
                if not row:
                    raise KeyError("campaign not found")
                d = dict(row)
                d["amd_options"] = _safe_json_loads(str(d.get("amd_options_json") or "{}"))
                d.pop("amd_options_json", None)
                return d
            finally:
                conn.close()

    async def get_campaign(self, campaign_id: str) -> Dict[str, Any]:
        return await self._run(lambda: self.get_campaign_sync(campaign_id))

    async def list_campaigns(self, *, include_archived: bool = False) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []

        def _sync():
            clauses = []
            args: List[Any] = []
            if not include_archived:
                clauses.append("status != 'archived'")
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

            with self._lock:
                conn = self._get_connection()
                try:
                    rows = conn.execute(
                        f"SELECT * FROM outbound_campaigns {where} ORDER BY created_at_utc DESC",
                        args,
                    ).fetchall()
                    out: List[Dict[str, Any]] = []
                    for r in rows:
                        d = dict(r)
                        d["amd_options"] = _safe_json_loads(str(d.get("amd_options_json") or "{}"))
                        d.pop("amd_options_json", None)
                        out.append(d)
                    return out
                finally:
                    conn.close()

        return await self._run(_sync)

    async def list_running_campaigns(self) -> List[Dict[str, Any]]:
        """Return campaigns with status=running (lightweight filter for scheduler)."""
        campaigns = await self.list_campaigns(include_archived=False)
        return [c for c in campaigns if (str(c.get("status") or "").lower() == "running")]

    async def update_campaign(
        self, campaign_id: str, payload: Dict[str, Any], *,
        validate_retained_media: Optional[Callable[[sqlite3.Row], None]] = None,
    ) -> Dict[str, Any]:
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        def _sync():
            now = _utcnow_iso()
            allowed_fields = {
                "name",
                "timezone",
                "run_start_at_utc",
                "run_end_at_utc",
                "daily_window_start_local",
                "daily_window_end_local",
                "max_concurrent",
                "min_interval_seconds_between_calls",
                "default_context",
                "agent_routing_method",
                "voicemail_drop_enabled",
                "voicemail_drop_mode",
                "voicemail_drop_text",
                "voicemail_drop_media_uri",
                "consent_enabled",
                "consent_media_uri",
                "consent_timeout_seconds",
                "amd_options_json",
            }

            updates: Dict[str, Any] = {}
            for key in allowed_fields:
                if key in payload:
                    updates[key] = payload[key]
            if "amd_options" in payload and isinstance(payload.get("amd_options"), dict):
                updates["amd_options_json"] = json.dumps(payload.get("amd_options") or {})

            if "timezone" in updates:
                updates["timezone"] = _validate_iana_timezone_name(_as_str(updates.get("timezone")).strip() or "UTC")

            if "agent_routing_method" in updates:
                updates["agent_routing_method"] = _normalize_agent_routing_method(
                    updates.get("agent_routing_method"), "ai_agent"
                )

            if "max_concurrent" in updates:
                updates["max_concurrent"] = max(1, min(5, _as_int(updates.get("max_concurrent"), 1)))
            if "min_interval_seconds_between_calls" in updates:
                updates["min_interval_seconds_between_calls"] = max(
                    0, _as_int(updates.get("min_interval_seconds_between_calls"), 5)
                )
            if "voicemail_drop_enabled" in updates:
                updates["voicemail_drop_enabled"] = 1 if bool(updates.get("voicemail_drop_enabled")) else 0
            if "consent_enabled" in updates:
                updates["consent_enabled"] = 1 if bool(updates.get("consent_enabled")) else 0
            if "consent_timeout_seconds" in updates:
                updates["consent_timeout_seconds"] = max(1, min(30, _as_int(updates.get("consent_timeout_seconds"), 5)))

            with self._lock:
                conn = self._get_connection()
                try:
                    # Serialize read/validate/write across separate Admin/Engine
                    # store instances as well as threads. Start takes the same lock.
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute(
                        "SELECT * FROM outbound_campaigns WHERE id=?", (campaign_id,)
                    ).fetchone()
                    if current is None:
                        raise KeyError("campaign not found")
                    if validate_retained_media is not None:
                        validate_retained_media(current)
                    merged = {**dict(current), **updates}
                    if str(current["status"]).lower() == "running":
                        validate_voicemail_recording(merged)
                    if (
                        "default_context" in updates
                        and "agent_routing_method" not in updates
                    ):
                        if _as_str(updates["default_context"]).strip() != _as_str(
                            current["default_context"]
                        ).strip():
                            updates["agent_routing_method"] = "ai_agent"

                    updates["updated_at_utc"] = now
                    set_clause = ", ".join([f"{k} = ?" for k in updates.keys()])
                    values = list(updates.values()) + [campaign_id]
                    cur = conn.execute(
                        f"UPDATE outbound_campaigns SET {set_clause} WHERE id = ?",
                        values,
                    )
                    if cur.rowcount == 0:
                        raise KeyError("campaign not found")
                    conn.commit()
                finally:
                    conn.close()

            return self.get_campaign_sync(campaign_id)

        return await self._run(_sync)

    async def set_campaign_status(self, campaign_id: str, status: str, *, cancel_pending: bool = False) -> Dict[str, Any]:
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        status = (status or "").strip().lower()
        if status not in ("draft", "running", "paused", "stopped", "archived", "completed"):
            raise ValueError("invalid status")

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute(
                        "SELECT * FROM outbound_campaigns WHERE id=?", (campaign_id,)
                    ).fetchone()
                    if current is None:
                        raise KeyError("campaign not found")
                    if status == "running":
                        validate_voicemail_recording(dict(current))
                    cur = conn.execute(
                        "UPDATE outbound_campaigns SET status = ?, updated_at_utc = ? WHERE id = ?",
                        (status, now, campaign_id),
                    )
                    if cur.rowcount == 0:
                        raise KeyError("campaign not found")
                    if status == "stopped" and cancel_pending:
                        conn.execute(
                            """
                            UPDATE outbound_leads
                            SET state = 'canceled', updated_at_utc = ?
                            WHERE campaign_id = ? AND state = 'pending'
                            """,
                            (now, campaign_id),
                        )
                    conn.commit()
                finally:
                    conn.close()
            return self.get_campaign_sync(campaign_id)

        return await self._run(_sync)

    async def delete_campaign(self, campaign_id: str) -> None:
        """
        Permanently delete a campaign and all associated leads/attempts.

        This is intentionally destructive and cannot be undone.
        """
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        def _sync():
            campaign = self.get_campaign_sync(campaign_id)
            if str(campaign.get("status") or "").lower() == "running":
                raise ValueError("cannot delete a running campaign")

            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.cursor()
                    cur.execute("BEGIN IMMEDIATE")
                    cur.execute("DELETE FROM outbound_attempts WHERE campaign_id = ?", (campaign_id,))
                    cur.execute("DELETE FROM outbound_leads WHERE campaign_id = ?", (campaign_id,))
                    cur.execute("DELETE FROM outbound_campaigns WHERE id = ?", (campaign_id,))
                    if cur.rowcount == 0:
                        raise KeyError("campaign not found")
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    conn.close()

        return await self._run(_sync)

    async def clone_campaign(self, campaign_id: str) -> Dict[str, Any]:
        original = await self.get_campaign(campaign_id)
        payload = dict(original)
        payload.pop("id", None)
        payload.pop("created_at_utc", None)
        payload.pop("updated_at_utc", None)
        payload.pop("status", None)
        payload["name"] = f"{original.get('name') or 'Campaign'} (Copy)"
        return await self.create_campaign(payload)

    async def cleanup_stale_attempts_and_leads(
        self, *, stale_seconds: int = 120, exclude_attempt_ids: Optional[List[str]] = None,
    ) -> Dict[str, int]:
        """
        Best-effort cleanup for attempts/leads stuck due to restarts or pre-answer failures.

        - Finalizes outbound_attempts where ended_at_utc is NULL and started_at_utc is older than stale_seconds.
        - Marks associated leads as failed if they are stuck in dialing/leased/amd_pending/in_progress.
        """
        if not self._enabled:
            return {"attempts_closed": 0, "leads_failed": 0}

        excluded = set(exclude_attempt_ids or [])

        def _sync():
            now = _utcnow_iso()
            cutoff_dt = datetime.now(timezone.utc) - timedelta(seconds=max(10, int(stale_seconds or 120)))
            attempts_closed = 0
            leads_failed = 0
            leads_repaired = 0

            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    terminal_leads = conn.execute(
                        """
                        SELECT l.id AS lead_id, a.id AS attempt_id, a.outcome
                        FROM outbound_leads l JOIN outbound_attempts a ON a.lead_id=l.id
                        WHERE l.state IN ('dialing','amd_pending','in_progress')
                          AND l.leased_until_utc IS NULL
                          AND a.ended_at_utc IS NOT NULL
                          AND (l.last_attempt_at_utc=a.started_at_utc
                               OR (l.state IN ('amd_pending','in_progress')
                                   AND l.updated_at_utc<=a.ended_at_utc
                                   AND (l.last_attempt_at_utc IS NULL OR l.last_attempt_at_utc<=a.ended_at_utc)))
                          AND a.outcome IN ('voicemail_dropped','machine_detected','error','no_answer','busy','congestion','chanunavail','canceled')
                          AND a.rowid = (
                              SELECT latest.rowid FROM outbound_attempts latest
                              WHERE latest.lead_id=l.id
                              ORDER BY latest.started_at_utc DESC, latest.rowid DESC LIMIT 1
                          )
                        """
                    ).fetchall()
                    for terminal in terminal_leads:
                        if terminal["attempt_id"] in excluded:
                            continue
                        state = "completed" if terminal["outcome"] in ("voicemail_dropped", "machine_detected") else "failed"
                        cur = conn.execute(
                            "UPDATE outbound_leads SET state=?, last_outcome=?, leased_until_utc=NULL, updated_at_utc=? WHERE id=?",
                            (state, terminal["outcome"], now, terminal["lead_id"]),
                        )
                        leads_failed += int(cur.rowcount or 0) if state == "failed" else 0
                        leads_repaired += int(cur.rowcount or 0)
                    rows = conn.execute(
                        """
                        SELECT id, lead_id, started_at_utc, action_owner
                        FROM outbound_attempts
                        WHERE ended_at_utc IS NULL
                        """
                    ).fetchall()
                    for r in rows:
                        if r["action_owner"] is not None:
                            continue
                        if str(r["id"]) in excluded:
                            continue
                        started_raw = str(r["started_at_utc"] or "")
                        try:
                            started_dt = datetime.fromisoformat(started_raw.replace("Z", "+00:00"))
                            if started_dt.tzinfo is None:
                                started_dt = started_dt.replace(tzinfo=timezone.utc)
                        except Exception:
                            started_dt = datetime.fromtimestamp(0, tz=timezone.utc)
                        if started_dt >= cutoff_dt:
                            continue

                        attempt_id = str(r["id"])
                        lead_id = str(r["lead_id"])
                        conn.execute(
                            """
                            UPDATE outbound_attempts
                            SET ended_at_utc = ?, action_owner=NULL,
                                outcome = COALESCE(outcome, 'error'),
                                error_message = COALESCE(error_message, 'stale attempt cleanup (engine restart or pre-answer failure)')
                            WHERE id = ? AND ended_at_utc IS NULL AND action_owner IS NULL
                            """,
                            (now, attempt_id),
                        )
                        attempts_closed += 1

                        cur = conn.execute(
                            """
                            UPDATE outbound_leads
                            SET state='failed',
                                last_outcome=COALESCE(last_outcome, 'error'),
                                leased_until_utc=NULL,
                                updated_at_utc=?
                            WHERE id = ?
                              AND state IN ('dialing','leased','amd_pending','in_progress')
                              AND EXISTS (
                                SELECT 1 FROM outbound_attempts a
                                WHERE a.id=? AND a.lead_id=outbound_leads.id
                                  AND a.rowid=(SELECT rowid FROM outbound_attempts WHERE lead_id=outbound_leads.id ORDER BY started_at_utc DESC,rowid DESC LIMIT 1)
                                  AND (
                                    (outbound_leads.state='leased' AND outbound_leads.updated_at_utc<=a.started_at_utc)
                                    OR (outbound_leads.leased_until_utc IS NULL AND
                                        (outbound_leads.last_attempt_at_utc=a.started_at_utc
                                         OR (outbound_leads.state IN ('amd_pending','in_progress')
                                             AND outbound_leads.updated_at_utc<=a.ended_at_utc
                                             AND (outbound_leads.last_attempt_at_utc IS NULL OR outbound_leads.last_attempt_at_utc<=a.ended_at_utc))))
                                  )
                              )
                            """,
                            (now, lead_id, attempt_id),
                        )
                        leads_failed += int(cur.rowcount or 0)

                    conn.commit()
                finally:
                    conn.close()

            return {"attempts_closed": attempts_closed, "leads_failed": leads_failed, "leads_repaired": leads_repaired}

        return await self._run(_sync)

    # ---------------------------------------------------------------------
    # Leads
    # ---------------------------------------------------------------------

    async def lease_pending_leads(
        self,
        campaign_id: str,
        *,
        limit: int,
        lease_seconds: int = 60,
    ) -> List[Dict[str, Any]]:
        """
        Atomically lease up to N pending leads.

        Notes:
        - This avoids reliance on SQLite RETURNING to be compatible with older distros.
        - Leases expire via leased_until_utc; expired leased leads are eligible again.
        """
        if not self._enabled:
            return []

        def _sync():
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            lease_until = (now_dt + timedelta(seconds=max(1, int(lease_seconds or 60)))).isoformat()
            batch = max(0, min(200, int(limit or 0)))
            if batch <= 0:
                return []

            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.cursor()
                    cur.execute("BEGIN IMMEDIATE")
                    rows = cur.execute(
                        """
                        SELECT id
                        FROM outbound_leads
                        WHERE campaign_id = ?
                          AND (
                            state = 'pending'
                            OR (state = 'leased' AND leased_until_utc IS NOT NULL AND leased_until_utc < ?)
                          )
                        ORDER BY created_at_utc ASC
                        LIMIT ?
                        """,
                        (campaign_id, now, batch),
                    ).fetchall()
                    lead_ids = [str(r["id"]) for r in rows]
                    if not lead_ids:
                        conn.commit()
                        return []

                    placeholders = ",".join(["?"] * len(lead_ids))
                    cur.execute(
                        f"""
                        UPDATE outbound_leads
                        SET state = 'leased',
                            leased_until_utc = ?,
                            updated_at_utc = ?
                        WHERE id IN ({placeholders})
                        """,
                        [lease_until, now, *lead_ids],
                    )
                    conn.commit()

                    data_rows = conn.execute(
                        f"SELECT * FROM outbound_leads WHERE id IN ({placeholders})",
                        lead_ids,
                    ).fetchall()
                    by_id = {str(r["id"]): dict(r) for r in data_rows}
                    out: List[Dict[str, Any]] = []
                    for lead_id in lead_ids:
                        d = by_id.get(lead_id)
                        if not d:
                            continue
                        d["custom_vars"] = _safe_json_loads(str(d.get("custom_vars_json") or "{}"))
                        d.pop("custom_vars_json", None)
                        out.append(d)
                    return out
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    conn.close()

        return await self._run(_sync)

    async def mark_lead_dialing(self, lead_id: str, *, attempt_id: Optional[str] = None) -> bool:
        """Transition a lead from leased -> dialing and increment attempt_count."""
        if not self._enabled:
            return False

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    generation = now
                    if attempt_id:
                        attempt = conn.execute(
                            "SELECT started_at_utc FROM outbound_attempts WHERE id=? AND lead_id=? AND ended_at_utc IS NULL "
                            "AND rowid=(SELECT rowid FROM outbound_attempts WHERE lead_id=? ORDER BY started_at_utc DESC,rowid DESC LIMIT 1)",
                            (attempt_id, lead_id, lead_id),
                        ).fetchone()
                        if attempt is None:
                            return False
                        generation = attempt["started_at_utc"]
                    cur = conn.execute(
                        """
                        UPDATE outbound_leads
                        SET state='dialing',
                            attempt_count=attempt_count+1,
                            last_attempt_at_utc=?,
                            leased_until_utc=NULL,
                            updated_at_utc=?
                        WHERE id=? AND state='leased'
                        """,
                        (generation, now, lead_id),
                    )
                    conn.commit()
                    return cur.rowcount > 0
                finally:
                    conn.close()

        return await self._run(_sync)

    async def admit_human_attempt(
        self, lead_id: str, attempt_id: str, *, action_owner: Optional[str] = None, channel_id: Optional[str] = None,
    ) -> str:
        return await self._claim_attempt_action(lead_id, attempt_id, action_owner, channel_id, human=True)

    async def claim_machine_attempt(self, lead_id: str, attempt_id: str, action_owner: str, *, channel_id: str) -> str:
        return await self._claim_attempt_action(lead_id, attempt_id, action_owner, channel_id, human=False)

    async def _claim_attempt_action(
        self, lead_id: str, attempt_id: str, action_owner: Optional[str], channel_id: Optional[str], *, human: bool,
    ) -> str:
        """Commit one current-generation action before releasing the DB lock."""
        if not self._enabled:
            raise RuntimeError("OutboundStore unavailable for action admission")
        if action_owner is not None and not re.fullmatch(r"[0-9a-f]{32}:[0-9a-f]{32}", action_owner):
            raise ValueError("Invalid outbound action owner")

        if action_owner and not str(channel_id or "").strip():
            raise ValueError("Outbound action requires its actual channel")
        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        """
                        SELECT l.state, l.leased_until_utc, l.last_attempt_at_utc,
                               a.started_at_utc, a.ended_at_utc, a.action_owner,
                               a.id AS attempt_id,
                               (SELECT latest.id FROM outbound_attempts latest
                                WHERE latest.lead_id=l.id
                                ORDER BY latest.started_at_utc DESC, latest.rowid DESC LIMIT 1) AS latest_attempt_id
                        FROM outbound_leads l
                        LEFT JOIN outbound_attempts a ON a.id=? AND a.lead_id=l.id AND a.campaign_id=l.campaign_id
                        WHERE l.id=?
                        """, (attempt_id, lead_id),
                    ).fetchone()
                    if (row is None or row["attempt_id"] != attempt_id
                            or row["latest_attempt_id"] != attempt_id or row["ended_at_utc"] is not None
                            or row["last_attempt_at_utc"] != row["started_at_utc"]):
                        return "retired"
                    prior_owner = row["action_owner"]
                    if prior_owner:
                        # Another boot may still be live on a peer Engine. Never take over.
                        return "busy"
                    if row["state"] == "canceled":
                        return "canceled"
                    allowed = {"dialing", "amd_pending", "in_progress"} if human else {"dialing", "amd_pending"}
                    if row["state"] not in allowed or row["leased_until_utc"] is not None:
                        return "retired"
                    if action_owner:
                        changed = conn.execute(
                            "UPDATE outbound_attempts SET action_owner=?, ari_channel_id=? WHERE id=? AND ended_at_utc IS NULL AND action_owner IS NULL",
                            (action_owner, channel_id, attempt_id),
                        )
                        if changed.rowcount != 1:
                            return "retired"
                    if human:
                        conn.execute(
                            "UPDATE outbound_leads SET state='in_progress', last_outcome='answered_human', leased_until_utc=NULL, updated_at_utc=? WHERE id=?",
                            (_utcnow_iso(), lead_id),
                        )
                    conn.commit()
                    return "admitted" if human else "claimed"
                finally:
                    conn.close()
        return await self._run(_sync)

    async def release_attempt_action(self, attempt_id: str, action_owner: str) -> None:
        if not self._enabled:
            raise RuntimeError("OutboundStore unavailable for action release")
        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("UPDATE outbound_attempts SET action_owner=NULL WHERE id=? AND action_owner=?", (attempt_id, action_owner))
                    conn.commit()
                finally:
                    conn.close()
        await self._run(_sync)

    async def list_attempt_action_owners(
        self, *, limit: int = 100, after_attempt_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self._enabled:
            raise RuntimeError("OutboundStore unavailable for action recovery")
        page_limit = max(1, min(100, int(limit)))
        cursor = str(after_attempt_id or "")
        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    return [dict(row) for row in conn.execute(
                        "SELECT id AS attempt_id, ari_channel_id AS channel_id, action_owner "
                        "FROM outbound_attempts WHERE action_owner IS NOT NULL AND id>? "
                        "ORDER BY id ASC LIMIT ?", (cursor, page_limit),
                    )]
                finally:
                    conn.close()
        return await self._run(_sync)


    async def set_lead_state(
        self,
        lead_id: str,
        *,
        state: str,
        last_outcome: Optional[str] = None,
        only_if_active: bool = False,
        expected_attempt_id: Optional[str] = None,
    ) -> None:
        if not self._enabled:
            return

        state = (state or "").strip().lower()
        allowed = {
            "pending",
            "leased",
            "dialing",
            "amd_pending",
            "in_progress",
            "completed",
            "failed",
            "canceled",
        }
        if state not in allowed:
            raise ValueError("invalid lead state")

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute(
                        """
                        UPDATE outbound_leads
                        SET state=?,
                            last_outcome=COALESCE(?, last_outcome),
                            leased_until_utc=NULL,
                            updated_at_utc=?
                        WHERE id=?
                        """ + (" AND state IN ('dialing','amd_pending','in_progress') AND leased_until_utc IS NULL" if only_if_active else "") + (
                            """
                            AND EXISTS (
                                SELECT 1 FROM outbound_attempts a
                                WHERE a.id=? AND a.lead_id=outbound_leads.id AND a.outcome=? AND a.ended_at_utc IS NOT NULL
                                  AND a.rowid=(SELECT rowid FROM outbound_attempts WHERE lead_id=outbound_leads.id ORDER BY started_at_utc DESC,rowid DESC LIMIT 1)
                                  AND (
                                    outbound_leads.last_attempt_at_utc=a.started_at_utc
                                    OR (outbound_leads.state IN ('amd_pending','in_progress')
                                        AND outbound_leads.updated_at_utc<=a.ended_at_utc
                                        AND (outbound_leads.last_attempt_at_utc IS NULL OR outbound_leads.last_attempt_at_utc<=a.ended_at_utc))
                                  )
                            )
                            """ if expected_attempt_id is not None else ""
                        ),
                        (state, last_outcome, now, lead_id, *([expected_attempt_id, last_outcome] if expected_attempt_id is not None else [])),
                    )
                    conn.commit()
                finally:
                    conn.close()

        await self._run(_sync)

    async def import_leads_csv(
        self,
        campaign_id: str,
        csv_bytes: bytes,
        *,
        skip_existing: bool = True,
        max_error_rows: int = 20,
        known_agents: Optional[List[str]] = None,
        known_contexts: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Import leads for a campaign.

        Expected columns:
          - name (optional; stored on lead and used for caller_name in outbound greeting)
          - phone_number (required)
          - custom_vars (optional JSON)
          - agent (optional; preferred Agent slug)
          - context (deprecated compatibility alias for agent)
          - timezone (optional)
          - caller_id (optional; stored but MVP uses extension identity)
        """
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        def _sync():
            now = _utcnow_iso()
            accepted = 0
            rejected = 0
            duplicates = 0
            errors: List[ImportErrorRow] = []
            warnings: List[ImportWarningRow] = []
            warning_total = 0

            # CSV decode
            text = (csv_bytes or b"").decode("utf-8-sig", errors="replace")
            reader = csv.DictReader(io.StringIO(text))
            if not reader.fieldnames:
                raise ValueError("CSV missing header row")

            normalized_to_raw: Dict[str, str] = {}
            for h in (reader.fieldnames or []):
                if not h:
                    continue
                normalized = _normalize_header_key(h)
                if normalized:
                    normalized_to_raw[normalized] = h

            phone_key = (
                normalized_to_raw.get("phone_number")
                or normalized_to_raw.get("phone")
                or normalized_to_raw.get("number")
            )
            if not phone_key:
                raise ValueError("CSV must include 'phone_number' column")

            custom_vars_key = normalized_to_raw.get("custom_vars")
            agent_key = normalized_to_raw.get("agent") or normalized_to_raw.get("agent_slug")
            legacy_context_key = normalized_to_raw.get("context")
            tz_key = normalized_to_raw.get("timezone")
            caller_id_key = normalized_to_raw.get("caller_id")
            name_key = normalized_to_raw.get("name")

            with self._lock:
                conn = self._get_connection()
                try:
                    # Campaign defaults (applied when CSV field is missing/blank/invalid)
                    camp = conn.execute(
                        "SELECT timezone, default_context, agent_routing_method "
                        "FROM outbound_campaigns WHERE id=?",
                        (campaign_id,),
                    ).fetchone()
                    if not camp:
                        raise KeyError("Campaign not found")

                    campaign_timezone_raw = _as_str(camp["timezone"]).strip()
                    campaign_default_context_raw = _as_str(camp["default_context"]).strip()
                    campaign_routing_method = _normalize_agent_routing_method(
                        camp["agent_routing_method"], "ai_context"
                    )

                    try:
                        campaign_timezone = _validate_iana_timezone_name(campaign_timezone_raw or "UTC")
                    except Exception:
                        campaign_timezone = "UTC"

                    campaign_default_context = campaign_default_context_raw or "default"
                    default_selector_valid = (
                        bool(
                            re.match(
                                r"^[a-zA-Z0-9_.-]{1,64}$",
                                campaign_default_context,
                            )
                        )
                        if campaign_routing_method == "ai_agent"
                        else _is_safe_legacy_agent_selector(campaign_default_context)
                    )
                    if not default_selector_valid:
                        campaign_default_context = "default"

                    known_agent_slugs: Optional[set[str]] = None
                    known_legacy_contexts: Optional[set[str]] = None
                    if known_agents is not None:
                        known_agent_slugs = {
                            str(x).strip() for x in known_agents if str(x).strip()
                        }
                    legacy_validation_values = (
                        known_contexts if known_contexts is not None else known_agents
                    )
                    if legacy_validation_values is not None:
                        known_legacy_contexts = {
                            str(x).strip()
                            for x in legacy_validation_values
                            if str(x).strip()
                        }

                    for idx, row in enumerate(reader, start=2):  # header is row 1
                        raw_phone = _as_str((row or {}).get(phone_key)).strip()
                        try:
                            phone = _normalize_phone_number(raw_phone)
                        except Exception as exc:
                            rejected += 1
                            if len(errors) < max_error_rows:
                                errors.append(ImportErrorRow(idx, (raw_phone or ""), str(exc)))
                            continue

                        custom_vars_raw = _as_str((row or {}).get(custom_vars_key)).strip() if custom_vars_key else ""
                        if custom_vars_raw:
                            try:
                                custom_vars = json.loads(custom_vars_raw)
                                if not isinstance(custom_vars, dict):
                                    raise ValueError("custom_vars must be a JSON object")
                            except Exception as exc:
                                rejected += 1
                                if len(errors) < max_error_rows:
                                    errors.append(ImportErrorRow(idx, phone, f"Invalid custom_vars JSON: {exc}"))
                                continue
                        else:
                            custom_vars = {}

                        # Agent (stored in the legacy context_override column for DB/API compatibility):
                        # - Missing/blank => campaign default_context
                        # - Invalid/unknown => warn + overwrite to campaign default_context
                        agent_raw = _as_str((row or {}).get(agent_key)).strip() if agent_key else ""
                        legacy_context_raw = (
                            _as_str((row or {}).get(legacy_context_key)).strip()
                            if legacy_context_key
                            else ""
                        )
                        context_raw = agent_raw or legacy_context_raw
                        context_candidate = context_raw.strip()
                        context_routing_method = campaign_routing_method
                        if not context_candidate:
                            context_override = campaign_default_context
                        else:
                            candidate_valid = (
                                bool(
                                    re.match(
                                        r"^[a-zA-Z0-9_.-]{1,64}$",
                                        context_candidate,
                                    )
                                )
                                if agent_raw
                                else _is_safe_legacy_agent_selector(context_candidate)
                            )
                            if not candidate_valid:
                                warning_total += 1
                                if len(warnings) < max_error_rows:
                                    warnings.append(
                                        ImportWarningRow(
                                            idx,
                                            phone,
                                            f"Invalid Agent selector '{context_candidate}' (overwritten with campaign default '{campaign_default_context}')",
                                        )
                                    )
                                context_override = campaign_default_context
                            elif (
                                agent_raw
                                and known_agent_slugs is not None
                                and context_candidate not in known_agent_slugs
                            ):
                                warning_total += 1
                                if len(warnings) < max_error_rows:
                                    warnings.append(
                                        ImportWarningRow(
                                            idx,
                                            phone,
                                            f"Unknown Agent slug '{context_candidate}' "
                                            f"(overwritten with campaign default "
                                            f"'{campaign_default_context}')",
                                        )
                                    )
                                context_override = campaign_default_context
                            elif (
                                not agent_raw
                                and known_legacy_contexts is not None
                                and context_candidate not in known_legacy_contexts
                            ):
                                warning_total += 1
                                if len(warnings) < max_error_rows:
                                    warnings.append(
                                        ImportWarningRow(
                                            idx,
                                            phone,
                                            f"Unknown legacy Agent selector "
                                            f"'{context_candidate}' (overwritten with "
                                            f"campaign default '{campaign_default_context}')",
                                        )
                                    )
                                context_override = campaign_default_context
                            else:
                                context_override = context_candidate
                                context_routing_method = "ai_agent" if agent_raw else "ai_context"

                        # Timezone:
                        # - Missing/blank => campaign timezone
                        # - Invalid IANA tz => warn + overwrite to campaign timezone
                        tz_override_raw = _as_str((row or {}).get(tz_key)).strip() if tz_key else ""
                        tz_candidate = (tz_override_raw or "").strip()
                        if not tz_candidate:
                            tz_override = campaign_timezone
                        else:
                            try:
                                tz_override = _validate_iana_timezone_name(tz_candidate)
                            except Exception:
                                warning_total += 1
                                if len(warnings) < max_error_rows:
                                    warnings.append(
                                        ImportWarningRow(
                                            idx,
                                            phone,
                                            f"Invalid timezone '{tz_candidate}' (overwritten with campaign timezone '{campaign_timezone}')",
                                        )
                                    )
                                tz_override = campaign_timezone

                        caller_id_override = _as_str((row or {}).get(caller_id_key)).strip() if caller_id_key else ""
                        caller_id_override = caller_id_override or None
                        lead_name = _as_str((row or {}).get(name_key)).strip() if name_key else ""
                        lead_name = lead_name or None

                        lead_id = str(uuid.uuid4())
                        try:
                            conn.execute(
                                """
                                INSERT INTO outbound_leads (
                                    id, campaign_id, name, phone_number,
                                    lead_timezone, context_override, agent_routing_method,
                                    caller_id_override,
                                    custom_vars_json, state,
                                    attempt_count, created_at_utc, updated_at_utc
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                                """,
                                (
                                    lead_id,
                                    campaign_id,
                                    lead_name,
                                    phone,
                                    tz_override,
                                    context_override,
                                    context_routing_method,
                                    caller_id_override,
                                    json.dumps(custom_vars or {}),
                                    now,
                                    now,
                                ),
                            )
                            accepted += 1
                        except sqlite3.IntegrityError:
                            duplicates += 1
                            if skip_existing:
                                continue
                            # update_existing (optional)
                            conn.execute(
                                """
                                UPDATE outbound_leads
                                SET name = COALESCE(?, name),
                                    lead_timezone = COALESCE(?, lead_timezone),
                                    context_override = COALESCE(?, context_override),
                                    agent_routing_method = ?,
                                    caller_id_override = COALESCE(?, caller_id_override),
                                    custom_vars_json = ?,
                                    updated_at_utc = ?
                                WHERE campaign_id = ? AND phone_number = ?
                                """,
                                (
                                    lead_name,
                                    tz_override,
                                    context_override,
                                    context_routing_method,
                                    caller_id_override,
                                    json.dumps(custom_vars or {}),
                                    now,
                                    campaign_id,
                                    phone,
                                ),
                            )
                    conn.commit()
                finally:
                    conn.close()

            error_csv_value = ""
            if errors:
                error_csv = io.StringIO()
                w = csv.writer(error_csv)
                w.writerow(["row_number", "phone_number", "error_reason"])
                for e in errors:
                    w.writerow([e.row_number, e.phone_number, e.error_reason])
                error_csv_value = error_csv.getvalue()

            return {
                "accepted": accepted,
                "rejected": rejected,
                "duplicates": duplicates,
                "errors": [e.__dict__ for e in errors],
                "error_csv": error_csv_value,
                "error_csv_truncated": rejected > len(errors),
                "warnings": [w.__dict__ for w in warnings],
                "warnings_truncated": warning_total > len(warnings),
            }

        return await self._run(_sync)

    async def list_leads(
        self,
        campaign_id: str,
        *,
        page: int = 1,
        page_size: int = 50,
        state: Optional[Union[str, Sequence[str]]] = None,
        q: Optional[str] = None,
        last_outcome: Optional[Sequence[str]] = None,
        attention: bool = False,
    ) -> Dict[str, Any]:
        if not self._enabled:
            return {"leads": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}

        def _sync():
            page_i = max(1, int(page or 1))
            size_i = max(1, min(200, int(page_size or 50)))
            offset = (page_i - 1) * size_i

            clauses = ["l.campaign_id = ?"]
            args: List[Any] = [campaign_id]

            states = [state] if isinstance(state, str) else [str(v) for v in (state or []) if v]
            if states:
                clauses.append(f"l.state IN ({','.join('?' * len(states))})")
                args.extend(states)
            outcomes = [str(v) for v in (last_outcome or []) if v]
            if outcomes:
                clauses.append(f"l.last_outcome IN ({','.join('?' * len(outcomes))})")
                args.extend(outcomes)
            if attention:
                clauses.append(LEAD_ATTENTION_SQL)
            if q:
                clauses.append("(l.phone_number LIKE ? OR COALESCE(l.name,'') LIKE ?)")
                args.append(f"%{q}%")
                args.append(f"%{q}%")

            where = " AND ".join(clauses)
            with self._lock:
                conn = self._get_connection()
                try:
                    total = conn.execute(
                        f"SELECT COUNT(*) AS c FROM outbound_leads l WHERE {where}",
                        args,
                    ).fetchone()["c"]
                    rows = conn.execute(
                        f"""
                        SELECT
                            l.*,
                            a.started_at_utc AS last_started_at_utc,
                            a.ended_at_utc AS last_ended_at_utc,
                            a.duration_seconds AS last_duration_seconds,
                            a.outcome AS last_outcome_attempt,
                            a.amd_status AS last_amd_status,
                            a.amd_cause AS last_amd_cause,
                            a.consent_dtmf AS last_consent_dtmf,
                            a.consent_result AS last_consent_result,
                            a.context AS last_context,
                            a.provider AS last_provider,
                            a.call_history_call_id AS last_call_history_call_id,
                            a.error_message AS last_error_message
                        FROM outbound_leads l
                        LEFT JOIN outbound_attempts a
                          ON a.id = (
                            SELECT id
                            FROM outbound_attempts
                            WHERE lead_id = l.id
                            ORDER BY started_at_utc DESC
                            LIMIT 1
                          )
                        WHERE {where}
                        ORDER BY l.created_at_utc DESC
                        LIMIT ? OFFSET ?
                        """,
                        args + [size_i, offset],
                    ).fetchall()
                    out = []
                    for r in rows:
                        d = dict(r)
                        d["custom_vars"] = _safe_json_loads(str(d.get("custom_vars_json") or "{}"))
                        d.pop("custom_vars_json", None)
                        out.append(d)
                    total_pages = (total + size_i - 1) // size_i
                    return {"leads": out, "total": total, "page": page_i, "page_size": size_i, "total_pages": total_pages}
                finally:
                    conn.close()

        return await self._run(_sync)

    async def cancel_lead(self, lead_id: str) -> bool:
        if not self._enabled:
            return False

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.execute(
                        """
                        UPDATE outbound_leads
                        SET state='canceled', updated_at_utc=?
                        WHERE id=? AND state IN ('pending','leased','dialing','amd_pending')
                          AND NOT EXISTS (
                              SELECT 1 FROM outbound_attempts a
                              WHERE a.lead_id=outbound_leads.id AND a.ended_at_utc IS NULL AND a.action_owner IS NOT NULL
                                AND a.rowid=(SELECT rowid FROM outbound_attempts WHERE lead_id=outbound_leads.id ORDER BY started_at_utc DESC,rowid DESC LIMIT 1)
                          )
                        """,
                        (now, lead_id),
                    )
                    conn.commit()
                    return cur.rowcount > 0
                finally:
                    conn.close()

        return await self._run(_sync)

    async def ignore_lead(self, lead_id: str) -> bool:
        """
        Mark a lead as ignored (state=canceled). Reversible via recycle.

        This is the operator-facing "Ignore" action in the Scheduling UI.
        """
        if not self._enabled:
            return False

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.execute(
                        """
                        UPDATE outbound_leads
                        SET state='canceled',
                            leased_until_utc=NULL,
                            updated_at_utc=?
                        WHERE id=? AND state NOT IN ('in_progress','amd_pending')
                          AND NOT EXISTS (
                              SELECT 1 FROM outbound_attempts a
                              WHERE a.lead_id=outbound_leads.id AND a.ended_at_utc IS NULL
                                AND a.action_owner IS NOT NULL
                          )
                        """,
                        (now, lead_id),
                    )
                    conn.commit()
                    return cur.rowcount > 0
                finally:
                    conn.close()

        return await self._run(_sync)

    async def recycle_lead(self, lead_id: str, *, mode: str = "redial") -> bool:
        """
        Re-queue a lead by moving it back to 'pending'.

        MVP policy:
        - Allowed from canceled/failed/completed (manual retry only; no automatic retries in v1).
        - attempt_count is preserved; attempts table remains the audit trail.
        """
        if not self._enabled:
            return False

        def _sync():
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    claimed = conn.execute(
                        "SELECT 1 FROM outbound_attempts WHERE lead_id=? "
                        "AND ended_at_utc IS NULL AND action_owner IS NOT NULL LIMIT 1",
                        (lead_id,),
                    ).fetchone()
                    if claimed is not None:
                        return False
                    m = (mode or "redial").strip().lower()
                    if m == "reset":
                        # Reset completely: delete attempts and reset lead counters/state.
                        conn.execute("DELETE FROM outbound_attempts WHERE lead_id = ?", (lead_id,))
                        cur = conn.execute(
                            """
                            UPDATE outbound_leads
                            SET state='pending',
                                attempt_count=0,
                                last_outcome=NULL,
                                last_attempt_at_utc=NULL,
                                leased_until_utc=NULL,
                                updated_at_utc=?
                            WHERE id=?
                            """,
                            (now, lead_id),
                        )
                    else:
                        # Re-dial: keep attempts/history; requeue lead.
                        cur = conn.execute(
                            """
                            UPDATE outbound_leads
                            SET state='pending',
                                last_outcome=NULL,
                                leased_until_utc=NULL,
                                updated_at_utc=?
                            WHERE id=?
                            """,
                            (now, lead_id),
                        )
                    conn.commit()
                    return cur.rowcount > 0
                finally:
                    conn.close()

        return await self._run(_sync)

    async def delete_lead(self, lead_id: str) -> None:
        """
        Hard delete a lead and all its attempts.

        The API layer should block this while a campaign is running.
        """
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    row = conn.execute(
                        "SELECT campaign_id FROM outbound_leads WHERE id=?",
                        (lead_id,),
                    ).fetchone()
                    if not row:
                        raise KeyError("lead not found")
                    campaign_id = str(row["campaign_id"])
                    camp = conn.execute(
                        "SELECT status FROM outbound_campaigns WHERE id=?",
                        (campaign_id,),
                    ).fetchone()
                    if camp and str(camp["status"] or "").strip().lower() == "running":
                        raise ValueError("Pause/stop the campaign before deleting leads")

                    conn.execute("DELETE FROM outbound_attempts WHERE lead_id=?", (lead_id,))
                    conn.execute("DELETE FROM outbound_leads WHERE id=?", (lead_id,))
                    conn.commit()
                finally:
                    conn.close()

        await self._run(_sync)

    async def campaign_stats(self, campaign_id: str) -> Dict[str, Any]:
        if not self._enabled:
            return {}

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    lead_rows = conn.execute(
                        "SELECT state, COUNT(*) AS c FROM outbound_leads WHERE campaign_id=? GROUP BY state",
                        (campaign_id,),
                    ).fetchall()
                    attempt_rows = conn.execute(
                        "SELECT outcome, COUNT(*) AS c FROM outbound_attempts WHERE campaign_id=? GROUP BY outcome",
                        (campaign_id,),
                    ).fetchall()
                    return {
                        "lead_states": {str(r["state"]): int(r["c"]) for r in lead_rows},
                        "attempt_outcomes": {str(r["outcome"]): int(r["c"]) for r in attempt_rows if r["outcome"] is not None},
                    }
                finally:
                    conn.close()

        return await self._run(_sync)

    async def scheduling_counts(
        self,
        days: Sequence[Tuple[str, str, str]],
        *,
        since_utc: str,
    ) -> Dict[str, Any]:
        """Read-only aggregates for the Call scheduling summaries.

        ``days`` holds ``(campaign_id, day_start_utc, day_end_utc)`` so each
        campaign's "today" uses its own timezone day; results are summed.
        """
        result: Dict[str, Any] = {"lead_groups": [], "today_outcomes": {}, "recent_attempts": 0,
                                  "last_started_at_utc": None}
        if not self._enabled or not days:
            return result

        def _sync():
            ids = [day[0] for day in days]
            marks = ",".join("?" * len(ids))
            with self._lock:
                conn = self._get_connection()
                try:
                    result["lead_groups"] = [
                        (str(r["state"]), r["last_outcome"], int(r["c"]))
                        for r in conn.execute(
                            f"SELECT state, last_outcome, COUNT(*) AS c FROM outbound_leads"
                            f" WHERE campaign_id IN ({marks}) GROUP BY state, last_outcome",
                            ids,
                        ).fetchall()
                    ]
                    today: Dict[str, int] = {}
                    for campaign_id, day_start, day_end in days:
                        for r in conn.execute(
                            "SELECT outcome, COUNT(*) AS c FROM outbound_attempts"
                            " WHERE campaign_id=? AND started_at_utc>=? AND started_at_utc<? GROUP BY outcome",
                            (campaign_id, day_start, day_end),
                        ).fetchall():
                            key = str(r["outcome"] or "")
                            today[key] = today.get(key, 0) + int(r["c"])
                    result["today_outcomes"] = today
                    recent = conn.execute(
                        f"SELECT COUNT(*) AS c FROM outbound_attempts"
                        f" WHERE campaign_id IN ({marks}) AND started_at_utc>=?",
                        [*ids, since_utc],
                    ).fetchone()
                    result["recent_attempts"] = int(recent["c"] or 0)
                    last = conn.execute(
                        f"SELECT MAX(started_at_utc) AS last FROM outbound_attempts WHERE campaign_id IN ({marks})",
                        ids,
                    ).fetchone()
                    result["last_started_at_utc"] = last["last"]
                    return result
                finally:
                    conn.close()

        return await self._run(_sync)

    # ---------------------------------------------------------------------
    # Attempts
    # ---------------------------------------------------------------------

    async def list_attempts(
        self,
        campaign_id: str,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> Dict[str, Any]:
        if not self._enabled:
            return {"attempts": [], "total": 0, "page": page, "page_size": page_size, "total_pages": 0}

        def _sync():
            page_i = max(1, int(page or 1))
            size_i = max(1, min(200, int(page_size or 50)))
            offset = (page_i - 1) * size_i

            with self._lock:
                conn = self._get_connection()
                try:
                    total = conn.execute(
                        "SELECT COUNT(*) AS c FROM outbound_attempts WHERE campaign_id=?",
                        (campaign_id,),
                    ).fetchone()["c"]
                    rows = conn.execute(
                        """
                        SELECT a.*, l.phone_number, l.name
                        FROM outbound_attempts a
                        LEFT JOIN outbound_leads l ON l.id = a.lead_id
                        WHERE a.campaign_id=?
                        ORDER BY a.started_at_utc DESC
                        LIMIT ? OFFSET ?
                        """,
                        (campaign_id, size_i, offset),
                    ).fetchall()
                    out = [dict(r) for r in rows]
                    total_pages = (total + size_i - 1) // size_i
                    return {"attempts": out, "total": total, "page": page_i, "page_size": size_i, "total_pages": total_pages}
                finally:
                    conn.close()

        return await self._run(_sync)

    async def create_attempt(
        self,
        campaign_id: str,
        lead_id: str,
        *,
        context: Optional[str] = None,
        provider: Optional[str] = None,
        routing_method: Optional[str] = None,
    ) -> str:
        if not self._enabled:
            raise RuntimeError("OutboundStore disabled")

        explicit_routing_method = (
            _normalize_agent_routing_method(routing_method)
            if _as_str(routing_method).strip()
            else None
        )

        def _sync():
            attempt_id = str(uuid.uuid4())
            now = _utcnow_iso()
            with self._lock:
                conn = self._get_connection()
                try:
                    snapshot_routing_method = explicit_routing_method
                    if snapshot_routing_method is None:
                        routing_row = conn.execute(
                            """
                            SELECT
                                l.context_override AS lead_context_override,
                                l.agent_routing_method AS lead_agent_routing_method,
                                c.agent_routing_method AS campaign_agent_routing_method
                            FROM outbound_leads l
                            JOIN outbound_campaigns c ON c.id = l.campaign_id
                            WHERE l.id = ? AND c.id = ?
                            LIMIT 1
                            """,
                            (lead_id, campaign_id),
                        ).fetchone()
                        if routing_row is not None:
                            lead_override = _as_str(
                                routing_row["lead_context_override"]
                            ).strip()
                            raw_method = (
                                routing_row["lead_agent_routing_method"]
                                if lead_override
                                else routing_row["campaign_agent_routing_method"]
                            )
                            snapshot_routing_method = _normalize_agent_routing_method(
                                raw_method, "ai_context"
                            )
                    conn.execute(
                        """
                        INSERT INTO outbound_attempts (
                            id, campaign_id, lead_id, started_at_utc, context, agent_routing_method, provider
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            attempt_id,
                            campaign_id,
                            lead_id,
                            now,
                            context,
                            snapshot_routing_method,
                            provider,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
            return attempt_id

        return await self._run(_sync)

    async def get_active_attempt_runtime_context(
        self,
        attempt_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Recover authoritative lead context for an unfinished attempt."""
        if not self._enabled or not str(attempt_id or "").strip():
            return None

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    row = conn.execute(
                        """
                        SELECT
                            a.id AS attempt_id,
                            a.started_at_utc, a.action_owner,
                            a.campaign_id,
                            a.lead_id,
                            a.context,
                            a.agent_routing_method AS attempt_agent_routing_method,
                            a.provider,
                            a.ari_channel_id AS channel_id,
                            a.amd_status, a.amd_cause,
                            l.phone_number,
                            l.name AS lead_name,
                            l.custom_vars_json
                        FROM outbound_attempts a
                        JOIN outbound_leads l ON l.id = a.lead_id
                        JOIN outbound_campaigns c ON c.id = a.campaign_id
                        WHERE a.id = ?
                          AND a.ended_at_utc IS NULL
                        LIMIT 1
                        """,
                        (str(attempt_id).strip(),),
                    ).fetchone()
                    if row is None:
                        return None
                    result = dict(row)
                    try:
                        started = datetime.fromisoformat(str(result.pop("started_at_utc")).replace("Z", "+00:00"))
                        if started.tzinfo is None:
                            started = started.replace(tzinfo=timezone.utc)
                        result["created_at_ts"] = started.timestamp()
                    except (TypeError, ValueError):
                        result["created_at_ts"] = 0.0
                    raw_custom_vars = str(
                        result.pop("custom_vars_json", "{}") or "{}"
                    )
                    try:
                        custom_vars = json.loads(raw_custom_vars)
                        if not isinstance(custom_vars, dict):
                            raise ValueError("custom_vars must be a JSON object")
                    except (TypeError, ValueError):
                        custom_vars = {}
                        result["custom_vars_valid"] = False
                    else:
                        result["custom_vars_valid"] = True
                    result["custom_vars"] = custom_vars
                    attempt_routing_method = (
                        _as_str(result.pop("attempt_agent_routing_method", None))
                        .strip()
                        .lower()
                    )
                    if attempt_routing_method in {"ai_agent", "ai_context"}:
                        result["routing_method"] = attempt_routing_method
                        result["routing_snapshot_missing"] = False
                    else:
                        result["routing_method"] = None
                        result["routing_snapshot_missing"] = True
                    return result
                finally:
                    conn.close()

        return await self._run(_sync)

    async def set_attempt_channel(self, attempt_id: str, channel_id: str) -> bool:
        if not self._enabled:
            return False

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    changed = conn.execute(
                        "UPDATE outbound_attempts SET ari_channel_id=? WHERE id=? AND action_owner IS NULL AND ended_at_utc IS NULL",
                        (channel_id, attempt_id),
                    )
                    conn.commit()
                    return changed.rowcount == 1
                finally:
                    conn.close()

        return await self._run(_sync)

    async def set_attempt_gate_result(
        self,
        attempt_id: str,
        *,
        amd_status: Optional[str] = None,
        amd_cause: Optional[str] = None,
        consent_dtmf: Optional[str] = None,
        consent_result: Optional[str] = None,
        context: Optional[str] = None,
        provider: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        """
        Persist mid-call classification data (AMD + consent) without finalizing the attempt.

        Used so the UI can display last AMD/DTMF while a call is still in progress.
        """
        if not self._enabled:
            return

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    conn.execute(
                        """
                        UPDATE outbound_attempts
                        SET amd_status=COALESCE(?, amd_status),
                            amd_cause=COALESCE(?, amd_cause),
                            consent_dtmf=COALESCE(?, consent_dtmf),
                            consent_result=COALESCE(?, consent_result),
                            context=COALESCE(?, context),
                            provider=COALESCE(?, provider),
                            error_message=COALESCE(?, error_message)
                        WHERE id=? AND ended_at_utc IS NULL
                        """,
                        (
                            amd_status,
                            amd_cause,
                            consent_dtmf,
                            consent_result,
                            context,
                            provider,
                            error_message,
                            attempt_id,
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()

        await self._run(_sync)

    async def finish_attempt(
        self,
        attempt_id: str,
        *,
        outcome: str,
        amd_status: Optional[str] = None,
        amd_cause: Optional[str] = None,
        consent_dtmf: Optional[str] = None,
        consent_result: Optional[str] = None,
        context: Optional[str] = None,
        provider: Optional[str] = None,
        call_history_call_id: Optional[str] = None,
        error_message: Optional[str] = None,
        only_if_unfinished: bool = False,
        expected_action_owner: Optional[str] = None,
        expected_action_channel: Optional[str] = None,
    ) -> str:
        if not self._enabled:
            raise RuntimeError("OutboundStore unavailable for terminal persistence")

        def _sync():
            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            with self._lock:
                conn = self._get_connection()
                try:
                    # Best-effort duration in seconds.
                    duration_seconds = None
                    try:
                        row = conn.execute(
                            "SELECT started_at_utc FROM outbound_attempts WHERE id=?",
                            (attempt_id,),
                        ).fetchone()
                        if row and row["started_at_utc"]:
                            started = datetime.fromisoformat(str(row["started_at_utc"]))
                            if started.tzinfo is None:
                                started = started.replace(tzinfo=timezone.utc)
                            duration_seconds = max(0, int((now_dt - started).total_seconds()))
                    except Exception:
                        duration_seconds = None
                    changed = conn.execute(
                        """
                        UPDATE outbound_attempts
                        SET ended_at_utc=?, action_owner=NULL,
                            duration_seconds=COALESCE(?, duration_seconds),
                            outcome=?,
                            amd_status=?,
                            amd_cause=?,
                            consent_dtmf=COALESCE(?, consent_dtmf),
                            consent_result=COALESCE(?, consent_result),
                            context=COALESCE(?, context),
                            provider=COALESCE(?, provider),
                            call_history_call_id=?,
                            error_message=?
                        WHERE id=?
                        """ + (" AND ended_at_utc IS NULL" if only_if_unfinished else "")
                        + (" AND action_owner=?" if expected_action_owner is not None else " AND action_owner IS NULL")
                        + (" AND ari_channel_id=?" if expected_action_channel is not None else ""),
                        (
                            now,
                            duration_seconds,
                            outcome,
                            amd_status,
                            amd_cause,
                            consent_dtmf,
                            consent_result,
                            context,
                            provider,
                            call_history_call_id,
                            error_message,
                            attempt_id,
                            *([expected_action_owner] if expected_action_owner is not None else []),
                            *([expected_action_channel] if expected_action_channel is not None else []),
                        ),
                    )
                    if changed.rowcount == 1:
                        conn.commit()
                        return "committed"
                    prior = conn.execute("SELECT * FROM outbound_attempts WHERE id=?", (attempt_id,)).fetchone()
                    if prior is None:
                        return "missing"
                    if ((prior["action_owner"] is not None and prior["action_owner"] != expected_action_owner)
                            or (expected_action_channel is not None and prior["ari_channel_id"] != expected_action_channel)):
                        return "not_owner"
                    if prior["ended_at_utc"] is None:
                        return "not_owner"
                    same = all(prior[field] == value for field, value in {
                        "outcome": outcome, "amd_status": amd_status, "amd_cause": amd_cause,
                        "call_history_call_id": call_history_call_id, "error_message": error_message,
                    }.items()) and all(value is None or prior[field] == value for field, value in {
                        "consent_dtmf": consent_dtmf, "consent_result": consent_result,
                        "context": context, "provider": provider,
                    }.items())
                    if prior["action_owner"] == expected_action_owner and expected_action_owner is not None:
                        conn.execute("UPDATE outbound_attempts SET action_owner=NULL WHERE id=? AND action_owner=? AND ended_at_utc IS NOT NULL", (attempt_id, expected_action_owner))
                    conn.commit()
                    return "already_committed" if same else "terminal_conflict"
                finally:
                    conn.close()

        return await self._run(_sync)


_outbound_store: Optional[OutboundStore] = None
_outbound_store_creation_lock = threading.Lock()


def get_outbound_store() -> OutboundStore:
    global _outbound_store
    # Admin worker lookups may enter concurrently on the first request. Publish
    # one constructed owner; cached retries retain their own readiness lock.
    with _outbound_store_creation_lock:
        if _outbound_store is None:
            _outbound_store = OutboundStore()
            return _outbound_store
        store = _outbound_store
    if store._configured_enabled and not store._initialized:
        store._init_db()
    return store
