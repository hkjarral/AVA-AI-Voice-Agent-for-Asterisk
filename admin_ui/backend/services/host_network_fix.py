"""The consented host network fix: scripts/host-network-fix.sh on the host, through the update helper image.

Admin never changes the host itself. It starts the helper image privileged in the
host PID namespace; the helper enters the host (nsenter) and runs the versioned
script, which writes its own log and status under .agent/host-network/.
"""
import json
import os
import re
import secrets
import time

from services import host_network_check as hnc

TERMINAL = {"succeeded", "failed", "refused", "needs_fix"}
STALE_AFTER = 15 * 60
_JOB = re.compile(r"^[a-f0-9]{16}$")
COMMAND = 'exec nsenter -t 1 -m -u -i -n -p -- bash "$PROJECT_ROOT/scripts/host-network-fix.sh" --job "$AAVA_JOB_ID"'


class Busy(Exception):
    pass


class HelperUnavailable(Exception):
    def __init__(self, fallback_command):
        super().__init__()
        self.fallback_command = fallback_command


def _helper_image(host_root):
    from api import system
    tag = system._updater_image_tag_for_sha(system._current_project_head_sha())
    return system._ensure_updater_image_for_ref(host_root, tag, prefer_pull_ref=None, allow_build=True)


def _docker_client():
    import docker
    return docker.from_env()


def _read(job):
    try:
        return json.loads((hnc.state_dir() / f"{job}.json").read_text())
    except (OSError, ValueError):
        return None


def _write(job, value):
    directory = hnc.state_dir()
    temporary = directory / f"{job}.json.tmp"
    temporary.write_text(json.dumps(value))
    temporary.replace(directory / f"{job}.json")


def _active():
    directory = hnc.state_dir()
    for path in directory.glob("*.json"):
        job = path.stem
        if _JOB.match(job) and _state(job, _read(job))["status"] not in TERMINAL:
            return job
    return None


def _state(job, value):
    value = dict(value or {"status": "unknown"})
    if value.get("status") not in TERMINAL and time.time() - float(value.get("started_at") or 0) > STALE_AFTER:
        value.update(status="failed", reason="stale")
    return value


def start(profile, *, client=None, image=None, host_root=None):
    """Start one fix job after the operator's confirmation. Raises Busy or HelperUnavailable."""
    if profile not in hnc.PROFILES:
        raise ValueError("unknown profile")
    hnc.state_dir().mkdir(parents=True, exist_ok=True)
    if _active():
        raise Busy()
    host_root = host_root or hnc._host_root()
    job = secrets.token_hex(8)
    _write(job, {"status": "starting", "profile": profile, "started_at": time.time()})
    environment = {"PROJECT_ROOT": host_root, "AAVA_JOB_ID": job,
                   "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}
    if project := (os.getenv("COMPOSE_PROJECT_NAME") or "").strip():
        environment["COMPOSE_PROJECT_NAME"] = project
    try:
        image = image or _helper_image(host_root)
        (client or _docker_client()).containers.run(
            image, command=[COMMAND], entrypoint=["bash", "-c"], environment=environment,
            privileged=True, pid_mode="host", network_mode="host",
            name=f"aava-host-network-{job}", labels={"aava.host-network-fix": job}, detach=True)
    except Exception:
        _write(job, {"status": "failed", "profile": profile, "reason": "helper_unavailable", "started_at": time.time()})
        raise HelperUnavailable(hnc.fallback_command(host_root)) from None
    hnc.invalidate()
    return {"job_id": job, "status": "starting"}


def status(job, *, client=None):
    """The job's state and the last lines of its log; removes the finished helper container."""
    if not _JOB.match(job or ""):
        raise ValueError("invalid job")
    value = _read(job)
    if value is None:
        raise LookupError(job)
    value = _state(job, value)
    try:
        lines = (hnc.state_dir() / f"{job}.log").read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    from services.bot_control import _SECRET_TEXT
    log = [_SECRET_TEXT.sub("[redacted]", line)[:300] for line in lines if line.strip()][-40:]
    if value["status"] in TERMINAL:
        hnc.invalidate()
        try:
            (client or _docker_client()).containers.get(f"aava-host-network-{job}").remove(force=True)
        except Exception:
            pass
    return {"job_id": job, "status": value["status"], "reason": value.get("reason"), "log": log,
            "fallback_command": hnc.fallback_command(hnc._host_root())}
