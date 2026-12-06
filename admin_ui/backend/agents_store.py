"""Agents store — source of truth for agent (context) configuration.
Write path lives here (admin_ui). The engine reads this DB via src/core/agent_store.py.
Spec: archived/AVAOperatorVersion.md §3 + 2026-05-23-v1-implementation-spec.md §5."""
import json, os, re, sqlite3, stat, uuid
from datetime import datetime, timezone
from pathlib import Path

DB_DEFAULT = "/app/data/operator/agents.db"
# Version 1 is the legacy Context import. Version 8 dates a proven Admin upgrade.
HOME_8_UPGRADE = 8
_TEXT_OWNERSHIP_COLUMNS = ("greeting_owned_at", "prompt_owned_at", "greeting_owned_hash", "prompt_owned_hash")
_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_PRIVATE_MODE = stat.S_IRUSR | stat.S_IWUSR

NULLABLE_MIGRATION_COLUMNS = {
    "email_recipient", "email_from", "email_enabled", "tool_configs_json",
    "hangup_policy_json", "avatar_preset", "avatar_image", "greeting_owned_at", "prompt_owned_at", "greeting_owned_hash", "prompt_owned_hash",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    extension TEXT,
    role_label TEXT,
    provider TEXT NOT NULL,
    voice TEXT,
    greeting TEXT,
    greeting_owned_at TEXT,
    prompt_owned_at TEXT,
    greeting_owned_hash TEXT,
    prompt_owned_hash TEXT,
    prompt TEXT NOT NULL,
    tools_json TEXT,
    tool_configs_json TEXT,             -- v7.4: structured per-agent tool-scope policies
    hangup_policy_json TEXT,             -- Per-agent end-call marker strategy and values
    mcp_json TEXT,                    -- NOTE: not read at runtime — MCP is configured globally, not per-agent (audit LOW-T2). Stored/round-tripped only.
    audio_profile TEXT,
    extra_json TEXT,                 -- D3: pipeline, background_music, phase tools, disable flags, anything else
    is_operator_managed INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    source_file TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    notes TEXT,
    email_recipient TEXT,
    email_from TEXT,
    avatar_preset TEXT,               -- UI only: NULL defaults to male
    avatar_image TEXT,                -- UI only: validated thumbnail data URL
    email_enabled INTEGER             -- tri-state: NULL=inherit, 0=off, 1=on
);
CREATE INDEX IF NOT EXISTS idx_agents_slug ON agents(slug);
CREATE INDEX IF NOT EXISTS idx_agents_mgmt ON agents(is_operator_managed);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agents_default ON agents(is_default) WHERE is_default = 1;
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL,
    contexts_hash TEXT
);
"""

def slugify(name: str) -> str:
    s = _SLUG_RE.sub("_", name.strip().lower().replace("-", "_")).strip("_")[:64]
    return re.sub(r"_+", "_", s)

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()

def has_agent_routing(provider, extra_json) -> bool:
    """An agent must have either a monolithic provider or a pipeline (in extra_json)."""
    if (provider or "").strip():
        return True
    try:
        extra = json.loads(extra_json) if isinstance(extra_json, str) else extra_json
    except (json.JSONDecodeError, TypeError):
        extra = {}
    return bool(isinstance(extra, dict) and str(extra.get("pipeline") or "").strip())

def _set_private_regular_mode(path: str, *, remove_extra_only: bool) -> None:
    """Check and chmod the same regular inode without following a replacement symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            mode = os.fstat(fd).st_mode
            if stat.S_ISREG(mode):
                private_mode = stat.S_IMODE(mode) & _PRIVATE_MODE if remove_extra_only else _PRIVATE_MODE
                os.fchmod(fd, private_mode)
        finally:
            os.close(fd)
    except OSError:
        pass

def _drop_extra_mode_bits(path: str) -> None:
    """Keep only owner read and write on ``path`` when it is an existing regular file.

    Every other bit is removed, including owner execute, setuid, setgid and sticky.
    Bits are only removed, never added, so a file that is already stricter stays as it is.
    A path that is missing, is a symlink or is otherwise not a regular file, and a refused
    chmod, leave the mode unchanged.
    """
    _set_private_regular_mode(path, remove_extra_only=True)

def _make_private(path: str) -> None:
    """Set ``path`` to 0600 when it is an existing regular file.

    A path that is missing, is a symlink or is otherwise not a regular file, and a refused
    chmod, leave the mode unchanged.
    """
    _set_private_regular_mode(path, remove_extra_only=False)

class AgentsStore:
    COLUMNS = ["id","slug","display_name","extension","role_label","provider","voice",
               "greeting","prompt","tools_json","tool_configs_json","hangup_policy_json","mcp_json","audio_profile","extra_json",
               "is_operator_managed","is_active","is_default","source_file",
               "created_at","updated_at","notes",
               "email_recipient","email_from","email_enabled","avatar_preset","avatar_image",
               "greeting_owned_at","prompt_owned_at","greeting_owned_hash","prompt_owned_hash"]

    def __init__(self, db_path: str = None, *, existing_only: bool = False):
        # Honor AGENTS_DB_PATH so a relocated DB is written/read consistently with
        # the engine reader; falls back to the historical default when unset.
        db_path = db_path or os.getenv("AGENTS_DB_PATH", DB_DEFAULT)
        self.db_path = db_path
        self._writing_agents = False
        parent = os.path.dirname(db_path)
        if parent and not existing_only:
            os.makedirs(parent, exist_ok=True)
        # SQLite places the -wal and -shm files next to the resolved file, so work on
        # that path. The in-memory and empty names have no file at a path the store can
        # chmod (the empty name opens a temporary database that SQLite manages itself),
        # and the empty name must not resolve to the working directory.
        name = os.fsdecode(db_path)
        real_path = None if name in ("", ":memory:") else os.path.realpath(name)
        if real_path:
            # SQLite gives the sidecars it creates the main file's mode, so keep only
            # owner read and write on an existing file before it connects. A file that
            # does not exist yet cannot be tightened first.
            _drop_extra_mode_bits(real_path)
        # The configured symlink may move after the permission pass. Open the
        # same resolved target that the permission updates use.
        self.conn = (sqlite3.connect(Path(real_path).as_uri() + "?mode=rw", uri=True)
                     if existing_only and real_path else sqlite3.connect(real_path if real_path is not None else db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._ensure_schema_sync()
        if real_path:
            # Set 0600 on the main file and on each sidecar that exists, including
            # sidecars that SQLite created during open or an earlier version left behind.
            for path in (real_path, real_path + "-wal", real_path + "-shm"):
                _make_private(path)

    def _ensure_schema_sync(self):
        """Apply additive migrations for existing installs and verify them.

        SQLite has limited ALTER TABLE support; we only add nullable columns
        when missing — never drop or rename. A partially migrated store must
        fail during initialization instead of serving requests whose writes
        reference columns that do not exist.
        """
        migration_error = None
        try:
            existing = {str(r[1]) for r in
                        self.conn.execute("PRAGMA table_info(agents)").fetchall()}
            with self.conn:
                if {"avatar_preset", "avatar_image"} <= existing and existing.isdisjoint(_TEXT_OWNERSHIP_COLUMNS):
                    # The 7.x Admin schema has avatars but no ownership columns.
                    # Neither a new 8.0 store nor the engine's Context importer
                    # starts in this shape. Record the date atomically with ALTER.
                    self.conn.execute("BEGIN IMMEDIATE")
                    existing = {r[1] for r in self.conn.execute("PRAGMA table_info(agents)")}
                    if existing.isdisjoint(_TEXT_OWNERSHIP_COLUMNS):
                        self.conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(?,?)",
                                          (HOME_8_UPGRADE, _now()))
                for column in ("avatar_preset", "avatar_image", *_TEXT_OWNERSHIP_COLUMNS):
                    if column not in existing:
                        self.conn.execute(f"ALTER TABLE agents ADD COLUMN {column} TEXT")
                if "email_recipient" not in existing:
                    self.conn.execute("ALTER TABLE agents ADD COLUMN email_recipient TEXT")
                if "email_from" not in existing:
                    self.conn.execute("ALTER TABLE agents ADD COLUMN email_from TEXT")
                if "email_enabled" not in existing:
                    self.conn.execute("ALTER TABLE agents ADD COLUMN email_enabled INTEGER")
                if "tool_configs_json" not in existing:
                    self.conn.execute("ALTER TABLE agents ADD COLUMN tool_configs_json TEXT")
                if "hangup_policy_json" not in existing:
                    self.conn.execute("ALTER TABLE agents ADD COLUMN hangup_policy_json TEXT")
        except sqlite3.Error as exc:
            migration_error = exc

        actual = {
            str(r[1]) for r in self.conn.execute("PRAGMA table_info(agents)").fetchall()
        }
        missing = sorted(NULLABLE_MIGRATION_COLUMNS - actual)
        if missing:
            raise RuntimeError(
                f"agents schema migration incomplete; missing columns: {', '.join(missing)}"
            ) from migration_error

    def upgrade_legacy_resource_policies(self) -> int:
        from services.agent_writes import audit_mutation
        from services.config_actor import MIGRATION
        try:
            return audit_mutation(self, self._upgrade_resource_policies, actor=MIGRATION,
                                 summary="Migrate legacy calendar policies")[0]
        except (sqlite3.Error, json.JSONDecodeError, TypeError):
            return 0

    def _upgrade_resource_policies(self) -> int:
        """Idempotently promote legacy calendar selections into tool_configs_json.

        Early v7.4 development databases stored Context ``tool_overrides`` in
        extra_json while the Agent runtime only read transfer policies. Keep the
        original extra payload intact, but make Google/Microsoft bindings visible
        and enforceable as first-class Agent policies.
        """
        changed = 0
        rows = self.conn.execute(
            "SELECT id, tool_configs_json, extra_json FROM agents"
        ).fetchall()
        for row in rows:
            current = json.loads(row["tool_configs_json"]) if row["tool_configs_json"] else {}
            extra = json.loads(row["extra_json"]) if row["extra_json"] else {}
            overrides = extra.get("tool_overrides") if isinstance(extra, dict) else None
            if not isinstance(current, dict) or not isinstance(overrides, dict):
                continue
            merged = dict(current)
            google = overrides.get("google_calendar") or {}
            selected = google.get("selected_calendars") if isinstance(google, dict) else None
            if "google_calendar" not in merged and isinstance(selected, list):
                keys = list(dict.fromkeys(str(key).strip() for key in selected if str(key).strip()))
                merged["google_calendar"] = {
                    "calendar_policy": "selected" if keys else "none",
                    "calendar_keys": keys,
                }
            microsoft = overrides.get("microsoft_calendar") or {}
            selected = microsoft.get("selected_accounts") if isinstance(microsoft, dict) else None
            if "microsoft_calendar" not in merged and isinstance(selected, list):
                keys = list(dict.fromkeys(str(key).strip() for key in selected if str(key).strip()))
                merged["microsoft_calendar"] = {
                    "account_policy": "selected" if keys else "none",
                    "account_keys": keys,
                }
            if merged != current:
                self.conn.execute(
                    "UPDATE agents SET tool_configs_json=? WHERE id=?",
                    (json.dumps(merged, sort_keys=True), row["id"]),
                )
                changed += 1
        return changed

    def close(self):
        """Close the underlying sqlite connection. Safe to call more than once."""
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- reads -------------------------------------------------------------
    def get_by_slug(self, slug):  # -> dict | None
        r = self.conn.execute("SELECT * FROM agents WHERE slug=?", (slug,)).fetchone()
        return dict(r) if r else None

    def list_all(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM agents ORDER BY is_active DESC, created_at")]

    def get_default(self):
        r = self.conn.execute(
            "SELECT * FROM agents WHERE is_default=1 AND is_active=1").fetchone()
        return dict(r) if r else None

    def count_active(self, operator_managed_only: bool = False) -> int:
        q = "SELECT COUNT(*) FROM agents WHERE is_active=1"
        if operator_managed_only:
            q += " AND is_operator_managed=1"
        return self.conn.execute(q).fetchone()[0]

    def has_schema_migration(self, version: int) -> bool:
        """Return whether a durable one-time migration marker exists."""
        return self.conn.execute(
            "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
        ).fetchone() is not None

    # -- writes ------------------------------------------------------------
    def create(self, **fields):
        from services.agent_writes import store_operation
        return store_operation(self, "create", fields.pop("slug", None), fields)[0]

    def update(self, slug, **fields):
        from services.agent_writes import store_operation
        return store_operation(self, "update", slug, fields)[0]

    def set_default(self, slug):
        from services.agent_writes import store_operation
        return store_operation(self, "set_default", slug, {})[0]

    def set_active(self, slug, active):
        from services.agent_writes import store_operation
        return store_operation(self, "set_active", slug, {"is_active": active})[0]

    def delete(self, slug):
        from services.agent_writes import store_operation
        return store_operation(self, "delete", slug, {})[0]

    def _create(self, *, display_name, provider=None, prompt, slug=None, extension=None,
               role_label=None, voice=None, greeting=None, tools_json=None,
               tool_configs_json=None, hangup_policy_json=None, mcp_json=None, audio_profile=None, extra_json=None,
               is_operator_managed=1, source_file=None, notes=None,
               email_recipient=None, email_from=None, email_enabled=None,
               avatar_preset=None, avatar_image=None, greeting_owned_at=None, prompt_owned_at=None,
               greeting_owned_hash=None, prompt_owned_hash=None, is_active=1) -> dict:
        slug = slug or slugify(display_name)
        if not slug or not _SLUG_RE.sub("", slug) == slug:
            raise ValueError(f"invalid slug: {slug!r}")
        if self.get_by_slug(slug):
            raise ValueError(f"slug exists: {slug}")
        now = _now()
        provider = provider or ""
        self.conn.execute(
            """INSERT INTO agents (id,slug,display_name,extension,role_label,provider,
               voice,greeting,prompt,tools_json,tool_configs_json,hangup_policy_json,mcp_json,audio_profile,extra_json,
               is_operator_managed,is_active,is_default,source_file,created_at,updated_at,notes,
               email_recipient,email_from,email_enabled,avatar_preset,avatar_image,greeting_owned_at,prompt_owned_at,greeting_owned_hash,prompt_owned_hash)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), slug, display_name, extension, role_label, provider,
             voice, greeting, prompt, tools_json, tool_configs_json, hangup_policy_json, mcp_json, audio_profile, extra_json,
             is_operator_managed, int(bool(is_active)), source_file, now, now, notes,
             email_recipient, email_from, email_enabled, avatar_preset, avatar_image, greeting_owned_at, prompt_owned_at,
             greeting_owned_hash, prompt_owned_hash))
        if is_active:
            self._ensure_default_invariant()
        return self.get_by_slug(slug)

    def _update(self, slug, *, preserve_default=False, **fields) -> dict:
        allowed = set(self.COLUMNS) - {"id","slug","created_at","is_default"}
        current = self.get_by_slug(slug)
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed: raise ValueError(f"field not updatable: {k}")
            if current is not None and current[k] != v:
                sets.append(f"{k}=?"); vals.append(v)
        if not sets:
            return current
        if "is_active" in fields and not fields["is_active"]:
            sets.append("is_default=0")
        sets.append("updated_at=?"); vals.append(_now()); vals.append(slug)
        self.conn.execute(f"UPDATE agents SET {', '.join(sets)} WHERE slug=?", vals)
        if not preserve_default:
            self._ensure_default_invariant()
        return self.get_by_slug(slug)

    def _set_default(self, slug):
        # Validate target first — only clear the existing default when we know the new
        # target exists and is active, so an invalid request never leaves zero defaults.
        r = self.conn.execute(
            "SELECT slug FROM agents WHERE slug=? AND is_active=1", (slug,)).fetchone()
        if r is None:
            return  # invalid / inactive target — leave current default untouched
        self.conn.execute("UPDATE agents SET is_default=0 WHERE is_default=1")
        self.conn.execute(
            "UPDATE agents SET is_default=1 WHERE slug=?", (slug,))
        self._ensure_default_invariant()

    def _set_active(self, slug, active: bool):
        self.conn.execute("UPDATE agents SET is_active=?, is_default=CASE WHEN ?=0 THEN 0 ELSE is_default END, updated_at=? WHERE slug=? AND is_active!=?",
                          (int(active), int(active), _now(), slug, int(active)))
        return self._ensure_default_invariant()

    def _delete(self, slug):
        self.conn.execute("DELETE FROM agents WHERE slug=?", (slug,))
        return self._ensure_default_invariant()

    def _ensure_default_invariant(self):
        """Exactly-one-default among active agents (spec §8.1).
        Returns the promoted slug if a promotion happened (A4 surfaces it in UI), else None."""
        if self.get_default() is not None:
            return None
        r = self.conn.execute(
            "SELECT slug FROM agents WHERE is_active=1 ORDER BY created_at LIMIT 1").fetchone()
        if r is None:
            return None   # no active agents — UI shows empty state; engine uses fallback prompt
        self.conn.execute("UPDATE agents SET is_default=0 WHERE is_default=1")
        self.conn.execute("UPDATE agents SET is_default=1 WHERE slug=?", (r[0],))
        return r[0]
