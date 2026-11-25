"""Compare service-local observations of the knowledge directory without exposing host paths."""
import hashlib
import os
from pathlib import Path
import re
import secrets

from .vault import VaultPathError, _directory, layout


ENGINE_REBUILD_CAUSE = "Calls can continue, but this engine image cannot search Knowledge."
ENGINE_REBUILD_FIX = ("When no calls are active, run docker compose up -d --build ai_engine from the AVA "
                      "installation directory. Then run Connection Check again.")


MOUNTINFO = Path("/proc/self/mountinfo")


def _mount_options(directory, mountinfo):
    for line in reversed(mountinfo.splitlines()):
        fields = line.split()
        if len(fields) < 10 or "-" not in fields:
            continue
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if path == str(directory):
            return fields[5].split(",")
    return ()


def observe_mount(role, *, data_dir=None, mountinfo=None, write_probe=False):
    """Run off the event loop. Never create the data or knowledge directory during a probe."""
    if role not in {"admin", "engine"}:
        raise ValueError("Expected the Admin or engine role")
    root = layout(data_dir=data_dir).root
    try:
        if mountinfo is None:
            mountinfo = MOUNTINFO.read_text()
        options = _mount_options(root.parent, mountinfo)
        if not options:
            return {"state":"not_mounted"}
        if role == "admin" and "ro" in options:
            return {"state":"read_only"}
        with _directory(root.parent) as parent, _directory(root.name, parent_fd=parent) as fd:
            # Opening the directory for enumeration plus a relative lookup needs read and search access.
            with os.scandir(fd) as entries:
                next(entries, None)
            os.stat(".", dir_fd=fd)
            if role == "admin" and not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
                return {"state":"read_only"}
            if role == "admin" and write_probe:
                name = ".mount-probe-" + secrets.token_hex(12)
                probe = os.open(name, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600, dir_fd=fd)
                try:
                    os.unlink(name, dir_fd=fd)
                    os.write(probe, b"1")
                finally:
                    os.close(probe)
            identity = os.fstat(fd)
        fingerprint = hashlib.sha256(f"{identity.st_dev}:{identity.st_ino}".encode("ascii")).hexdigest()
        return {"state":"ready", "identity":fingerprint}
    except FileNotFoundError:
        return {"state":"missing"}
    except (OSError, VaultPathError):
        return {"state":"unavailable"}


def compare_mounts(admin, engine):
    """Project the observations to a nonblocking operator check. Calling still works without knowledge."""
    status, message = "error", "Admin cannot save to the Knowledge folder. Check the data folder used by Admin and the AI Engine, then run Connection Check."
    if admin.get("state") == "rename_unavailable":
        message = "AVA cannot save notes safely on this file system. Move the Knowledge folder to a supported local disk and run Connection Check again."
    if admin.get("state") == "vault_changed":
        message = "AVA cannot verify the original Knowledge folder. Restore the original folder, or follow the Knowledge restore steps before rebuilding the index."
    if isinstance(engine, dict) and engine.get("state") == "engine_rebuild_required":
        message = f"{ENGINE_REBUILD_CAUSE} {ENGINE_REBUILD_FIX}"
    elif admin.get("state") == "ready":
        if not isinstance(engine, dict) or "state" not in engine:
            status, message = "warning", "Waiting for the engine to report its knowledge directory."
        elif engine["state"] != "ready":
            message = "The AI Engine cannot read the Knowledge folder. Check that Admin and the AI Engine use the same data folder, then run Connection Check."
        elif admin["identity"] != engine.get("identity"):
            message = "Admin and the AI Engine are using different Knowledge folders. Configure both services to use the same data folder, then run Connection Check again."
        else:
            status, message = "ok", "Admin and engine have access to the same knowledge directory."
    return {"id":"knowledge_mount", "blocking":False, "status":status, "message":message, "action":None}
