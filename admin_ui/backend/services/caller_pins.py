"""Durable caller PIN profiles, limits and reset for #977. No live path or Admin route uses this yet.

Two SQLite files share every transaction. ``caller-pins.db`` belongs in the private Admin
volume. ``caller-pins-vault.db`` belongs outside it and holds the hashing key, the limits and
every subject that still has data to erase. Each write advances a revision in both files, so
restoring either one alone blocks access until ``recover`` runs.
"""
from contextlib import closing, contextmanager
from dataclasses import astuple, dataclass
from enum import Enum
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from services.admin_state import configured_state_dir
from services.sqlite_files import ensure_private_database

DB_NAME = "caller-pins.db"
VAULT_NAME = "caller-pins-vault.db"
PIN_LENGTH = 6
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024, "dklen": 32}
_REPLAY_SECONDS = 86400


class StoreUnavailable(RuntimeError):
    """Deny protected work. The message is a fixed code without caller data."""


class WeakPin(ValueError):
    pass


class ProfileExists(RuntimeError):
    pass


class ErasurePending(RuntimeError):
    """The previous subject's scope is not confirmed blocked yet."""


class Outcome(Enum):
    VERIFIED = "verified"
    WRONG = "wrong"
    LOCKED = "locked"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True, repr=False)
class PinResult:
    """An answer for one attempt. The receiver must match all four identifiers."""

    tenant: str
    subject: str
    call_id: str
    attempt: str
    outcome: Outcome


@dataclass(frozen=True, slots=True)
class Limits:
    attempts: int = 5
    window_seconds: int = 900
    lock_seconds: int = 900
    streak: int = 10

    def __post_init__(self) -> None:
        if (any(type(value) is not int for value in astuple(self))
                or not 1 <= self.attempts <= 20
                or not 60 <= self.window_seconds <= 86400
                or not 60 <= self.lock_seconds <= 86400
                or not self.attempts <= self.streak <= 100):
            raise ValueError("Invalid PIN limits")


@dataclass(frozen=True, slots=True, repr=False)
class Erasure:
    tenant: str
    subject: str
    state: str
    queued_at: float
    failures: int
    last_error: str | None


def _ids(*values) -> None:
    if any(type(v) is not str or not 0 < len(v) <= 256 or not v.isprintable() or v.strip() != v for v in values):
        raise ValueError("Expected canonical, non-empty identifiers")


def _is_number(value) -> bool:
    return type(value) is str and re.fullmatch(r"\+?[0-9]{2,32}", value) is not None


def _check_pin(pin) -> None:
    if type(pin) is not str or not re.fullmatch(r"[0-9]{%d}" % PIN_LENGTH, pin):
        raise ValueError("Expected a complete PIN")


def _easy(pin, caller_number) -> bool:
    steps = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:])}
    return (len(set(pin)) <= 2 or steps in ({1}, {9}) or pin[:3] == pin[3:]
            or pin[:2] * 3 == pin or pin in caller_number)


def _digest(key, salt, subject, pin) -> bytes:
    keyed = hmac.new(key, f"{subject}:{pin}".encode("utf-8"), hashlib.sha256).digest()
    return hashlib.scrypt(keyed, salt=salt, **_SCRYPT)


def _locked(rows, streak_after, limits, now) -> bool:
    """``rows`` are the (id, time) of wrong or unfinished attempts, oldest first."""
    if sum(row_id > streak_after for row_id, _ in rows) >= limits.streak:
        return True
    times = [at for _, at in rows]
    # A clock set back leaves these differences negative, which keeps the lock.
    return any(now - last < limits.lock_seconds and last - first < limits.window_seconds
               for first, last in zip(times, times[limits.attempts - 1:]))


class CallerPinStore:
    """Synchronous. Call it from a worker thread. Safe across threads and processes."""

    def __init__(self, db_path, vault_path, *, clock=time.time, parallel_checks=2):
        self._db, self._vault = Path(db_path).resolve(), Path(vault_path).resolve()
        # Downloads recognise these files by name.
        if (self._db.name, self._vault.name) != (DB_NAME, VAULT_NAME):
            raise ValueError("The PIN files must keep their own names")
        state = configured_state_dir()
        if any(self._vault.is_relative_to(root) for root in (self._db.parent, state and state.resolve()) if root):
            raise ValueError("The PIN vault must be outside the Admin state directory")
        self._clock = clock
        self._slots = threading.BoundedSemaphore(parallel_checks)
        if not any(path.exists() and path.stat().st_size for path in (self._db, self._vault)):
            self._rebuild(only_if_new=True)

    # Storage

    def _open(self):
        # A missing file must block access, never become an empty store.
        self._db.lstat()
        self._vault.lstat()
        # A copied-back file may be readable by others.
        ensure_private_database(self._db)
        ensure_private_database(self._vault)
        db = sqlite3.connect(self._db.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("ATTACH ? AS vault", (self._vault.as_uri() + "?mode=rw",))
            for name in ("main", "vault"):
                # SQLite commits attached files atomically only with a rollback journal.
                if db.execute(f"PRAGMA {name}.journal_mode=DELETE").fetchone()[0] != "delete":
                    raise StoreUnavailable("storage")
                db.execute(f"PRAGMA {name}.synchronous=EXTRA")
                db.execute(f"PRAGMA {name}.secure_delete=ON")
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def _transaction(self, begin):
        try:
            with closing(self._open()) as db:
                db.execute(begin)
                try:
                    yield db
                    db.execute("COMMIT")
                except BaseException:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
        except (sqlite3.Error, OSError):
            raise StoreUnavailable("storage") from None

    @staticmethod
    def _require_current(db, erasing=False):
        row = db.execute("""SELECT m.revision=v.revision AND m.lineage=v.lineage AS matches, v.unlisted
                            FROM main.meta m, vault.meta v""").fetchone()
        if row is None or not row["matches"] or (row["unlisted"] and not erasing):
            raise StoreUnavailable("recovery_required")

    @contextmanager
    def _read(self, erasing=False):
        with self._transaction("BEGIN") as db:
            self._require_current(db, erasing)
            yield db

    @contextmanager
    def _write(self, erasing=False):
        with self._transaction("BEGIN IMMEDIATE") as db:
            self._require_current(db, erasing)
            yield db
            db.execute("UPDATE main.meta SET revision=revision+1")
            db.execute("UPDATE vault.meta SET revision=revision+1")

    @contextmanager
    def _slot(self):
        if not self._slots.acquire(blocking=False):
            raise StoreUnavailable("busy")
        try:
            yield
        finally:
            self._slots.release()

    @staticmethod
    def _profile(db, tenant, subject):
        # The vault decides who is live, even if an old store file ever shows a current revision.
        return db.execute("""SELECT p.* FROM main.profiles p JOIN vault.subjects s USING(subject)
                             WHERE p.tenant=? AND p.subject=? AND s.state='active'""", (tenant, subject)).fetchone()

    # Engine

    def find(self, tenant, caller_number):
        """Name a candidate subject, or None. This proves nothing about the caller."""
        _ids(tenant)
        if not _is_number(caller_number):
            return None
        with self._read() as db:
            row = db.execute("SELECT subject FROM main.profiles WHERE tenant=? AND caller_number=?",
                             (tenant, caller_number)).fetchone()
        return row["subject"] if row else None

    def is_current(self, tenant, subject) -> bool:
        """Ask before each protected action, private result and write. An exception means deny."""
        _ids(tenant, subject)
        with self._read() as db:
            return self._profile(db, tenant, subject) is not None

    def verify(self, tenant, subject, call_id, attempt, pin) -> PinResult:
        """Check one PIN. ``attempt`` is used once, so a lost reply needs a fresh attempt."""
        _ids(tenant, subject, call_id, attempt)
        _check_pin(pin)
        try:
            with self._slot():
                outcome = self._verify(tenant, subject, attempt, pin)
        except StoreUnavailable:
            outcome = Outcome.UNAVAILABLE
        return PinResult(tenant, subject, call_id, attempt, outcome)

    def _verify(self, tenant, subject, attempt, pin):
        # Counted as wrong before the comparison, so a crash or a parallel call is never a free guess.
        with self._write() as db:
            now, limits = self._clock(), self._limits(db)
            # The newest wrong attempts stay, so a clock set back still finds the lock they caused.
            db.execute("""DELETE FROM main.attempts WHERE at<? AND (verified=1 OR id<=(
                          SELECT streak_after FROM main.profiles p WHERE p.subject=attempts.subject)
                          AND id NOT IN (SELECT id FROM main.attempts newest WHERE newest.subject=attempts.subject
                                         AND newest.verified=0 ORDER BY id DESC LIMIT ?))""",
                       (now - max(_REPLAY_SECONDS, limits.window_seconds + limits.lock_seconds), limits.attempts))
            profile = self._profile(db, tenant, subject)
            if profile is None:
                return Outcome.UNAVAILABLE
            rows = db.execute("SELECT id,at FROM main.attempts WHERE subject=? AND verified=0 AND id>? ORDER BY id",
                              (subject, profile["cleared_after"])).fetchall()
            if _locked(rows, profile["streak_after"], limits, now):
                return Outcome.LOCKED
            # A repeated attempt breaks its UNIQUE constraint, which answers unavailable.
            row_id = db.execute("INSERT INTO main.attempts(subject,attempt,at) VALUES(?,?,?)",
                                (subject, attempt, now)).lastrowid
            key = db.execute("SELECT key FROM vault.meta").fetchone()["key"]
        if not hmac.compare_digest(_digest(key, profile["salt"], subject, pin), profile["digest"]):
            return Outcome.WRONG
        # A reset during the hash removed both rows, so a retired subject cannot be verified.
        with self._write() as db:
            if self._profile(db, tenant, subject) is None:
                return Outcome.UNAVAILABLE
            db.execute("UPDATE main.attempts SET verified=1 WHERE id=?", (row_id,))
            db.execute("UPDATE main.profiles SET streak_after=max(streak_after,?) WHERE subject=?", (row_id, subject))
        return Outcome.VERIFIED

    # Enrollment

    def create(self, tenant, caller_number, pin) -> str:
        """Store the caller's own PIN under a new random subject."""
        _ids(tenant)
        if not _is_number(caller_number):
            raise ValueError("Expected a caller number")
        _check_pin(pin)
        if _easy(pin, caller_number):
            raise WeakPin("Choose a PIN that is harder to guess")
        subject, salt = secrets.token_hex(16), secrets.token_bytes(16)
        with self._slot():
            with self._read() as db:
                key = db.execute("SELECT key FROM vault.meta").fetchone()["key"]
            digest = _digest(key, salt, subject, pin)
            with self._write() as db:
                if db.execute("SELECT key FROM vault.meta").fetchone()["key"] != key:
                    raise StoreUnavailable("recovery_required")
                if db.execute("SELECT 1 FROM main.profiles WHERE tenant=? AND caller_number=?",
                              (tenant, caller_number)).fetchone():
                    raise ProfileExists("This caller already has a PIN")
                if db.execute("SELECT 1 FROM vault.subjects WHERE tenant=? AND caller_number=? AND state='queued'",
                              (tenant, caller_number)).fetchone():
                    raise ErasurePending("The previous profile is not blocked yet")
                db.execute("INSERT INTO main.profiles(subject,tenant,caller_number,salt,digest) VALUES(?,?,?,?,?)",
                           (subject, tenant, caller_number, salt, digest))
                db.execute("INSERT INTO vault.subjects(subject,tenant,caller_number) VALUES(?,?,?)",
                           (subject, tenant, caller_number))
        return subject

    # Administrator

    @staticmethod
    def _limits(db) -> Limits:
        return Limits(*db.execute("SELECT attempts,window_seconds,lock_seconds,streak FROM vault.meta").fetchone())

    def limits(self) -> Limits:
        with self._read() as db:
            return self._limits(db)

    def set_limits(self, limits) -> None:
        if type(limits) is not Limits:
            raise ValueError("Invalid PIN limits")
        with self._write() as db:
            db.execute("UPDATE vault.meta SET attempts=?,window_seconds=?,lock_seconds=?,streak=?", astuple(limits))

    def clear_lock(self, tenant, subject) -> bool:
        """Forget earlier wrong attempts. Keeps the PIN and the subject."""
        _ids(tenant, subject)
        with self._write() as db:
            if self._profile(db, tenant, subject) is None:
                return False
            last = db.execute("SELECT coalesce(max(id),0) FROM main.attempts").fetchone()[0]
            db.execute("UPDATE main.profiles SET cleared_after=?,streak_after=? WHERE subject=?", (last, last, subject))
            return True

    def reset(self, tenant, subject, *, confirm_erase) -> bool:
        """Remove the PIN, retire the subject and queue its erasure in one transaction."""
        _ids(tenant, subject)
        if confirm_erase is not True:
            raise ValueError("Confirm the erasure")
        with self._write() as db:
            if self._profile(db, tenant, subject) is None:
                return False
            db.execute("DELETE FROM main.attempts WHERE subject=?", (subject,))
            db.execute("DELETE FROM main.profiles WHERE subject=?", (subject,))
            db.execute("UPDATE vault.subjects SET state='queued',queued_at=? WHERE subject=?", (self._clock(), subject))
            return True

    # Erasure worker

    def erasures(self) -> list[Erasure]:
        with self._read(erasing=True) as db:
            return [Erasure(*row) for row in db.execute("""
                SELECT tenant,subject,state,queued_at,failures,last_error FROM vault.subjects
                WHERE state!='active' ORDER BY queued_at,subject""")]

    def _erasure(self, sql, tenant, subject, *values) -> bool:
        _ids(tenant, subject)
        with self._write(erasing=True) as db:
            return db.execute(sql, (*values, tenant, subject)).rowcount == 1

    def scope_blocked(self, tenant, subject) -> bool:
        """The memory owner refuses all reads and writes for this subject. The caller may enroll again."""
        return self._erasure("""UPDATE vault.subjects SET state='blocked',caller_number=NULL
                                WHERE tenant=? AND subject=? AND state='queued'""", tenant, subject)

    def erasure_failed(self, tenant, subject, code) -> bool:
        if type(code) is not str or not re.fullmatch(r"[a-z_]{1,64}", code):
            raise ValueError("Expected a fixed error code")
        return self._erasure("""UPDATE vault.subjects SET failures=failures+1,last_error=?
                                WHERE tenant=? AND subject=? AND state!='active'""", tenant, subject, code)

    def erased(self, tenant, subject) -> bool:
        """The provider confirmed deletion. Refused until the scope is blocked."""
        return self._erasure("DELETE FROM vault.subjects WHERE tenant=? AND subject=? AND state='blocked'",
                             tenant, subject)

    # Recovery

    def recover(self, *, vault_restored) -> bool:
        """After a restore, retire every known subject and require re-enrollment.

        Pass True if the vault was restored, lost or newly created. The files cannot show that.
        False means that some subjects may be missing from both files. Access then stays blocked
        until their data is gone and ``confirm_unlisted_erased`` is called.
        """
        if type(vault_restored) is not bool:
            raise ValueError("Say whether the vault was restored")
        return self._rebuild(only_if_new=False, vault_restored=vault_restored)

    def confirm_unlisted_erased(self) -> None:
        """An administrator confirms that no data remains for subjects missing from ``erasures``."""
        with self._write(erasing=True) as db:
            db.execute("UPDATE vault.meta SET unlisted=0")

    def _rebuild(self, *, only_if_new, vault_restored=False) -> bool:
        try:
            ensure_private_database(self._db)
            ensure_private_database(self._vault)
        except OSError:
            raise StoreUnavailable("storage") from None
        with self._transaction("BEGIN IMMEDIATE") as db:
            for name in ("main", "vault"):
                extra = "" if name == "main" else """, key BLOB NOT NULL, unlisted INTEGER NOT NULL,
                    attempts INTEGER NOT NULL, window_seconds INTEGER NOT NULL,
                    lock_seconds INTEGER NOT NULL, streak INTEGER NOT NULL"""
                db.execute(f"""CREATE TABLE IF NOT EXISTS {name}.meta(id INTEGER PRIMARY KEY CHECK(id=1),
                               lineage TEXT NOT NULL, revision INTEGER NOT NULL{extra})""")
            db.execute("""CREATE TABLE IF NOT EXISTS main.profiles(subject TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                          caller_number TEXT NOT NULL, salt BLOB NOT NULL, digest BLOB NOT NULL,
                          cleared_after INTEGER NOT NULL DEFAULT 0, streak_after INTEGER NOT NULL DEFAULT 0,
                          UNIQUE(tenant,caller_number))""")
            db.execute("""CREATE TABLE IF NOT EXISTS main.attempts(id INTEGER PRIMARY KEY AUTOINCREMENT,
                          subject TEXT NOT NULL, attempt TEXT NOT NULL UNIQUE, at REAL NOT NULL,
                          verified INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS vault.subjects(subject TEXT PRIMARY KEY, tenant TEXT NOT NULL,
                          caller_number TEXT, state TEXT NOT NULL DEFAULT 'active'
                          CHECK(state IN ('active','queued','blocked')), queued_at REAL,
                          failures INTEGER NOT NULL DEFAULT 0, last_error TEXT)""")
            main = db.execute("SELECT * FROM main.meta").fetchone()
            vault = db.execute("SELECT * FROM vault.meta").fetchone()
            if only_if_new and (main or vault):
                return True
            # Only a vault that was never restored, and is not behind the store, lists every subject.
            complete = only_if_new or (
                not vault_restored and vault is not None and not vault["unlisted"]
                and (main is None or main["revision"] <= vault["revision"]))
            db.execute("""INSERT OR IGNORE INTO vault.subjects(subject,tenant,caller_number)
                          SELECT subject,tenant,caller_number FROM main.profiles""")
            db.execute("UPDATE vault.subjects SET state='queued',queued_at=? WHERE state='active'", (self._clock(),))
            db.execute("DELETE FROM main.attempts")
            db.execute("DELETE FROM main.profiles")
            lineage = secrets.token_hex(16)  # copies made before this recovery never match again
            revision = max(row["revision"] if row else 0 for row in (main, vault)) + 1
            limits = self._limits(db) if vault else Limits()
            db.execute("INSERT OR REPLACE INTO main.meta VALUES(1,?,?)", (lineage, revision))
            db.execute("INSERT OR REPLACE INTO vault.meta VALUES(1,?,?,?,?,?,?,?,?)",
                       (lineage, revision, secrets.token_bytes(32), not complete, *astuple(limits)))
            return complete
