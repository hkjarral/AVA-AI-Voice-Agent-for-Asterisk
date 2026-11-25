"""Read-only evidence for comparing the Admin reader with the engine's configured call store."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from uuid import UUID


MOUNTINFO = Path("/proc/self/mountinfo")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def _mountpoints():
    points = set()
    for line in MOUNTINFO.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 10 and "-" in fields:
            points.add(Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])))
    return points


def _digest(*parts):
    return hashlib.sha256(":".join(map(str, parts)).encode("utf-8", errors="surrogateescape")).hexdigest()


def observe():
    """Inspect the schema and mount only. Never initialize a database, read rows or write a WAL sidecar."""
    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() not in {"1", "true", "yes"}:
        return {"state": "disabled"}
    try:
        path = Path(os.environ.get("CALL_HISTORY_DB_PATH", "/app/data/call_history.db")).resolve(strict=True)
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            return {"state": "invalid"}
        try:
            points = _mountpoints()
            boot = UUID(BOOT_ID.read_text().strip()).hex
        except (OSError, ValueError):
            return {"state": "unverified"}
        # A file-only bind can leave each process with private WAL/SHM sidecars.
        if (not any(p in points for p in path.parents if p.parent != p)
                or any(Path(str(path) + suffix) in points for suffix in ("", "-shm", "-wal"))):
            return {"state": "unmounted"}
        # immutable opens no shared-memory file and never creates a journal. A newly created
        # schema may live only in WAL until the first checkpoint, in which case wait for it.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as db:
            deadline = time.monotonic() + 0.25
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            table = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='call_records'").fetchone()
            if not table:
                return {"state": "unverified" if Path(str(path) + "-wal").exists() else "invalid"}
            db.execute("SELECT call_id, start_time, outcome FROM call_records LIMIT 0")
        after = path.stat()
        if (before.st_dev, before.st_ino, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_mtime_ns):
            return {"state": "unverified"}
        # Different hard links to the same file may use entirely different WAL/SHM sidecars.
        parent = path.parent.stat()
        identity = _digest(boot, parent.st_dev, parent.st_ino, path.name, after.st_dev, after.st_ino)
        return {"state": "ready", "kernel": _digest(boot), "file": identity}
    except FileNotFoundError:
        return {"state": "missing"}
    except (OSError, RuntimeError, sqlite3.Error):
        return {"state": "invalid"}


def compare(admin, engine):
    """Return fixed operator text; kernel and file observations stay internal to the comparison."""
    engine = engine if isinstance(engine, dict) else {}
    repair = ("Check CALL_HISTORY_DB_PATH and mount the same persistent data directory in Admin and the engine. "
              "Keep its SQLite database and sidecars together, then run the checks again.")
    for label, observation in (("Admin", admin), ("The engine", engine)):
        state = observation.get("state")
        if state == "disabled":
            return "not_applicable", f"{label} has call history disabled.", ""
        if state in {"missing", "invalid", "unmounted"}:
            detail = {"missing": "cannot find its configured call history database.",
                      "invalid": "cannot read a valid call history database.",
                      "unmounted": "cannot verify a mounted data directory shared with the database sidecars."}[state]
            return "fail", f"{label} {detail}", repair
    if admin.get("state") == engine.get("state") == "ready" and admin["kernel"] == engine.get("kernel"):
        if re.fullmatch(r"[a-f0-9]{64}", str(engine.get("file", ""))):
            if admin["file"] == engine["file"]:
                return "pass", "Admin and the engine can read the same mounted call history database.", ""
            return "fail", "Admin and the engine see different call history databases.", repair
    return ("unknown", "The two services have not verified the same call history store.",
            "Check engine connectivity and the shared data mount, then run the checks again.")
