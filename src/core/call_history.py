"""
Call History persistence layer.

Stores call records in SQLite for historical analysis and debugging.
"""

import asyncio
import json
import logging
import math
import os
import sqlite3
import statistics
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple, Union

from src.core import activity_history, call_feed_events, callback_requests, export_outbox, transfer_followups
from src.core.export_outbox import enqueue_export

logger = logging.getLogger(__name__)

DEFAULT_EXTERNAL_ACTIVITY_MAX_ROWS = 5000


# Stage events whose gaps time the modular pipeline stages (speech recognised, first reply token, first audio).
STAGE_TIMING_EVENTS = ("caller_frame_first_received", "user_transcript_first_final", "model_output_first",
                       "reply_audio_first_sent")


def ordinary_call_predicate(db):
    """SQL condition for customer-call statistics, including pre-routing histories."""
    columns = db.execute("PRAGMA table_info(call_records)")
    return "routing_method IS NOT 'system_phone'" if any(row[1] == "routing_method" for row in columns) else "1"


def _utc_stamp(raw):
    try:
        parsed = datetime.fromisoformat(raw)
        parsed = parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat(timespec="microseconds")
    except (TypeError, ValueError, OverflowError):
        return None


def _history_json(value, fallback):
    """Encode optional evidence without stringifying private runtime objects."""
    try:
        return json.dumps(value, allow_nan=False)
    except Exception:
        pass

    active = set()

    def clean(item, depth):
        if depth >= 64:
            return None
        if item is None or isinstance(item, (str, bool, int)):
            return item
        if isinstance(item, float):
            return item if math.isfinite(item) else None
        if not isinstance(item, (dict, list, tuple)) or id(item) in active:
            return None
        active.add(id(item))
        try:
            if isinstance(item, dict):
                return {key: clean(child, depth + 1) for key, child in item.items()
                        if key is None or isinstance(key, (str, bool, int))
                        or isinstance(key, float) and math.isfinite(key)}
            return [clean(child, depth + 1) for child in item]
        finally:
            active.remove(id(item))

    try:
        safe = clean(value, 0)
        return json.dumps(safe if safe is not None else fallback, allow_nan=False)
    except Exception:
        # Even a custom container or oversized integer cannot discard the call.
        return json.dumps(fallback)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    """Backfill the nullable call history columns on pre-versioning installations."""
    cur = conn.cursor()
    existing = {str(r[1]) for r in cur.execute("PRAGMA table_info(call_records)").fetchall()}
    if "pre_call_tool_calls" not in existing:
        cur.execute("ALTER TABLE call_records ADD COLUMN pre_call_tool_calls TEXT")
    if "post_call_tool_calls" not in existing:
        cur.execute("ALTER TABLE call_records ADD COLUMN post_call_tool_calls TEXT")
    if "routing_method" not in existing:
        cur.execute("ALTER TABLE call_records ADD COLUMN routing_method TEXT")
    if "voice" not in existing:
        cur.execute("ALTER TABLE call_records ADD COLUMN voice TEXT")
    if "voice_source" not in existing:
        cur.execute("ALTER TABLE call_records ADD COLUMN voice_source TEXT")
    additive_columns = {
        "called_number": "TEXT",
        "external_platform": "TEXT",
        "external_call_id": "TEXT",
        "external_direction": "TEXT",
        "external_disposition": "TEXT",
        "external_metadata": "TEXT",
        "call_metadata": "TEXT",
        "call_metadata_updates": "TEXT",
        "diagnostics_snapshot": "TEXT",
    }
    for name, sql_type in additive_columns.items():
        if name not in existing:
            cur.execute(f"ALTER TABLE call_records ADD COLUMN {name} {sql_type}")


MAX_CALL_TURNS = 200


def _migrate_v2(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS call_turns (
            call_id TEXT NOT NULL, turn_index INTEGER NOT NULL, total_ms REAL NOT NULL,
            stt_ms REAL, llm_ms REAL, tts_ms REAL, stack TEXT NOT NULL,
            PRIMARY KEY (call_id, turn_index)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_call_turns_stack ON call_turns(stack)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_call_records_call_id ON call_records(call_id)")
    # Older schemas do not guarantee uniqueness of call_id. Prune after the
    # last matching parent, including when an older process handles retention.
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS prune_call_turns AFTER DELETE ON call_records
        WHEN NOT EXISTS (SELECT 1 FROM call_records WHERE call_id = OLD.call_id)
        BEGIN
            DELETE FROM call_turns WHERE call_id = OLD.call_id;
        END
    """)


def _migrate_v3(conn: sqlite3.Connection) -> None:
    if "record_version" not in {row[1] for row in conn.execute("PRAGMA table_info(call_records)")}:
        conn.execute("ALTER TABLE call_records ADD COLUMN record_version INTEGER NOT NULL DEFAULT 1")


# This expression is shared with the read-only after-call subscription query.
# Excluding SQLite's special "now" token keeps the maintained index deterministic.
CALL_END_SECOND = ("CASE WHEN end_time GLOB '[0-9][0-9][0-9][0-9]-*' "
                   "THEN CAST(strftime('%s', end_time) AS INTEGER) END")


def _migrate_v7(conn: sqlite3.Connection) -> None:
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_call_records_end_second ON call_records({CALL_END_SECOND})")


def _migrate_v8(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS call_notes (
            id TEXT PRIMARY KEY,
            record_id TEXT NOT NULL REFERENCES call_records(id) ON DELETE CASCADE,
            author_id TEXT NOT NULL, author_name TEXT NOT NULL, text TEXT NOT NULL,
            follow_up INTEGER NOT NULL, done INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL,
            request_key TEXT UNIQUE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_call_notes_record ON call_notes(record_id, created_at, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_call_notes_open ON call_notes(record_id) WHERE follow_up=1 AND done=0")
    # A supported older writer may prune a parent with foreign key enforcement disabled.
    conn.execute("""CREATE TRIGGER IF NOT EXISTS prune_call_notes AFTER DELETE ON call_records BEGIN
        DELETE FROM call_notes WHERE record_id=OLD.id;
    END""")


def _migrate_v10(conn: sqlite3.Connection) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(call_notes)")}
    if "kind" not in columns:
        conn.execute("ALTER TABLE call_notes ADD COLUMN kind TEXT NOT NULL DEFAULT 'note' "
                     "CHECK(kind IN ('note','follow_up','call_back'))")
    if "origin" not in columns:
        conn.execute("ALTER TABLE call_notes ADD COLUMN origin TEXT NOT NULL DEFAULT 'operator' "
                     "CHECK(origin IN ('operator','agent'))")
    for column in ("callback_number", "due_at"):
        if column not in columns:
            conn.execute(f"ALTER TABLE call_notes ADD COLUMN {column} TEXT")

    conn.execute("UPDATE call_notes SET kind='follow_up' WHERE follow_up=1 AND kind='note'")
    # Older writers supply only follow_up. Keep typed reads coherent during rollback and upgrade.
    for event, suffix in (("INSERT", "insert"), ("UPDATE OF follow_up", "update")):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS call_notes_legacy_{suffix} AFTER {event} ON call_notes
            WHEN (NEW.follow_up=0 AND NEW.kind!='note') OR (NEW.follow_up=1 AND NEW.kind='note')
            BEGIN
              UPDATE call_notes SET kind=CASE WHEN NEW.follow_up=1 THEN 'follow_up' ELSE 'note' END,
                                    callback_number=NULL, due_at=NULL WHERE id=NEW.id;
            END""")


def _migrate_v11(conn: sqlite3.Connection) -> None:
    if "request_fingerprint" not in {row[1] for row in conn.execute("PRAGMA table_info(call_notes)")}:
        conn.execute("ALTER TABLE call_notes ADD COLUMN request_fingerprint TEXT")


def _migrate_v12(conn: sqlite3.Connection) -> None:
    # Existing completed rows have no reliable author or completion time.
    columns = {row[1] for row in conn.execute("PRAGMA table_info(call_notes)")}
    for column in ("done_by", "done_by_id", "done_at"):
        if column not in columns:
            conn.execute(f"ALTER TABLE call_notes ADD COLUMN {column} TEXT")
    # Older clients can reopen an item during a rollback. Do not let the next
    # completion inherit the previous operator and time.
    conn.execute("""CREATE TRIGGER IF NOT EXISTS clear_reopened_note_completion
        AFTER UPDATE OF done ON call_notes WHEN NEW.done=0 AND OLD.done=1
        BEGIN
          UPDATE call_notes SET done_by=NULL, done_by_id=NULL, done_at=NULL WHERE id=NEW.id;
        END""")


MIGRATIONS: list[tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migrate_v1), (2, _migrate_v2), (3, _migrate_v3), (4, export_outbox.migrate_export),
    (5, export_outbox.migrate_source_tracking), (6, export_outbox.migrate_delivery_state),
    (7, _migrate_v7), (8, _migrate_v8),
    (9, call_feed_events.migrate), (10, _migrate_v10), (11, _migrate_v11), (12, _migrate_v12), (13, callback_requests.migrate),
    (14, activity_history.migrate), (15, transfer_followups.migrate),
]


def current_schema_version(conn: sqlite3.Connection) -> int:
    """Return zero for an unversioned call history database."""
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if table is None:
        return 0
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]


@lru_cache(maxsize=128)
def _warn_newer_schema(db_path: str, version: int, latest: int) -> None:
    logger.warning(
        "Call history database %s has a newer schema version (%s) than supported (%s); continuing",
        db_path, version, latest,
    )


@lru_cache(maxsize=128)
def _warn_optional_migration(db_path: str, error_type: str) -> None:
    logger.warning(
        "Call history migration failed (%s) for %s. Recording with available columns until restart.",
        error_type, db_path,
    )


def _calendly_path_present_or_unknown(path: Path) -> bool:
    """Treat an unreadable footprint path as requiring conservative tracking."""
    try:
        return path.is_file()
    except OSError:
        return True


def _calendly_erasure_tracking_required() -> bool:
    """Return whether adapter footprints require erasure for new history.

    A stock installation must not accumulate provider-specific cleanup work for
    an integration it never configured. The marker preserves a prior Calendly
    footprint after disconnect and while the journal is temporarily unavailable.
    Pre-upgrade history also retains an independent per-record obligation.
    """
    try:
        journal = Path(os.getenv("CALENDLY_DB_PATH") or "/app/data/operator/calendly.db")
        credential = Path(
            os.getenv("CALENDLY_TOKEN_PATH") or "/app/project/secrets/calendly-default-token.json"
        )
        footprint = journal.with_name(journal.name + ".configured")
        return any(
            _calendly_path_present_or_unknown(path)
            for path in (journal, credential, footprint)
        )
    except ValueError as exc:
        # Invalid path state must not roll back a durable History deletion.
        logger.warning("Calendly footprint unavailable (%s); erasure tracking retained", type(exc).__name__)
        return True


@dataclass
class CallRecord:
    """Persisted call record for history and analytics."""
    
    # Core identifiers
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    call_id: str = ""
    caller_number: Optional[str] = None
    caller_name: Optional[str] = None
    called_number: Optional[str] = None
    
    # Timing
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    duration_seconds: float = 0.0
    
    # Configuration
    provider_name: str = "unknown"
    pipeline_name: Optional[str] = None
    pipeline_components: Dict[str, str] = field(default_factory=dict)
    context_name: Optional[str] = None
    routing_method: Optional[str] = None  # 'ai_agent' | 'ai_context' | 'default' | None
    voice: Optional[str] = None  # Resolved session voice (None = provider default decided)
    voice_source: Optional[str] = None  # 'override' | 'agent' | 'provider-default' | None

    # Conversation
    conversation_history: List[Dict[str, Any]] = field(default_factory=list)
    
    # Outcome
    outcome: str = "completed"  # completed | transferred | error | abandoned | no_input_timeout
    transfer_destination: Optional[str] = None
    error_message: Optional[str] = None

    # External dialer lifecycle (additive; null for ordinary AAVA calls).
    external_platform: Optional[str] = None
    external_call_id: Optional[str] = None
    external_direction: Optional[str] = None
    external_disposition: Optional[str] = None
    external_metadata: Dict[str, Any] = field(default_factory=dict)

    # Operator-selected enrichment only. Kept separate from external_metadata,
    # which is owned by VICIdial/external dialer lifecycle integration.
    call_metadata: Dict[str, str] = field(default_factory=dict)
    call_metadata_updates: List[Dict[str, Any]] = field(default_factory=list)
    
    # Tool executions (debugging)
    # tool_calls = append-only terminal in-call tool results. Entries retain
    # legacy fields and include stable tool_call_id/status/target_id metadata.
    # pre_call_tool_calls = pre-call enrichment tool execution metadata (lookup tools).
    # post_call_tool_calls = post-call webhook/notification execution metadata (fire-and-forget).
    # All three share the same per-entry shape (see ToolCallEntry typedef in admin_ui frontend).
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    pre_call_tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    post_call_tool_calls: List[Dict[str, Any]] = field(default_factory=list)

    # Latency metrics (debugging)
    avg_turn_latency_ms: float = 0.0
    max_turn_latency_ms: float = 0.0
    total_turns: int = 0
    
    # Audio stats (debugging)
    caller_audio_format: str = "ulaw"
    codec_alignment_ok: bool = True
    barge_in_count: int = 0
    diagnostics_snapshot: Dict[str, Any] = field(default_factory=dict)
    
    # Metadata
    created_at: Optional[datetime] = field(default_factory=lambda: datetime.now(timezone.utc))
    record_version: int = 1

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization."""
        data = asdict(self)
        # Convert datetime objects to ISO strings
        for key in ['start_time', 'end_time', 'created_at']:
            if data[key] is not None:
                data[key] = data[key].isoformat() if isinstance(data[key], datetime) else data[key]
        return data
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CallRecord":
        """Create CallRecord from dictionary."""
        # Parse datetime strings back to datetime objects
        for key in ['start_time', 'end_time', 'created_at']:
            if data.get(key) and isinstance(data[key], str):
                try:
                    data[key] = datetime.fromisoformat(data[key])
                except ValueError:
                    data[key] = None
        
        # Parse JSON strings for complex fields
        _list_fields = [
            'conversation_history', 'tool_calls', 'pre_call_tool_calls',
            'post_call_tool_calls', 'call_metadata_updates',
        ]
        for key in ['pipeline_components', 'external_metadata', 'call_metadata', 'diagnostics_snapshot', *_list_fields]:
            if data.get(key) and isinstance(data[key], str):
                try:
                    data[key] = json.loads(data[key])
                except json.JSONDecodeError:
                    data[key] = [] if key in _list_fields else {}
            elif data.get(key) is None:
                # NULL columns on pre-migration rows must retain their declared
                # collection type instead of overriding dataclass defaults with None.
                data[key] = [] if key in _list_fields else {}
        if not isinstance(data.get('call_metadata'), dict):
            data['call_metadata'] = {}
        if not isinstance(data.get('call_metadata_updates'), list):
            data['call_metadata_updates'] = []
        
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


class CallHistoryStore:
    """SQLite-based call history storage."""

    @staticmethod
    def _escape_like(value: str) -> str:
        """Escape special characters for use in a SQL LIKE pattern with ESCAPE '\\'."""
        return (
            value
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )

    @staticmethod
    def _transcript_matches(history: Optional[bytes], needle: str) -> bool:
        """SQL function: does any turn's content contain the casefolded needle?

        The column is JSON that stores non-ASCII text as \\uXXXX escapes, and
        SQLite's LOWER() folds ASCII only, so match against the decoded text.
        """
        try:
            turns = json.loads(history or "[]")
        except (TypeError, ValueError, RecursionError):
            return False
        if not isinstance(turns, list):
            return False
        return any(
            isinstance(turn, dict)
            and isinstance(turn.get("content"), str)
            and needle in turn["content"].casefold()
            for turn in turns
        )

    @staticmethod
    def _split_values(value: Union[str, Iterable[str], None]) -> List[str]:
        """Normalize a single value, a comma-separated string, or a list into distinct values."""
        if value is None:
            return []
        items = value.split(",") if isinstance(value, str) else list(value)
        values: List[str] = []
        for item in items:
            item = str(item).strip()
            if item and item not in values:
                values.append(item)
        return values

    def _build_filter_conditions(
        self,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        caller_number: Optional[str] = None,
        caller_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        pipeline_name: Optional[str] = None,
        context_name: Optional[str] = None,
        outcome: Union[str, Iterable[str], None] = None,
        exclude_outcome: Union[str, Iterable[str], None] = None,
        has_tool_calls: Optional[bool] = None,
        min_duration: Optional[float] = None,
        max_duration: Optional[float] = None,
        transcript_search: Optional[str] = None,
        call_metadata_key: Optional[str] = None,
        call_metadata_value: Optional[str] = None,
        normalize_time: bool = False,
    ) -> Tuple[List[str], List[Any]]:
        """Build the WHERE conditions shared by list(), count() and get_stats().

        ``outcome`` keeps only the given outcomes and ``exclude_outcome`` drops
        them; both accept one value, a comma-separated string or a list.
        Records without an outcome are kept by ``exclude_outcome``.
        """
        conditions: List[str] = []
        params: List[Any] = []

        if normalize_time:
            # Local-date fences can use the start-time index. Check the smaller
            # candidate set at microsecond precision across historical UTC offsets.
            for bound, comparison, padding in ((start_date, ">=", -1), (end_date, "<=", 2)):
                if bound is None:
                    continue
                utc = bound.astimezone(timezone.utc) if bound.tzinfo else bound.replace(tzinfo=timezone.utc)
                if 1 < utc.year < 9999:
                    fence = (utc + timedelta(days=padding)).date().isoformat()
                    conditions.append("start_time >= ?" if padding < 0 else "start_time < ?")
                    params.append(fence)
                conditions.append(f"call_utc(start_time) {comparison} ?")
                params.append(utc.isoformat(timespec="microseconds"))
        else:
            if start_date:
                conditions.append("start_time >= ?")
                params.append(start_date.isoformat())
            if end_date:
                conditions.append("start_time <= ?")
                params.append(end_date.isoformat())
        if caller_number:
            conditions.append("caller_number LIKE ?")
            params.append(f"%{caller_number}%")
        if caller_name:
            conditions.append("caller_name LIKE ?")
            params.append(f"%{caller_name}%")
        if provider_name:
            # LOW-CH3: case-insensitive match so mixed-case legacy rows
            # bucket together with normalized writes.
            conditions.append("LOWER(provider_name) = ?")
            params.append(provider_name.lower())
        if pipeline_name:
            conditions.append("pipeline_name = ?")
            params.append(pipeline_name)
        if context_name:
            conditions.append("context_name = ?")
            params.append(context_name)
        outcomes = self._split_values(outcome)
        if outcomes:
            conditions.append(f"outcome IN ({', '.join('?' for _ in outcomes)})")
            params.extend(outcomes)
        excluded = self._split_values(exclude_outcome)
        if excluded:
            conditions.append(f"(outcome IS NULL OR outcome NOT IN ({', '.join('?' for _ in excluded)}))")
            params.extend(excluded)
        if has_tool_calls is not None:
            if has_tool_calls:
                conditions.append("tool_calls IS NOT NULL AND tool_calls != '[]'")
            else:
                conditions.append("(tool_calls IS NULL OR tool_calls = '[]')")
        if min_duration is not None:
            conditions.append("duration_seconds >= ?")
            params.append(min_duration)
        if max_duration is not None:
            conditions.append("duration_seconds <= ?")
            params.append(max_duration)
        if transcript_search:
            # Spoken transcript content is decoded before matching; operator notes
            # and metadata remain searchable without matching transcript JSON keys.
            sql, values = self._search_match(transcript_search)
            conditions.append("(" + " OR ".join(sql) + ")")
            params.extend(values)
        if call_metadata_key is not None and call_metadata_value is not None:
            if "call_metadata" not in self._columns:
                return ["0"], []
            from src.core.call_metadata import call_metadata_json_path

            conditions.append("CAST(json_extract(call_metadata, ?) AS TEXT) = ?")
            params.extend([call_metadata_json_path(call_metadata_key), call_metadata_value])

        return conditions, params

    _has_call_notes = False

    def _search_match(self, term: str) -> Tuple[List[str], List[Any]]:
        """SQL for (transcript match, notes match); notes cover call notes and metadata values."""
        pattern = f"%{self._escape_like(term)}%"
        transcript = "transcript_matches(CAST(conversation_history AS BLOB), ?)"
        notes = []
        if self._has_call_notes:
            notes.append("EXISTS (SELECT 1 FROM call_notes n WHERE n.record_id = call_records.id "
                         "AND LOWER(n.text) LIKE LOWER(?) ESCAPE '\\')")
        if "call_metadata" in getattr(self, "_columns", ()):
            notes.append("(json_valid(call_metadata) AND EXISTS (SELECT 1 FROM json_each(call_metadata) m "
                         "WHERE LOWER(m.value) LIKE LOWER(?) ESCAPE '\\'))")
        return [transcript, *notes], [term.casefold(), *([pattern] * len(notes))]

    _CREATE_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS call_records (
        id TEXT PRIMARY KEY,
        call_id TEXT NOT NULL,
        caller_number TEXT,
        caller_name TEXT,
        called_number TEXT,
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        duration_seconds REAL,
        provider_name TEXT,
        pipeline_name TEXT,
        pipeline_components TEXT,
        context_name TEXT,
        routing_method TEXT,
        voice TEXT,
        voice_source TEXT,
        conversation_history TEXT,
        outcome TEXT,
        transfer_destination TEXT,
        error_message TEXT,
        external_platform TEXT,
        external_call_id TEXT,
        external_direction TEXT,
        external_disposition TEXT,
        external_metadata TEXT,
        call_metadata TEXT,
        call_metadata_updates TEXT,
        tool_calls TEXT,
        pre_call_tool_calls TEXT,
        post_call_tool_calls TEXT,
        avg_turn_latency_ms REAL,
        max_turn_latency_ms REAL,
        total_turns INTEGER,
        caller_audio_format TEXT,
        codec_alignment_ok INTEGER,
        barge_in_count INTEGER,
        diagnostics_snapshot TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        calendly_erasure_required INTEGER NOT NULL DEFAULT 1
    )
    """
    
    _CREATE_INDEXES_SQL = [
        "CREATE INDEX IF NOT EXISTS idx_call_records_start_time ON call_records(start_time)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_external_platform_start ON call_records(external_platform COLLATE NOCASE, start_time)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_caller_number ON call_records(caller_number)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_outcome ON call_records(outcome)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_provider ON call_records(provider_name)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_pipeline ON call_records(pipeline_name)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_context ON call_records(context_name)",
        "CREATE INDEX IF NOT EXISTS idx_call_records_agent_recent ON call_records(context_name, julianday(start_time) DESC, id DESC)",
    ]

    def __init__(self, db_path: Optional[str] = None):
        """
        Initialize call history store.
        
        Args:
            db_path: Path to SQLite database file. Defaults to data/call_history.db
        """
        self._db_path = db_path or os.getenv(
            "CALL_HISTORY_DB_PATH", 
            "/app/data/call_history.db"
        )
        try:
            self._retention_days = int((os.getenv("CALL_HISTORY_RETENTION_DAYS") or "0").strip())
        except ValueError:
            self._retention_days = 0
        self._enabled = os.getenv("CALL_HISTORY_ENABLED", "true").lower() in ("true", "1", "yes")
        self._export_requested = os.getenv("AAVA_EXPORT_ENABLED", "").lower() in {"true", "yes", "1"}
        self._export_ready = False
        self._export_warning_issued = False
        self._lock = threading.Lock()
        self._initialized = False
        self._callback_ready = False
        
        if self._enabled:
            self._init_db()
    
    def _init_db(self) -> None:
        """Initialize database and create tables."""
        try:
            # Ensure directory exists
            db_dir = os.path.dirname(self._db_path)
            if db_dir:
                Path(db_dir).mkdir(parents=True, exist_ok=True)
            
            with self._lock:
                conn = self._get_startup_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("BEGIN IMMEDIATE")
                    cursor.execute(self._CREATE_TABLE_SQL)
                    cursor.execute("CREATE TABLE IF NOT EXISTS pending_calendly_purges (call_id TEXT PRIMARY KEY)")
                    columns = {row[1] for row in cursor.execute("PRAGMA table_info(call_records)")}
                    if "calendly_erasure_required" not in columns:
                        # SQLite applies the default to existing rows without
                        # copying history. Older writers also retain the prior
                        # unconditional erasure contract if code is rolled back.
                        # Check on every open so a missing privacy column always
                        # blocks writes and deletion if its repair fails.
                        cursor.execute("ALTER TABLE call_records ADD COLUMN calendly_erasure_required INTEGER NOT NULL DEFAULT 1")
                    conn.commit()

                    # The privacy guard above is mandatory. Optional migrations can
                    # retry at the next open after their DDL and version row roll back.
                    try:
                        self._ensure_schema_sync(conn)
                    except Exception as exc:
                        _warn_optional_migration(self._db_path, type(exc).__name__)
                    self._columns = {row[1] for row in cursor.execute("PRAGMA table_info(call_records)")}
                    # Exhaust the catalog read before BEGIN IMMEDIATE. Leaving a
                    # PRAGMA table_info cursor half-read pins an old WAL snapshot.
                    tables = {row[0] for row in cursor.execute("""
                        SELECT name FROM sqlite_master WHERE type='table' AND name IN ('export_keys', 'call_turns', 'call_notes')
                    """)}
                    self._export_ready = "export_source_seq" in self._columns and "export_keys" in tables
                    self._has_call_turns = "call_turns" in tables
                    self._has_call_notes = "call_notes" in tables
                    self._callback_ready = (
                        {"call_id", "record_id", "note_id", "created_at"}
                        <= {
                            r[1]
                            for r in conn.execute(
                                "PRAGMA table_info(agent_callback_requests)"
                            )
                        }
                        and {"record_id"}
                        <= {
                            r[1]
                            for r in conn.execute(
                                "PRAGMA table_info(agent_callback_erased_records)"
                            )
                        }
                        and {
                            "kind",
                            "origin",
                            "callback_number",
                            "due_at",
                            "request_key",
                        }
                        <= {r[1] for r in conn.execute("PRAGMA table_info(call_notes)")}
                    )
                    self._version_update = (
                        ", record_version = record_version + 1" if "record_version" in self._columns else ""
                    )
                    if current_schema_version(conn) == MIGRATIONS[-1][0] and "export_source_seq" in self._columns:
                        with conn:
                            conn.execute("BEGIN IMMEDIATE")
                            self._check_export_schema(conn)
                            if self._export_ready and self._export_requested and not conn.execute(
                                "SELECT 1 FROM export_state WHERE key='source_capture'"
                            ).fetchone():
                                export_outbox.configure_source_tracking(conn, True)
                    # Only application-owned identifiers are interpolated. Newer schemas
                    # may have additional columns that must retain their own defaults.
                    writable = [name for name in CallRecord.__dataclass_fields__ if name in self._columns and name != "record_version"]
                    writable.append("calendly_erasure_required")
                    placeholders = ", ".join(":" + name for name in writable)
                    self._insert_record_sql = (
                        f"INSERT INTO call_records ({', '.join(writable)}) VALUES ({placeholders})"
                    )
                    cursor.execute("BEGIN IMMEDIATE")
                    for idx_sql in self._CREATE_INDEXES_SQL:
                        try:
                            cursor.execute(idx_sql)
                        except sqlite3.OperationalError as exc:
                            if "no such column:" not in str(exc):
                                raise
                    conn.commit()
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        self._activity_enabled = current_schema_version(conn) >= 14 and conn.execute(
                            "SELECT 1 FROM schema_migrations WHERE version=14"
                        ).fetchone() is not None
                        if self._activity_enabled:
                            activity_history.repair(conn, self._db_path)
                    self._activity_schema_cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
                    self._export_schema_cookie = self._activity_schema_cookie
                    self._initialized = True
                    logger.info(f"Call history database initialized: {self._db_path}")
                finally:
                    conn.close()
        except Exception as e:
            logger.error(f"Failed to initialize call history database: {e}", exc_info=True)
            self._enabled = False

    def _get_startup_connection(self) -> sqlite3.Connection:
        # Concurrent first opens can receive SQLITE_BUSY immediately while changing
        # journal mode, before SQLite's normal busy timeout takes effect.
        deadline = time.monotonic() + 30
        while True:
            try:
                return self._get_connection()
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def _ensure_schema_sync(self, conn: sqlite3.Connection) -> None:
        """Serialize concurrent upgrades and commit each version with its DDL."""
        for version, migrate in MIGRATIONS:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
                    )
                """)
                current = current_schema_version(conn)
                if current > MIGRATIONS[-1][0]:
                    _warn_newer_schema(self._db_path, current, MIGRATIONS[-1][0])
                    return
                if current < version:
                    migrate(conn)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                        (version, datetime.now(timezone.utc).isoformat()),
                    )

    def _get_connection(self) -> sqlite3.Connection:
        """Get a database connection with WAL mode and busy timeout for multi-process safety."""
        conn = sqlite3.connect(self._db_path, timeout=30.0, check_same_thread=False)  # 30s busy timeout
        try:
            conn.row_factory = sqlite3.Row
            # Enable WAL mode for better concurrent read/write performance
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=30000;")  # 30s in milliseconds
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.create_function("transcript_matches", 2, self._transcript_matches)
        except sqlite3.Error:
            conn.close()
            raise
        return conn
    
    async def save(self, record: CallRecord, turns: Optional[List[dict]] = None, *, callback_request=None) -> bool:
        """
        Save a call record to the database.
        
        Args:
            record: CallRecord to save
            
        Returns:
            True if successful, False otherwise
        """
        if not self._enabled:
            return False
        
        def _save_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    self._begin_history_write(conn)
                    if (
                        callback_request is not None
                        and self._callback_ready
                        and callback_requests.erased(conn, record.id)
                    ):
                        return False
                    # Check if record with same call_id already exists (prevent duplicates)
                    cursor.execute("SELECT id FROM call_records WHERE call_id = ?", (record.call_id,))
                    existing = cursor.fetchone()
                    if existing:
                        # A callback can attach only to this exact saved parent.
                        self._save_callback(conn,existing[0],record.call_id,callback_request)
                        self._save_transfer_followups(conn, existing[0])
                        conn.commit()
                        return True
                    
                    from src.core.call_metadata import history_metadata
                    call_metadata, call_metadata_updates, omitted = history_metadata(
                        record.call_metadata or {}, record.call_metadata_updates or []
                    )
                    if omitted:
                        logger.warning("Omitted invalid call metadata while recording the call")

                    # Current writers explicitly opt into footprint-based
                    # tracking (literal 0). Older INSERTs omit this column and
                    # retain DEFAULT 1, including during an application rollback.
                    values = vars(record).copy()
                    values.update(
                        provider_name=(record.provider_name or "unknown").lower(),
                        call_metadata=call_metadata,
                        call_metadata_updates=call_metadata_updates,
                        diagnostics_snapshot=record.diagnostics_snapshot if record.diagnostics_snapshot is not None else {},
                        calendly_erasure_required=0,
                    )
                    for key in ("start_time", "end_time", "created_at"):
                        values[key] = values[key].isoformat() if values[key] else None
                    for key in (
                        "pipeline_components", "conversation_history", "external_metadata",
                        "call_metadata", "call_metadata_updates", "tool_calls", "pre_call_tool_calls",
                        "post_call_tool_calls", "diagnostics_snapshot",
                    ):
                        fallback = [] if key in {"conversation_history", "call_metadata_updates", "tool_calls",
                                                 "pre_call_tool_calls", "post_call_tool_calls"} else {}
                        values[key] = _history_json(values[key], fallback)
                    cursor.execute(self._insert_record_sql, values)
                    if cursor.rowcount == 0:  # An erased call cannot be recreated by a late save.
                        return False
                    self._save_transfer_followups(conn, record.id)
                    if turns and self._has_call_turns:
                        cursor.execute("SAVEPOINT save_turns")
                        try:
                            cursor.executemany("""
                                INSERT INTO call_turns(call_id, turn_index, total_ms, stt_ms, llm_ms, tts_ms, stack)
                                VALUES (?, ?, ?, ?, ?, ?, ?)
                            """, (
                                (record.call_id, turn["turn_index"], turn["total_ms"], turn.get("stt_ms"),
                                 turn.get("llm_ms"), turn.get("tts_ms"), turn["stack"])
                                for turn in turns[:MAX_CALL_TURNS]
                            ))
                        except Exception:
                            cursor.execute("ROLLBACK TO save_turns")
                            logger.warning("Omitted invalid call turn measurements")
                        finally:
                            cursor.execute("RELEASE save_turns")
                    self._save_callback(conn,record.id,record.call_id,callback_request)
                    self._best_effort_export(conn, enqueue_export, record.call_id, 1)
                    conn.commit()
                    return True
                except Exception as e:
                    logger.error(f"Failed to save call record {record.call_id}: {e}")
                    return False
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _save_sync)
    
    async def callback_target_available(self, record_id, call_id):
        if not self._enabled or not self._callback_ready:
            return False

        def check():
            try:
                with closing(
                    sqlite3.connect(
                        Path(self._db_path).absolute().as_uri() + "?mode=ro",
                        uri=True,
                        timeout=1,
                    )
                ) as db:
                    db.execute("BEGIN")
                    return (
                        not callback_requests.erased(db, record_id)
                        and not db.execute(
                            "SELECT 1 FROM call_records WHERE call_id=? AND id!=? LIMIT 1",
                            (call_id, record_id),
                        ).fetchone()
                    )
            except (sqlite3.Error, OSError):
                return False

        return await asyncio.to_thread(check)

    def _save_transfer_followups(self, conn, record_id):
        conn.execute("SAVEPOINT transfer_followup_note")
        try:
            transfer_followups.capture(conn, record_id)
        except Exception:
            conn.execute("ROLLBACK TO transfer_followup_note")
            logger.warning("Transfer follow-up could not be saved; Call History is retained")
        finally:
            conn.execute("RELEASE transfer_followup_note")

    def _save_callback(self, conn, record_id, call_id, pending):
        if pending is None:
            return
        conn.execute("SAVEPOINT agent_callback_note")
        try:
            if not callback_requests.insert(conn, record_id, call_id, pending):
                logger.warning(
                    "Pending callback request could not be saved; Call History is retained"
                )
        except Exception:
            conn.execute("ROLLBACK TO agent_callback_note")
            logger.warning(
                "Pending callback request could not be saved; Call History is retained"
            )
        finally:
            conn.execute("RELEASE agent_callback_note")

    # ---------------------------------------------------------------
    # Phase-tool execution metadata (pre-call / post-call)
    #
    # Pre-call tools run synchronously before the AI greets, so their entries
    # could in principle be inlined into the initial save(). We still expose
    # the same append/update API as post-call to keep the engine code symmetric.
    #
    # Post-call tools are fire-and-forget; the call_records row is written
    # *before* tools complete, then each tool calls append_phase_tool() to
    # add a `pending` placeholder and update_phase_tool() to record its result.
    # Read-modify-write is serialized by self._lock + SQLite WAL so concurrent
    # tools for the same call don't clobber each other.
    # ---------------------------------------------------------------

    _PHASE_COLUMN = {"pre_call": "pre_call_tool_calls", "post_call": "post_call_tool_calls"}

    async def append_phase_tool(self, call_id: str, phase: str, record: Dict[str, Any]) -> bool:
        """
        Append a tool-execution entry to either pre_call_tool_calls or post_call_tool_calls.

        Used at scheduling time to write a `pending` placeholder. If the call_records
        row is missing (race with persist), returns False — the engine should ensure
        persist runs first.
        """
        column = self._PHASE_COLUMN.get(phase)
        if not self._enabled or column not in self._columns:
            return False

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.cursor()
                    self._begin_history_write(conn)
                    cur.execute(f"SELECT {column} FROM call_records WHERE call_id = ?", (call_id,))
                    row = cur.fetchone()
                    if row is None:
                        return False
                    existing_raw = row[0] if not isinstance(row, sqlite3.Row) else row[column]
                    try:
                        entries = json.loads(existing_raw) if existing_raw else []
                    except (TypeError, json.JSONDecodeError):
                        entries = []
                    if not isinstance(entries, list):
                        entries = []
                    entries.append(record)
                    cur.execute(
                        f"UPDATE call_records SET {column} = ?{self._version_update} WHERE call_id = ?",
                        (_history_json(entries, []), call_id),
                    )
                    self._best_effort_export(conn, export_outbox.enqueue_live, call_id)
                    conn.commit()
                    return True
                except Exception as exc:
                    logger.error(
                        "append_phase_tool failed",
                        extra={"call_id": call_id, "phase": phase, "error": str(exc)},
                    )
                    return False
                finally:
                    conn.close()

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _sync)

    async def update_phase_tool(
        self,
        call_id: str,
        phase: str,
        tool_name: str,
        started_at: Optional[str],
        updates: Dict[str, Any],
    ) -> bool:
        """
        Merge ``updates`` into an existing entry in ``<phase>_tool_calls`` matched by
        (``name`` == ``tool_name``, ``started_at`` == ``started_at``). If ``started_at``
        is None, matches by name and updates the most recent entry. If no entry matches,
        appends a new one (keeps the API forgiving for callers that skipped the pending
        placeholder).
        """
        column = self._PHASE_COLUMN.get(phase)
        if not self._enabled or column not in self._columns:
            return False

        def _sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cur = conn.cursor()
                    self._begin_history_write(conn)
                    cur.execute(f"SELECT {column} FROM call_records WHERE call_id = ?", (call_id,))
                    row = cur.fetchone()
                    if row is None:
                        return False
                    existing_raw = row[0] if not isinstance(row, sqlite3.Row) else row[column]
                    try:
                        entries = json.loads(existing_raw) if existing_raw else []
                    except (TypeError, json.JSONDecodeError):
                        entries = []
                    if not isinstance(entries, list):
                        entries = []

                    target_idx = None
                    for i, entry in enumerate(entries):
                        if not isinstance(entry, dict):
                            continue
                        if entry.get("name") != tool_name:
                            continue
                        if started_at is None or entry.get("started_at") == started_at:
                            target_idx = i  # keep iterating to land on most recent match
                    if target_idx is None:
                        merged = {"name": tool_name}
                        if started_at is not None:
                            merged["started_at"] = started_at
                        merged.update(updates)
                        entries.append(merged)
                    else:
                        entries[target_idx] = {**entries[target_idx], **updates}

                    cur.execute(
                        f"UPDATE call_records SET {column} = ?{self._version_update} WHERE call_id = ?",
                        (_history_json(entries, []), call_id),
                    )
                    self._best_effort_export(conn, export_outbox.enqueue_live, call_id)
                    conn.commit()
                    return True
                except Exception as exc:
                    logger.error(
                        "update_phase_tool failed",
                        extra={"call_id": call_id, "phase": phase, "tool": tool_name, "error": str(exc)},
                    )
                    return False
                finally:
                    conn.close()

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _sync)

    async def get(self, record_id: str) -> Optional[CallRecord]:
        """
        Get a call record by ID.
        
        Args:
            record_id: UUID of the record
            
        Returns:
            CallRecord if found, None otherwise
        """
        if not self._enabled:
            return None
        
        def _get_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM call_records WHERE id = ?", (record_id,))
                    row = cursor.fetchone()
                    if row:
                        return CallRecord.from_dict(dict(row))
                    return None
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _get_sync)
    
    def _check_export_schema(self, conn):
        # Always remove dangling triggers if repair cannot complete. Optional
        # export DDL must not make SQLite reject a subsequent call-record write.
        conn.execute("SAVEPOINT repair_export")
        try:
            self._export_ready = export_outbox.repair_capture_dependencies(conn, self._export_requested)
        except (sqlite3.Error, ValueError):
            conn.execute("ROLLBACK TO repair_export")
            export_outbox._remove_triggers(conn)
            self._export_ready = False
            _warn_optional_migration(self._db_path, "CaptureUnavailable")
        finally:
            conn.execute("RELEASE repair_export")

    def _begin_history_write(self, conn):
        conn.execute("BEGIN IMMEDIATE")
        cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
        if "export_source_seq" in self._columns and cookie != self._export_schema_cookie:
            self._check_export_schema(conn)
            self._export_schema_cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
        if self._activity_enabled and conn.execute("PRAGMA schema_version").fetchone()[0] != self._activity_schema_cookie:
            activity_history.repair(conn, self._db_path)
            self._activity_schema_cookie = conn.execute("PRAGMA schema_version").fetchone()[0]

    def _best_effort_export(self, conn, operation, *args):
        """Keep optional queue work atomic without rolling back the call write."""
        if not self._export_requested or not self._export_ready:
            return
        conn.execute("SAVEPOINT capture_export")
        try:
            operation(conn, *args)
        except Exception:
            conn.execute("ROLLBACK TO capture_export")
            if not self._export_warning_issued:
                logger.warning("Call export deferred. Call history will reconcile the local queue.")
                self._export_warning_issued = True
            # The source stamp survives the savepoint and lets the worker repair
            # the missed version. Show the affected range before its next poll.
            try:
                if isinstance(args[0], str):
                    stamp = conn.execute("SELECT strftime('%s', start_time) FROM call_records WHERE call_id=?",
                                         (args[0],)).fetchone()
                    if stamp and stamp[0] is not None:
                        export_outbox._record_source_gap(conn, [int(stamp[0])])
            except sqlite3.Error:
                pass
        finally:
            conn.execute("RELEASE capture_export")

    async def fail_export_key(self, call_id, version, category) -> bool:
        return await self._export_transaction(export_outbox.delivery_failure, call_id, version, category)

    async def _export_transaction(self, operation, *args):
        def run():
            with closing(self._get_connection()) as db, db:
                self._begin_history_write(db)
                return operation(db, *args)

        return await asyncio.to_thread(run)

    async def configure_export_capture(self) -> None:
        """Only engine startup sets capture mode shared by all SQLite connections."""
        if self._export_ready:
            await self._export_transaction(export_outbox.configure_source_tracking, self._export_requested)

    async def claim_export_batch(self, limit: int = 100) -> list[tuple[str, int]]:
        if not self._export_requested or not self._export_ready:
            return []
        await self._export_transaction(export_outbox.reconcile_page)
        return await self._export_transaction(export_outbox.claim, limit)

    async def ack_export(self, items: list[tuple[str, int]]) -> None:
        if self._export_requested and self._export_ready and items:
            await self._export_transaction(export_outbox.ack, items)

    async def _finish_export_reconcile(self, job: str) -> int:
        total = 0
        while True:
            count, done = await self._export_transaction(export_outbox.reconcile_page, job)
            total += count
            if done:
                return total

    async def enqueue_range(self, since_ts: float, until_ts: float) -> int:
        if not self._export_requested or not self._export_ready:
            return 0
        job = await self._export_transaction(export_outbox.start_range, since_ts, until_ts)
        return await self._finish_export_reconcile(job)

    async def prepare_export_policy(self, transcripts: str, numbers: str) -> int:
        if not self._export_requested or not self._export_ready:
            return 0
        job = await self._export_transaction(export_outbox.start_policy, transcripts, numbers)
        return await self._finish_export_reconcile(job)

    async def set_export_state(self, key: str, value: Any) -> None:
        if key not in {"last_success_at", "last_error_at", "last_error"}:
            raise ValueError("Unknown export status key")
        if self._export_ready:
            await self._export_transaction(export_outbox.write_state, key, value)

    async def get_export_status(self) -> dict:
        status = {"enabled": self._export_requested, "ready": self._export_ready, "backlog": 0,
                  "oldest_enqueued_at": None, "last_success_at": None, "last_error": None,
                  "last_error_at": None, "last_gap_at": None, "gap_since_ts": None, "gap_until_ts": None,
                  "privacy_reexport": None, "quarantine_errors": {}}
        if not self._export_ready:
            return status

        def read():
            with closing(self._get_connection()) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='export_outbox'").fetchone():
                    status["backlog"], status["oldest_enqueued_at"] = db.execute(
                        "SELECT COUNT(*), MIN(enqueued_at) FROM export_outbox"
                    ).fetchone()
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='export_failures'").fetchone():
                    status["quarantine_errors"] = dict(db.execute("""SELECT f.error_class,COUNT(*)
                        FROM export_failures f JOIN export_keys k ON k.call_id=f.call_id
                        AND k.record_version=f.record_version WHERE f.attempts>=?
                        GROUP BY f.error_class""", (export_outbox.MAX_DELIVERY_FAILURES,)))
                for key, value in db.execute("SELECT key,value FROM export_state"):
                    if key in status:
                        status[key] = json.loads(value)
                return status

        return await asyncio.to_thread(read)

    async def read_export_record(self, call_id: str) -> tuple[dict | None, list[dict], int | None]:
        """Read the current record, children and version from one SQLite snapshot."""
        if not self._export_ready:
            return None, [], None

        def read():
            with closing(self._get_connection()) as db:
                db.execute("BEGIN")
                deleted = db.execute("SELECT record_version FROM export_keys WHERE call_id=? AND deleted_at IS NOT NULL",
                                     (call_id,)).fetchone()
                if deleted is not None:
                    return None, [], deleted[0]
                row = db.execute("SELECT * FROM call_records WHERE call_id=? ORDER BY record_version DESC LIMIT 1",
                                 (call_id,)).fetchone()
                if row is None:
                    return None, [], None
                record = CallRecord.from_dict(dict(row)).to_dict()
                turns = [dict(item) for item in db.execute(
                    "SELECT * FROM call_turns WHERE call_id=? ORDER BY turn_index", (call_id,)
                )]
                return record, turns, record["record_version"]

        return await asyncio.to_thread(read)

    async def get_turns(self, call_id: str) -> List[Dict[str, Any]]:
        """Return only observed turn samples, in call order."""
        if not self._enabled or not self._has_call_turns:
            return []

        def read():
            with closing(self._get_connection()) as conn:
                return [dict(row) for row in conn.execute(
                    "SELECT * FROM call_turns WHERE call_id = ? ORDER BY turn_index", (call_id,)
                )]

        return await asyncio.to_thread(read)

    def _turn_medians(self, conn, where: str, params: List[Any]) -> Dict[str, float]:
        """Per-call median of observed turn latency for the matching call records."""
        if not self._has_call_turns:
            return {}
        samples: Dict[str, List[float]] = {}
        for call_id, total in conn.execute(
            f"SELECT call_id, total_ms FROM call_turns WHERE call_id IN (SELECT call_id FROM call_records WHERE {where})",
            params,
        ):
            if type(total) in (int, float) and math.isfinite(total) and total >= 0:
                samples.setdefault(call_id, []).append(total)
        return {call_id: statistics.median(values) for call_id, values in samples.items()}

    def _measure_rows(self, conn, where: str, params: List[Any], *, search: Optional[str] = None,
                      include_tools: bool = False, include_providers: bool = False,
                      tail: str = "") -> List[Dict[str, Any]]:
        """Per-call measures without transcript or caller identity payloads.

        ``median_latency_ms`` is the per-turn median when turns were recorded, else the
        stored per-call average (pre-8.0 calls).
        """
        side = ("CASE WHEN json_valid(diagnostics_snapshot) THEN "
                "json_extract(diagnostics_snapshot, '$.stage_events.hangup.side') END"
                if "diagnostics_snapshot" in self._columns else "NULL")
        cols = [
            "id", "call_id", "call_utc(start_time) AS start_utc", "context_name", "outcome", "duration_seconds",
            "total_turns", "barge_in_count",
            "avg_turn_latency_ms" if "avg_turn_latency_ms" in self._columns else "NULL AS avg_turn_latency_ms",
            f"{side} AS hangup_side",
            "CASE WHEN json_valid(conversation_history) AND json_type(conversation_history) = 'array' "
            "THEN json_array_length(conversation_history) > 0 ELSE 0 END AS has_transcript",
        ]
        search_params: List[Any] = []
        if include_tools:
            cols.append("tool_calls")
        if include_providers:
            cols += ["provider_name", "pipeline_name", "pipeline_components", "error_message"]
            for event in STAGE_TIMING_EVENTS:
                cols.append(f"CASE WHEN json_valid(diagnostics_snapshot) THEN json_extract(diagnostics_snapshot, "
                            f"'$.stage_events.events.{event}.at_ms') END AS {event}_ms"
                            if "diagnostics_snapshot" in self._columns else f"NULL AS {event}_ms")
        if search:
            sql, search_params = self._search_match(search)
            cols.append(f"{sql[0]} AS transcript_match")
            cols.append(f"({' OR '.join(sql[1:]) or '0'}) AS notes_match")
        rows = [dict(row) for row in conn.execute(
            f"SELECT {', '.join(cols)} FROM call_records WHERE {where} {tail}", [*search_params, *params])]
        medians = self._turn_medians(conn, where, params) if not tail else self._turn_medians(
            conn, f"id IN ({', '.join('?' for _ in rows)})" if rows else "0", [r["id"] for r in rows])
        for row in rows:
            average = row.pop("avg_turn_latency_ms")
            fallback = average if type(average) in (int, float) and math.isfinite(average) and average > 0 else None
            row["median_latency_ms"] = medians.get(row["call_id"], fallback)
        return rows

    async def call_measures(self, record_ids: Optional[List[str]] = None, *, search: Optional[str] = None,
                            include_tools: bool = False, include_providers: bool = False,
                            **filters: Any) -> List[Dict[str, Any]]:
        """Measures for the given records, or for every call matching the history filters (as the list counts them)."""
        if not self._enabled:
            return []

        def read():
            with closing(self._get_connection()) as conn:
                conn.create_function("call_utc", 1, _utc_stamp, deterministic=True)
                conn.execute("BEGIN")  # One snapshot for records and their turn samples.
                if record_ids is not None:
                    if not record_ids:
                        return []
                    where = f"id IN ({', '.join('?' for _ in record_ids)})"
                    return self._measure_rows(conn, where, list(record_ids), search=search, include_tools=include_tools)
                # Same conditions as list()/count() (system-phone calls included), so a summary and its list agree.
                conditions, params = self._build_filter_conditions(**filters)
                return self._measure_rows(conn, " AND ".join(conditions) or "1=1", params, include_tools=include_tools,
                                          include_providers=include_providers)

        return await asyncio.to_thread(read)

    async def detail_context(self, record: CallRecord, *, baseline_size: int = 50) -> Dict[str, Any]:
        """This call's measures, its note kinds and its agent's recent completed-call baseline."""
        if not self._enabled:
            return {"measures": None, "notes": [], "baseline": []}
        start = record.start_time
        if start is not None:
            start = start.astimezone(timezone.utc) if start.tzinfo else start.replace(tzinfo=timezone.utc)

        def read():
            with closing(self._get_connection()) as conn:
                conn.create_function("call_utc", 1, _utc_stamp, deterministic=True)
                conn.execute("BEGIN")
                own = self._measure_rows(conn, "id = ?", [record.id])
                notes = [dict(row) for row in conn.execute(
                    "SELECT created_at, kind FROM call_notes WHERE record_id = ? ORDER BY created_at, id", (record.id,)
                )] if self._has_call_notes else []
                baseline: List[Dict[str, Any]] = []
                if record.context_name and start is not None:
                    baseline = self._measure_rows(
                        conn,
                        f"context_name = ? AND outcome = 'completed' AND id != ? AND call_utc(start_time) < ? "
                        f"AND {ordinary_call_predicate(conn)}",
                        [record.context_name, record.id, start.isoformat(timespec="microseconds")],
                        tail=f"ORDER BY call_utc(start_time) DESC, id DESC LIMIT {int(baseline_size)}",
                    )
                return {"measures": own[0] if own else None, "notes": notes, "baseline": baseline}

        return await asyncio.to_thread(read)

    async def latency_by_stack(self, *, since_ts: float, until_ts: float | None = None) -> List[Dict[str, Any]]:
        """Median and linearly interpolated 95th percentile of observed turn times."""
        if not self._enabled or not self._has_call_turns:
            return []

        def read():
            with closing(self._get_connection()) as conn:
                rows = conn.execute(f"""
                    WITH ranked AS (
                        SELECT t.stack, t.total_ms,
                               ROW_NUMBER() OVER (PARTITION BY t.stack ORDER BY t.total_ms) - 1 AS i,
                               COUNT(*) OVER (PARTITION BY t.stack) AS n
                        FROM call_turns t
                        WHERE EXISTS (
                            SELECT 1 FROM call_records c WHERE c.call_id = t.call_id AND {ordinary_call_predicate(conn)}
                              AND julianday(c.start_time) >= julianday(?, 'unixepoch')
                              AND (? IS NULL OR julianday(c.start_time) <= julianday(?, 'unixepoch'))
                        )
                    )
                    SELECT stack, COUNT(*) AS samples,
                           AVG(CASE WHEN i IN ((n - 1) / 2, n / 2) THEN total_ms END) AS median_ms,
                           MAX(CASE WHEN i = ((n - 1) * 95) / 100 THEN total_ms END) AS p95_lo,
                           MAX(CASE WHEN i = ((n - 1) * 95 + 99) / 100 THEN total_ms END) AS p95_hi
                    FROM ranked GROUP BY stack ORDER BY stack
                """, (since_ts, until_ts, until_ts))
                result = []
                for stack, samples, median, lo, hi in rows:
                    weight = (95 * (samples - 1) % 100) / 100
                    result.append({"stack": stack, "samples": samples, "median_ms": median,
                                   "p95_ms": lo + (hi - lo) * weight})
                return result

        return await asyncio.to_thread(read)

    async def previous_successful_call(self, record: CallRecord):
        """Find the most recent supported comparison for this resolved agent."""
        from src.core.call_stages import comparison_basis

        if not record.context_name or not record.start_time:
            return None
        start = record.start_time
        start = start.astimezone(timezone.utc) if start.tzinfo else start.replace(tzinfo=timezone.utc)
        lower = start - timedelta(days=30)

        def read():
            with closing(self._get_connection()) as db:
                db.create_function("call_utc", 1, _utc_stamp, deterministic=True)
                # The indexed local-date range includes historical UTC offsets.
                # Normalize the smaller candidate set for exact ordering and bounds.
                rows = db.execute("""SELECT * FROM call_records WHERE context_name=? AND outcome='completed'
                    AND start_time>=? AND start_time<? AND call_utc(start_time)>=? AND call_utc(start_time)<?
                    ORDER BY call_utc(start_time) DESC, id DESC""",
                    (record.context_name, (lower - timedelta(days=1)).date().isoformat(),
                     (start + timedelta(days=2)).date().isoformat(),
                     lower.isoformat(timespec="microseconds"), start.isoformat(timespec="microseconds")))
                for row in rows:
                    candidate = CallRecord.from_dict(dict(row))
                    basis = comparison_basis(vars(candidate))
                    if basis:
                        return candidate, basis
            return None

        return await asyncio.to_thread(read)

    async def update_stage_hangup(self, call_id: str, observation: dict, *, terminal_cause=False, record_id=None) -> bool:
        """Merge delayed ARI release evidence without overwriting other record updates."""
        if not self._enabled:
            return False

        if observation.get("during_greeting") and not record_id:
            return False
        def merge():
            with self._lock, closing(self._get_connection()) as conn, conn:
                self._begin_history_write(conn)
                row = conn.execute(
                    "SELECT diagnostics_snapshot,id FROM call_records WHERE call_id=? AND id=COALESCE(?,id)",
                    (call_id, record_id),
                ).fetchone()
                if not row:
                    return False
                snapshot = json.loads(row[0] or "{}")
                prior = (snapshot.get("stage_events") or {}).get("hangup")
                if not prior:
                    return False
                from src.core.stage_events import merge_hangup
                merged = merge_hangup(prior, observation, terminal_cause=terminal_cause)
                if merged == prior:
                    return False
                snapshot["stage_events"]["hangup"] = merged
                conn.execute(f"UPDATE call_records SET diagnostics_snapshot=?{self._version_update} WHERE id=?",
                             (_history_json(snapshot, {}), row[1]))
                if self._export_requested:
                    self._best_effort_export(conn, export_outbox.enqueue_live, call_id)
                return True

        return await asyncio.to_thread(merge)

    async def recent_summaries(self, *, limit: int = 2, call_ids=None):
        """Small scalar-only history projection; never deserialize raw call payloads."""
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10")
        if call_ids is not None and (not 1 <= len(call_ids) <= 10 or
                any(not isinstance(value, str) or not 1 <= len(value) <= 160 for value in call_ids)):
            raise ValueError("call_ids must contain 1 to 10 references")
        if not self._enabled:
            return []
        def read():
            with self._lock:
                conn = self._get_connection()
                try:
                    # Bound source strings in SQLite, before loading into Python.
                    columns = ["substr(" + key + ",1,160) AS " + key for key in
                               ("call_id", "start_time", "context_name", "provider_name", "outcome")]
                    columns += ["duration_seconds", "total_turns", "avg_turn_latency_ms"]
                    where = ordinary_call_predicate(conn)
                    values = []
                    if call_ids is not None:
                        where += " AND call_id IN (" + ",".join("?" for _ in call_ids) + ")"
                        values.extend(call_ids)
                    values.append(limit if call_ids is None else len(call_ids))
                    return [dict(row) for row in conn.execute(
                        "SELECT " + ",".join(columns) + " FROM call_records WHERE " + where +
                        " ORDER BY start_time DESC,id DESC LIMIT ?", values)]
                finally:
                    conn.close()
        return await asyncio.to_thread(read)

    async def get_by_call_id(self, call_id: str) -> Optional[CallRecord]:
        """
        Get a call record by Asterisk call ID.
        
        Args:
            call_id: Asterisk channel ID
            
        Returns:
            CallRecord if found, None otherwise
        """
        if not self._enabled:
            return None
        
        def _get_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM call_records WHERE call_id = ?", (call_id,))
                    row = cursor.fetchone()
                    if row:
                        return CallRecord.from_dict(dict(row))
                    return None
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _get_sync)

    async def update_external_lifecycle(
        self,
        call_id: str,
        *,
        external_disposition: Optional[str],
        external_metadata: Dict[str, Any],
        retry_action_id: Optional[str] = None,
    ) -> bool:
        """Merge a late external-dialer result into an existing history row.

        Durable external-dialer retries can finish after normal call cleanup has
        already saved Call History. Keep the original call record intact while
        appending retry events and replacing only lifecycle summary fields. A
        missing row is a successful no-op (history may be disabled, expired, or
        not yet written); database failures return ``False`` so the durable
        action remains retryable.
        """
        if not self._enabled:
            return True

        # Keep a durable external action retryable until both fields can be saved.
        if not {"external_metadata", "external_disposition"} <= self._columns:
            return False

        def _update_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    self._begin_history_write(conn)
                    cursor.execute(
                        "SELECT external_metadata FROM call_records WHERE call_id = ?",
                        (call_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return True

                    try:
                        current = json.loads(row["external_metadata"] or "{}")
                    except (TypeError, json.JSONDecodeError):
                        current = {}
                    if not isinstance(current, dict):
                        current = {}

                    updates = dict(external_metadata or {})
                    if retry_action_id:
                        applied = current.get("applied_retry_actions")
                        applied = applied if isinstance(applied, list) else []
                        if retry_action_id in applied:
                            return True
                        updates["applied_retry_actions"] = [*applied, retry_action_id]
                    previous_events = current.get("events")
                    retry_events = updates.pop("events", None)
                    current.update(updates)
                    if isinstance(retry_events, list):
                        current["events"] = [
                            *(previous_events if isinstance(previous_events, list) else []),
                            *retry_events,
                        ]

                    cursor.execute(
                        f"""
                        UPDATE call_records
                        SET external_disposition = ?, external_metadata = ?{self._version_update}
                        WHERE call_id = ?
                        """,
                        (
                            external_disposition,
                            json.dumps(current),
                            call_id,
                        ),
                    )
                    self._best_effort_export(conn, export_outbox.enqueue_live, call_id)
                    conn.commit()
                    return True
                except Exception as exc:
                    logger.error(
                        "Failed to update external lifecycle for call %s: %s",
                        call_id,
                        exc,
                    )
                    return False
                finally:
                    conn.close()

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _update_sync)
    
    async def list(
        self,
        limit: int = 50,
        offset: int = 0,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        caller_number: Optional[str] = None,
        caller_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        pipeline_name: Optional[str] = None,
        context_name: Optional[str] = None,
        outcome: Union[str, Iterable[str], None] = None,
        exclude_outcome: Union[str, Iterable[str], None] = None,
        has_tool_calls: Optional[bool] = None,
        min_duration: Optional[float] = None,
        max_duration: Optional[float] = None,
        transcript_search: Optional[str] = None,
        call_metadata_key: Optional[str] = None,
        call_metadata_value: Optional[str] = None,
        order_by: str = "start_time",
        order_dir: str = "DESC",
        include_details: bool = True,
        normalize_time: bool = False,
    ) -> List[CallRecord]:
        """
        List call records with filtering and pagination.
        
        Args:
            limit: Maximum records to return
            offset: Records to skip
            start_date: Filter by start date (inclusive)
            end_date: Filter by end date (inclusive)
            caller_number: Filter by caller number (partial match)
            caller_name: Filter by caller name (partial match)
            provider_name: Filter by provider
            pipeline_name: Filter by pipeline
            context_name: Filter by context
            outcome: Keep only these outcomes (single value, comma list or list)
            exclude_outcome: Drop these outcomes (records without outcome are kept)
            has_tool_calls: Filter calls with/without tool calls
            min_duration: Minimum duration in seconds
            max_duration: Maximum duration in seconds
            transcript_search: Case-insensitive search in the transcript
            order_by: Column to order by
            order_dir: ASC or DESC
            include_details: If False, excludes large payload fields (transcript/tool JSON)
            
        Returns:
            List of CallRecord objects
        """
        if not self._enabled:
            return []
        
        def _list_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    if normalize_time:
                        conn.create_function("call_utc", 1, _utc_stamp, deterministic=True)
                    conditions, params = self._build_filter_conditions(
                        normalize_time=normalize_time,
                        start_date=start_date,
                        end_date=end_date,
                        caller_number=caller_number,
                        caller_name=caller_name,
                        provider_name=provider_name,
                        pipeline_name=pipeline_name,
                        context_name=context_name,
                        outcome=outcome,
                        exclude_outcome=exclude_outcome,
                        has_tool_calls=has_tool_calls,
                        min_duration=min_duration,
                        max_duration=max_duration,
                        transcript_search=transcript_search,
                        call_metadata_key=call_metadata_key,
                        call_metadata_value=call_metadata_value,
                    )

                    # Validate order_by to prevent SQL injection
                    valid_columns = [
                        'start_time', 'end_time', 'duration_seconds', 
                        'caller_number', 'caller_name', 'provider_name', 'pipeline_name',
                        'context_name', 'outcome', 'created_at'
                    ]
                    safe_order_by = order_by if order_by in valid_columns else 'start_time'
                    safe_order_dir = order_dir.upper() if order_dir.upper() in ['ASC', 'DESC'] else 'DESC'
                    
                    ordering = f"{safe_order_by} {safe_order_dir}"
                    if normalize_time and safe_order_by == "start_time":
                        ordering = f"call_utc(start_time) {safe_order_dir}, id {safe_order_dir}"

                    where_clause = " AND ".join(conditions) if conditions else "1=1"

                    select_cols = "*"
                    if not include_details:
                        # Exclude transcript/tool payloads to keep list views fast and reduce exposure.
                        select_cols = ", ".join(col for col in (
                            "id",
                            "call_id",
                            "caller_number",
                            "caller_name",
                            "called_number",
                            "start_time",
                            "end_time",
                            "duration_seconds",
                            "provider_name",
                            "pipeline_name",
                            "pipeline_components",
                            "context_name",
                            "routing_method",
                            "outcome",
                            "transfer_destination",
                            "error_message",
                            "external_platform",
                            "external_call_id",
                            "external_direction",
                            "external_disposition",
                            "avg_turn_latency_ms",
                            "max_turn_latency_ms",
                            "total_turns",
                            "caller_audio_format",
                            "codec_alignment_ok",
                            "barge_in_count",
                            "created_at",
                        ) if col in self._columns)

                    query = f"""
                        SELECT {select_cols} FROM call_records 
                        WHERE {where_clause}
                        ORDER BY {ordering}
                        LIMIT ? OFFSET ?
                    """
                    params.extend([limit, offset])
                    
                    cursor = conn.cursor()
                    cursor.execute(query, params)
                    rows = cursor.fetchall()
                    return [CallRecord.from_dict(dict(row)) for row in rows]
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _list_sync)

    async def list_external_activity(
        self,
        platform: str,
        start_date: datetime,
        end_date: Optional[datetime] = None,
        max_rows: int = DEFAULT_EXTERNAL_ACTIVITY_MAX_ROWS,
        mapping_id: Optional[str] = None,
    ) -> List[CallRecord]:
        """Return lightweight external-dialer records for bounded activity summaries.

        The query intentionally includes ``external_metadata`` (mapping and
        VICIdial lifecycle state) while excluding transcripts, tool payloads,
        and latency detail. Callers must provide a start date so this cannot
        accidentally become an unbounded history export.
        """
        if not self._enabled:
            return []

        normalized_platform = str(platform or "").strip().lower()
        if not normalized_platform or "external_platform" not in self._columns:
            return []
        normalized_mapping_id = str(mapping_id or "").strip()
        if normalized_mapping_id and "external_metadata" not in self._columns:
            return []
        bounded_max_rows = max(1, min(int(max_rows), 50000))

        def _list_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    conditions = [
                        "external_platform = ? COLLATE NOCASE",
                        "start_time >= ?",
                    ]
                    params: List[Any] = [normalized_platform, start_date.isoformat()]
                    if end_date:
                        conditions.append("start_time <= ?")
                        params.append(end_date.isoformat())
                    if normalized_mapping_id:
                        # Filter before LIMIT so activity from other mappings
                        # cannot crowd the requested mapping out of the bounded
                        # result set.
                        conditions.append(
                            "json_extract(external_metadata, '$.mapping_id') = ?"
                        )
                        params.append(normalized_mapping_id)

                    projection = ", ".join(col for col in (
                        'id', 'call_id', 'caller_number', 'called_number',
                        'start_time', 'end_time', 'duration_seconds', 'context_name', 'outcome', 'error_message',
                        'external_platform', 'external_call_id', 'external_direction', 'external_disposition', 'external_metadata'
                    ) if col in self._columns)
                    cursor = conn.cursor()
                    cursor.execute(
                        f"""
                        SELECT {projection}
                        FROM call_records
                        WHERE {' AND '.join(conditions)}
                        ORDER BY start_time DESC
                        LIMIT ?
                        """,
                        [*params, bounded_max_rows],
                    )
                    return [CallRecord.from_dict(dict(row)) for row in cursor.fetchall()]
                finally:
                    conn.close()

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _list_sync)
    
    async def count(
        self,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        caller_number: Optional[str] = None,
        caller_name: Optional[str] = None,
        provider_name: Optional[str] = None,
        pipeline_name: Optional[str] = None,
        context_name: Optional[str] = None,
        outcome: Union[str, Iterable[str], None] = None,
        exclude_outcome: Union[str, Iterable[str], None] = None,
        has_tool_calls: Optional[bool] = None,
        min_duration: Optional[float] = None,
        max_duration: Optional[float] = None,
        transcript_search: Optional[str] = None,
        call_metadata_key: Optional[str] = None,
        call_metadata_value: Optional[str] = None,
    ) -> int:
        """Count records matching filters."""
        if not self._enabled:
            return 0
        
        def _count_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    conditions, params = self._build_filter_conditions(
                        start_date=start_date,
                        end_date=end_date,
                        caller_number=caller_number,
                        caller_name=caller_name,
                        provider_name=provider_name,
                        pipeline_name=pipeline_name,
                        context_name=context_name,
                        outcome=outcome,
                        exclude_outcome=exclude_outcome,
                        has_tool_calls=has_tool_calls,
                        min_duration=min_duration,
                        max_duration=max_duration,
                        transcript_search=transcript_search,
                        call_metadata_key=call_metadata_key,
                        call_metadata_value=call_metadata_value,
                    )

                    where_clause = " AND ".join(conditions) if conditions else "1=1"
                    query = f"SELECT COUNT(*) FROM call_records WHERE {where_clause}"
                    
                    cursor = conn.cursor()
                    cursor.execute(query, params)
                    return cursor.fetchone()[0]
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _count_sync)
    
    async def delete(self, record_id: str) -> bool:
        """Delete a call record by ID."""
        if not self._enabled:
            return False
        
        def _delete_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    self._begin_history_write(conn)
                    rows = cursor.execute("SELECT call_id, calendly_erasure_required FROM call_records WHERE id = ?", (record_id,)).fetchall()
                    exporting = self._export_requested and self._export_ready
                    if exporting:
                        for row in rows:
                            self._best_effort_export(conn, export_outbox.track_live, row[0])
                    configured = _calendly_erasure_tracking_required()
                    cursor.executemany("INSERT OR IGNORE INTO pending_calendly_purges(call_id) VALUES(?)",
                                       [(row[0],) for row in rows if configured or row[1] != 0])
                    cursor.execute("DELETE FROM call_records WHERE id = ?", (record_id,))
                    deleted = cursor.rowcount > 0
                    if exporting:
                        self._best_effort_export(conn, export_outbox.enqueue_deleted, rows)
                    conn.commit()
                    return deleted
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        deleted = await loop.run_in_executor(None, _delete_sync)
        await self.retry_pending_calendly_purges()
        return deleted
    
    async def delete_before(self, before_date: datetime) -> int:
        """Delete all records before a date. Returns count deleted."""
        if not self._enabled:
            return 0
        
        def _delete_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    self._begin_history_write(conn)
                    rows = cursor.execute("SELECT call_id, calendly_erasure_required FROM call_records WHERE start_time < ?", (before_date.isoformat(),)).fetchall()
                    exporting = self._export_requested and self._export_ready
                    if exporting:
                        for row in rows:
                            self._best_effort_export(conn, export_outbox.track_live, row[0])
                    configured = _calendly_erasure_tracking_required()
                    cursor.executemany("INSERT OR IGNORE INTO pending_calendly_purges(call_id) VALUES(?)",
                                       [(row[0],) for row in rows if configured or row[1] != 0])
                    cursor.execute(
                        "DELETE FROM call_records WHERE start_time < ?",
                        (before_date.isoformat(),)
                    )
                    deleted = cursor.rowcount
                    if exporting:
                        self._best_effort_export(conn, export_outbox.enqueue_deleted, rows)
                    conn.commit()
                    return deleted
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        deleted = await loop.run_in_executor(None, _delete_sync)
        await self.retry_pending_calendly_purges()
        return deleted

    async def retry_pending_calendly_purges(self) -> None:
        """Retry bounded cross-store erasure without blocking history deletion.

        Call IDs are queued atomically with deletion, so a crash or an unavailable
        Calendly journal cannot lose the erasure obligation. No caller data is
        copied to the queue. Scrub outside the history lock; remove only after
        success. Repeated/concurrent scrubs are idempotent.
        """
        if not self._enabled and not Path(self._db_path).is_file():
            return

        def _retry_sync():
            try:
                with self._lock:
                    conn = self._get_connection()
                    try:
                        # Disabling new history collection does not revoke an
                        # already committed erasure obligation. Older/disabled
                        # stores without this queue have no work to retry here.
                        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_calendly_purges'").fetchone():
                            return
                        calls = [r[0] for r in conn.execute("SELECT call_id FROM pending_calendly_purges LIMIT 100")]
                    finally:
                        conn.close()
                if not calls:
                    return
                from src.core.calendly_store import scrub_deleted_calls
                if not scrub_deleted_calls(calls):
                    logger.debug("Calendly erasure deferred; journal absent and retry retained")
                    return
                with self._lock:
                    conn = self._get_connection()
                    try:
                        conn.executemany("DELETE FROM pending_calendly_purges WHERE call_id=?", [(c,) for c in calls])
                        conn.commit()
                    finally:
                        conn.close()
            except Exception as exc:  # noqa: BLE001 - erasure retry must not fail history deletion
                logger.warning("Calendly erasure deferred (%s); history deletion completed and retry retained", type(exc).__name__)

        await asyncio.get_running_loop().run_in_executor(None, _retry_sync)
    
    async def get_stats(
        self,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        *,
        normalize_time: bool = False,
        summary_only: bool = False,
        by_agent: bool = False,
        **filters: Any,
    ) -> Dict[str, Any]:
        """
        Get aggregate statistics for the dashboard.

        Accepts the history filters and excludes internal Call AVA attempts from totals.
        
        Returns:
            Dictionary with stats: total_calls, avg_duration, outcomes, providers, etc.
        """
        if not self._enabled:
            return {}
        
        def _stats_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    if normalize_time:
                        conn.create_function("call_utc", 1, _utc_stamp, deterministic=True)
                    if by_agent:
                        conn.execute("BEGIN")  # Keep the capped Agent breakdown and total on one snapshot.
                    cursor = conn.cursor()
                    
                    conditions, params = self._build_filter_conditions(
                        start_date=start_date, end_date=end_date, normalize_time=normalize_time, **filters
                    )
                    conditions.append(ordinary_call_predicate(conn))
                    where_clause = " AND ".join(conditions)
                    
                    # Total calls and duration stats
                    cursor.execute(f"""
                        SELECT 
                            COUNT(*) as total_calls,
                            AVG(duration_seconds) as avg_duration,
                            MAX(duration_seconds) as max_duration,
                            MIN(duration_seconds) as min_duration,
                            SUM(duration_seconds) as total_duration,
                            AVG(avg_turn_latency_ms) as avg_latency,
                            SUM(total_turns) as total_turns,
                            SUM(barge_in_count) as total_barge_ins
                        FROM call_records WHERE {where_clause}
                    """, params)
                    row = cursor.fetchone()
                    stats = {
                        "total_calls": row[0] or 0,
                        "avg_duration_seconds": round(row[1] or 0, 2),
                        "max_duration_seconds": round(row[2] or 0, 2),
                        "min_duration_seconds": round(row[3] or 0, 2),
                        "total_duration_seconds": round(row[4] or 0, 2),
                        "avg_latency_ms": round(row[5] or 0, 2),
                        "total_turns": row[6] or 0,
                        "total_barge_ins": row[7] or 0,
                    }
                    
                    # Outcome breakdown
                    cursor.execute(f"""
                        SELECT outcome, COUNT(*) as count
                        FROM call_records WHERE {where_clause}
                        GROUP BY outcome
                    """, params)
                    stats["outcomes"] = {row[0]: row[1] for row in cursor.fetchall()}
                    
                    if summary_only:
                        # Historic completed/transferred outcomes do not establish whether
                        # Asterisk confirmed an answer on the original caller channel.
                        cursor.execute(f"""SELECT COUNT(*) FROM call_records WHERE {where_clause} AND
                            CASE WHEN json_valid(diagnostics_snapshot) THEN
                                json_extract(diagnostics_snapshot, '$.stage_events.v') = 1 AND
                                json_extract(diagnostics_snapshot, '$.stage_events.events.caller_answered.source') = 'asterisk' AND
                                json_type(diagnostics_snapshot, '$.stage_events.events.caller_answered.at_ms') = 'integer' AND
                                json_extract(diagnostics_snapshot, '$.stage_events.events.caller_answered.at_ms') >= 0
                            ELSE 0 END""", params)
                        stats["answered"] = cursor.fetchone()[0]
                        stats["answer_unknown"] = stats["total_calls"] - stats["answered"]
                        if by_agent:
                            cursor.execute(f"""SELECT context_name,COUNT(*) AS n FROM call_records
                                WHERE {where_clause} GROUP BY context_name
                                ORDER BY n DESC,context_name LIMIT 8""", params)
                            stats["agent_counts"] = [(name, count) for name, count in cursor]
                        return stats

                    # Provider usage
                    cursor.execute(f"""
                        SELECT provider_name, COUNT(*) as count
                        FROM call_records WHERE {where_clause}
                        GROUP BY provider_name
                    """, params)
                    stats["providers"] = {row[0]: row[1] for row in cursor.fetchall()}
                    
                    # Pipeline usage
                    cursor.execute(f"""
                        SELECT pipeline_name, COUNT(*) as count
                        FROM call_records WHERE {where_clause} AND pipeline_name IS NOT NULL
                        GROUP BY pipeline_name
                    """, params)
                    stats["pipelines"] = {row[0]: row[1] for row in cursor.fetchall()}
                    
                    # Context usage
                    cursor.execute(f"""
                        SELECT context_name, COUNT(*) as count
                        FROM call_records WHERE {where_clause} AND context_name IS NOT NULL
                        GROUP BY context_name
                    """, params)
                    stats["contexts"] = {row[0]: row[1] for row in cursor.fetchall()}
                    
                    # Calls per day (last 30 days)
                    cursor.execute(f"""
                        SELECT DATE(start_time) as day, COUNT(*) as count
                        FROM call_records 
                        WHERE {where_clause}
                        GROUP BY DATE(start_time)
                        ORDER BY day DESC
                        LIMIT 30
                    """, params)
                    stats["calls_per_day"] = [
                        {"date": row[0], "count": row[1]} 
                        for row in cursor.fetchall()
                    ]
                    
                    # Top callers
                    cursor.execute(f"""
                        SELECT caller_number, COUNT(*) as count
                        FROM call_records 
                        WHERE {where_clause} AND caller_number IS NOT NULL
                        GROUP BY caller_number
                        ORDER BY count DESC
                        LIMIT 10
                    """, params)
                    stats["top_callers"] = [
                        {"number": row[0], "count": row[1]} 
                        for row in cursor.fetchall()
                    ]
                    
                    # Tool usage stats
                    cursor.execute(f"""
                        SELECT COUNT(*) FROM call_records 
                        WHERE {where_clause} AND tool_calls != '[]'
                    """, params)
                    stats["calls_with_tools"] = cursor.fetchone()[0]
                    
                    # Top tools aggregation (parse JSON tool_calls field)
                    cursor.execute(f"""
                        SELECT tool_calls FROM call_records 
                        WHERE {where_clause} AND tool_calls != '[]'
                    """, params)
                    tool_counts: Dict[str, int] = {}
                    for row in cursor.fetchall():
                        try:
                            tools = json.loads(row[0]) if row[0] else []
                            for tool in tools:
                                name = tool.get("name", "unknown")
                                tool_counts[name] = tool_counts.get(name, 0) + 1
                        except (json.JSONDecodeError, TypeError):
                            pass
                    stats["top_tools"] = dict(sorted(tool_counts.items(), key=lambda x: x[1], reverse=True)[:10])
                    
                    return stats
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _stats_sync)
    
    async def cleanup_old_records(self) -> int:
        """
        Delete records older than retention period.
        
        Returns:
            Number of records deleted
        """
        if not self._enabled or self._retention_days <= 0:
            return 0
        
        # UTC-aware to match stored start_time (ISO with +00:00); a naive local
        # cutoff would string-compare incorrectly against the stored values (LOW-CH4).
        cutoff = datetime.now(timezone.utc) - timedelta(days=self._retention_days)
        deleted = await self.delete_before(cutoff)
        if deleted > 0:
            logger.info(f"Cleaned up {deleted} old call history records (retention: {self._retention_days} days)")
        return deleted
    
    async def get_distinct_values(self, column: str) -> List[str]:
        """Get distinct values for a column (for filter dropdowns)."""
        if not self._enabled:
            return []
        
        valid_columns = ['provider_name', 'pipeline_name', 'context_name', 'outcome']
        if column not in valid_columns:
            return []
        
        def _get_sync():
            with self._lock:
                conn = self._get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute(f"""
                        SELECT DISTINCT {column} FROM call_records 
                        WHERE {column} IS NOT NULL
                        ORDER BY {column}
                    """)
                    return [row[0] for row in cursor.fetchall()]
                finally:
                    conn.close()
        
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _get_sync)


# Global instance (lazy initialization)
_call_history_store: Optional[CallHistoryStore] = None
_call_history_init_lock = threading.Lock()


def get_call_history_store() -> CallHistoryStore:
    """Get the global call history store instance."""
    global _call_history_store
    if _call_history_store is None:
        with _call_history_init_lock:
            if _call_history_store is None:
                _call_history_store = CallHistoryStore()
    return _call_history_store


async def get_call_history_store_async() -> CallHistoryStore:
    """Acquire the process singleton without blocking an event loop on first open."""
    if _call_history_store is None:
        return await asyncio.to_thread(get_call_history_store)
    return get_call_history_store()
