"""Read-only evidence for a failed image build, captured inside the packaged updater."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

SERVICES = ("ai_engine", "admin_ui", "local_ai_server")
SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")
CONTAINER = re.compile(r"[a-f0-9]{64}")
IMAGE = re.compile(r"sha256:[a-f0-9]{64}")
CONFIG_LIMIT = 32 * 1024 * 1024


def settings_hash(root, env_files=()):
    """Fingerprint operator configuration. A missing required file or partial read is unknown."""
    digest = hashlib.sha256()
    budget = CONFIG_LIMIT
    paths = [root / name for name in (".env", "config/ai-agent.yaml", "config/ai-agent.local.yaml", "config/users.json", "config/contexts")]
    required = {root / "config/ai-agent.yaml", *(env_files or [root / ".env"])}
    paths.extend(path for path in env_files if path not in paths)
    if (root / "config").is_symlink():
        return None
    try:
        index = 0
        while index < len(paths):
            path = paths[index]
            index += 1
            if path.parent.resolve() != path.parent or root not in path.parents:
                return None
            digest.update(os.fsencode(path.relative_to(root)) + b"\0")
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                if path in required:
                    return None
                digest.update(b"absent\0")
                continue
            if stat.S_ISDIR(mode) and (path == root / "config/contexts" or root / "config/contexts" in path.parents):
                digest.update(b"directory\0")
                children = []
                for child in path.iterdir():
                    children.append(child)
                    if len(children) + len(paths) > 2048:
                        return None
                paths.extend(sorted(children))
                continue
            if not stat.S_ISREG(mode):
                return None
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                initial = os.fstat(stream.fileno())
                if not stat.S_ISREG(initial.st_mode) or initial.st_size > budget:
                    return None
                content = stream.read(initial.st_size + 1)
                if len(content) != initial.st_size or initial.st_mtime_ns != os.fstat(stream.fileno()).st_mtime_ns:
                    return None
            budget -= len(content)
            digest.update(b"file\0" + hashlib.sha256(content).digest())
    except (OSError, ValueError):
        return None
    return digest.hexdigest()


# Run inside the exact container inspected. The application response stays there.
# http.client uses the literal loopback endpoint without proxies or redirects.
PROBE = """
import http.client, json, os, sys
port = int(os.environ.get(sys.argv[1]) or sys.argv[2])
conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
conn.request('GET', '/health')
response = conn.getresponse()
payload = json.loads(response.read(131073))
print('healthy' if response.status == 200 and payload.get('status') == 'healthy' else 'unhealthy')
"""


def run(root, *args):
    try:
        result = subprocess.run(args, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        limit = 65536 if args[0] == "/usr/local/bin/agent" else 4096
        if result.returncode == 0 and len(result.stdout) <= limit:
            return result.stdout.decode("utf-8").strip()
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass
    return ""


def compose_selection(root, expected):
    raw = run(root, "/usr/local/bin/agent", "update-compose-args", "--project-root", str(root))
    try:
        args = json.loads(raw)
    except ValueError:
        return None
    if (not isinstance(args, list) or len(args) < 7
            or args[:4] != ["compose", "--project-directory", str(root), "-p"]
            or args[5] != "-f" or not all(isinstance(arg, str) and arg for arg in args)):
        return None
    if expected is not None and args != expected:
        return None
    return args


def capture(root, expected=None):
    head = run(root, "git", "-c", f"safe.directory={root}", "rev-parse", "--verify", "HEAD")
    services = {}
    args = compose_selection(root, expected)
    inventory = run(root, "docker", *args, "ps", "--status", "running", "--services") if args else ""
    for name in SERVICES:
        if name not in inventory.splitlines():
            continue
        container = run(root, "docker", *args, "ps", "-q", name)
        if not CONTAINER.fullmatch(container):
            services[name] = None
            continue
        fields = run(root, "docker", "inspect", "--format",
                     "{{.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}unknown{{end}}", container).split()
        if len(fields) != 3 or not IMAGE.fullmatch(fields[0]) or fields[1] != "true":
            services[name] = None
            continue
        health = fields[2]
        if health == "unknown" and name in {"ai_engine", "admin_ui"}:
            variable, default = ("HEALTH_BIND_PORT", "15000") if name == "ai_engine" else ("UVICORN_PORT", "3003")
            health = run(root, "docker", "exec", container, "python3", "-c", PROBE, variable, default)
        services[name] = {"container": container, "image": fields[0], "health": health if health in {"healthy", "unhealthy", "starting"} else "unknown"}
    fingerprint = None
    if args:
        env_files = [Path(value) for flag, value in zip(args[1::2], args[2::2]) if flag == "--env-file"]
        fingerprint = settings_hash(root, env_files)
    return {"head": head if SHA.fullmatch(head) else None, "settings_hash": fingerprint, "services": services}


def compare(before, after, target):
    previous, current = before.get("services", {}), after.get("services", {})
    old_healthy = (
        "ai_engine" in previous
        and previous.keys() == current.keys()
        and all(
            row
            and current[name]
            and row["image"] == current[name]["image"]
            and row["container"] == current[name]["container"]
            and current[name]["health"] == "healthy"
            for name, row in previous.items()
        )
    )
    return {
        "before": before,
        "after": after,
        "target_on_disk": bool(
            SHA.fullmatch(target or "")
            and before.get("head")
            and after.get("head") == target
        ),
        "settings_match": bool(
            before.get("settings_hash")
            and before["settings_hash"] == after.get("settings_hash")
        ),
        "old_services_healthy": bool(old_healthy),
    }


def post_start(before, after, target):
    """A changed running container AND image with positive bad health only.

    A failed compose invocation, missing observation or unchanged image is not
    proof that the new version started. This is recorded evidence, not readiness.
    """
    report = compare(before, after, target)
    bad = []
    for name in SERVICES:
        old = (before.get("services") or {}).get(name)
        new = (after.get("services") or {}).get(name)
        if not isinstance(old, dict) or not isinstance(new, dict):
            continue
        if (
            CONTAINER.fullmatch(str(old.get("container", "")))
            and CONTAINER.fullmatch(str(new.get("container", "")))
            and IMAGE.fullmatch(str(old.get("image", "")))
            and IMAGE.fullmatch(str(new.get("image", "")))
            and old["container"] != new["container"]
            and old["image"] != new["image"]
            and new.get("health") == "unhealthy"
        ):
            bad.append(name)
    confirmed = report["target_on_disk"] and bool(bad)
    return {
        **report,
        "state": "started_unhealthy" if confirmed else "uncertain",
        "unhealthy_services": bad if confirmed else [],
    }


def journal_binding(root, before, target, checkout):
    """Only bind the exact bounded pending journal observed at failure."""
    if any(
        not isinstance(value, str) or not SHA.fullmatch(value)
        for value in (before, target, checkout)
    ):
        return {}
    folder = root / ".agent/updates"
    if folder.is_symlink() or folder.parent.is_symlink():
        return {}
    path = folder / "pending-docker.json"
    try:
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            data = stream.read(16385)
        if len(data) > 16384:
            return {}
        value = json.loads(data)
        # A bound Retry retains the original journal base while HEAD already
        # equals the target. Continuity needs the exact previously reviewed
        # digest and component identity; an arbitrary same-target journal fails.
        retry_continuity = False
        encoded = os.environ.get("AAVA_UPDATE_RETRY_BINDING", "")
        if encoded and len(encoded) <= 4096:
            try:
                binding = json.loads(encoded)
                retry_continuity = (
                    before == target == checkout
                    and isinstance(binding, dict)
                    and binding.get("target_sha") == target
                    and binding.get("checkout_sha") == checkout
                    and binding.get("pending_sha256")
                    == hashlib.sha256(data).hexdigest()
                    and binding.get("services_rebuild") == value.get("rebuild")
                    and binding.get("services_restart") == value.get("restart")
                    and SHA.fullmatch(str(value.get("base_sha", ""))) is not None
                )
            except (ValueError, TypeError, AttributeError):
                pass
        if (
            not isinstance(value, dict)
            or type(value.get("version")) is not int
            or value["version"] != 1
            or (value.get("base_sha") != before and not retry_continuity)
            or value.get("target_sha") != target
            or checkout != (value.get("checkout_sha") or target)
        ):
            return {}
        rebuild, restart = value.get("rebuild") or [], value.get("restart") or []
        if not rebuild or not all(
            isinstance(group, list)
            and len(group) <= len(SERVICES)
            and all(item in SERVICES for item in group)
            and len(set(group)) == len(group)
            for group in (rebuild, restart)
        ):
            return {}
        return {
            "pending_sha256": hashlib.sha256(data).hexdigest(),
            "target_sha": target,
            "checkout_sha": checkout,
            "services_rebuild": sorted(rebuild),
            "services_restart": sorted(restart),
        }
    except (OSError, TypeError, ValueError):
        return {}


if __name__ == "__main__":
    project = Path(sys.argv[2])
    expected = json.loads(sys.argv[3]) if len(sys.argv) > 3 else None
    result = capture(project, expected)
    if sys.argv[1] == "post-start":
        before, target = json.load(sys.stdin)
        result = post_start(before, result, target)
    elif sys.argv[1] == "after":
        before, target = json.load(sys.stdin)
        result = {
            **compare(before, result, target),
            **journal_binding(project, before.get("head"), target, result["head"]),
        }
    print(json.dumps(result))
