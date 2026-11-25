"""Append-only configuration history. A pending write can finish exactly once."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import quote



IMPORT_FILE_STATES = frozenset({"restored", "unchanged", "external change", "restore failed", "recovery evidence unavailable"})


@dataclass(frozen=True)
class Actor:
    id: str
    type: Literal["user", "assistant-approved", "system", "migration", "external"]
    principal_id: str | None = None


@dataclass(frozen=True)
class Revision:
    rev: int
    ts: str
    actor_id: str
    actor_type: str
    approved_by: str | None
    target: str
    summary: str
    changes: list[dict]
    inverse: list[dict]
    base_hash: str
    new_hash: str
    has_secret_change: bool
    apply_plan: dict | None
    state: str
    fail_reason: str | None
    undo_of: int | None
    group_id: str | None
    actor_principal_id: str | None = None

    @classmethod
    def from_row(cls, row):
        if row is None:
            return None
        fields = dict(row)
        for key in ("changes", "inverse", "apply_plan"):
            if fields[key] is not None:
                fields[key] = json.loads(fields[key])
        fields["has_secret_change"] = bool(fields["has_secret_change"])
        return cls(**fields)


def _serialized_changes(changes, target, secret_names):
    from services.config_diff import redact

    for item in changes:
        if (not isinstance(item, dict) or set(item) != {"path", "before", "after"}
                or not isinstance(item["path"], str) or not item["path"]):
            raise ValueError("invalid revision change")
    if redact(changes, target=target, secret_names=secret_names) != changes:
        raise ValueError("unredacted secret")
    return json.dumps(changes, allow_nan=False)


class JournalNotReady(Exception):
    """A diagnostics reader cannot use this journal until its owner finishes upgrading it."""


def _require_public_schema(db):
    from services.revision_privacy import PUBLIC_SCHEMA_VERSION
    try:
        version = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        if version != PUBLIC_SCHEMA_VERSION or db.execute("SELECT 1 FROM revision_privacy_cleanup LIMIT 1").fetchone():
            raise JournalNotReady()
    except sqlite3.DatabaseError:
        raise JournalNotReady() from None


def _restrict_file(path):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Invalid revision journal file")
        if stat.S_IMODE(info.st_mode) != 0o600:
            # A raw open/fchmod/close here can release another thread's SQLite
            # advisory locks. Change metadata without opening the database inode.
            os.chmod(path, 0o600, follow_symlinks=False)
        return True
    except FileNotFoundError:
        # SQLite can remove its own sidecars after we inspect their metadata.
        return False


def _prepare_files(path):
    exists = _restrict_file(path)
    for suffix in ("-wal", "-shm", "-journal"):
        _restrict_file(path.with_name(path.name + suffix))
    if not exists:
        # SQLite's Unix VFS creates the main file with the requested private
        # mode before any connection can write. The template is never a DB inode.
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".revision-mode-") as template:
            os.fchmod(template.fileno(), 0o600)
            uri = path.absolute().as_uri() + "?mode=rwc&modeof=" + quote(template.name, safe="")
            with closing(sqlite3.connect(uri, uri=True, timeout=2)):
                pass
        _restrict_file(path)


def _enable_wal(db):
    # Simultaneous transactions upgrading a rollback journal can receive BUSY
    # immediately, even with a busy handler installed. Retry only contention.
    deadline = time.monotonic() + 2
    db.execute("PRAGMA busy_timeout=100")
    try:
        while True:
            try:
                if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal":
                    return
                if time.monotonic() >= deadline:
                    raise sqlite3.OperationalError("Unable to enable WAL for revision history")
            except sqlite3.OperationalError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xff
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or time.monotonic() >= deadline:
                    raise
            time.sleep(0.025)
    finally:
        db.execute("PRAGMA busy_timeout=2000")


class RevisionStore:
    def __init__(self, db_path: str | Path | None = None, *, read_only: bool = False):
        from services.admin_state_migration import journal_path
        self.path = Path(db_path) if db_path else journal_path()
        self.read_only = read_only
        if read_only:
            return
        from services.journal_rekey import recover_journal_key
        recover_journal_key(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _prepare_files(self.path)
        with self._connect() as db:
            _enable_wal(db)
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS config_revisions(
                rev INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
                actor_id TEXT NOT NULL, actor_type TEXT NOT NULL, approved_by TEXT,
                target TEXT NOT NULL, summary TEXT NOT NULL, changes TEXT NOT NULL,
                inverse TEXT NOT NULL, base_hash TEXT NOT NULL, new_hash TEXT NOT NULL,
                has_secret_change INTEGER NOT NULL, apply_plan TEXT, state TEXT NOT NULL
                CHECK(state IN ('pending','committed','failed')), fail_reason TEXT,
                undo_of INTEGER REFERENCES config_revisions(rev))""")
            db.execute("CREATE INDEX IF NOT EXISTS revisions_by_target ON config_revisions(target,rev)")
            db.execute("CREATE INDEX IF NOT EXISTS revisions_pending ON config_revisions(rev) WHERE state='pending'")
            db.execute("INSERT OR IGNORE INTO schema_migrations VALUES (1,?)", (self._now(),))
            db.execute("CREATE TABLE IF NOT EXISTS observation_flags(name TEXT PRIMARY KEY, observed_at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS config_state(target TEXT PRIMARY KEY, hash TEXT NOT NULL, flat TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS revision_checkpoints(
                rev INTEGER PRIMARY KEY REFERENCES config_revisions(rev), flat TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations VALUES (2,?)", (self._now(),))

            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=3").fetchone():
                db.execute("ALTER TABLE config_revisions ADD COLUMN group_id TEXT")
                db.execute("""UPDATE config_revisions SET group_id=json_extract(apply_plan,'$.group_id'),
                            apply_plan=NULL WHERE json_type(apply_plan,'$.group_id')='text'""")
                db.execute("CREATE INDEX revisions_by_group ON config_revisions(group_id,rev)")
                db.execute("INSERT INTO schema_migrations VALUES (3,?)", (self._now(),))

            if 'actor_principal_id' not in {row[1] for row in db.execute('PRAGMA table_info(config_revisions)')}:
                db.execute('ALTER TABLE config_revisions ADD COLUMN actor_principal_id TEXT')
            from services.revision_privacy import upgrade
            db.execute("CREATE TABLE IF NOT EXISTS revision_privacy_cleanup(version INTEGER PRIMARY KEY)")
            upgrade(self, db)
            pending = db.execute("SELECT version FROM revision_privacy_cleanup").fetchall()
            if pending:
                # A reader can retain old WAL frames. Keep a durable retry flag
                # until both the main file and every old frame have been replaced.
                db.commit()
                db.execute("VACUUM")
                if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0:
                    db.executemany("DELETE FROM revision_privacy_cleanup WHERE version=?", [(row[0],) for row in pending])

    @property
    def privacy_key(self):
        from src.core.revision_privacy import _installation_key_and_identity
        from services.journal_rekey import contains_private_state
        cached = getattr(self, "_key_cache", None)
        key_path = self.path.with_name("revision-state.key")
        try:
            info = key_path.lstat()
            stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        except FileNotFoundError:
            stamp = None
        if cached is not None:
            if stamp != cached[1]:
                raise RuntimeError("The private key changed; reopen the revision journal.")
            return cached[0]
        may_create = stamp is None and not contains_private_state(self.path)
        try:
            # A second worker can publish the first key and commit keyed rows
            # between our lstat and state query. Read that key without minting a
            # replacement for a journal whose published key really was lost.
            self._key_cache = _installation_key_and_identity(self.path, create=may_create)
        except FileNotFoundError:
            raise RuntimeError("The private key is missing; reopen the revision journal.") from None
        return self._key_cache[0]

    def document_digest(self, fingerprint):
        from src.core.revision_privacy import document_digest
        return document_digest(self.privacy_key, fingerprint)

    def list_guards(self, rev):
        with self._connect() as db:
            return dict(db.execute("SELECT path,digest FROM revision_list_guards WHERE rev=?", (rev,)))

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    @contextmanager
    def _connect(self):
        if self.read_only:
            with self._read_connection() as db:
                yield db
            return
        # A store whose database was removed must not recreate an unprotected
        # empty file behind the initializer's back.
        uri = self.path.absolute().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    @contextmanager
    def _read_connection(self):
        if self.path.is_symlink():
            raise JournalNotReady()
        uri = self.path.absolute().as_uri() + "?mode=ro"
        try:
            wal = self.path.with_name(self.path.name + "-wal")
            shm = self.path.with_name(self.path.name + "-shm")
            if wal.exists() != shm.exists():
                raise JournalNotReady()
            if not wal.exists():
                # SQLite mode=ro may create WAL and SHM for a checkpointed database.
                # Screen the main file without side effects before opening a live reader.
                with closing(sqlite3.connect(uri + "&immutable=1", uri=True)) as probe:
                    _require_public_schema(probe)
            db = sqlite3.connect(uri, uri=True, timeout=2)
        except sqlite3.DatabaseError:
            raise JournalNotReady() from None
        with closing(db):
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            # Recheck the actual WAL-aware transaction used by the caller.
            _require_public_schema(db)
            yield db

    def append_access_event(self, event):
        """Publish one committed, non-reversible account administration event."""
        target = event["target"]
        group = "access:" + event["event_id"]
        imported = re.fullmatch(r"import:([0-9a-f]{32}):((?:user|api_token):[0-9a-f]{32}|service identities)", event["event_id"])
        if imported and event["summary"] == "Backup imported" and target == imported.group(2):
            group = imported.group(1)
        elif target not in {"mcp_server", "call_ava", "chat_activity", "ava_bot"} and not target.startswith(("user:", "api_token:")):
            raise ValueError("Invalid access revision target")
        changes = json.loads(event["changes"])
        forward = _serialized_changes(changes, target, ())
        secret = any(side == {"secret": True} for item in changes for side in (item["before"], item["after"]))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM config_revisions WHERE group_id=? AND target=?", (group, target)).fetchone():
                return
            db.execute("""INSERT INTO config_revisions(ts,actor_id,actor_principal_id,actor_type,target,summary,changes,inverse,
                base_hash,new_hash,has_secret_change,state,group_id) VALUES(?,?,?,?,?,?,?,'[]','','',?,'committed',?)""",
                (event["ts"], event["actor"] or "system", event["actor_principal_id"], "user" if event["actor"] else "system", target,
                 event["summary"], forward, secret, group))

    def record_vault_adoption(self, actor, operation, count):
        """Commit explicit operator approval before the replacement becomes scannable."""
        group = "vault-adoption:" + operation
        target = "knowledge:vault-adoption"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT rev FROM config_revisions WHERE group_id=? AND target=?",
                             (group, target)).fetchone()
            if row:
                return row[0]
            changes = [{"path": "note_count", "before": {"missing": True}, "after": count}]
            result = db.execute("""INSERT INTO config_revisions
                (ts,actor_id,actor_principal_id,actor_type,target,summary,changes,inverse,
                 base_hash,new_hash,has_secret_change,state,group_id)
                VALUES(?,?,?,'user',?,'Knowledge vault adoption approved',?,'[]','','',0,'committed',?)""",
                (self._now(), actor.id, actor.principal_id, target, json.dumps(changes), group))
            return result.lastrowid

    def begin(self, *, target: str, actor: Actor, summary: str, changes: list[dict], inverse: list[dict],
              base_hash: str, new_hash: str, has_secret_change: bool, apply_plan: dict | None = None,
              approved_by: str | None = None, undo_of: int | None = None, secret_names=(), checkpoint=None, group_id=None, list_guards=None) -> int:
        if target not in ("yaml", "yaml:base", "env") and not (target.startswith("agent:") and target[6:]):
            from services.knowledge_writes import valid_target
            if not valid_target(target):
                raise ValueError("unknown revision target")
        if actor.type not in ("user", "assistant-approved", "system", "migration", "external") or not actor.id:
            raise ValueError("invalid revision actor")
        from services.apply_advice import public_steps
        from services.revision_privacy import validate_list_guards
        validate_list_guards(list_guards, changes)
        forward = _serialized_changes(changes, target, secret_names)
        backward = _serialized_changes(inverse, target, secret_names)
        has_secret_change = has_secret_change or any(
            item[key] == {"secret": True} for item in (*changes, *inverse) for key in ("before", "after")
        )
        with self._connect() as db:
            row = db.execute("""INSERT INTO config_revisions(
                ts,actor_id,actor_principal_id,actor_type,approved_by,target,summary,changes,inverse,base_hash,
                new_hash,has_secret_change,apply_plan,state,undo_of,group_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)""", (
                    self._now(), actor.id, actor.principal_id, actor.type, approved_by, target, summary, forward, backward,
                    self.document_digest(base_hash), self.document_digest(new_hash), has_secret_change,
                    json.dumps({"steps": public_steps(apply_plan)}) if apply_plan is not None else None, undo_of, group_id,
                ))
            if list_guards:
                db.executemany("INSERT INTO revision_list_guards(rev,path,digest) VALUES (?,?,?)",
                               [(row.lastrowid, path, digest) for path, digest in list_guards.items()])
            if checkpoint is not None:
                db.execute("INSERT INTO revision_checkpoints VALUES (?,?)",
                           (row.lastrowid, json.dumps(checkpoint, allow_nan=False)))
            return row.lastrowid

    @staticmethod
    def _finish(db, rev, state, reason):
        updated = db.execute("UPDATE config_revisions SET state=?,fail_reason=? WHERE rev=? AND state='pending'",
                             (state, reason, rev))
        if not updated.rowcount:
            existing = db.execute("SELECT state,fail_reason FROM config_revisions WHERE rev=?", (rev,)).fetchone()
            if existing is None or tuple(existing) != (state, reason):
                raise ValueError("revision cannot change state")

        if updated.rowcount:
            if state == "committed":
                db.execute("""INSERT OR REPLACE INTO config_state(target,hash,flat)
                              SELECT r.target,r.new_hash,c.flat FROM config_revisions r
                              JOIN revision_checkpoints c USING(rev) WHERE r.rev=?""", (rev,))
            db.execute("DELETE FROM revision_checkpoints WHERE rev=?", (rev,))

    def record_recovered_gap(self, sources):
        """Commit recovery evidence and marker cursors together before removing markers."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM config_revisions WHERE state='pending' LIMIT 1").fetchone():
                return False
            db.execute("""CREATE TABLE IF NOT EXISTS history_gap_sources(
                id TEXT PRIMARY KEY, acknowledged INTEGER NOT NULL)""")
            pending = []
            for location, events in sources:
                source = location + ":" + events[0][0]
                row = db.execute("SELECT acknowledged FROM history_gap_sources WHERE id=?", (source,)).fetchone()
                offset = row[0] if row else 0
                pending.extend(events[offset:])
                if len(events) > offset:
                    db.execute("INSERT OR REPLACE INTO history_gap_sources VALUES (?,?)", (source, len(events)))
            if not pending:
                return True
            start = min(ts for _, ts, _ in pending)
            end = max(self._now(), max(ts for _, ts, _ in pending))
            insert = """INSERT INTO config_revisions(ts,actor_id,actor_type,target,summary,
                changes,inverse,base_hash,new_hash,has_secret_change,state)
                VALUES(?,?,?,?,?,'[]','[]','','',0,'committed')"""
            confirmed = {}
            for _, ts, targets in pending:
                for target in targets:
                    confirmed[target] = max(confirmed.get(target, ts), ts)
            for target, since in sorted(confirmed.items()):
                recorded = db.execute("""SELECT 1 FROM config_revisions WHERE target=?
                    AND actor_type='external' AND state='committed' AND ts>=? LIMIT 1""", (target,since)).fetchone()
                if not recorded:
                    db.execute(insert, (end, "external", "external", target,
                       "Confirmed write during a history gap. Its field changes could not be reconstructed."))
            db.execute(insert, (end, "system", "system", "history", f"History was incomplete from {start} to {end}."))
        return True

    def baseline(self, target):
        with self._connect() as db:
            row = db.execute("SELECT hash,flat FROM config_state WHERE target=?", (target,)).fetchone()
            return (row["hash"], json.loads(row["flat"])) if row else None

    def agent_observation_targets(self):
        with self._connect() as db:
            previous = dict(db.execute("SELECT target,hash FROM config_state WHERE target LIKE 'agent:%'"))
            for row in db.execute("SELECT DISTINCT target FROM config_revisions WHERE target LIKE 'agent:%' AND state='pending'"):
                previous[row[0]] = None
            scanned = db.execute("SELECT 1 FROM observation_flags WHERE name='agents'").fetchone() is not None
        return scanned, previous

    def knowledge_observation_targets(self):
        """A pending target must be reconciled even if its old baseline still matches."""
        with self._connect() as db:
            tracked = dict(db.execute("SELECT target,hash FROM config_state WHERE target LIKE 'knowledge:%'"))
            for row in db.execute("SELECT DISTINCT target FROM config_revisions WHERE target LIKE 'knowledge:%' AND state='pending'"):
                tracked[row[0]] = None
            scanned = db.execute("SELECT 1 FROM observation_flags WHERE name='knowledge'").fetchone() is not None
        return scanned, tracked

    def seed_knowledge_observations(self, baselines, *, complete=False):
        """Batch first observations without assigning pre-existing files to an actor."""
        with self._connect() as db:
            db.executemany("INSERT OR IGNORE INTO config_state(target,hash,flat) VALUES (?,?,?)",
                           ((target, digest, json.dumps(flat, allow_nan=False)) for target, digest, flat in baselines))
            if complete:
                db.execute("INSERT OR REPLACE INTO observation_flags VALUES ('knowledge',?)", (time.time(),))

    def agent_observed_at(self):
        with self._connect() as db:
            row = db.execute("SELECT observed_at FROM observation_flags WHERE name='agents'").fetchone()
            return row[0] if row else None

    def finish_agent_observation(self, observed_at=None):
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO observation_flags VALUES ('agents',?)",
                       (time.time() if observed_at is None else observed_at,))

    def later_committed(self, target, rev):
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM config_revisions WHERE target=? AND rev>?
                                 AND state='committed' ORDER BY rev DESC""", (target, rev))
            return [Revision.from_row(row) for row in rows]

    def initialize_baseline(self, target, digest, flat):
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO config_state VALUES (?,?,?)",
                       (target, self.document_digest(digest), json.dumps(flat, allow_nan=False)))

    def advance_schema_baseline(self, target, previous_hash, digest, flat):
        """Advance an unchanged logical baseline after schema or formatting changes."""
        with self._connect() as db:
            db.execute("UPDATE config_state SET hash=?,flat=? WHERE target=? AND hash=?",
                       (digest, json.dumps(flat, allow_nan=False), target, previous_hash))

    def commit(self, rev: int) -> None:
        with self._connect() as db:
            self._finish(db, rev, "committed", None)

    def fail(self, rev: int, reason: str) -> None:
        with self._connect() as db:
            self._finish(db, rev, "failed", reason)

    def finish_many(self, revisions, *, failed=False):
        with self._connect() as db:
            for rev in revisions:
                self._finish(db, rev, "failed" if failed else "committed", "write failed" if failed else None)

    def pending_import_groups(self):
        with self._connect() as db:
            return [row[0] for row in db.execute("""SELECT DISTINCT group_id FROM config_revisions
                WHERE state='pending' AND summary='Backup imported' AND group_id IS NOT NULL""")]

    def finish_import_group(self, group_id, states=None):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT rev,target FROM config_revisions WHERE state='pending'
                AND summary='Backup imported' AND group_id=? ORDER BY rev""", (group_id,)).fetchall()
            for rev, target in rows:
                reason = states.get(target, "recovery evidence unavailable") if states is not None else None
                if reason is not None and reason not in IMPORT_FILE_STATES:
                    raise ValueError("Unknown import outcome")
                self._finish(db, rev, "failed" if reason else "committed", reason)

    def import_resolution(self, group_id):
        with self._connect() as db:
            return Revision.from_row(db.execute("""SELECT * FROM config_revisions
                WHERE target='import recovery' AND group_id=?""", (group_id,)).fetchone())

    def append_import_resolution(self, group_id, states, actor, *, accepted):
        """Append exactly one value-free outcome, even after a cross-database crash."""
        allowed = ({"missing", "original contents", "imported contents", "changed outside import",
                    "unverified contents", "unreadable"} if accepted else IMPORT_FILE_STATES - {"restore failed"})
        if not states or set(states) - {"yaml", "env"} or any(s not in allowed for s in states.values()):
            raise ValueError("Unknown backup recovery state")
        title = "Accepted current backup files" if accepted else "Automatic backup recovery completed"
        summary = title + " (" + ", ".join(f"{key} {states[key]}" for key in sorted(states)) + ")"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT rev FROM config_revisions
                WHERE target='import recovery' AND group_id=?""", (group_id,)).fetchone()
            if existing:
                return existing[0]
            return db.execute("""INSERT INTO config_revisions
                (ts,actor_id,actor_principal_id,actor_type,target,summary,changes,inverse,base_hash,new_hash,
                 has_secret_change,state,group_id) VALUES (?,?,?,?,'import recovery',?,'[]','[]','','',0,'committed',?)""",
                (self._now(), actor.id, actor.principal_id, actor.type, summary, group_id)).lastrowid

    def group(self, rev: int) -> list[Revision]:
        row = self.get(rev)
        if row is None:
            return []
        group_id = row.group_id
        if not group_id:
            return [row]
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM config_revisions WHERE group_id=? ORDER BY rev""", (group_id,))
            return [Revision.from_row(record) for record in rows]

    def get(self, rev: int) -> Revision | None:
        with self._connect() as db:
            return Revision.from_row(db.execute("SELECT * FROM config_revisions WHERE rev=?", (rev,)).fetchone())

    def list(self, *, limit: int = 50, before: int | None = None, target: str | None = None,
             state: str | None = None, collapse_imports: bool = False) -> list[Revision]:
        if not 1 <= limit <= 500:
            raise ValueError("revision page size must be between 1 and 500")
        filters, params = [], []
        if collapse_imports and target is None:
            # Use the newest member as the representative on every cursor page.
            filters.append("""(group_id IS NULL OR summary!='Backup imported' OR rev=(
                SELECT MAX(r.rev) FROM config_revisions r WHERE r.group_id=config_revisions.group_id AND r.summary='Backup imported'))""")
        if before is not None:
            filters.append("rev < ?")
            params.append(before)
        if target is not None:
            filters.append("target = ?")
            params.append(target)
        if state is not None:
            if state not in ("pending", "committed", "failed"):
                raise ValueError("unknown revision state")
            filters.append("state = ?")
            params.append(state)
        where = " WHERE " + " AND ".join(filters) if filters else ""
        with self._connect() as db:
            rows = db.execute(f"SELECT * FROM config_revisions{where} ORDER BY rev DESC LIMIT ?", (*params, limit))
            return [Revision.from_row(row) for row in rows]

    def committed_between(self, earlier: datetime, later: datetime, agent: str) -> list[Revision]:
        def utc(value):
            value = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
            return value.isoformat()
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM config_revisions WHERE state='committed'
                AND target IN ('env','yaml','yaml:base',?) AND ts>? AND ts<=? ORDER BY rev""",
                (f"agent:{agent}", utc(earlier), utc(later)))
            return [Revision.from_row(row) for row in rows]

    def knowledge_upload_revision(self, target, upload_id, after):
        """Find the original publication even if another operator later edited or deleted the note."""
        with self._connect() as db:
            row = db.execute("""SELECT * FROM config_revisions WHERE target=? AND rev>?
                                AND state IN ('committed','pending')
                                AND group_id GLOB ?
                                ORDER BY rev DESC LIMIT 1""", (target, after, f"knowledge-upload:{upload_id}:*")).fetchone()
        return Revision.from_row(row) if row is not None else None

    def last_committed(self, target: str) -> Revision | None:
        with self._connect() as db:
            row = db.execute("""SELECT * FROM config_revisions WHERE target=? AND state='committed'
                                ORDER BY rev DESC LIMIT 1""", (target,)).fetchone()
            return Revision.from_row(row)

    def reconcile_pending(self, current_hash: Callable[[str], str | None], *, target=None) -> list[int]:
        resolved = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT rev,target,base_hash,new_hash FROM config_revisions
                                 WHERE state='pending' AND (group_id IS NULL OR summary!='Backup imported')
                                   AND (? IS NULL OR target=?) ORDER BY rev""", (target, target)).fetchall()
            for rev, target, base_hash, new_hash in rows:
                observed = current_hash(target)
                if isinstance(observed, str):
                    observed = self.document_digest(observed)
                if observed == new_hash:
                    self._finish(db, rev, "committed", None)
                else:
                    reason = "write did not take effect" if observed == base_hash else "unknown file state"
                    self._finish(db, rev, "failed", reason)
                resolved.append(rev)
        return resolved
