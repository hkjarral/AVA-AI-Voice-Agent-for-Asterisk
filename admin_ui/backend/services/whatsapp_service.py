"""Start or stop the optional local Evolution service and list its WhatsApp groups for administrators."""
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import threading

from services.admin_state import AdminStateError, validate_admin_state

INSTANCE = "ava"
URL = "http://evolution-api:8080"
SERVICE = "evolution-api"
TIMEOUT = 300
BACKUP_LIMIT = 64 * 1024
GROUP = re.compile(r"[0-9]{6,40}(-[0-9]{6,20})?@g\.us")
_SCRIPT = 'python3 "$PROJECT_ROOT/scripts/optional-whatsapp.py" --state-dir "$PROJECT_ROOT/data/whatsapp"'
# Evolution needs a moment after `start` before it accepts the instance request.
COMMANDS = {
    "start": (f"set -e; {_SCRIPT} init; {_SCRIPT} start; "
              f"for attempt in $(seq 1 24); do {_SCRIPT} create-instance {INSTANCE} && exit 0; sleep 5; done; exit 1"),
    "stop": f"set -e; {_SCRIPT} stop",
}
# Runs inside the Evolution container with its own global key; only ids, names and sizes leave it.
FETCH_GROUPS = """
(async () => {
  const response = await fetch('http://127.0.0.1:8080/group/fetchAllGroups/%s?getParticipants=false',
    {headers:{apikey:process.env.AUTHENTICATION_API_KEY}, signal:AbortSignal.timeout(10000)});
  if (!response.ok) { process.exitCode = 1; return; }
  const rows = await response.json();
  if (!Array.isArray(rows)) { process.exitCode = 1; return; }
  process.stdout.write(JSON.stringify(rows.slice(0, 500).map(g => ({id: g && g.id, subject: g && g.subject, size: g && g.size}))));
})().catch(() => { process.exitCode = 1; });
""" % INSTANCE

_lock = threading.Lock()
_run = {"action": None, "error": None}


class Busy(Exception):
    pass


class Unavailable(Exception):
    pass


def _state_dir():
    return Path(os.getenv("PROJECT_ROOT", "/app/project")) / "data" / "whatsapp"


def instance_key():
    """The scoped instance key the script stored, or None. Never logged or returned to a browser."""
    try:
        fd = os.open(_state_dir() / f"{INSTANCE}.key", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(fd, encoding="ascii", errors="replace") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            return None
        value = stream.read(256).strip()
    return value if re.fullmatch(r"[a-f0-9]{64}", value) else None


def backup_files():
    """The local service's credential and instance key files, for a confidential export only.

    A restore needs them; only regular `*.env` and `*.key` files in a real directory are read.
    """
    directory = _state_dir()
    try:
        if not stat.S_ISDIR(os.lstat(directory).st_mode):
            return []
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    files = []
    for name in names:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}\.(env|key)", name):
            continue
        try:
            fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                continue
            data = stream.read(BACKUP_LIMIT + 1)
        if len(data) <= BACKUP_LIMIT:
            files.append((name, data))
    return files


def fill_settings(payload, current=None):
    """Complete a local linked-device setup with the service's address, instance and key.

    Only a payload that selects linked-device mode and names none of url, instance or api_key
    is filled, and only while the saved settings name no server or this local one, so an edit
    of an operator-managed Evolution server is never redirected here.
    """
    saved = (current or {}).get("url")
    if (not isinstance(payload, dict) or payload.get("mode") != "WHATSAPP-BAILEYS"
            or payload.keys() & {"url", "instance", "api_key"} or saved not in {None, URL}):
        return payload
    key = instance_key()
    if key is None:
        return payload
    return {**payload, "url": URL, "instance": INSTANCE, "api_key": key}


def _updater(command):
    from api import system
    host = system._project_host_root_from_admin_ui_container()
    env = {"PROJECT_ROOT": host}
    if project := os.getenv("COMPOSE_PROJECT_NAME"):
        env["COMPOSE_PROJECT_NAME"] = project
    return system._run_updater_ephemeral(host, env=env, command=command, timeout_sec=TIMEOUT)


def _container():
    """The Evolution container, None when absent. Raises Unavailable when Docker cannot be read."""
    try:
        import docker
        from api import system
        client = docker.from_env()
        return system._find_compose_service_container(
            client, SERVICE, project=os.getenv("COMPOSE_PROJECT_NAME") or None)
    except Exception:
        raise Unavailable from None


def _work(action, fd):
    error = None
    try:
        try:
            code, _ = _updater(COMMANDS[action])
        except Exception:
            error = "docker_unavailable"
        else:
            if code:
                error = "script_failed"
    finally:
        with _lock:
            _run.update(action=None, error=error)
        os.close(fd)


def act(action):
    """Begin one start or stop run through the ephemeral updater; 409 while one is in progress."""
    if action not in COMMANDS:
        raise ValueError("unknown action")
    directory = validate_admin_state()
    if directory is None:
        raise AdminStateError("WhatsApp setup requires private Admin storage.")
    fd = os.open(directory / "optional-whatsapp.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Busy from None
    with _lock:
        _run.update(action=action, error=None)
    try:
        threading.Thread(target=_work, args=(action, fd), daemon=True, name="whatsapp-service").start()
    except Exception:
        with _lock:
            _run.update(action=None, error="docker_unavailable")
        os.close(fd)
        raise
    return {"state": "starting" if action == "start" else "stopping"}


def status():
    with _lock:
        action, error = _run["action"], _run["error"]
    if action == "start":
        return {"state": "starting", "instance": None, "error": None}
    if error:
        return {"state": "failed", "instance": None, "error": error}
    try:
        container = _container()
    except Unavailable:
        return {"state": "failed", "instance": None, "error": "docker_unavailable"}
    if container is None or getattr(container, "status", None) != "running":
        return {"state": "absent", "instance": None, "error": None}
    return {"state": "running", "instance": INSTANCE if instance_key() else None, "error": None}


def groups():
    """Group ids, names and member counts the paired number belongs to. Never participant numbers."""
    container = _container()
    if container is None or getattr(container, "status", None) != "running" or not instance_key():
        raise LookupError("service not running")
    try:
        code, output = container.exec_run(["node", "-e", FETCH_GROUPS], stdout=True, stderr=False)
        rows = json.loads(output) if not code else None
    except Exception:
        raise Unavailable from None
    if not isinstance(rows, list):
        raise Unavailable
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not GROUP.fullmatch(row["id"]):
            continue
        title = row.get("subject")
        title = " ".join(title.split()) if isinstance(title, str) else ""
        size = row.get("size")
        result.append({
            "group_id": row["id"],
            "title": title if 0 < len(title) <= 200 and title.isprintable() else None,
            "members": size if type(size) is int and 0 <= size <= 100000 else None,
        })
    return {"groups": result}
