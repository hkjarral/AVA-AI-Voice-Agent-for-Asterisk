"""Inspect the two mounts and other observable writers without exposing key material."""
from contextlib import closing
from pathlib import Path, PurePosixPath

import docker

TRUST_PATH = "/var/lib/ava-engine-trust"


def mount_status(rows):
    containers = {name.lstrip("/"): row for row in rows for name in row.get("Names", ())}
    mounts = []
    for name, writable in (("admin_ui", True), ("ai_engine", False)):
        row = containers.get(name)
        if row is None:
            return "unsafe"
        matches = [m for m in row.get("Mounts", ()) if m.get("Destination") == TRUST_PATH]
        if len(matches) != 1:
            return "unsafe"
        mount = matches[0]
        if mount.get("Type") != "volume" or mount.get("RW") is not writable or not mount.get("Name"):
            return "unsafe"
        mounts.append(mount)
    admin, engine = mounts
    if admin["Name"] != engine["Name"]:
        return "unsafe"
    for row in rows:
        for mount in row.get("Mounts", ()):
            if mount is admin or mount is engine:
                continue
            if mount.get("Name") == admin["Name"]:
                return "unsafe"
            if mount.get("RW") is True and admin.get("Source") and mount.get("Source"):
                source = PurePosixPath(mount["Source"])
                trust = PurePosixPath(admin["Source"])
                if source == trust or source in trust.parents or trust in source.parents:
                    return "unsafe"
    return "verified"


def observe_mounts():
    if not Path("/.dockerenv").exists():
        return "unverified"
    try:
        # Only container summaries: image environment and keys are never inspected.
        with closing(docker.from_env(timeout=2)) as client:
            return mount_status(client.api.containers(all=True))
    except (docker.errors.DockerException, OSError):
        return "unverified"


def status():
    from services.engine_pairing import pairing_status
    mounts = observe_mounts()
    return {"status": "unavailable" if mounts == "unsafe" else pairing_status(), "mounts": mounts}


def model_loopback_targets(path):
    """Use the signed callers' configured destinations, without DNS or a health probe."""
    from api.system import _ai_engine_health_urls
    from services.engine_pairing import loopback_url, PairingUnavailable

    targets = []
    for url in _ai_engine_health_urls(path):
        try:
            targets.append(loopback_url(url, path))
        except PairingUnavailable:
            continue
    return targets


def connection_check():
    state = status()
    if state["mounts"] == "unsafe":
        level, message = "error", "Engine trust volume is missing, incorrectly mounted, or shared with another container. Recreate Admin and engine with the shipped Compose mounts."
    elif state["status"] == "not_paired":
        level, message = "warning", "Engine not paired. Check key and directory permissions, then open System → Docker and select Re-pair engine."
    elif state["status"] == "unavailable":
        level, message = "error", "Engine pairing storage is unavailable. Check the Admin state and trust volume ownership and permissions."
    elif state["mounts"] == "unverified":
        level, message = "warning", "Pairing keys are present. Container mount permissions could not be verified."
    else:
        level, message = "ok", "Engine pairing keys and container mount permissions are ready."
    if not model_loopback_targets("/assistant/complete"):
        if level == "ok":
            level = "warning"
        message += " Ask AVA model answers and typed Agent tests require Admin and engine on the same host with a loopback engine URL."
    return {"id": "engine_pairing", "status": level, "blocking": False, "message": message, "action": None}

if __name__ == "__main__":
    check = connection_check()
    print(check["message"])
    raise SystemExit({"ok": 0, "warning": 2, "error": 1}[check["status"]])
