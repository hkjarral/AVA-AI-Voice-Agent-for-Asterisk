"""Defensive, stdlib-only helpers for the standalone recovery tools (Python 3.6+)."""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import threading
import sqlite3
import stat
import subprocess
import tempfile


class Refused(Exception):
    """A recovery prerequisite could not be established; no bypass is offered."""


RECOVERY_SIGNALS = (signal.SIGHUP, signal.SIGTERM, signal.SIGINT)
_CLEANUP_SCOPE = threading.local()


@contextlib.contextmanager
def handling_interrupts(handler):
    # Executable entry points run on the main thread. Library callers may not.
    if threading.current_thread() != threading.main_thread():
        yield
        return
    previous = {}
    try:
        with deferred_interrupts():
            for sig in RECOVERY_SIGNALS:
                previous[sig] = signal.signal(sig, handler)
        yield
    finally:
        with deferred_interrupts():
            for sig, old in previous.items():
                signal.signal(sig, old)


@contextlib.contextmanager
def deferred_interrupts():
    old = signal.pthread_sigmask(signal.SIG_BLOCK, RECOVERY_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


@contextlib.contextmanager
def protected_cleanup():
    # Go programs can reset inherited masks/handlers. Isolate cleanup children
    # from the terminal's foreground group as well as protecting this parent.
    previous = getattr(_CLEANUP_SCOPE, "active", False)
    with handling_interrupts(signal.SIG_IGN), deferred_interrupts():
        _CLEANUP_SCOPE.active = True
        try:
            yield
        finally:
            _CLEANUP_SCOPE.active = previous


def protected_process_options():
    return {"start_new_session": True} if getattr(_CLEANUP_SCOPE, "active", False) else {}


def _stop_process(process, isolated):
    if isolated:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        process.kill()
    process.communicate()


def run_subprocess(argv, **options):
    """Keep normal Ctrl-C semantics; reap isolated cleanup groups on failure."""
    isolated = bool(protected_process_options())
    if not isolated:
        return subprocess.run(argv, **options)
    timeout = options.pop("timeout", None)
    input_bytes = options.pop("input", None)
    check = options.pop("check", False)
    if input_bytes is not None:
        options["stdin"] = subprocess.PIPE
    process = subprocess.Popen(argv, start_new_session=True, **options)
    try:
        output, error = process.communicate(input_bytes, timeout=timeout)
    except BaseException:
        _stop_process(process, True)
        raise
    if check and process.returncode:
        raise subprocess.CalledProcessError(process.returncode, argv, output, error)
    return subprocess.CompletedProcess(argv, process.returncode, output, error)


def inside(path, root):
    return path == root or root in path.parents


_HASH_SCOPE = threading.local()


@contextlib.contextmanager
def inventory_hash_cache(enabled=True):
    """Reuse only this stopped operation's unchanged, fd-bound file hashes."""
    previous = getattr(_HASH_SCOPE, "state", None)
    metrics = {"hash_reads": 0, "cache_hits": 0, "bytes_hashed": 0}
    _HASH_SCOPE.state = (
        {"pid": os.getpid(), "digests": {}, "metrics": metrics} if enabled else None
    )
    try:
        yield metrics
    finally:
        _HASH_SCOPE.state = previous


def _file_hash_identity(info):
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
    )


def digest(path):
    state = getattr(_HASH_SCOPE, "state", None)
    if state is not None and state["pid"] != os.getpid():
        state = None
    try:
        fd = os.open(
            str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK
        )
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise Refused("A recovery hash source is not a regular file.")
            identity = _file_hash_identity(before)
            if _file_hash_identity(os.lstat(str(path))) != identity:
                raise Refused("A recovery hash path changed while being opened.")
            cached = state["digests"].get(identity) if state is not None else None
            if cached is None:
                result = hashlib.sha256()
                total = 0
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    result.update(block)
                    total += len(block)
                value = result.hexdigest()
            else:
                value = cached
            if identity != _file_hash_identity(
                os.fstat(stream.fileno())
            ) or identity != _file_hash_identity(os.lstat(str(path))):
                raise Refused(
                    "A recovery file changed during hashing; no cached integrity proof is accepted."
                )
            if state is not None:
                if cached is None:
                    state["digests"][identity] = value
                    state["metrics"]["hash_reads"] += 1
                    state["metrics"]["bytes_hashed"] += total
                else:
                    state["metrics"]["cache_hits"] += 1
            return value
    except OSError as error:
        raise Refused("A regular recovery file could not be hashed safely.") from error


def read_json(path, limit=64 * 1024 * 1024):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise Refused("Recovery metadata is missing, linked or too large.")
    try:
        with path.open("r", encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError, UnicodeError) as exc:
        raise Refused("Recovery metadata cannot be read.") from exc


def write_json(path, value):
    # Every destination is new. Never overwrite another recovery copy or receipt.
    fd = os.open(
        str(path),
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=True, sort_keys=True, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def checked_paths(install, backup, existing_backup=False):
    a, b = Path(install), Path(backup)
    if not a.is_absolute() or not b.is_absolute():
        raise Refused("Use absolute --install and --backup paths.")
    # No symlink traversal or aliases to a different installation/backup.
    if str(a.resolve()) != str(a) or str(b.resolve()) != str(b):
        raise Refused("Install and backup paths must not contain symlinks.")
    if not a.is_dir() or inside(a, b) or inside(b, a):
        raise Refused(
            "Install and backup must be separate, non-overlapping directories."
        )
    if b.exists() != existing_backup:
        raise Refused(
            "Use a new backup directory."
            if not existing_backup
            else "Backup directory is missing."
        )
    if not b.parent.is_dir():
        raise Refused("The backup parent directory must already exist.")
    return a, b


def run(argv, cwd=None, input_bytes=None, timeout=120):
    """No shell, interpolation, inherited Git overrides or unbounded diagnostics."""
    env = dict(os.environ)
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_EXTERNAL_DIFF",
        "GIT_INDEX_FILE",
    ):
        if env.get(name):
            raise Refused(
                "Custom Git settings need a recovery plan. See Community and support in README.md."
            )
    session_options = protected_process_options()
    process = subprocess.Popen(
        list(argv),
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **session_options
    )
    try:
        output, error = process.communicate(input_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_process(process, bool(session_options))
        raise Refused("A recovery observation timed out; no further step was run.")
    except BaseException:
        _stop_process(process, bool(session_options))
        raise
    if process.returncode:
        # Command output may contain tokens/private configuration. Never echo it.
        raise Refused(
            "A required {} command failed; stop and follow Community and support in README.md.".format(
                argv[0]
            )
        )
    if len(output) > 64 * 1024 * 1024:
        raise Refused("A recovery observation exceeded its safe size limit.")
    return output


def git_identity(install):
    install = Path(install)
    git = install / ".git"
    if not git.is_dir() or git.is_symlink() or (git / "commondir").exists():
        raise Refused(
            "Recovery supports a standalone local Git clone, not a linked worktree."
        )
    alternate = git / "objects/info/alternates"
    if alternate.exists() and alternate.read_bytes().strip():
        raise Refused("Shared Git objects need a separate recovery plan.")
    prefix = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.untrackedCache=false",
        "-c",
        "safe.directory=" + str(install),
    ]
    root = run(prefix + ["rev-parse", "--show-toplevel"], cwd=install).decode().strip()
    if root != str(install):
        raise Refused("Git identifies a different installation.")
    sha = run(prefix + ["rev-parse", "HEAD"], cwd=install).decode().strip()
    branch = (
        run(prefix + ["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=install)
        .decode()
        .strip()
    )
    if not re.fullmatch("[0-9a-f]{40}", sha) or not branch:
        raise Refused("A detached or unverified source needs a reviewed recovery plan.")
    return {"sha": sha, "branch": branch}


def tree_inventory(root):
    """Byte hashes and POSIX metadata; no symlinks are followed, including directory links."""
    root = Path(root)
    entries = []
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        item = {
            "path": str(path.relative_to(root)) or ".",
            "mode": stat.S_IMODE(info.st_mode),
            "uid": info.st_uid,
            "gid": info.st_gid,
        }
        if stat.S_ISLNK(info.st_mode):
            item.update(type="symlink", target=os.readlink(str(path)))
            if not inside(path.resolve(), root.resolve()):
                raise Refused(
                    "An external symlink requires a separate storage recovery plan."
                )
        elif stat.S_ISDIR(info.st_mode):
            item["type"] = "directory"
            pending.extend(sorted(path.iterdir(), reverse=True))
        elif stat.S_ISREG(info.st_mode):
            item.update(type="file", size=info.st_size, sha256=digest(path))
        else:
            raise Refused(
                "Special files inside the installation require a separate recovery plan."
            )
        if hasattr(os, "listxattr"):
            try:
                attributes = os.listxattr(str(path), follow_symlinks=False)
                if attributes:
                    item["xattrs"] = {
                        name: hashlib.sha256(
                            os.getxattr(str(path), name, follow_symlinks=False)
                        ).hexdigest()
                        for name in sorted(attributes)
                    }
            except OSError as exc:
                raise Refused("Extended file permissions cannot be verified.") from exc
        entries.append(item)
    return sorted(entries, key=lambda entry: entry["path"])


def verify_tree(root, entries):
    if tree_inventory(root) != entries:
        raise Refused(
            "Recovery files, owners or permissions do not match the verified copy."
        )


def sqlite_workspace_bytes(root, entries):
    """Largest private database verification copy, including its sidecars."""
    sizes = {entry["path"]: entry.get("size", 0) for entry in entries}
    largest = 0
    for entry in entries:
        if entry.get("type") != "file":
            continue
        path = Path(root) / entry["path"]
        with path.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\x00":
                continue
        largest = max(largest, sum(sizes.get(entry["path"] + suffix, 0)
                                  for suffix in ("", "-wal", "-shm", "-journal")))
    return largest


def check_workspace_space(destination, destination_bytes, temporary_bytes):
    """Reserve peak simultaneous writes on the filesystems that receive them."""
    destination = Path(destination)
    temporary = Path(tempfile.gettempdir())
    same = destination.stat().st_dev == temporary.stat().st_dev
    needs = [(destination, destination_bytes + (temporary_bytes if same else 0))]
    if not same:
        needs.append((temporary, temporary_bytes))
    for path, required in needs:
        if shutil.disk_usage(str(path)).free < required:
            raise Refused("Recovery workspace filesystem at " + str(path) +
                          " lacks free space (requires " + str(required) + " bytes).")


def check_sqlite(root):
    """Validate private disposable copies so SQLite never changes the recovery files."""
    root = Path(root)
    checked = []
    entries = [{"path": str(path.relative_to(root)), "type": "file", "size": path.stat().st_size}
               for path in root.rglob("*") if not path.is_symlink() and path.is_file()]
    check_workspace_space(root, 0, sqlite_workspace_bytes(root, entries) + 16 * 1024 * 1024)
    with tempfile.TemporaryDirectory(prefix="ava-sqlite-verify-") as temp:
        temp = Path(temp)
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as stream:
                header = stream.read(16)
            expected = path.suffix.lower() in (".db", ".sqlite", ".sqlite3")
            if header != b"SQLite format 3\x00":
                if expected:
                    raise Refused(
                        "A database is not a valid SQLite file; the copy is incomplete."
                    )
                continue
            relative = path.relative_to(root)
            copied = temp / relative
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(path), str(copied))
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = Path(str(path) + suffix)
                if sidecar.exists():
                    if sidecar.is_symlink() or not sidecar.is_file():
                        raise Refused(
                            "A linked database sidecar needs separate review."
                        )
                    shutil.copy2(str(sidecar), str(copied) + suffix)
            try:
                with contextlib.closing(sqlite3.connect(str(copied))) as db:
                    result = db.execute("PRAGMA integrity_check").fetchall()
                    counts = {}
                    tables = {
                        row[0]
                        for row in db.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        )
                    }
                    for table in ("agents", "call_records"):
                        if table in tables:
                            counts[table] = db.execute(
                                "SELECT count(*) FROM " + table
                            ).fetchone()[0]
                if result != [("ok",)]:
                    raise Refused("SQLite integrity check failed.")
            except sqlite3.Error as exc:
                raise Refused("SQLite integrity check failed.") from exc
            entry = {"path": str(relative), "integrity": "ok"}
            if counts:
                entry["counts"] = counts
            checked.append(entry)
            # Each completed check releases its private copy before the next DB.
            for suffix in ("", "-wal", "-shm", "-journal"):
                candidate = Path(str(copied) + suffix)
                if candidate.exists():
                    candidate.unlink()
    return checked


def operator_summary(root, source_commit, services, databases):
    """Show counts only. The 7.x login directory contains password hashes."""
    login = Path(root) / "config" / "users.json"
    if login.resolve() != login:
        raise Refused("The login directory is linked. Its count cannot be verified.")
    login_count = None
    if login.exists():
        users = read_json(login)
        if not isinstance(users, dict):
            raise Refused("The 7.x login directory could not be counted.")
        login_count = len(users)
    return {
        "source_commit": source_commit,
        "running_service_images": {
            s["name"]: s["image_id"] for s in services if s["running"]
        },
        "database_counts": {
            db["path"]: db["counts"]
            for db in databases
            if db.get("counts") and Path(db["path"]).parts[0] not in {".git", ".agent"}
        },
        "legacy_login_count": login_count,
    }


def live_counts(root, recorded):
    """Count the same application tables in each saved store, using its current WAL."""
    result = []
    for relative, expected in recorded.items():
        path = root / relative
        if not inside(path, root) or path.resolve() != path or not path.is_file():
            raise Refused("A recorded database is missing or linked.")
        if any(
            Path(str(path) + suffix).is_symlink()
            for suffix in ("-wal", "-shm", "-journal")
        ):
            raise Refused("A database sidecar is linked.")
        counts = {}
        try:
            with contextlib.closing(
                sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            ) as db:
                db.execute("PRAGMA query_only=ON")
                for table in expected:
                    if table not in ("agents", "call_records"):
                        raise Refused(
                            "Unexpected database table in the recovery summary."
                        )
                    counts[table] = db.execute(
                        "SELECT count(*) FROM " + table
                    ).fetchone()[0]
        except sqlite3.Error as exc:
            raise Refused("A recorded database could not be counted.") from exc
        result.append({"path": relative, "counts": counts})
    return result


def _read_manifest(backup):
    backup = Path(backup)
    if (
        backup.is_symlink()
        or not backup.is_dir()
        or stat.S_IMODE(backup.stat().st_mode) & 0o077
    ):
        raise Refused("Recovery directory must be private and must not be a symlink.")
    value = read_json(backup / "recovery.json")
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value.get("schema_version") not in (1, 2)
        or value.get("complete") is not True
    ):
        raise Refused("Recovery copy is incomplete or uses an unsupported format.")
    for key, expected in [
        ("source_copy", "install"),
        ("image_archive", "images.tar"),
        ("inventory", "inventory.json"),
    ]:
        if value.get(key) != expected:
            raise Refused("Recovery file mapping is not supported.")
    if not isinstance(value.get("installation"), dict) or not isinstance(
        value.get("services"), list
    ):
        raise Refused("Recovery service/source mapping is missing.")
    installation = value["installation"]
    name_pattern = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}"
    image_pattern = r"sha256:[0-9a-f]{64}"

    def fail():
        raise Refused(
            "Recovery source, service or storage identity is not fully bound."
        )

    path = installation.get("path")
    if not isinstance(path, str) or "\x00" in path or not Path(path).is_absolute():
        fail()
    if not re.fullmatch(r"[0-9a-f]{40}", installation.get("source_sha", "")):
        fail()
    branch = installation.get("branch")
    if (
        not isinstance(branch, str)
        or not branch
        or branch.startswith("-")
        or any(c in branch for c in "\x00\r\n")
    ):
        fail()
    if not re.fullmatch(name_pattern, installation.get("project", "")):
        fail()
    files = installation.get("compose_files")
    if (
        not isinstance(files, list)
        or not 1 <= len(files) <= 16
        or len(set(files)) != len(files)
    ):
        fail()
    for name in files:
        if (
            not isinstance(name, str)
            or not name
            or "\x00" in name
            or Path(name).is_absolute()
            or ".." in Path(name).parts
        ):
            fail()
    environment = installation.get("compose_environment")
    allowed = {
        "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_PROFILES",
        "COMPOSE_PATH_SEPARATOR",
    }
    if (
        not isinstance(environment, dict)
        or not set(environment) <= allowed
        or any(
            not isinstance(v, str) or len(v) > 4096 or "\x00" in v
            for v in environment.values()
        )
    ):
        fail()
    host, daemon = installation.get("docker_host"), installation.get("daemon_id")
    if (
        not isinstance(host, str)
        or not host.startswith("unix:///")
        or any(c in host for c in "\x00\r\n?#")
    ):
        fail()
    if not isinstance(daemon, str) or not re.fullmatch(r"[!-~]{1,200}", daemon):
        fail()
    services = value["services"]
    if not 1 <= len(services) <= 1000:
        fail()
    names, ids = set(), set()
    for service in services:
        if not isinstance(service, dict):
            fail()
        name, identifier = service.get("name"), service.get("container_id")
        if (
            not re.fullmatch(name_pattern, name or "")
            or name in names
            or not re.fullmatch(r"[0-9a-f]{64}", identifier or "")
            or identifier in ids
        ):
            fail()
        if (
            not re.fullmatch(image_pattern, service.get("image_id", ""))
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,300}", service.get("image_name", "")
            )
            or not isinstance(service.get("running"), bool)
        ):
            fail()
        names.add(name)
        ids.add(identifier)
    running = value.get("prior_running")
    if (
        not isinstance(running, list)
        or len(running) != len(set(running))
        or set(running) != {s["name"] for s in services if s["running"]}
    ):
        fail()
    admin = [s for s in services if s["name"] == "admin_ui"]
    if len(admin) != 1 or value.get("helper_image_id") != admin[0]["image_id"]:
        fail()
    volumes = value.get("volumes")
    if not isinstance(volumes, list):
        fail()
    logicals, actuals = set(), set()
    for volume in volumes:
        if not isinstance(volume, dict):
            fail()
        logical, actual = volume.get("logical"), volume.get("original_name")
        if (
            not re.fullmatch(name_pattern, logical or "")
            or not re.fullmatch(name_pattern, actual or "")
            or logical in logicals
            or actual in actuals
        ):
            fail()
        if volume.get("archive") != "volumes/" + logical + ".tar" or not re.fullmatch(
            r"[0-9a-f]{64}", volume.get("sha256", "")
        ):
            fail()
        logicals.add(logical)
        actuals.add(actual)
    return value


def read_manifest(backup):
    try:
        return _read_manifest(backup)
    except Refused:
        raise
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise Refused("Recovery metadata is malformed or cannot be verified.") from exc


def verify_snapshot(backup):
    """Read-only validation. SQLite's saved integrity results are bound by file hashes."""
    backup = Path(backup)
    value = read_manifest(backup)
    if digest(backup / "inventory.json") != value.get("inventory_sha256"):
        raise Refused("Recovery file inventory changed.")
    if "operator_summary_sha256" in value:
        summary_file = backup / "operator-summary.json"
        read_json(summary_file)
        if digest(summary_file) != value["operator_summary_sha256"]:
            raise Refused("The saved operator summary changed.")
    inventory = read_json(backup / "inventory.json")
    if (
        not isinstance(inventory, dict)
        or inventory.get("schema_version") != 1
        or not isinstance(inventory.get("entries"), list)
    ):
        raise Refused("Recovery inventory is not supported.")
    verify_tree(backup / "install", inventory["entries"])
    identity = git_identity(backup / "install")
    if identity["sha"] != value["installation"].get("source_sha") or identity[
        "branch"
    ] != value["installation"].get("branch"):
        raise Refused("Saved source does not match the recorded recovery revision.")
    if digest(backup / "images.tar") != value.get("image_archive_sha256"):
        raise Refused("Saved image archive changed.")
    verify_image_archive(backup / "images.tar", value)
    for volume in value.get("volumes", []):
        name = volume.get("archive")
        if (
            not isinstance(name, str)
            or name.startswith("/")
            or ".." in Path(name).parts
        ):
            raise Refused("Volume archive path is unsafe.")
        if digest(backup / name) != volume.get("sha256"):
            raise Refused("Saved volume archive changed.")
        if __package__:
            from . import volumes
        else:
            import volumes
        volumes.verify(backup, volume)
    return value


def sync_directory(path):
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def recovery_lock_path(install):
    suffix = hashlib.sha256(str(install).encode()).hexdigest()[:12]
    return install.parent / (".ava-upgrade-recovery-" + suffix + ".lock")


@contextlib.contextmanager
def recovery_lock(install, owner_path=None):
    install = Path(install)
    path = recovery_lock_path(install)
    owner = (owner_path or install).stat()
    try:
        fd = os.open(
            str(path),
            os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        if os.geteuid() == 0:
            os.fchown(fd, owner.st_uid, owner.st_gid)
        os.fchmod(fd, 0o600)
    except FileExistsError:
        fd = os.open(str(path), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != owner.st_uid
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise Refused(
                "Recovery lock is not a private regular file owned by this operator."
            )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Refused(
                "Another recovery operation is using this installation."
            ) from exc
        yield fd
    finally:
        os.close(fd)


def check_no_active_updates(install):
    jobs = Path(install) / ".agent/updates/jobs"
    if jobs.exists():
        if jobs.is_symlink() or not jobs.is_dir():
            raise Refused(
                "The update record layout needs review. See Community and support in README.md."
            )
        paths = list(jobs.glob("*.json"))
        if len(paths) > 1000:
            raise Refused("Update journal inventory exceeds the recovery safety limit.")
        for path in paths:
            value = read_json(path, 256 * 1024)
            if not isinstance(value, dict) or value.get("status") in (
                "starting",
                "running",
            ):
                raise Refused(
                    "An update may still be active. Follow that job; do not remove its locks or journal."
                )


@contextlib.contextmanager
def updater_locks(install, verify_active_jobs=None):
    """Hold original updater leases without following any .agent/updates component."""
    held = []
    directories = []
    try:
        root = os.open(
            str(install), os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        )
        directories.append(root)
        parent = root
        for name in (".agent", "updates"):
            try:
                child = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=parent,
                )
            except FileNotFoundError:
                trusted = os.fstat(parent)
                mode = stat.S_IMODE(trusted.st_mode) & 0o2777
                os.mkdir(name, mode, dir_fd=parent)
                child = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=parent,
                )
                if os.geteuid() == 0:
                    os.fchown(child, trusted.st_uid, trusted.st_gid)
                os.fchmod(child, mode)
            directories.append(child)
            parent = child
        for name in ("control.lock", "update.lock"):
            trusted = os.fstat(parent)
            mode = stat.S_IMODE(trusted.st_mode) & 0o666
            try:
                fd = os.open(
                    name,
                    os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
                    mode,
                    dir_fd=parent,
                )
                if os.geteuid() == 0:
                    os.fchown(fd, trusted.st_uid, trusted.st_gid)
                os.fchmod(fd, mode)
            except FileExistsError:
                fd = os.open(
                    name, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), dir_fd=parent
                )
            held.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Refused("Updater lock identity is unsafe.")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Refused(
                    "An updater is using this installation; wait for its normal completion."
                ) from exc
        root_info = os.fstat(root)
        identity = (root_info.st_dev, root_info.st_ino)

        def same_directory():
            observed = os.lstat(str(install))
            if (
                not stat.S_ISDIR(observed.st_mode)
                or (observed.st_dev, observed.st_ino) != identity
            ):
                raise Refused(
                    "The updater lease directory changed while locks were acquired."
                )

        same_directory()
        if verify_active_jobs is None:
            check_no_active_updates(install)
        else:
            verify_active_jobs()
        same_directory()
        yield identity
    except OSError as exc:
        raise Refused(
            "Recovery could not acquire the original updater locks without following links."
        ) from exc
    finally:
        for fd in reversed(directories + held):
            os.close(fd)


def engine_idle_counts(docker, services):
    """Read only the three counters from the exact owning Engine's loopback namespace."""
    engines = [row for row in services if row.get("name") == "ai_engine"]
    if len(engines) != 1 or not isinstance(engines[0].get("running"), bool):
        raise Refused("The owning engine cannot be identified for the call check.")
    engine = engines[0]
    keys = ("active_calls", "active_playbacks", "provider_sessions")
    if not engine["running"]:
        return dict.fromkeys(keys, 0)
    code = """import contextlib, io, json, os, sys, urllib.request
sys.path.insert(0, '/app')
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    from src.config import load_config
    config = load_config()
health = getattr(config, 'health', None)
try:
    host = os.environ.get('HEALTH_BIND_HOST', getattr(health, 'host', '127.0.0.1'))
    port = int(os.environ.get('HEALTH_BIND_PORT', getattr(health, 'port', 15000)))
except Exception:
    host, port = '127.0.0.1', 15000
# Wildcard bind addresses are reached through loopback in this exact namespace.
if host == '0.0.0.0': host = '127.0.0.1'
if host == '::': host = '::1'
if ':' in host: host = '[' + host + ']'
endpoint = 'http://' + host + ':' + str(port) + '/sessions/stats'
# Default endpoint: http://127.0.0.1:15000/sessions/stats
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
try:
    with opener.open(endpoint, timeout=3) as response:
        if response.status != 200:
            raise ValueError('unknown')
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('unknown')
    value = json.loads(raw)
    print(json.dumps({key:value.get(key) for key in ['active_calls','active_playbacks','provider_sessions']}))
except Exception:
    print(json.dumps({'unavailable_endpoint': endpoint}))
"""
    try:
        try:
            raw = docker(
                "exec", engine["container_id"], "python3", "-I", "-B", "-c", code
            )
        except Refused as exc:
            raise Refused("The engine health endpoint configured by HEALTH_BIND_HOST/HEALTH_BIND_PORT or YAML health.host/health.port could not be checked; nothing may be stopped.") from exc
        if len(raw) > 65536:
            raise Refused("Current call/session counts are unknown.")
        values = json.loads(raw.decode("utf-8"))
        if isinstance(values, dict) and "unavailable_endpoint" in values:
            endpoint = values["unavailable_endpoint"]
            if isinstance(endpoint, str) and re.fullmatch(
                r"http://(?:[A-Za-z0-9_.-]{1,253}|\[[0-9A-Fa-f:]+\]):[0-9]{1,5}/sessions/stats", endpoint
            ):
                raise Refused("Engine health endpoint " + endpoint + " is unavailable; nothing may be stopped.")
            raise Refused("The engine health endpoint is unverified; nothing may be stopped.")
        if (
            not isinstance(values, dict)
            or set(values) != set(keys)
            or any(
                type(values.get(key)) is not int or not 0 <= values[key] <= 1000000
                for key in keys
            )
        ):
            raise Refused("Current call/session counts are unknown.")
        return values
    except Refused:
        raise
    except (OSError, ValueError, UnicodeError, KeyError, TypeError) as exc:
        raise Refused(
            "Current call/session counts are unknown; the engine health endpoint could not be checked; nothing may be stopped."
        ) from exc


def startup_order(services, running):
    """Topologically order only the exact previously running service/container set."""
    by_name = {row["name"]: row for row in services}
    pending = set(running)
    if len(by_name) != len(services) or not pending <= set(by_name):
        raise Refused("Service startup identity is ambiguous.")
    for row in services:
        if (
            row["name"] in pending
            and not set(row.get("namespace_dependencies", [])) <= pending
        ):
            raise Refused(
                "A running service requires a stopped or unrecorded namespace owner; a reversible stop cannot be proved."
            )
    result = []
    while pending:
        ready = sorted(
            name
            for name in pending
            if not (set(by_name[name].get("dependencies", [])) & pending)
        )
        if not ready:
            raise Refused("The recorded service startup dependencies contain a cycle.")
        result.extend(ready)
        pending.difference_update(ready)
    return result


def verify_image_archive(path, manifest):
    if __package__:
        from .images import validate_image_archive, ImageArchiveError
    else:
        from images import validate_image_archive, ImageArchiveError
    try:
        return validate_image_archive(
            path,
            {row["image_id"] for row in manifest["services"]}
            | {manifest["helper_image_id"]}
            | set(compose_image_targets(manifest).values()),
        )
    except ImageArchiveError as exc:
        raise Refused(
            "The saved image archive is not the exact content-only recovery set."
        ) from exc


def validate_restore_contract(install, backup, manifest, check_archive=False):
    """Apply the actual restore static rules before any backup stop/success."""
    if __package__:
        from . import restore
    else:
        import restore
    try:
        value = dict(manifest, complete=True)
        if not value.get("prior_running") or set(value["prior_running"]) != {
            row["name"] for row in value["services"] if row.get("running") is True
        }:
            raise Refused(
                "A nonempty exact prior running service set is required; start and verify the intended AVA services before a new backup."
            )
        validate_restore_environment(Path(install), value)
        return restore._validate(
            Path(install), Path(backup), value, check_archive=check_archive
        )
    except restore.Refused as error:
        raise Refused(
            "This installation's restart layout is not supported by this restore tool: "
            + str(error)
        )
    except (KeyError, TypeError, ValueError) as error:
        raise Refused(
            "The installation restart mapping is incomplete or malformed."
        ) from error


def model_image_references(model, project):
    services = model.get("services") if isinstance(model, dict) else None
    if not isinstance(services, dict) or not services or len(services) > 1000:
        raise Refused("The saved Compose service/image model cannot be verified.")
    result = {}
    for name, service in services.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", name)
            or not isinstance(service, dict)
        ):
            raise Refused("A configured service/image identity is ambiguous.")
        reference = service.get("image")
        if not reference and service.get("build"):
            reference = project + "-" + name
        if not isinstance(reference, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,300}", reference
        ):
            raise Refused("A configured service has no verified normal image name.")
        result[name] = reference
    return result


def compose_image_targets(manifest):
    """Present IDs to archive/retag. None is explicit prior absence, never pull."""
    bindings = manifest.get("compose_images")
    if bindings is None:
        if manifest.get("schema_version") == 2:
            raise Refused(
                "This backup format requires complete Compose image-reference evidence."
            )
        return {}
    if not isinstance(bindings, list) or not 1 <= len(bindings) <= 1000:
        raise Refused("Complete Compose image-reference evidence is malformed.")
    services, names, result = {}, set(), {}
    for row in bindings:
        if not isinstance(row, dict) or set(row) != {
            "service",
            "image_name",
            "image_id",
        }:
            raise Refused("Complete Compose image-reference evidence is malformed.")
        name, reference, image = row["service"], row["image_name"], row["image_id"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", name)
            or name in names
            or not isinstance(reference, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,300}", reference)
            or image is not None
            and (
                not isinstance(image, str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            )
        ):
            raise Refused("Complete Compose image-reference evidence is malformed.")
        if (
            image_reference_key(reference) in services
            and services[image_reference_key(reference)] != image
        ):
            raise Refused("Configured services disagree about one image name.")
        if reference.startswith("sha256:") and image is not None and reference != image:
            raise Refused("Immutable image content does not match its reference.")
        services[image_reference_key(reference)] = image
        names.add(name)
        if image is not None:
            result[reference] = image
    by_service = {row["service"]: row for row in bindings}
    for service in manifest.get("services", []):
        row = by_service.get(service["name"])
        if row is None or (image_reference_key(row["image_name"]), row["image_id"]) != (
            image_reference_key(service["image_name"]),
            service["image_id"],
        ):
            raise Refused(
                "A saved container disagrees with the complete Compose image-reference evidence."
            )
    return result


def inspect_local_image(host, reference):
    """Fixed read-only local Docker endpoint, known absence only on HTTP 404."""
    import http.client
    import socket
    from urllib.parse import quote

    if (
        not isinstance(host, str)
        or not host.startswith("unix:///")
        or any(c in host for c in "\x00\r\n?#")
        or not isinstance(reference, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,300}", reference)
    ):
        raise Refused("The local image-reference query is not safely bound.")

    class LocalConnection(http.client.HTTPConnection):
        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(3)
            self.sock.connect(host[len("unix://") :])

    connection = LocalConnection("localhost", timeout=3)
    try:
        connection.request(
            "GET",
            "/images/" + quote(reference, safe="") + "/json",
            headers={"Connection": "close"},
        )
        response = connection.getresponse()
        body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise Refused("Local image metadata exceeds the safe bound.")
        if response.status == 404:
            return None
        if response.status != 200:
            raise Refused(
                "Local image presence is unavailable; absence cannot be assumed."
            )
        value = json.loads(body.decode("utf-8"))
        image = value.get("Id") if isinstance(value, dict) else None
        if not isinstance(image, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", image
        ):
            raise Refused("Local image content identity cannot be verified.")
        return image
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise Refused(
            "Local image presence could not be checked; no absence was assumed."
        ) from error
    finally:
        connection.close()


def image_reference_key(reference):
    if (
        reference.startswith("sha256:")
        or "@" in reference
        or ":" in reference.rsplit("/", 1)[-1]
    ):
        return reference
    return reference + ":latest"


def validate_restore_environment(source, manifest):
    """The normal 7.x restart mapping cannot preserve custom selector files."""
    path = Path(source) / ".env"
    if not path.exists() and not path.is_symlink():
        return
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024 * 1024:
        raise Refused(
            "A linked or unsupported project environment needs a separate restart plan."
        )
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise Refused(
            "The saved project environment cannot be checked for restart selectors."
        ) from error
    for line in lines:
        match = re.match(
            r"^\s*(?:export\s+)?(COMPOSE_FILE|COMPOSE_PROFILES|COMPOSE_ENV_FILES|COMPOSE_PROJECT_NAME)\s*=\s*(.*)$",
            line,
        )
        if not match:
            continue
        key, value = match.groups()
        value = value.strip()
        if value in ("", '""', "''"):
            continue
        if (
            key == "COMPOSE_PROJECT_NAME"
            and value.strip("\"'") == manifest["installation"]["project"]
        ):
            continue
        raise Refused(
            "The project environment selects custom Compose files, profiles or project identity; this installation needs a separately verified persistent restart plan."
        )


def prove_no_updaters(
    docker, install, expected_daemon, job_id=None, authoritative_install=None
):
    """Bounded read-only runner proof shared by explicit recovery exceptions."""
    if job_id is not None and not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise Refused("The selected update job identity is invalid.")
    expected = expected_daemon
    refusal = (
        "No stale job was accepted."
        if job_id is not None
        else "No interrupted backup selection was accepted."
    )

    def _read_json(raw):
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError, AttributeError) as error:
            raise Refused("Updater-container evidence is unrecognized.") from error

    roots = {str(install), str(authoritative_install or install)}
    if _read_json(docker("info", "--format", "{{json .}}")).get("ID") != expected:
        raise Refused("The Docker daemon changed; " + refusal)
    ids = docker("ps", "-aq", "--no-trunc").decode().split()
    if len(ids) > 1000 or any(not re.fullmatch(r"[0-9a-f]{12,64}", cid) for cid in ids):
        raise Refused("The complete updater-container observation is unverified.")
    rows = _read_json(docker("inspect", *ids)) if ids else []
    if not isinstance(rows, list) or len(rows) != len(ids):
        raise Refused("Docker did not return every container; " + refusal)
    observed_ids = [row.get("Id") if isinstance(row, dict) else None for row in rows]
    if any(not isinstance(value, str) for value in observed_ids) or len(
        set(observed_ids)
    ) != len(ids):
        raise Refused("The updater-container identity set is incomplete.")
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("Id"), str)
            or not any(row["Id"].startswith(cid) for cid in ids)
        ):
            raise Refused("Container identity is incomplete; " + refusal)
        name = row.get("Name")
        if not isinstance(name, str) or not name:
            raise Refused("Container names are unverified; " + refusal)
        values = {}
        for value in (row.get("Config") or {}).get("Env") or []:
            if not isinstance(value, str) or "=" not in value:
                raise Refused("Container runner metadata is unverified.")
            key, content = value.split("=", 1)
            if key in values:
                raise Refused("Container runner metadata is ambiguous.")
            values[key] = content
        exact = job_id is not None and (
            values.get("AAVA_UPDATE_JOB_ID") == job_id
            or name.lstrip("/")
            in {
                "aava-update-" + job_id[:12],
                "aava-rollback-" + job_id[:12],
            }
        )
        runner = name.lstrip("/").startswith(
            ("aava-update-", "aava-rollback-")
        ) or values.get("AAVA_UPDATE_MODE") in {"run", "rollback"}
        shared_mount = any(
            mount.get("Type") == "bind"
            and mount.get("RW") is not False
            and isinstance(mount.get("Source"), str)
            and os.path.isabs(mount["Source"])
            and any(
                os.path.commonpath([mount["Source"], root]) == mount["Source"]
                for root in roots
            )
            for mount in row.get("Mounts") or []
        )
        if (
            exact
            or runner
            and (
                values.get("PROJECT_ROOT") is None
                or values.get("PROJECT_ROOT") in roots
                or shared_mount
            )
        ):
            raise Refused(
                "Docker still has a matching or potentially live updater, including a stopped container that could restart. "
                + refusal
                + " Inspect that exact job in Recent Runs."
            )
    if _read_json(docker("info", "--format", "{{json .}}")).get("ID") != expected:
        raise Refused("The Docker daemon changed during the check.")
