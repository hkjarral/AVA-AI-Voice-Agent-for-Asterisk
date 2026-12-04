"""Fresh write checks and bounded, non-authoritative Web preview measurements."""

import asyncio
from collections import OrderedDict
from concurrent.futures import Future
from contextvars import ContextVar
import copy
import errno
from functools import wraps
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import threading
from time import monotonic as _clock
from fastapi import HTTPException

_forecast = ContextVar("update_capacity_forecast", default=False)
_cache = OrderedDict()
_pending = {}
_cache_lock = threading.Lock()
_generation = 0
TTL = 60
MAX_ENTRIES = 32


class _InFlightOnlyKey(str):
    """Share concurrent checks without retaining their completed measurement."""


def forecast(endpoint):
    """Mark only this preview request, including its copied thread context."""
    @wraps(endpoint)
    async def wrapped(*args, **kwargs):
        token = _forecast.set(True)
        try:
            return await endpoint(*args, **kwargs)
        finally:
            _forecast.reset(token)
    return wrapped


def _script():
    packaged = Path("/usr/local/lib/aava-update-preflight.py")
    if packaged.is_file():
        return packaged
    root = Path(os.environ.get("PROJECT_ROOT") or Path(__file__).resolve().parents[3])
    return root / "cli/internal/updatepreflight/probe.py"


def _lead():
    if _forecast.get():
        return "This preview predicts that the update would be refused with the current resources. No update has been attempted. "
    return "The update was refused before it started. Your code, configuration and running services stayed as they were. "


def _probe(host_root, services=(), *, source_commit=None, target_commit=None, preliminary=False):
    try:
        args = [sys.executable, str(_script()), "--project", host_root, "--services", ",".join(services)]
        for flag, value in (("--source-commit", source_commit), ("--target-commit", target_commit)):
            if value is not None:
                if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{40}", value) is None:
                    raise ValueError()
                args.extend((flag, value))
        if preliminary:
            args.extend(("--phase", "preliminary"))
        result = subprocess.run(
            args,
            env={**os.environ, "AAVA_PREFLIGHT_WEB": "1"},
            capture_output=True, text=True, timeout=65,
        )
        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            raise ValueError()
        if result.returncode or value.get("ok") is not True:
            error = HTTPException(409, _lead() + (value.get("detail") or "Check host resources using the installation's CLI."))
            # Display-only measurements may accompany a refusal. The caller must
            # still handle the refusal; no raw helper fields enter the API.
            from services.upgrade_prep_capacity import project as project_capacity
            display = project_capacity(value.get("measured"))
            if display is not None:error.resource_preflight = display
            raise error
        if not isinstance(value.get("measured"), dict):
            raise ValueError()
        return value["measured"]
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        raise HTTPException(409, _lead() + "On the installation host, run the normal agent update with Python 3 available.") from None


def invalidate():
    global _generation
    with _cache_lock:
        _generation += 1
        _cache.clear()


def check(host_root: str, services=(), *, source_commit=None, target_commit=None, preliminary=False):
    """Every write-side caller measures again, even just after a preview."""
    invalidate()
    return _probe(host_root, services, source_commit=source_commit, target_commit=target_commit, preliminary=preliminary)


def _json_command(args):
    value = subprocess.run(args, capture_output=True, text=True, timeout=3)
    if value.returncode or len(value.stdout) > 1024 * 1024:
        raise ValueError()
    return json.loads(value.stdout)


def _acl_stamp(path):
    values = []
    if not hasattr(os, "getxattr"):
        return values
    for name in ("system.posix_acl_access", "system.posix_acl_default"):
        try:
            value = os.getxattr(path, name, follow_symlinks=False)
        except OSError as error:
            if error.errno not in {getattr(errno, "ENODATA", -1), getattr(errno, "ENOATTR", -1), errno.ENOTSUP}:
                raise
        else:
            if len(value) > 65536:
                raise ValueError()
            values.append((name, hashlib.sha256(value).hexdigest()))
    return values


def _stamps(paths, *, limit, recursive=True, probe_roots=()):
    """Metadata only; never cache file contents, credentials or a guessed path."""
    result, stack = [], list(paths)
    while stack:
        path = stack.pop()
        if len(result) + len(stack) >= limit:
            raise ValueError()
        try:
            info = path.lstat()
        except FileNotFoundError:
            result.append((str(path), None))
            continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError()
        directory = stat.S_ISDIR(info.st_mode)
        # Our create/rename/delete permission probes change directory times.
        # Actual entries, ownership/mode and POSIX ACLs still participate, so a
        # real job or access change invalidates without self-invalidating.
        result.append((str(path), info.st_dev, info.st_ino, 0 if directory else info.st_size,
                       info.st_mode, info.st_uid, info.st_gid,
                       0 if directory else info.st_mtime_ns, 0 if directory else info.st_ctime_ns,
                       _acl_stamp(path) if directory else []))
        if directory and recursive:
            for child in path.iterdir():
                if path in probe_roots and re.fullmatch(r"\.preflight-[a-f0-9]{32}(?:-renamed)?", child.name):
                    continue
                stack.append(child)
    return sorted(result)


def _measurement_key(host_root, services, context):
    """Fresh cheap identity reads bind the cached expensive helper results.

    These keys authorize nothing. Any unavailable identity disables caching.
    Selected components and the policy digest are part of the key, so a cached
    successful smaller-set check cannot stand in for another image set.
    """
    try:
        info = _json_command(["docker", "info", "--format", "{{json .}}"])
        admin = _json_command(["docker", "inspect", "--type", "container", "admin_ui"])
        if not isinstance(info, dict) or not isinstance(admin, list) or len(admin) != 1:
            return None
        admin = admin[0]
        local = Path(os.environ.get("PROJECT_ROOT") or Path(__file__).resolve().parents[3])
        if not local.is_absolute() or not any(
            row.get("Source") == host_root and row.get("Destination") == str(local)
            for row in admin.get("Mounts", [])
        ):
            return None
        if not info.get("ID") or not admin.get("Id") or not admin.get("Image") or not admin.get("State", {}).get("StartedAt"):
            return None
        policy = _script().read_bytes()
        if len(policy) > 2 * 1024 * 1024:
            return None
        snapshot = [local / path for path in (
            ".env", "config", "data/operator", "data/call_history.db",
            "data/call_history.db-wal", "secrets", ".git/HEAD", ".git/index", ".git/packed-refs",
        )]
        # Ownership/ACL changes, a new reservation or journal changes invalidate
        # forecasts without waiting for the time boundary.
        snapshot += [local / ".agent"]
        probe_roots = {local, local / ".agent", local / ".agent/updates", local / ".agent/updates/jobs"}
        docker_config = Path(os.environ.get("DOCKER_CONFIG") or Path.home() / ".docker")
        configuration = _stamps([docker_config], limit=1000)
        certificate_path = os.environ.get("DOCKER_CERT_PATH")
        if certificate_path:
            configuration += _stamps([Path(certificate_path)], limit=1000)
        value = {
            "host_root": host_root, "local_root": str(local), "services": sorted(set(services)), "context": context,
            "policy": hashlib.sha256(policy).hexdigest(),
            "daemon": {key: info.get(key) for key in ("ID", "DockerRootDir", "Driver", "ServerVersion", "Containerd")},
            "admin": {"id": admin["Id"], "image": admin["Image"], "started_at": admin["State"]["StartedAt"], "mounts": admin.get("Mounts")},
            "environment": {key: os.environ.get(key) for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "BUILDX_BUILDER")},
            "identity": [os.getuid(), os.getgid(), sorted(os.getgroups())],
            "files": _stamps(snapshot, limit=10000, probe_roots=probe_roots),
            "project_access": _stamps([local], limit=2, recursive=False),
            "client_configuration": configuration,
        }
        digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        containerd = info.get("Containerd") or {}
        address = containerd.get("Address") if isinstance(containerd, dict) else None
        # Docker identity is not an identity for an external containerd process,
        # its effective configuration, or its mounted store. Share only the
        # in-flight check; every later preview must revalidate those resources.
        if containerd and (not isinstance(address, str) or not address.endswith("/docker/containerd/containerd.sock")):
            return _InFlightOnlyKey(digest)
        return digest
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        return None


def preview(host_root: str, services=(), *, context=(), source_commit=None, target_commit=None):
    """Reuse a successful measurement for strictly less than 60 seconds.

    Age starts before the actual probe. Refusals are never cached, and writes
    invalidate even an in-flight preview. External containerd layouts share
    only in-flight measurements; completed results are never reused for them.
    Authorization is never stored here.
    """
    key = _measurement_key(host_root, services, (context, source_commit, target_commit))
    def probe():
        if source_commit is None and target_commit is None:
            return _probe(host_root, services)
        return _probe(host_root, services, source_commit=source_commit, target_commit=target_commit)
    token = _forecast.set(True)
    try:
        if key is None:
            return probe()
        with _cache_lock:
            now = _clock()
            reusable = not isinstance(key, _InFlightOnlyKey)
            previous = _cache.get(key) if reusable else None
            if previous is not None and 0 <= now - previous[0] < TTL:
                _cache.move_to_end(key)
                return copy.deepcopy(previous[1])
            _cache.pop(key, None)
            waiting = _pending.get(key)
            uncached = waiting is None and len(_pending) >= MAX_ENTRIES
            if waiting is None and not uncached:
                waiting = Future()
                _pending[key] = waiting
                owner = True
                generation = _generation
            else:
                owner = False
        if uncached:
            return probe()
        if not owner:
            try:
                return copy.deepcopy(waiting.result(timeout=66))
            except TimeoutError:
                raise HTTPException(409, "The preview measurement is still unavailable. Refresh the preview; no update has been attempted.") from None
        started = _clock()
        try:
            value = probe()
            with _cache_lock:
                if generation != _generation:
                    raise HTTPException(409, "Installation checks changed while this preview was measured. Refresh the preview; no update has been attempted.")
                if not 0 <= _clock() - started < TTL:
                    raise HTTPException(409, "The preview measurement expired while it was running. Refresh the preview; no update has been attempted.")
                if reusable:
                    _cache[key] = (started, copy.deepcopy(value))
                    while len(_cache) > MAX_ENTRIES:
                        _cache.popitem(last=False)
            waiting.set_result(copy.deepcopy(value))
            return value
        except BaseException as error:
            waiting.set_exception(error)
            raise
        finally:
            with _cache_lock:
                _pending.pop(key, None)
    finally:
        _forecast.reset(token)
