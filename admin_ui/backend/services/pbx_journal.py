"""Private PBX transaction journal. Every state change is an fsynced rename."""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat

from services.admin_state import configured_state_dir

_KINDS = {"dialplan", "ari", "env"}
_LIMIT = 2 * 1024**2
_ID = re.compile(r"[0-9a-f]{32}")


class JournalError(RuntimeError):
    """A fixed public error code."""


class DamagedJournal(JournalError):
    def __init__(self, run_id=None):
        super().__init__("damaged_journal")
        self.run_id = run_id if isinstance(run_id, str) and _ID.fullmatch(run_id) else None


def manual_recovery(run_id=None):
    """Read-only instructions derived entirely from the verified private state location."""
    directory = _root()
    if isinstance(run_id, str) and _ID.fullmatch(run_id):
        try:
            directory = _folder(run_id)
        except (OSError, JournalError):
            pass
    source = shlex.quote("admin_ui:" + str(directory) + "/.")
    return {
        "instructions": (
            "The setup journal is unreadable. Leave automatic setup stopped. On the Admin host, "
            "make a private copy of the journal and any .before files with the commands below. "
            "Compare them against your last verified backup and the current PBX configuration. "
            "A saved ARI or environment file may contain credentials. An administrator must "
            "reconstruct the last verified operation state from a trusted backup before retrying cleanup. "
            "Do not delete the journal or copy an unverified pre-image over the current configuration."
        ),
        "preimage_directory": str(directory),
        "files": [],
        "commands": ["umask 077", 'recovery_dir=$(mktemp -d)', f'docker cp {source} "$recovery_dir/"',
                     'find "$recovery_dir" -type f -exec sha256sum -- {} +'],
    }


def operation_active():
    """Observe the existing kernel lock. Never create a lock file during detection."""
    try:
        fd = os.open(_root() / "operation.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise JournalError("unsafe_journal")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _root(*, create=False):
    state = configured_state_dir()
    if state is None:
        raise JournalError("private_state_unavailable")
    root = state / "pbx-setup"
    for path in (state, root):
        if path == root and create and not path.exists():
            try:
                path.mkdir(mode=0o700)
                _fsync_dir(state)
            except FileExistsError:
                pass
        if path == root and not path.exists() and not path.is_symlink():
            return root
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()
        ):
            raise JournalError("private_state_unavailable")
    return root


def _folder(run_id):
    if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
        raise JournalError("invalid_run")
    path = _root() / run_id
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o700
        or info.st_uid != os.geteuid()
    ):
        raise JournalError("private_state_unavailable")
    return path


def _pbx_publish(path, raw):
    tmp = path.parent / (".pending-" + secrets.token_hex(16))
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path, *, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > limit
        ):
            raise JournalError("unsafe_journal")
        raw = source.read(limit + 1)
        if len(raw) != info.st_size:
            raise JournalError("unsafe_journal")
        return raw


def _pbx_json(path, data):
    _pbx_publish(path, json.dumps(data, allow_nan=False, separators=(",", ":")).encode())


@contextmanager
def lock():
    path = _root(create=True) / "operation.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise JournalError("unsafe_journal")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise JournalError("busy") from None
        yield
    finally:
        os.close(fd)


def _index():
    try:
        value = json.loads(_read(_root() / "index.json", limit=_LIMIT))
    except FileNotFoundError:
        return {"open": None, "applied": []}
    except (ValueError, RecursionError):
        raise DamagedJournal() from None
    if (
        not isinstance(value, dict) or not {"open", "applied"} <= value.keys()
        or not isinstance(value["applied"], list)
        or any(not isinstance(i, str) or not _ID.fullmatch(i) for i in value["applied"])
        or (value["open"] is not None and (not isinstance(value["open"], str) or not _ID.fullmatch(value["open"])))
    ):
        raise DamagedJournal()
    return value


def get(run_id):
    directory = _folder(run_id)
    try:
        row = json.loads(_read(directory / "journal.json", limit=8 * 1024**2))
        if (not isinstance(row, dict) or row.get("run_id") != run_id or
                not all(isinstance(row.get(k), str) for k in ("step", "state", "started_at")) or
                not all(isinstance(row.get(k), list) for k in ("steps", "intents"))):
            raise DamagedJournal(run_id)
        return row
    except (ValueError, FileNotFoundError, RecursionError):
        raise DamagedJournal(run_id) from None


def save(row):
    _pbx_json(_folder(row["run_id"]) / "journal.json", row)


def create(run_id, actor_id, *, action):
    index = _index()
    if index["open"]:
        raise JournalError("open_run")
    if not _ID.fullmatch(run_id) or action not in {"apply", "undo"}:
        raise JournalError("invalid_run")
    root = _root(create=True)
    (root / run_id).mkdir(mode=0o700)
    _fsync_dir(root)
    row = {
        "run_id": run_id,
        "actor_id": actor_id,
        "action": action,
        "state": "running",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "step": "capture",
        "stages": {kind: f".ava-{secrets.token_hex(16)}-{kind}.tmp" for kind in ("dialplan", "ari")},
        "targets": {},
        "steps": [],
        "intents": [],
    }
    save(row)
    index["open"] = run_id
    _pbx_json(root / "index.json", index)
    return row


def save_preimage(row, kind, raw, *, path, existed):
    if kind not in _KINDS or not isinstance(raw, bytes) or len(raw) > _LIMIT or kind in row["targets"]:
        raise JournalError("invalid_preimage")
    file_name = kind + ".before"
    _pbx_publish(_folder(row["run_id"]) / file_name, raw)
    row["targets"][kind] = {
        "path": path,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(raw),
        "file": file_name,
        "existed": bool(existed),
    }
    save(row)


def directory(row):
    return str(_folder(row["run_id"]))


def read_preimage(row, kind):
    if kind not in _KINDS or kind not in row["targets"]:
        raise JournalError("invalid_preimage")
    target = row["targets"][kind]
    raw = _read(_folder(row["run_id"]) / (kind + ".before"), limit=_LIMIT)
    if len(raw) != target["size"] or hashlib.sha256(raw).hexdigest() != target["sha256"]:
        raise JournalError("corrupt_preimage")
    return raw


def verified_dialplan():
    index = _index()
    return None if index["open"] else index.get("verified_dialplan")


def applied():
    return _index()["applied"]


def open_run():
    if configured_state_dir() is None:
        return None
    key = _index()["open"]
    if not key:
        return None
    try:
        row = get(key)
    except FileNotFoundError:
        raise DamagedJournal(key) from None
    result = {k: row[k] for k in ("run_id", "state", "step", "started_at")}
    result["steps"] = [
        {key: step[key] for key in ("name", "outcome", "detail")} for step in row["steps"]
    ]
    return result


def _settle(row):
    index = _index()
    if index["open"] != row["run_id"]:
        raise JournalError("journal_changed")
    if row["state"] == "applied":
        if row["action"] == "apply":
            index["applied"].append(row["run_id"])
        else:
            index["applied"] = []
    # A clean close retains only ownership receipts. Undo removes the current
    # owned blocks surgically; private pre-images are for rollback only.
    folder = _folder(row["run_id"])
    for kind in _KINDS:
        (folder / (kind + ".before")).unlink(missing_ok=True)
    for pending in folder.iterdir():
        if re.fullmatch(r"\.pending-[0-9a-f]{32}", pending.name):
            info = pending.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise JournalError("unsafe_journal")
            pending.unlink()
    _fsync_dir(folder)
    # Published atomically with closing the transaction. A crash/open, undo or
    # rollback cannot expose the previous proof as the outcome of this run.
    index["verified_dialplan"] = (
        row.get("verified_dialplan") if row["action"] == "apply"
        and row["state"] in ("applied", "already_up_to_date") else None
    )
    index["open"] = None
    _pbx_json(_root() / "index.json", index)


def finish(row, outcome):
    row["state"] = outcome
    save(row)
    if outcome != "rollback_failed":
        _settle(row)


def mark_interrupted():
    found = open_run()
    if not found:
        return None
    try:
        with lock():
            current = open_run()
            if not current:
                return None
            row = get(current["run_id"])
            if row["state"] in ("running", "rolling_back"):
                row["state"] = "interrupted"
                save(row)
            elif row["state"] in ("applied", "already_up_to_date", "refused", "rolled_back"):
                _settle(row)
                return None
            return open_run()
    except JournalError as exc:
        if str(exc) != "busy":
            raise
        return open_run()
