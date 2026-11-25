"""Defensive, stdlib-only helpers for the standalone recovery tools (Python 3.6+)."""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile


class Refused(Exception):
    """A recovery prerequisite could not be established; no bypass is offered."""


def inside(path, root):
    return path == root or root in path.parents


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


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
    with Path(path).open("x", encoding="utf-8") as stream:
        os.chmod(str(path), 0o600)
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
                "Custom Git environment needs an administrator-reviewed recovery procedure."
            )
    process = subprocess.Popen(
        list(argv),
        cwd=str(cwd) if cwd else None,
        env=env,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        output, error = process.communicate(input_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise Refused("A recovery observation timed out; no further step was run.")
    except BaseException:
        process.kill()
        process.communicate()
        raise
    if process.returncode:
        # Command output may contain tokens/private configuration. Never echo it.
        raise Refused(
            "A required {} command failed; stop and ask your server administrator.".format(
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


def check_sqlite(root):
    """Validate private disposable copies so SQLite never changes the recovery files."""
    root = Path(root)
    checked = []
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
                with sqlite3.connect(str(copied)) as db:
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
        "running_service_images": {s["name"]: s["image_id"] for s in services if s["running"]},
        "database_counts": {db["path"]: db["counts"] for db in databases if db.get("counts")},
        "legacy_login_count": login_count,
    }


def live_counts(root, recorded):
    """Count the same application tables in each saved store, using its current WAL."""
    result = []
    for relative, expected in recorded.items():
        path = root / relative
        if not inside(path, root) or path.resolve() != path or not path.is_file():
            raise Refused("A recorded database is missing or linked.")
        if any(Path(str(path) + suffix).is_symlink() for suffix in ("-wal", "-shm", "-journal")):
            raise Refused("A database sidecar is linked.")
        counts = {}
        try:
            with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA query_only=ON")
                for table in expected:
                    if table not in ("agents", "call_records"):
                        raise Refused("Unexpected database table in the recovery summary.")
                    counts[table] = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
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
        or value.get("schema_version") != 1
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


@contextlib.contextmanager
def recovery_lock(install):
    install = Path(install)
    name = (
        ".ava-upgrade-recovery-"
        + hashlib.sha256(str(install).encode()).hexdigest()[:12]
        + ".lock"
    )
    path = install.parent / name
    owner = install.stat()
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
        yield
    finally:
        os.close(fd)


def check_no_active_updates(install):
    jobs = Path(install) / ".agent/updates/jobs"
    if jobs.exists():
        if jobs.is_symlink() or not jobs.is_dir():
            raise Refused("Update journal layout needs administrator review.")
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
def updater_locks(install):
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
        check_no_active_updates(install)
        yield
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
    port = engine.get("health_port", 15000)
    if type(port) is not int or not 1 <= port <= 65535:
        raise Refused("The owning engine health port is unverified.")
    code = """import json, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
with opener.open('http://127.0.0.1:PORT/sessions/stats', timeout=3) as response:
    if response.status != 200:
        raise ValueError('unknown')
    raw = response.read(65537)
if len(raw) > 65536:
    raise ValueError('unknown')
value = json.loads(raw)
print(json.dumps({key:value.get(key) for key in ['active_calls','active_playbacks','provider_sessions']}))
""".replace(":PORT/", ":" + str(port) + "/")
    try:
        raw = docker(
            "exec", engine["container_id"], "python3", "-I", "-S", "-B", "-c", code
        )
        if len(raw) > 65536:
            raise Refused("Current call/session counts are unknown.")
        values = json.loads(raw.decode("utf-8"))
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
    except (OSError, ValueError, UnicodeError, KeyError, TypeError) as exc:
        raise Refused(
            "Current call/session counts are unknown; nothing may be stopped."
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
            | {manifest["helper_image_id"]},
        )
    except ImageArchiveError as exc:
        raise Refused(
            "The saved image archive is not the exact content-only recovery set."
        ) from exc
