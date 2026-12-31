from services.principal import Principal, get_principal
from services.route_policy import ADMIN, cap, policy
from services import update_job_control, update_observations
from fastapi import APIRouter, Depends, HTTPException
from services.private_inputs import PrivateInputRoute
from api import call_export
import asyncio
from collections import OrderedDict
from functools import lru_cache
import docker
from typing import List, Literal, Optional
from pydantic import BaseModel
import psutil
import os
import shutil
import logging
import re
import shlex
import subprocess
import signal
import threading
import tempfile
import time
import uuid
import yaml
from services.ari_topology import is_local_ari
from services.env_writes import upsert_env_vars
from services.update_build_retry import RetryBinding

logger = logging.getLogger(__name__)

_RECREATE_PROVENANCE_LABEL = "org.ava.recreate-recovery"
# Shown with every update impact; the same sentence as the CLI updater and runner.
OPTIONAL_SERVICES_RULE = ("An upgrade never installs optional services. Installed AVA Bot is rebuilt "
                          "last, after AVA is healthy; if that fails, AVA keeps working and the AVA Bot page offers Retry.")


def _validate_git_ref(ref: str) -> str:
    """
    Basic defense-in-depth: reject values that could be interpreted by git as options.

    We intentionally keep this permissive (allow typical branch names with `/._-`) and
    rely on `git` to enforce full refname rules.
    """
    r = (ref or "").strip()
    if not r or r.startswith("-") or any(c.isspace() for c in r):
        raise HTTPException(status_code=400, detail="Invalid ref")
    return r


def _extract_mounts(container) -> List[dict]:
    """
    Normalize Docker mount info into a stable, UI-friendly shape.
    Returns a list of dicts with snake_case keys.
    """
    mounts: List[dict] = []
    try:
        raw_mounts = container.attrs.get("Mounts", []) or []
        for m in raw_mounts:
            mounts.append(
                {
                    "type": m.get("Type"),
                    "source": m.get("Source"),
                    "destination": m.get("Destination"),
                    "rw": m.get("RW"),
                    "mode": m.get("Mode"),
                    "propagation": m.get("Propagation"),
                    "name": m.get("Name"),
                    "driver": m.get("Driver"),
                }
            )
    except Exception as e:
        logger.debug("Error extracting mounts for %s: %s", getattr(container, "name", "<unknown>"), e)
    return mounts


def _settings_file_identity(path):
    path = os.fspath(path)
    try:
        item = os.stat(path)
    except FileNotFoundError:
        return (path, None)
    return (path, item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)


_dotenv_snapshots = OrderedDict()
_dotenv_snapshot_lock = threading.Lock()


def _dotenv_value(key: str) -> Optional[str]:
    """Read current project values, preserving edits and environment interpolation.

    Dashboard probes request many keys per poll. Parsing/interpolating the whole
    file for every key is expensive for large installations. A bounded private
    snapshot is reusable only while both file identity and interpolation inputs
    remain unchanged; no credentials or paths are added to API responses.
    """
    try:
        from settings import ENV_PATH
        from dotenv import dotenv_values
        identity = _settings_file_identity(ENV_PATH)
        if identity[1] is None:
            return None
        environment = frozenset(os.environ.items())
        cache_key = (identity, environment)
        with _dotenv_snapshot_lock:
            raw = _dotenv_snapshots.get(cache_key)
        if raw is None:
            raw = dotenv_values(ENV_PATH)
            # A concurrent edit cannot publish a snapshot under the wrong key.
            if identity == _settings_file_identity(ENV_PATH) and environment == frozenset(os.environ.items()):
                with _dotenv_snapshot_lock:
                    _dotenv_snapshots[cache_key] = raw
                    _dotenv_snapshots.move_to_end(cache_key)
                    while len(_dotenv_snapshots) > 3:
                        _dotenv_snapshots.popitem(last=False)
        val = raw.get(key)
        return None if val is None else str(val).strip()
    except Exception:
        return None


def _is_truthy_env(value: Optional[str]) -> bool:
    raw = (value or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _compose_service_command(
    service: str,
    *,
    build: bool,
    build_only: bool = False,
    no_cache: bool = False,
    build_args: Optional[List[str]] = None,
    recreate: bool = False,
    binding: Optional[dict] = None,
) -> str:
    """Build/start within exactly one verified running-stack binding."""
    if service not in {"ai_engine", "admin_ui", "local_ai_server"}:
        raise ValueError("Unsupported Compose service")
    binding = binding or _compose_operation_binding(service)
    if binding["service"] != service:
        raise HTTPException(
            409, "The selected service changed; request a fresh operation."
        )
    options = [
        *shlex.split(binding["files"]),
        *shlex.split(binding["environment"]),
        "-p",
        binding["project"],
    ]
    commands = _compose_bound_prelude(binding)
    if build:
        commands.append(
            shlex.join(
                [
                    "bash",
                    "./scripts/compose-build.sh",
                    *options,
                    *(["--no-cache"] if no_cache else []),
                    *list(build_args or []),
                    service,
                ]
            )
        )
    if not build_only:
        if build:
            # A build may take minutes; recheck again before the distinct up.
            commands.extend(_compose_bound_prelude(binding))
        commands.append(
            shlex.join(
                [
                    "docker",
                    "compose",
                    *options,
                    "up",
                    "-d",
                    "--no-build",
                    "--pull",
                    "never",
                    *(["--force-recreate"] if recreate else []),
                    service,
                ]
            )
        )
    return "; ".join(commands)


def _compose_labels_host_command(service: str, labels: dict, host_root: str) -> str:
    """Produce only safely quoted operator guidance; never include env values."""
    return _compose_inspection_advice(
        service=service,
        host_root=host_root,
        reason="The recorded labels alone do not verify the host Docker socket.",
    )["command"]


def _compose_recovery_files(
    service_name: str,
    previous_labels: dict,
    project_root: str,
    host_root: str,
) -> tuple[str, tuple]:
    """Bind the actual container's ordered file set to this mounted checkout.

    GPU flags and default override discovery cannot reconstruct explicit files.
    Container labels are authoritative for the file set; regular local files
    must still exist unchanged before either replacement or recovery dispatch.
    """
    import hashlib
    import stat

    def refuse(reason):
        raise HTTPException(
            409,
            detail=(
                "Cannot safely recreate this service: "
                + reason
                + ". No further Compose command was started. Restore the recorded Compose files "
                "before retrying. On the host run: "
                + _compose_labels_host_command(service_name, previous_labels, host_root)
            ),
        )

    svc = {
        "local-ai-server": "local_ai_server",
        "ai-engine": "ai_engine",
        "admin-ui": "admin_ui",
    }.get(service_name, service_name)
    if not isinstance(previous_labels, dict) or (
        not re.fullmatch(
            r"[a-z0-9][a-z0-9_-]{0,199}",
            previous_labels.get("com.docker.compose.project", ""),
        )
        or previous_labels.get("com.docker.compose.service") != svc
        or previous_labels.get("com.docker.compose.project.working_dir") != host_root
    ):
        refuse(
            "the prior container's project, service or working directory is unverified"
        )
    if (
        not os.path.isabs(host_root)
        or os.path.normpath(host_root) != host_root
        or not os.path.isabs(project_root)
    ):
        refuse("the trusted project mount is unverified")
    raw = previous_labels.get("com.docker.compose.project.config_files")
    if not isinstance(raw, str) or len(raw) > 16384:
        refuse("the prior container's Compose file list is missing")
    files = raw.split(",")
    provenance = previous_labels.get(_RECREATE_PROVENANCE_LABEL)
    if provenance is not None:
        import json

        try:
            if not isinstance(provenance, str) or len(provenance) > 32768:
                raise ValueError("unbounded provenance")
            proof = json.loads(provenance)
            if not isinstance(proof, dict) or set(proof) != {
                "version",
                "service",
                "transient",
                "base_files",
            }:
                raise ValueError("unsupported provenance")
            transient = proof["transient"]
            base_files = proof["base_files"]
            if (
                type(proof["version"]) is not int
                or proof["version"] != 1
                or proof["service"] != svc
                or not isinstance(transient, str)
                or not re.fullmatch(
                    r"\.agent/recreate-recovery/recreate-[A-Za-z0-9_-]{8,64}\.yml",
                    transient,
                )
                or not isinstance(base_files, list)
                or not base_files
                or not all(isinstance(name, str) for name in base_files)
                or files != base_files + [os.path.join(host_root, transient)]
            ):
                raise ValueError("mismatched provenance")
            files = base_files
        except (TypeError, ValueError, KeyError):
            refuse(
                "the prior recovery file provenance is ambiguous; review the stable files using the original Compose command"
            )
    if any(
        name.startswith(os.path.join(host_root, ".agent", "recreate-recovery") + os.sep)
        for name in files
    ):
        refuse(
            "a prior private environment override has no verified transient-file provenance"
        )
    if not 1 <= len(files) <= 16 or len(set(files)) != len(files):
        refuse("the prior Compose file list is missing, duplicated or too large")
    relative, observed = [], []
    root = os.path.realpath(project_root)
    for name in files:
        if (
            not name
            or any(c in name for c in "\x00\r\n")
            or not os.path.isabs(name)
            or os.path.normpath(name) != name
            or os.path.commonpath([host_root, name]) != host_root
            or name == host_root
        ):
            refuse("a recorded Compose file is outside the trusted project")
        rel = os.path.relpath(name, host_root)
        if rel.split(os.sep)[0] in {
            "data",
            "models",
            "asterisk_media",
            "secrets",
            "logs",
            "config",
            "src",
            "scripts",
            ".agent",
        }:
            refuse("a selected file is inside a service-writable directory")
        local = os.path.join(root, rel)
        current = root
        for part in rel.split(os.sep):
            current = os.path.join(current, part)
            if os.path.islink(current):
                refuse("a recorded Compose path is a symbolic link")
        try:
            fd = os.open(
                local,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024 * 1024:
                    refuse("a recorded Compose file is not a bounded regular file")
                if info.st_mode & 0o002:
                    refuse("a recorded Compose or environment file is world-writable")
                data = stream.read(2 * 1024 * 1024 + 1)
                after = os.fstat(stream.fileno())
                if after.st_mode & 0o002:
                    refuse("a recorded Compose or environment file became world-writable")
                if len(data) > 2 * 1024 * 1024 or (
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                ) != (after.st_ino, after.st_size, after.st_mtime_ns):
                    refuse("a recorded Compose file changed while being inspected")
        except OSError:
            refuse("a recorded Compose file is missing or unreadable")
        relative.append(rel)
        observed.append(
            (
                rel,
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_uid,
                info.st_gid,
                info.st_mtime_ns,
                info.st_ctime_ns,
                hashlib.sha256(data).hexdigest(),
            )
        )
    return shlex.join([value for name in relative for value in ("-f", name)]), tuple(
        observed
    )


def _compose_stack_container(client, host_root: str, project_root: str):
    """Resolve this Admin's container from its actual project bind mount."""
    names = [
        os.getenv("AAVA_ADMIN_UI_CONTAINER_NAME"),
        "admin_ui",
        os.getenv("HOSTNAME"),
    ]
    matches = {}
    for name in dict.fromkeys(value for value in names if value):
        try:
            container = client.containers.get(name)
            container.reload()
        except docker.errors.NotFound:
            continue
        except Exception:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    service="admin_ui",
                    client=client,
                    host_root=host_root,
                    project_root=project_root,
                    reason="Cannot inspect this Admin's running stack. Check Docker access; no service was changed.",
                ),
            )
        attrs = getattr(container, "attrs", None) or {}
        if any(
            mount.get("Type") == "bind"
            and mount.get("Source") == host_root
            and mount.get("Destination") == project_root
            for mount in attrs.get("Mounts") or []
        ):
            labels = (attrs.get("Config") or {}).get("Labels")
            _compose_recovery_files("admin_ui", labels, project_root, host_root)
            matches[container.id] = container
    if len(matches) != 1:
        raise HTTPException(
            409,
            _compose_inspection_hint(
                service="admin_ui",
                client=client,
                host_root=host_root,
                project_root=project_root,
                reason="Cannot identify exactly one Admin stack for this checkout. No service was changed.",
            ),
        )
    return next(iter(matches.values()))


def _compose_stack_labels(client, host_root: str, project_root: str) -> dict:
    """Keep existing callers on the same positively bound Admin authority."""
    container = _compose_stack_container(client, host_root, project_root)
    return dict(container.attrs["Config"]["Labels"])


def _compose_environment_files(
    service_name: str, labels: dict, project_root: str, host_root: str, *, client=None
) -> tuple[str, tuple]:
    """Select the recorded CLI environment files, never process-env guesses."""
    selected = dict(labels)
    selected.pop(_RECREATE_PROVENANCE_LABEL, None)
    raw = labels.get("com.docker.compose.project.environment_file")
    if raw is None or raw == "":
        raw = os.path.join(host_root, ".env")
    selected["com.docker.compose.project.config_files"] = raw
    try:
        flags, binding = _compose_recovery_files(
            service_name, selected, project_root, host_root
        )
    except HTTPException:
        raise HTTPException(
            409,
            _compose_inspection_hint(
                service=service_name,
                client=client,
                host_root=host_root,
                project_root=project_root,
                reason="The selected Compose environment file is missing or unverified. Restore it before retrying; no service was changed.",
            ),
        ) from None
    paths = shlex.split(flags)[1::2]
    return (
        shlex.join([value for path in paths for value in ("--env-file", path)]),
        binding,
    )


_COMPOSE_RECHECK_CODE = r"""
import hashlib,json,os,pathlib,stat,sys
try:
    root=pathlib.Path(sys.argv[1]); records=json.loads(sys.argv[2])
    for relative,expected in records:
        path=root/relative
        assert root.is_absolute() and pathlib.Path.cwd()==root and path.resolve()==path
        assert not any(parent.is_symlink() for parent in [path]+list(path.parents) if parent!=root.parent)
        fd=os.open(str(path),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as stream:
            info=os.fstat(stream.fileno()); assert stat.S_ISREG(info.st_mode) and info.st_size<=2097152
            assert not info.st_mode & 0o002
            body=stream.read(2097153); assert len(body)<=2097152
            assert not os.fstat(stream.fileno()).st_mode & 0o002
        assert hashlib.sha256(body).hexdigest()==expected
except Exception:
    raise SystemExit('Selected Compose or environment files changed; no Compose command was dispatched. Review the files and retry.')
"""


def _compose_admin_project_mounts(client, project_root):
    """Read Admin project mounts without requiring coherent Compose files/labels."""
    if not _host_command_builder().canonical_absolute(project_root):
        raise ValueError("The current installation path cannot be verified.")
    names = [
        os.getenv("AAVA_ADMIN_UI_CONTAINER_NAME"),
        "admin_ui",
        os.getenv("HOSTNAME"),
    ]
    matches = {}
    for name in dict.fromkeys(value for value in names if value):
        try:
            container = client.containers.get(name)
            container.reload()
        except docker.errors.NotFound:
            continue
        except Exception:
            raise ValueError(
                "The current Admin containers cannot be inspected."
            ) from None
        attrs = getattr(container, "attrs", None) or {}
        mounts = attrs.get("Mounts")
        if not isinstance(mounts, list) or len(mounts) > 1000:
            raise ValueError("The current Admin project mounts cannot be verified.")
        selected = [
            mount
            for mount in mounts
            if isinstance(mount, dict)
            and mount.get("Type") == "bind"
            and mount.get("Destination") == project_root
        ]
        if not selected:
            continue
        source = selected[0].get("Source")
        if (
            len(selected) != 1
            or not _host_command_builder().canonical_absolute(source)
            or (attrs.get("State") or {}).get("Running") is not True
        ):
            raise ValueError(
                "The current Admin project mount is not positively identified."
            )
        matches[container.id] = (container, source)
    if not matches:
        raise ValueError("No running Admin project bind identifies this installation.")
    return tuple(matches.values())


def _compose_bound_project_root(client, project_root):
    """Return a unique actual host Source, independently of Compose-file authority."""
    sources = {
        source for _, source in _compose_admin_project_mounts(client, project_root)
    }
    if len(sources) != 1:
        raise ValueError("The Admin project mounts identify different installations.")
    return next(iter(sources))


def _compose_inspection_socket(client, host_root, project_root):
    rows = _compose_admin_project_mounts(client, project_root)
    if {source for _, source in rows} != {host_root}:
        raise ValueError("The Admin project mounts do not identify this installation.")
    observed = {
        container.id: _compose_host_socket(client, container) for container, _ in rows
    }
    if len(set(observed.values())) != 1:
        raise ValueError(
            "The current Admin containers use different host Docker sockets."
        )
    latest = _compose_admin_project_mounts(client, project_root)
    if {source for _, source in latest} != {host_root} or {
        container.id: _compose_host_socket(client, container) for container, _ in latest
    } != observed:
        raise ValueError("The current Admin socket binding changed during inspection.")
    return next(iter(observed.values()))


_COMPOSE_INSPECTION_REASONS = frozenset(
    [
        "The current installation path cannot be verified.",
        "The current Admin containers cannot be inspected.",
        "The current Admin project mounts cannot be verified.",
        "The current Admin project mount is not positively identified.",
        "No running Admin project bind identifies this installation.",
        "The Admin project mounts identify different installations.",
        "The Admin project mounts do not identify this installation.",
        "The current Admin containers use different host Docker sockets.",
        "The current Admin socket binding changed during inspection.",
        "Docker endpoint is not a verified local Unix socket",
        "Docker socket destination is not canonical",
        "Bound Admin is not running",
        "Admin mount evidence is unavailable",
        "Docker socket bind is ambiguous",
        "Docker socket is not an exact verified host bind",
    ]
)


def _compose_inspection_advice(
    binding=None,
    service="ai_engine",
    *,
    client=None,
    host_root=None,
    project_root=None,
    project=None,
    reason=None,
    metadata_only=False,
):
    """Safe observation guidance; never infer an ambient/default Docker daemon."""
    binding = binding if isinstance(binding, dict) else {}
    builder = _host_command_builder()
    selected = service or binding.get("service")
    if selected not in (None, "ai_engine", "admin_ui", "local_ai_server", "ava_bot", "ava_agent"):
        selected = None
    project = project or binding.get("project")
    if not isinstance(project, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,199}", project
    ):
        project = None
    client = client or binding.get("_client")
    host_root = host_root or binding.get("host_root")
    project_root = project_root or binding.get("project_root")
    socket = None
    failure = "This response has no verified Admin Docker socket binding."
    if client is not None:
        try:
            socket = _compose_inspection_socket(client, host_root, project_root)
        except ValueError as error:
            # These explanations originate only from our fixed metadata checks.
            explanation = str(error)
            failure = (
                explanation
                if explanation in _COMPOSE_INSPECTION_REASONS
                else "The current Admin Docker socket cannot be verified."
            )
        except Exception:
            failure = "The current Admin Docker socket cannot be inspected."
    if socket is None:
        return {
            "command": builder.inspection_command(service=selected),
            "reason": ((reason + " ") if reason else "")
            + failure
            + " The command lists local Docker contexts only; it does not query a daemon.",
            "daemon_verified": False,
        }
    if binding and not metadata_only:
        try:
            _verify_compose_operation_binding(binding, inspection=False)
            files = shlex.split(binding["files"])
            envs = shlex.split(binding["environment"])
            if (
                len(files) % 2
                or files[::2] != ["-f"] * (len(files) // 2)
                or len(envs) % 2
                or envs[::2] != ["--env-file"] * (len(envs) // 2)
            ):
                raise ValueError("Unverified selectors")
            command = builder.inspection_command(
                docker_host=socket,
                root=host_root,
                project=project,
                compose_files=files[1::2],
                environment_files=envs[1::2],
                service=selected,
            )
            return {
                "command": command,
                "reason": reason
                or "Inspect the selected stack without changing services.",
                "daemon_verified": True,
            }
        except Exception:
            reason = (
                ((reason + " ") if reason else "")
                + "The saved Compose or environment files cannot be verified; inspect current container state first."
            )
    return {
        "command": builder.inspection_command(
            docker_host=socket, project=project, service=selected
        ),
        "reason": reason
        or "Inspect current container names, state and image on the verified host Docker socket.",
        "daemon_verified": True,
    }


def _compose_inspection_hint(*args, **kwargs):
    advice = _compose_inspection_advice(*args, **kwargs)
    return advice["reason"] + " On the Docker host, run: " + advice["command"]


def _compose_inspection_command(
    binding: dict, service: Optional[str] = None, *, metadata_only: bool = False
) -> str:
    """Observe only via the same formatter, pinned socket or neutral fallback."""
    return _compose_inspection_advice(
        binding,
        service or binding.get("service"),
        metadata_only=metadata_only,
    )["command"]


def _normalize_group_gpu_files(flags: str) -> str:
    paths = shlex.split(flags)[1::2]
    standard = {
        "docker-compose.yml",
        "docker-compose.override.yml",
        "docker-compose.override.yaml",
        "docker-compose.gpu.yml",
    }
    if paths and paths[0] == "docker-compose.yml" and set(paths) <= standard:
        paths = [path for path in paths if path != "docker-compose.gpu.yml"]
    return shlex.join([value for path in paths for value in ("-f", path)])


def _compose_group_files(
    labels: dict, project_root: str, host_root: str
) -> tuple[str, tuple]:
    flags, signatures = _compose_recovery_files(
        "admin_ui", labels, project_root, host_root
    )
    normalized = _normalize_group_gpu_files(flags)
    paths = shlex.split(normalized)[1::2]
    standard = {
        "docker-compose.yml",
        "docker-compose.override.yml",
        "docker-compose.override.yaml",
    }
    if not paths or paths[0] != "docker-compose.yml" or not set(paths) <= standard:
        return flags, signatures
    selected = dict(labels)
    selected.pop(_RECREATE_PROVENANCE_LABEL, None)
    selected["com.docker.compose.service"] = "local_ai_server"
    selected["com.docker.compose.project.config_files"] = ",".join(
        os.path.join(host_root, path) for path in paths
    )
    # The group uses one canonical GPU suffix selected from the bound env file.
    return _compose_recreate_files("local_ai_server", selected, project_root, host_root)


def _load_host_command_builder():
    try:
        import host_command
    except ModuleNotFoundError as error:
        if error.name != "host_command":
            raise
        from scripts.upgrade_recovery import host_command
    return host_command


# Pure, immutable code is loaded once with the API, before filesystem probes.
_HOST_COMMAND_BUILDER = _load_host_command_builder()


def _host_command_builder():
    return _HOST_COMMAND_BUILDER


def _compose_host_socket(client, admin):
    """Translate the actual SDK Unix endpoint through the same bound Admin."""
    from docker.transport.unixconn import UnixHTTPAdapter

    api = client.api
    adapter = getattr(api, "_custom_adapter", None)
    if api.base_url != "http+docker://localhost" or not isinstance(
        adapter, UnixHTTPAdapter
    ):
        raise ValueError("Docker endpoint is not a verified local Unix socket")
    destination = adapter.socket_path
    if not _host_command_builder().canonical_absolute(destination):
        raise ValueError("Docker socket destination is not canonical")
    if (admin.attrs.get("State") or {}).get("Running") is not True:
        raise ValueError("Bound Admin is not running")
    mounts = admin.attrs.get("Mounts")
    if not isinstance(mounts, list) or len(mounts) > 1000:
        raise ValueError("Admin mount evidence is unavailable")
    covering = [
        mount
        for mount in mounts
        if isinstance(mount, dict)
        and isinstance(mount.get("Destination"), str)
        and (
            destination == mount["Destination"]
            or destination.startswith(mount["Destination"].rstrip("/") + "/")
        )
    ]
    if len(covering) != 1:
        raise ValueError("Docker socket bind is ambiguous")
    mount = covering[0]
    if (
        mount.get("Type") != "bind"
        or mount.get("Destination") != destination
        or not _host_command_builder().canonical_absolute(mount.get("Source"))
    ):
        raise ValueError("Docker socket is not an exact verified host bind")
    return "unix://" + mount["Source"]


def _compose_verified_host_command(binding: dict, service=None, *, admin=None) -> str:
    """Only positively bound current topology may produce a mutating host hint."""
    _verify_compose_operation_binding(binding)
    client = binding["_client"]
    current = _compose_stack_container(
        client, binding["host_root"], binding["project_root"]
    )
    if admin is not None and current.id != admin.id:
        raise ValueError("Admin authority changed")
    labels = dict((current.attrs.get("Config") or {}).get("Labels") or {})
    if labels.get("com.docker.compose.project") != binding["project"]:
        raise ValueError("Admin project changed")
    socket = _compose_host_socket(client, current)
    files = shlex.split(binding["files"])
    envs = shlex.split(binding["environment"])
    if (
        len(files) % 2
        or files[::2] != ["-f"] * (len(files) // 2)
        or len(envs) % 2
        or envs[::2] != ["--env-file"] * (len(envs) // 2)
    ):
        raise ValueError("Unverified selector flags")
    command = _host_command_builder().recreate_command(
        binding["host_root"],
        binding["project"],
        socket,
        files[1::2],
        envs[1::2],
        service or binding.get("service"),
    )
    latest = _compose_stack_container(
        client, binding["host_root"], binding["project_root"]
    )
    if (
        latest.id != current.id
        or (latest.attrs.get("Config") or {}).get("Labels") != labels
        or _compose_host_socket(client, latest) != socket
    ):
        raise ValueError("Admin socket authority changed")
    return command


def _compose_host_command(binding: dict, service: Optional[str] = None) -> str:
    try:
        return _compose_verified_host_command(binding, service)
    except Exception:
        # A refusal is not permission to repeat saved settings on a guessed daemon.
        return _compose_inspection_command(binding, service, metadata_only=True)


def _compose_operation_binding(
    service_name: Optional[str] = None, *, client=None, host_root: Optional[str] = None
) -> dict:
    """One local authority for all Admin Compose mutations, including callers."""
    client = client or docker.from_env()
    host_root = host_root or _project_host_root_from_admin_ui_container()
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    stack = _compose_stack_labels(client, host_root, project_root)
    project = stack["com.docker.compose.project"]
    container = (
        _find_compose_service_container(client, service_name, project=project)
        if service_name
        else None
    )
    if container is not None:
        try:
            container.reload()
            labels = dict(container.attrs["Config"]["Labels"])
        except Exception:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    service=service_name,
                    client=client,
                    host_root=host_root,
                    project_root=project_root,
                    project=project,
                    reason="AVA could not inspect the selected service; no command was sent.",
                ),
            ) from None
        if labels.get("com.docker.compose.project") != project:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    service=service_name,
                    client=client,
                    host_root=host_root,
                    project_root=project_root,
                    project=project,
                    reason="The selected container belongs to another project; no command was sent.",
                ),
            )
    elif service_name:
        labels = _compose_labels_for_absent_service(
            client, service_name, project_root, host_root, stack_labels=stack
        )
    else:
        labels = stack
    role = service_name or "admin_ui"
    if service_name is None:
        siblings = client.containers.list(
            all=True, filters={"label": "com.docker.compose.project=" + project}
        )
        if not isinstance(siblings, list) or len(siblings) > 1000:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    service=None,
                    client=client,
                    host_root=host_root,
                    project_root=project_root,
                    project=project,
                    reason="AVA cannot verify this project's service set. No command was sent.",
                ),
            )
        stack_files, _ = _compose_recovery_files(
            "admin_ui", labels, project_root, host_root
        )
        stack_env, _ = _compose_environment_files(
            "admin_ui", labels, project_root, host_root
        )
        for sibling in siblings:
            attrs = getattr(sibling, "attrs", None) or {}
            if (attrs.get("State") or {}).get("Running") is not True:
                continue
            sibling_labels = (attrs.get("Config") or {}).get("Labels") or {}
            sibling_role = sibling_labels.get("com.docker.compose.service")
            observed_files, _ = _compose_recovery_files(
                sibling_role, sibling_labels, project_root, host_root
            )
            observed_env, _ = _compose_environment_files(
                sibling_role, sibling_labels, project_root, host_root
            )
            if (
                _normalize_group_gpu_files(observed_files)
                != _normalize_group_gpu_files(stack_files)
                or observed_env != stack_env
            ):
                raise HTTPException(
                    409,
                    _compose_inspection_hint(
                        service=None,
                        client=client,
                        host_root=host_root,
                        project_root=project_root,
                        project=project,
                        reason="This project's running services use different Compose or environment files. AVA did not choose one for all services. Restart them individually after reviewing their recorded commands.",
                    ),
                )
    files, signatures = (
        _compose_group_files(labels, project_root, host_root)
        if service_name is None
        else _compose_recreate_files(role, labels, project_root, host_root)
    )
    environment, env_signatures = _compose_environment_files(
        role, labels, project_root, host_root, client=client
    )
    # Runtime-writable custom bind mounts must not supply execution policy.
    for writer in ("ai_engine", "local_ai_server"):
        rows = client.containers.list(
            all=True,
            filters={
                "label": [
                    "com.docker.compose.project=" + project,
                    "com.docker.compose.service=" + writer,
                ]
            },
        )
        if not isinstance(rows, list) or len(rows) > 1:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    service=None,
                    client=client,
                    host_root=host_root,
                    project_root=project_root,
                    project=project,
                    reason="AVA cannot verify service-writable paths. No command was sent.",
                ),
            )
        for row in rows:
            for mount in (getattr(row, "attrs", None) or {}).get("Mounts") or []:
                if mount.get("Type") != "bind" or mount.get("RW") is not True:
                    continue
                source = mount.get("Source")
                if not isinstance(source, str) or not os.path.isabs(source):
                    raise HTTPException(
                        409,
                        "A service writable mount is unverified; no command was sent. Check the stack's bind mounts on the host.",
                    )
                for record in signatures + env_signatures:
                    selected = os.path.join(host_root, record[0])
                    if os.path.commonpath([source, selected]) == source:
                        raise HTTPException(
                            409,
                            _compose_inspection_hint(
                                service=None,
                                client=client,
                                host_root=host_root,
                                project_root=project_root,
                                project=project,
                                reason="A selected Compose or environment file is writable by a voice service. Move it into an operator-owned configuration directory before retrying; no command was sent.",
                            ),
                        )
    return {
        "host_root": host_root,
        "project_root": project_root,
        "project": project,
        "service": service_name,
        "labels": labels,
        "files": files,
        "environment": environment,
        "signatures": signatures,
        "environment_signatures": env_signatures,
        "container": container,
        "selection": "group" if service_name is None else "current",
        "_client": client,
    }


def _verify_compose_operation_binding(
    binding: dict, *, inspection: bool = True
) -> None:
    role = binding["service"] or "admin_ui"
    select = (
        _compose_recovery_files
        if binding.get("selection") == "recovery"
        else _compose_recreate_files
    )
    files, signatures = (
        _compose_group_files(
            binding["labels"], binding["project_root"], binding["host_root"]
        )
        if binding.get("selection") == "group"
        else select(
            role, binding["labels"], binding["project_root"], binding["host_root"]
        )
    )
    environment, env_signatures = _compose_environment_files(
        role,
        binding["labels"],
        binding["project_root"],
        binding["host_root"],
        client=binding.get("_client"),
    )
    if (
        files != binding["files"]
        or environment != binding["environment"]
        or signatures != binding["signatures"]
        or env_signatures != binding["environment_signatures"]
    ):
        reason = "The selected Compose or environment files changed. AVA sent no further command. Review the saved settings."
        raise HTTPException(
            409,
            (
                _compose_inspection_hint(binding, metadata_only=True, reason=reason)
                if inspection
                else reason
            ),
        )


def _compose_bound_prelude(binding: dict) -> list:
    import json

    _verify_compose_operation_binding(binding)
    records = [
        (record[0], record[-1])
        for record in binding["signatures"] + binding["environment_signatures"]
    ]
    if binding.get("transient"):
        transient = binding["transient"]
        if not re.fullmatch(
            r"\.agent/recreate-recovery/recreate-[A-Za-z0-9_-]{8,64}\.yml", transient[0]
        ):
            raise HTTPException(
                409,
                "Private recovery file identity changed; no command was dispatched.",
            )
        records.append(transient)
    return [
        "set -euo pipefail",
        'cd "$PROJECT_ROOT"',
        shlex.join(
            [
                "python3",
                "-I",
                "-S",
                "-B",
                "-c",
                _COMPOSE_RECHECK_CODE,
                binding["host_root"],
                json.dumps(records, separators=(",", ":")),
            ]
        ),
    ]


def _compose_bound_command(binding: dict, *arguments: str) -> str:
    commands = _compose_bound_prelude(binding)
    transient = ["-f", binding["transient"][0]] if binding.get("transient") else []
    commands.append(
        shlex.join(
            [
                "docker",
                "compose",
                *shlex.split(binding["files"]),
                *transient,
                *shlex.split(binding["environment"]),
                "-p",
                binding["project"],
                *arguments,
            ]
        )
    )
    return "; ".join(commands)


def _selected_compose_env_value(key: str) -> Optional[str]:
    from dotenv import dotenv_values

    binding = _compose_operation_binding("ai_engine")
    values = {}
    for path in shlex.split(binding["environment"])[1::2]:
        values.update(dotenv_values(os.path.join(binding["project_root"], path)))
    return values.get(key)


def _compose_recreate_files(
    service_name: str,
    previous_labels: dict,
    project_root: str,
    host_root: str,
) -> tuple[str, tuple]:
    """Keep explicit files; retain the supported standard Local AI GPU toggle."""
    flags, binding = _compose_recovery_files(
        service_name, previous_labels, project_root, host_root
    )
    paths = shlex.split(flags)[1::2]
    standard = {
        "docker-compose.yml",
        "docker-compose.override.yml",
        "docker-compose.override.yaml",
        "docker-compose.gpu.yml",
    }
    if (
        service_name != "local_ai_server"
        or not paths
        or paths[0] != "docker-compose.yml"
        or not set(paths) <= standard
    ):
        return flags, binding
    selected = [path for path in paths if path != "docker-compose.gpu.yml"]
    from dotenv import dotenv_values

    environment_flags, environment_before = _compose_environment_files(
        service_name, previous_labels, project_root, host_root
    )
    environment_values = {}
    for name in shlex.split(environment_flags)[1::2]:
        environment_values.update(dotenv_values(os.path.join(project_root, name)))
    _, environment_after = _compose_environment_files(
        service_name, previous_labels, project_root, host_root
    )
    if environment_after != environment_before:
        raise HTTPException(
            409,
            "The selected environment file changed while checking GPU availability. No command was sent. Review the saved setting and retry.",
        )
    if _is_truthy_env(environment_values.get("GPU_AVAILABLE")):
        selected = (
            paths
            if "docker-compose.gpu.yml" in paths
            else paths + ["docker-compose.gpu.yml"]
        )
    labels = dict(previous_labels)
    labels.pop(_RECREATE_PROVENANCE_LABEL, None)
    labels["com.docker.compose.project.config_files"] = ",".join(
        os.path.join(host_root, path) for path in selected
    )
    return _compose_recovery_files(service_name, labels, project_root, host_root)


def _compose_labels_for_absent_service(
    client,
    service_name: str,
    project_root: str,
    host_root: str,
    *,
    stack_labels: Optional[dict] = None,
) -> dict:
    """No prior generation exists: inherit only this verified running stack."""
    labels = dict(
        stack_labels or _compose_stack_labels(client, host_root, project_root)
    )
    project = labels["com.docker.compose.project"]
    try:
        try:
            client.containers.get(service_name)
        except docker.errors.NotFound:
            pass
        else:
            raise ValueError("conflicting known name")
        matches = client.containers.list(
            all=True,
            filters={
                "label": [
                    "com.docker.compose.project=" + project,
                    "com.docker.compose.service=" + service_name,
                ]
            },
        )
        if not isinstance(matches, list) or matches:
            raise ValueError("existing or ambiguous service")
    except Exception:
        raise HTTPException(
            409,
            _compose_inspection_hint(
                service=service_name,
                client=client,
                host_root=host_root,
                project_root=project_root,
                project=project,
                reason="Cannot establish that the service is absent from this stack. No replacement was started.",
            ),
        ) from None
    labels["com.docker.compose.service"] = service_name
    # A successful Admin recovery's transient marker belongs only to Admin.
    if _RECREATE_PROVENANCE_LABEL in labels:
        flags, _ = _compose_recovery_files("admin_ui", labels, project_root, host_root)
        labels.pop(_RECREATE_PROVENANCE_LABEL, None)
        labels["com.docker.compose.project.config_files"] = ",".join(
            os.path.join(host_root, path) for path in shlex.split(flags)[1::2]
        )
    _compose_recovery_files(service_name, labels, project_root, host_root)
    return labels


def _escape_compose_environment(previous_environment: List[str]) -> List[str]:
    """Preserve literal dollar signs when values pass through Compose YAML."""
    return [entry.replace("$", "$$") for entry in previous_environment]


def _sanitize_for_log(value: str) -> str:
    """Best-effort: prevent log injection via control characters."""
    try:
        return (value or "").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    except Exception:
        return "<unprintable>"


def _is_safe_container_identifier(value: str) -> bool:
    """
    Accept only Docker-like container identifiers (defense-in-depth).
    This avoids passing arbitrary user input into logs or subprocess calls.
    """
    import re

    if not value:
        return False
    # Disallow leading '-' to avoid option-like values when used as CLI args.
    if value.startswith("-"):
        return False
    # Docker container names are typically [a-zA-Z0-9][a-zA-Z0-9_.-]*
    return re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", value) is not None


def get_docker_compose_cmd() -> List[str]:
    """
    Find docker-compose binary dynamically.
    Returns the command as a list (either ['docker-compose'] or ['docker', 'compose']).
    """
    # Try docker-compose standalone first
    compose_path = shutil.which('docker-compose')
    if compose_path:
        return [compose_path]
    
    # Try docker compose (v2 plugin)
    docker_path = shutil.which('docker')
    if docker_path:
        # Verify 'docker compose' works
        import subprocess
        try:
            result = subprocess.run(
                [docker_path, 'compose', 'version'],
                capture_output=True,
                timeout=5
            )
            if result.returncode == 0:
                return [docker_path, 'compose']
        except:
            pass
    
    # Fallback to hardcoded paths for backwards compatibility
    if os.path.exists('/usr/local/bin/docker-compose'):
        return ['/usr/local/bin/docker-compose']
    if os.path.exists('/usr/bin/docker-compose'):
        return ['/usr/bin/docker-compose']
    
    raise FileNotFoundError('docker-compose not found in PATH or standard locations')

router = APIRouter(route_class=PrivateInputRoute)
router.include_router(call_export.router)

class ContainerInfo(BaseModel):
    id: str
    name: str
    status: str
    state: str


def _safe_container_image_name(container) -> str:
    """
    Resolve a human-readable image name without failing the whole containers endpoint.

    Docker can return ImageNotFound for stale image IDs after prune/rebuild windows.
    """
    try:
        image = container.image
        tags = getattr(image, "tags", None) or []
        if tags:
            return tags[0]
        short_id = getattr(image, "short_id", "")
        if short_id:
            return short_id
    except docker.errors.ImageNotFound:
        pass
    except Exception as e:
        logger.debug("Error resolving image object for container %s: %s", getattr(container, "name", "<unknown>"), e)

    try:
        config_image = str((container.attrs.get("Config", {}) or {}).get("Image") or "").strip()
        if config_image:
            return f"{config_image} (missing locally)"
        image_id = str(container.attrs.get("Image") or "").strip()
        if image_id:
            if image_id.startswith("sha256:") and len(image_id) > 19:
                return f"{image_id[:19]}... (missing locally)"
            return f"{image_id} (missing locally)"
    except Exception:
        pass

    return "unknown (image unavailable)"


def _collect_containers() -> List[dict]:
    """Synchronous Docker SDK calls. Blocking — must run off the event loop."""
    from datetime import datetime, timezone

    client = docker.from_env()
    containers = client.containers.list(all=True)
    result = []
    for c in containers:
        # Get image name
        image_name = _safe_container_image_name(c)

        # Calculate uptime from StartedAt
        uptime = None
        started_at = None
        if c.status == "running":
            try:
                started_str = c.attrs['State'].get('StartedAt', '')
                if started_str and started_str != '0001-01-01T00:00:00Z':
                    # Docker uses nanoseconds (9 digits), Python only handles microseconds (6)
                    # Truncate nanoseconds to microseconds and normalize timezone
                    import re
                    # Match: 2025-12-03T06:23:45.362413338+00:00 or 2025-12-03T06:23:45.362413338Z
                    match = re.match(r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)(Z|[+-]\d{2}:\d{2})?', started_str)
                    if match:
                        base = match.group(1)
                        frac = match.group(2)[:6].ljust(6, '0')  # Truncate to 6 digits
                        tz = match.group(3) or '+00:00'
                        if tz == 'Z':
                            tz = '+00:00'
                        normalized = f"{base}.{frac}{tz}"
                        started_dt = datetime.fromisoformat(normalized)
                    else:
                        # Fallback for simple format
                        started_dt = datetime.fromisoformat(started_str.replace('Z', '+00:00'))

                    started_at = started_str
                    now = datetime.now(timezone.utc)
                    delta = now - started_dt

                    # Format uptime nicely
                    days = delta.days
                    hours, remainder = divmod(delta.seconds, 3600)
                    minutes, _ = divmod(remainder, 60)

                    if days > 0:
                        uptime = f"{days}d {hours}h {minutes}m"
                    elif hours > 0:
                        uptime = f"{hours}h {minutes}m"
                    else:
                        uptime = f"{minutes}m"
            except Exception as e:
                logger.debug("Error calculating uptime for %s: %s", c.name, e)

        # Get exposed ports
        ports = []
        try:
            port_bindings = c.attrs.get('NetworkSettings', {}).get('Ports', {})
            for container_port, host_bindings in (port_bindings or {}).items():
                if host_bindings:
                    for binding in host_bindings:
                        host_port = binding.get('HostPort', '')
                        if host_port:
                            ports.append(f"{host_port}:{container_port}")
        except Exception:
            pass

        result.append({
            "id": c.id,
            "name": c.name,
            "image": image_name,
            "status": c.status,
            "state": c.attrs.get("State", {}).get("Status", c.status),
            "uptime": uptime,
            "started_at": started_at,
            "ports": ports,
            "mounts": _extract_mounts(c),
        })
    return result


@router.get("/containers")
async def get_containers():
    try:
        # I7: Docker SDK socket calls block the event loop — run them in a thread.
        return await asyncio.to_thread(_collect_containers)
    except Exception as e:
        logger.error("Error listing containers: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/containers/{container_id}/start")
async def start_container(container_id: str):
    """Start a stopped container using docker-compose or Docker API."""
    import subprocess
    
    # Map container names to docker compose service names (canonical)
    service_map = {
        "ai_engine": "ai_engine",
        "admin_ui": "admin_ui",
        "local_ai_server": "local_ai_server",
    }
    # Accept both canonical underscored and legacy hyphenated service names as inputs.
    container_name_map = {
        "ai_engine": "ai_engine",
        "admin_ui": "admin_ui",
        "local_ai_server": "local_ai_server",
        "ai-engine": "ai_engine",
        "admin-ui": "admin_ui",
        "local-ai-server": "local_ai_server",
    }
    
    service_name = service_map.get(container_id)
    
    # If not in map, it might be an ID or a raw name.
    if not service_name:
        try:
            client = docker.from_env()
            container = client.containers.get(container_id)
            name = container.name.lstrip('/')
            service_name = service_map.get(name)
        except:
            service_name = None

    # If the caller used compose service names (canonical or legacy)
    if not service_name and container_id in container_name_map:
        service_name = service_map.get(container_name_map[container_id])

    # Only allow starting AAVA services from Admin UI.
    if service_name not in set(service_map.values()):
        raise HTTPException(status_code=400, detail="Only AAVA services can be started from Admin UI")
    
    binding = _compose_operation_binding(service_name)
    host_root = binding["host_root"]
    logger.info("Starting %s via updater-runner (host_root=%s)", _sanitize_for_log(service_name), _sanitize_for_log(host_root))

    try:
        if service_name == "local_ai_server":
            # Fast path: start without build if the image already exists.
            code, out = _run_updater_ephemeral(
                host_root,
                env={"PROJECT_ROOT": host_root},
                command=_compose_service_command(service_name, build=False,binding=binding),
                timeout_sec=120,
            )
            if code == 0:
                return {"status": "success", "output": out.strip() or "Container started"}

            err = (out or "").strip()
            needs_build_markers = [
                "No such image",
                "pull access denied",
                "failed to solve",
                "unable to find image",
                "requires build",
            ]
            if any(m.lower() in err.lower() for m in needs_build_markers):
                code2, out2 = _run_updater_ephemeral(
                    host_root,
                    env={"PROJECT_ROOT": host_root},
                    command=_compose_service_command(service_name, build=True,binding=binding),
                    timeout_sec=1800,
                )
                if code2 == 0:
                    return {"status": "success", "output": out2.strip() or "Container started"}
                raise HTTPException(status_code=500, detail=f"Failed to build/start local_ai_server: {(out2 or '').strip()[:800]}")

            raise HTTPException(status_code=500, detail=f"Failed to start: {err[:800] or 'Unknown error'}")

        code, out = _run_updater_ephemeral(
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_compose_service_command(service_name, build=True,binding=binding),
            timeout_sec=600,
        )
        if code == 0:
            return {"status": "success", "output": out.strip() or "Container started"}
        raise HTTPException(status_code=500, detail=f"Failed to start: {(out or '').strip()[:800]}")
    except HTTPException:
        raise
    except Exception:
        logger.error("Error starting service %s", _sanitize_for_log(str(service_name)), exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to start service")


async def _check_active_calls() -> dict:
    """
    Check if AI Engine has active calls in progress.
    
    Returns:
        Dict with active_calls count and warning message if any.
    """
    try:
        data = await _fetch_ai_engine_sessions_stats()
        if not data:
            return {"active_calls": 0, "reachable": False}
        active_calls = data.get("active_calls", data.get("active_sessions", 0))
        return {"active_calls": active_calls, "reachable": True}
    except Exception:
        logger.debug("Could not check active calls", exc_info=True)
        return {"active_calls": 0, "reachable": False}


def _get_health_api_token() -> str:
    # Prefer container env, but fall back to project .env (useful when admin_ui isn't recreated yet).
    return (os.getenv("HEALTH_API_TOKEN") or _dotenv_value("HEALTH_API_TOKEN") or "").strip()


def _parse_health_port(raw) -> Optional[int]:
    try:
        port = int(str(raw).strip())
    except Exception:
        return None
    if 1 <= port <= 65535:
        return port
    return None


@lru_cache(maxsize=8)
def _yaml_health_port(identities) -> int:
    # Exceptions must escape the memoized function: a transient read failure is
    # not a successfully observed default port and must be retried next poll.
    for identity in identities:
        if identity[1] is None:
            continue
        with open(identity[0], "r", encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh) or {}
        if isinstance(cfg, dict):
            port = _parse_health_port((cfg.get("health") or {}).get("port"))
            if port:
                return port
    return 15000


def _configured_ai_engine_health_port() -> int:
    for read in (lambda: os.getenv("HEALTH_BIND_PORT"), lambda: _dotenv_value("HEALTH_BIND_PORT")):
        port = _parse_health_port(read())
        if port:
            return port
    try:
        from settings import CONFIG_PATH, LOCAL_CONFIG_PATH
        for _ in range(2):
            identities = tuple(_settings_file_identity(path) for path in (LOCAL_CONFIG_PATH, CONFIG_PATH))
            port = _yaml_health_port(identities)
            if identities == tuple(_settings_file_identity(path) for path in (LOCAL_CONFIG_PATH, CONFIG_PATH)):
                return port
    except Exception:
        pass
    return 15000


def _ai_engine_health_urls(path: str, *, discover_if_configured: bool = False) -> List[str]:
    urls: List[str] = []
    env_url = (os.getenv("AI_ENGINE_HEALTH_URL") or _dotenv_value("AI_ENGINE_HEALTH_URL") or "").strip()
    if env_url:
        urls.append(env_url.rstrip("/") + path)
        if not discover_if_configured:
            return urls
    port = _configured_ai_engine_health_port()
    # Candidates (some deployments run outside Docker, others inside Compose network).
    urls.extend(
        [
            f"http://127.0.0.1:{port}{path}",
            f"http://ai_engine:{port}{path}",
            f"http://ai-engine:{port}{path}",
        ]
    )
    # Deduplicate while preserving order.
    seen = set()
    out: List[str] = []
    for u in urls:
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _ai_engine_sessions_stats_urls() -> List[str]:
    return _ai_engine_health_urls("/sessions/stats", discover_if_configured=True)


def _find_compose_service_container(client, service: str, *, project: Optional[str] = None):
    """
    Find a container by compose service name in a robust way.
    Prefers a direct name match (ai_engine), then falls back to compose labels.
    """
    if project is not None:
        try:
            return client.containers.get(service)
        except docker.errors.NotFound:
            pass
        except Exception:
            raise HTTPException(
                409,
                "Cannot inspect the known service name. Check Docker access before retrying; no further replacement was started.",
            )
        try:
            matches = client.containers.list(
                all=True,
                filters={
                    "label": [
                        "com.docker.compose.project=" + project,
                        "com.docker.compose.service=" + service,
                    ]
                },
            )
            if not isinstance(matches, list) or len(matches) > 1:
                raise ValueError("ambiguous project service")
            return matches[0] if matches else None
        except Exception:
            raise HTTPException(
                409,
                "Cannot identify one service in this Compose project. Check its containers before retrying; no further replacement was started.",
            )

    try:
        return client.containers.get(service)
    except Exception:
        pass

    try:
        containers = client.containers.list(all=True) or []
        # Compose v2 label keys.
        for c in containers:
            labels = (getattr(c, "labels", None) or {}) if hasattr(c, "labels") else (c.attrs.get("Config", {}).get("Labels", {}) if getattr(c, "attrs", None) else {})
            if labels.get("com.docker.compose.service") == service:
                return c
    except Exception:
        pass
    return None


async def _fetch_ai_engine_sessions_stats() -> Optional[dict]:
    """
    Fetch AI Engine /sessions/stats.

    This endpoint is security-gated in ai_engine: it requires localhost OR a valid HEALTH_API_TOKEN.
    In Docker deployments, admin_ui calling ai_engine over the compose network isn't localhost, so
    we either attach Authorization or fall back to docker exec (localhost inside the ai_engine container).
    """
    import httpx
    import json

    headers = {}
    def settings_for_read():
        return _get_health_api_token(), _ai_engine_sessions_stats_urls()
    token, urls = await asyncio.to_thread(settings_for_read)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    last_status: Optional[int] = None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            for url in urls:
                try:
                    resp = await client.get(url, headers=headers)
                    last_status = resp.status_code
                    if resp.status_code == 200:
                        return resp.json()
                except httpx.ConnectError:
                    continue
                except Exception:
                    continue
    except Exception:
        pass

    # If we got a 403 (or no token), try docker exec inside ai_engine so the request is localhost.
    # This avoids forcing users to set HEALTH_API_TOKEN for basic UI telemetry.
    def _exec_fetch_sync() -> Optional[dict]:
        try:
            client = docker.from_env()
            container = _find_compose_service_container(client, "ai_engine")
            if not container:
                return None
            # Use python3 + urllib to avoid requiring curl/wget.
            fallback_port = _configured_ai_engine_health_port()
            cmd = f"""python3 - <<'PY'
import json
import os
import sys
import urllib.request


def add_port(candidates, raw):
    try:
        port = int(str(raw).strip())
    except Exception:
        return
    if 1 <= port <= 65535 and port not in candidates:
        candidates.append(port)


ports = []
add_port(ports, os.getenv("HEALTH_BIND_PORT", ""))
try:
    import yaml
    for path in ("/app/config/ai-agent.local.yaml", "/app/config/ai-agent.yaml"):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {{}}
            add_port(ports, (cfg.get("health") or {{}}).get("port"))
        except Exception:
            pass
except Exception:
    pass
add_port(ports, {fallback_port})
add_port(ports, 15000)

for port in ports:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{{port}}/sessions/stats", timeout=3) as resp:
            print(json.dumps(json.load(resp)))
        sys.exit(0)
    except Exception:
        pass
sys.exit(2)
PY"""
            code, out = container.exec_run(["sh", "-lc", cmd])
            if code != 0:
                return None
            raw = (out or b"").decode("utf-8", errors="replace").strip()
            if not raw:
                return None
            return json.loads(raw)
        except Exception:
            return None

    if last_status == 403 or not token:
        return await asyncio.to_thread(_exec_fetch_sync)

    return None


def _validate_websocket_restart_environment(*, recreate: bool) -> None:
    """Check the intended engine credential source before stopping its container.

    Saving incomplete configuration is allowed for staged setup. Applying it
    must not turn a functioning previous transport into a predictable startup
    failure. Never use the Admin process environment as engine-secret proof.
    """
    try:
        merged = _read_merged_config_dict_for_system()
    except Exception:
        # Restart never depended on YAML parseability; do not start now.
        logger.warning("Skipping media credential check: could not read YAML config", exc_info=True)
        return
    if merged.get("audio_transport") != "websocket":
        return
    try:
        from src.config import WebSocketMediaConfig

        config = WebSocketMediaConfig.model_validate(merged.get("websocket_media") or {})
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Cannot apply invalid media configuration; correct Audio Transport settings first.",
        ) from None
    if not config.auth.required:
        return
    key = config.auth.password_env
    source = "the selected stack environment file" if recreate else "the existing AI Engine container"
    if recreate:
        present = bool(_selected_compose_env_value(key))
    else:
        client = None
        try:
            client = docker.from_env()
            container = client.containers.get("ai_engine")
            env = (container.attrs.get("Config") or {}).get("Env") or []
            present = any(
                isinstance(entry, str) and entry.startswith(key + "=")
                and bool(entry.partition("=")[2].strip())
                for entry in env
            )
        except docker.errors.NotFound:
            # The restart endpoint recovers absent services through Compose,
            # which loads env_file rather than an existing container's env.
            source = "the selected stack environment file"
            present = bool(_selected_compose_env_value(key))
        except Exception:
            raise HTTPException(
                status_code=409,
                detail="Cannot verify the AI Engine media credential; check Docker access or recreate from a configured .env file.",
            ) from None
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
    if not present:
        raise HTTPException(
            status_code=409,
            detail=f"WebSocket media requires {key} in {source}. Configure it and recreate the AI Engine; no container was stopped.",
        )


@router.post("/containers/{container_id}/restart")
async def restart_container(container_id: str, force: bool = False, recreate: bool = False):
    """
    Restart a container using Docker SDK (preferred) or docker-compose.
    
    Args:
        container_id: Container name or service name
        force: If False and active calls exist, returns warning instead of restarting
        recreate: If True, use docker-compose --force-recreate to pick up .env changes (AAVA-161)
    
    Returns:
        Success response with health_status, or warning if active calls and not forced.
    """
    # Map container names to docker compose service names (canonical)
    service_map = {
        "ai_engine": "ai_engine",
        "admin_ui": "admin_ui",
        "local_ai_server": "local_ai_server",
    }
    
    # Accept both canonical underscored and legacy hyphenated service names as inputs.
    container_name_map = {
        "ai_engine": "ai_engine",
        "admin_ui": "admin_ui",
        "local_ai_server": "local_ai_server",
        "ai-engine": "ai_engine",
        "admin-ui": "admin_ui",
        "local-ai-server": "local_ai_server",
    }
    
    # Resolve container name
    is_known = False
    container_name = container_id
    if container_id in service_map:
        # Input is already a container name like "ai_engine"
        container_name = container_id
        is_known = True
    elif container_id in container_name_map:
        # Input is a service name (canonical or legacy)
        container_name = container_name_map[container_id]
        is_known = True

    if not _is_safe_container_identifier(container_name):
        raise HTTPException(status_code=400, detail=f"Invalid container id: {container_id!r}")
    
    safe_container_name = _sanitize_for_log(container_name)
    logger.info("Restarting container: %s", safe_container_name)

    if container_name == "ai_engine":
        await asyncio.to_thread(_validate_websocket_restart_environment, recreate=recreate)

    # Check for active calls before restarting AI Engine (unless forced)
    if container_name == "ai_engine" and not force:
        call_status = await _check_active_calls()
        if call_status["active_calls"] > 0:
            return {
                "status": "warning",
                "message": f"Cannot restart: {call_status['active_calls']} active call(s) in progress",
                "active_calls": call_status["active_calls"],
                "action_required": "Set force=true to restart anyway, or wait for calls to complete",
            }

    # NOTE: docker restart does NOT reload env_file changes.
    # Restart is still useful for recovering from crashes and non-env changes.
    # Use explicit "recreate" actions (via updater-runner) when env_file changes must be applied.

    # AAVA-161: If recreate=True, use docker-compose --force-recreate to pick up .env changes
    if recreate and is_known and container_name != "admin_ui":
        logger.info("Using force-recreate for %s to apply env changes", safe_container_name)
        return await _recreate_via_compose(container_name, health_check=True)

    try:
        return _restart_via_sdk(container_name)

    except docker.errors.NotFound:
        # Container doesn't exist. Only allow compose-based start for known AAVA services.
        logger.warning("Container %s not found", safe_container_name)
        if is_known:
            logger.warning("Attempting docker-compose up for %s", safe_container_name)
            return await _start_via_compose(container_id, service_map)
        raise HTTPException(status_code=404, detail=f"Container not found: {container_id}")
        
    except docker.errors.APIError as e:
        logger.error("Docker API error restarting %s: %s", safe_container_name, _sanitize_for_log(str(e)))
        # Fallback to docker-compose only for known AAVA services.
        raise HTTPException(status_code=409, detail="Docker did not confirm the restart outcome. AVA did not replace the service. Check Docker Services before retrying.")
        
    except Exception as e:
        logger.error("Error restarting container %s", safe_container_name, exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to restart container")


class RestartRefused(ValueError):
    """The requested Docker restart has definitely not been sent."""


def _restart_claim(container_name, identity):
    """Serialize chat effects across workers; retain uncertain incarnation claims."""
    if container_name not in {"ai_engine", "admin_ui", "local_ai_server"}:
        raise RestartRefused("Nothing was restarted. Choose an AVA service in Docker Services.")
    import fcntl
    import hashlib
    from services.admin_state import validate_admin_state
    directory = validate_admin_state()
    if directory is None:
        raise RestartRefused("Nothing was restarted. Check that private Admin storage is available.")
    digest = hashlib.sha256(repr(identity).encode()).hexdigest().encode()
    fd = os.open(directory / f".chat-restart-{container_name}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RestartRefused("Another restart is already in progress. This request did not restart the service again.") from None
        if os.read(fd, 128) == digest:
            raise RestartRefused("This service already has a restart request. This request did not restart it again.")
        return fd, digest
    except BaseException:
        os.close(fd)
        raise


def _restart_via_sdk(container_name: str, *, expected_identity=None, before_restart=None, on_refusal=None):
    """Shared restart operation; chat binds an existing container and never recovers via Compose."""
    if container_name not in {"ai_engine", "admin_ui", "local_ai_server"} and expected_identity is not None:
        raise RestartRefused("Nothing was restarted. Choose an AVA service in Docker Services.")
    try:
        claim = _restart_claim(container_name, expected_identity) if expected_identity is not None else None
    except OSError:
        raise RestartRefused("Nothing was restarted. Check that private Admin storage is available.") from None

    def release():
        if claim is not None:
            os.close(claim[0])

    def restart_now():
        request_sent = False
        client = None
        try:
            client = docker.from_env(timeout=15)
            container = client.containers.get(container_name)
            if expected_identity is not None:
                state = container.attrs.get("State", {})
                if (container.id, state.get("StartedAt")) != expected_identity or state.get("Running") is not True:
                    raise RestartRefused("Nothing was restarted by this request. The service changed. Request a fresh card.")
            if before_restart is not None:
                before_restart()
            if expected_identity is not None:
                # Safety probes can take seconds. Refresh this exact Docker
                # object after them so a concurrent manual restart is detected.
                container.reload()
                state = container.attrs.get("State", {})
                if (container.id, state.get("StartedAt")) != expected_identity or state.get("Running") is not True:
                    raise RestartRefused("Nothing was restarted by this request. The service changed during the checks. Request a fresh card.")
            if claim is not None:
                fd, digest = claim
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, digest)
                os.ftruncate(fd, len(digest))
                os.fsync(fd)
            request_sent = True
            container.restart(timeout=10)
        except RestartRefused:
            raise
        except Exception:
            if expected_identity is not None and not request_sent:
                raise RestartRefused("Nothing was restarted. AVA could not check the service. Open Docker Services before requesting another restart.") from None
            raise
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    logger.warning("Could not close Docker client after restart handling.")

    if container_name == "admin_ui":
        # Check the bound incarnation before scheduling, and again in the timer.
        if expected_identity is not None:
            try:
                client = docker.from_env(timeout=5)
                try:
                    container = client.containers.get(container_name)
                    state = container.attrs.get("State", {})
                    if (container.id, state.get("StartedAt")) != expected_identity or state.get("Running") is not True:
                        raise RestartRefused("Nothing was restarted by this request. The service changed. Request a fresh card.")
                finally:
                    client.close()
            except RestartRefused:
                release()
                raise
            except Exception:
                release()
                raise RestartRefused("Nothing was restarted. Open Docker Services and check that Admin is available.") from None
            except BaseException:
                release()
                raise

        def delayed():
            try:
                restart_now()
            except RestartRefused as exc:
                if on_refusal is not None:
                    on_refusal(str(exc))
                else:
                    logger.info("Scheduled Admin restart was refused before dispatch.")
            except Exception:
                logger.error("Failed to restart admin_ui via Docker SDK", exc_info=True)
            finally:
                release()

        # A process timer survives the dispatch worker's temporary loop closing.
        timer = threading.Timer(0.75, delayed)
        timer.daemon = True
        try:
            timer.start()
        except BaseException:
            release()
            raise
        return {"status": "success", "method": "docker-sdk",
                "output": "Admin UI restart scheduled (page will reload shortly)",
                "note": ("If you need admin_ui env_file changes to apply, run on the host: "
                         "the verified host command shown by Docker Services after reviewing this stack's files.")}

    try:
        restart_now()
    finally:
        release()
    payload = {"status": "success", "method": "docker-sdk",
               "output": f"Container {_sanitize_for_log(container_name)} restarted"}
    if container_name in {"ai_engine", "local_ai_server"}:
        payload["note"] = ("Restart does not reload env_file (.env) changes. "
                           "If you changed .env, use a recreate/force-recreate for this service.")
    return payload


async def _start_via_compose(container_id: str, service_map: dict):
    """Helper to start a container via docker-compose."""
    service_name = service_map.get(container_id)
    if not service_name:
        raise HTTPException(
            status_code=400, detail="Unsupported service for compose start"
        )

    try:
        binding = _compose_operation_binding(service_name)
        host_root = binding["host_root"]
        timeout_sec = 1800 if service_name == "local_ai_server" else 300
        cmd = _compose_service_command(
            service_name,
            build=service_name == "local_ai_server",
            binding=binding,
        )

        code, out = _run_updater_ephemeral(
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=cmd,
            timeout_sec=timeout_sec,
        )
        if code == 0:
            return {
                "status": "success",
                "method": "docker-compose",
                "output": (out or "").strip() or "Container started",
            }
        raise HTTPException(
            status_code=500,
            detail=f"Failed to start via compose: {(out or '').strip()[:800]}",
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


async def _recreate_via_compose(
    service_name: str, health_check: bool = True, *, binding: Optional[dict] = None
):
    """
    Force-recreate a compose service so env_file changes (.env) are applied.

    Args:
        service_name: Docker Compose service name (e.g., "ai_engine")
        health_check: If True, poll health endpoint after recreate (default: True)

    Returns:
        Dict with status, method, and health_status fields
    """
    service_name = {
        "ai-engine": "ai_engine",
        "admin-ui": "admin_ui",
        "local-ai-server": "local_ai_server",
    }.get(service_name, service_name)
    if service_name not in {"ai_engine", "admin_ui", "local_ai_server"}:
        raise HTTPException(400, "Unknown service")
    binding = binding or _compose_operation_binding(service_name)
    if binding["service"] != service_name:
        raise HTTPException(
            409, "The requested service does not match the reviewed stack."
        )
    _verify_compose_operation_binding(binding)
    host_root = binding["host_root"]

    # Normalize legacy hyphenated service names to canonical underscored service names.
    legacy_to_canonical = {
        "ai-engine": "ai_engine",
        "admin-ui": "admin_ui",
        "local-ai-server": "local_ai_server",
    }
    service_name = legacy_to_canonical.get(service_name, service_name)
    if not _is_safe_container_identifier(service_name):
        raise HTTPException(status_code=400, detail="Invalid service name")

    # Map service names to container names and health URLs
    # NOTE: Use /ready endpoint for ai_engine (returns 503 when degraded, 200 when ready)
    # local_ai_server is WebSocket-only, no HTTP health endpoint
    service_config = {
        "ai_engine": {
            "container": "ai_engine",
            "health_url": "http://127.0.0.1:15000/ready",  # /ready returns proper status codes
            "health_timeout": 30,
        },
        "admin_ui": {
            "container": "admin_ui",
            "health_url": None,  # No health check for admin-ui
            "health_timeout": 10,
        },
        "local_ai_server": {
            "container": "local_ai_server",
            "health_url": None,  # WebSocket server - no HTTP health endpoint
            "health_timeout": 60,
        },
    }
    if service_name not in service_config:
        raise HTTPException(status_code=400, detail="Unknown service")
    config = service_config[service_name]
    container_name = config["container"]
    safe_container_name = _sanitize_for_log(container_name)

    timeout_sec = 600 if service_name == "local_ai_server" else 300

    # Prepare the runner before inspecting or changing the service. Build, pull,
    # permission, network, and disk failures therefore leave the current
    # container completely untouched.
    sha = _current_project_head_sha()
    updater_tag = _ensure_updater_image_for_ref(
        host_root,
        _updater_image_tag_for_sha(sha),
        prefer_pull_ref=None,
        allow_build=True,
    )

    client = binding.get("_client") or docker.from_env()
    previous_running = False
    previous_container_id: Optional[str] = None
    previous_image_ref: Optional[str] = None
    previous_image_id: Optional[str] = None
    last_observed = {}
    previous_environment: List[str] = []
    previous_labels: dict = {}
    project_root = binding["project_root"]
    compose_files = ""
    compose_binding = None
    stack_labels = binding["labels"]
    project = binding["project"]
    rollback_ref: Optional[str] = None
    previous = binding["container"]
    if previous is not None:
        try:
            previous.reload()
        except Exception:
            raise HTTPException(
                409,
                "Cannot inspect the prior service; it was not changed. Check Docker access and retry.",
            )
        inspected_labels = (
            (getattr(previous, "attrs", None) or {}).get("Config", {}).get("Labels")
        )
        previous_labels = (
            dict(inspected_labels) if isinstance(inspected_labels, dict) else {}
        )
        if previous_labels.get("com.docker.compose.project") != project:
            raise HTTPException(
                409,
                _compose_inspection_hint(
                    binding,
                    service_name,
                    metadata_only=True,
                    reason="This service name belongs to another Compose project. No service was changed.",
                ),
            )
        compose_files, compose_binding = _compose_recovery_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )
        previous_running = getattr(previous, "status", None) == "running"
        previous_container_id = getattr(previous, "id", None)
        previous_image_ref = (getattr(previous, "attrs", None) or {}).get(
            "Config", {}
        ).get("Image") or getattr(getattr(previous, "image", None), "id", None)
        previous_environment = list(
            (
                (getattr(previous, "attrs", None) or {}).get("Config", {}).get("Env")
                or []
            )
        )
        forward_files, forward_binding = _compose_recreate_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )
        if previous_running:
            previous_image = getattr(previous, "image", None)
            if (
                previous_image is None
                or not previous_image_ref
                or previous_image_ref.startswith("sha256:")
                or "@" in previous_image_ref
            ):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "AVA cannot safely recreate this service because its current image has no restorable tag. Nothing was recreated.",
                        "inspection_command": _compose_inspection_command(
                            binding, service_name
                        ),
                        "remediation": "Inspect the current image and review a verified image recovery plan before retrying. Do not reapply saved settings blindly.",
                    },
                )

            previous_image_id = (getattr(previous, "attrs", None) or {}).get(
                "Image"
            ) or getattr(previous_image, "id", None)
            if not isinstance(previous_image_id, str) or not re.fullmatch(
                r"sha256:[0-9a-f]{64}", previous_image_id
            ):
                raise HTTPException(
                    409,
                    "The previous image identity cannot be verified. No service was changed. On the host run: "
                    + _compose_host_command(binding, service_name),
                )
            rollback_ref = (
                f"aava-recreate-rollback/{service_name}:" f"{uuid.uuid4().hex[:12]}"
            )
            if not previous_image.tag(rollback_ref):
                raise HTTPException(
                    status_code=500,
                    detail="Failed to create a rollback image tag; service was not changed",
                )

    if previous is None:
        previous_labels = dict(binding["labels"])
        compose_files, compose_binding = _compose_recovery_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )
        forward_files, forward_binding = _compose_recreate_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )

    environment_flags, environment_binding = _compose_environment_files(
        service_name,
        previous_labels,
        project_root,
        host_root,
    )
    project_flags = shlex.join(["-p", project])

    def _verify_compose_binding(*, forward: bool = False) -> str:
        _verify_compose_operation_binding(binding)
        flags, current_files_signature = _compose_recovery_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )
        if flags != compose_files or current_files_signature != compose_binding:
            raise HTTPException(
                409,
                "Recorded Compose files changed during recreate. Keep calls paused "
                "and restore the reviewed files before recovery; no further replacement was started.",
            )
        current_env_flags, current_env_binding = _compose_environment_files(
            service_name,
            previous_labels,
            project_root,
            host_root,
        )
        if (
            current_env_flags != environment_flags
            or current_env_binding != environment_binding
        ):
            raise HTTPException(
                409,
                "The selected environment file changed during recreate. No further replacement was started. Review it and retry from Docker Services.",
            )
        if forward:
            selected, selected_binding = _compose_recreate_files(
                service_name,
                previous_labels,
                project_root,
                host_root,
            )
            if selected != forward_files or selected_binding != forward_binding:
                raise HTTPException(
                    409,
                    "Forward Compose selection changed during review. Review the files and GPU setting, then retry; no replacement was started.",
                )
            return selected
        return flags

    def _service_state() -> tuple[bool, Optional[str]]:
        current = _find_compose_service_container(
            client,
            container_name,
            project=project,
        )
        if current is None:
            return False, None
        try:
            current.reload()
        except Exception:
            pass
        last_observed["container"] = current
        return (
            getattr(current, "status", None) == "running",
            getattr(current, "id", None),
        )

    def _remove_rollback_tag() -> None:
        if not rollback_ref:
            return
        try:
            client.images.remove(rollback_ref, noprune=True)
        except Exception:
            logger.debug(
                "Failed to remove recreate rollback tag",
                extra={
                    "service": safe_container_name,
                    "rollback_ref": _sanitize_for_log(rollback_ref),
                },
                exc_info=True,
            )

    def _restore_previous_image_tag() -> None:
        if not rollback_ref or not previous_image_ref:
            return
        image = client.images.get(rollback_ref)
        if previous_image_ref.startswith("sha256:") or "@" in previous_image_ref:
            raise RuntimeError("Cannot restore a digest-only image reference")
        slash = previous_image_ref.rfind("/")
        colon = previous_image_ref.rfind(":")
        if colon > slash:
            repository, tag = (
                previous_image_ref[:colon],
                previous_image_ref[colon + 1 :],
            )
        else:
            repository, tag = previous_image_ref, "latest"
        if not image.tag(repository, tag=tag, force=True):
            raise RuntimeError("Docker refused the rollback image tag")

    async def _recreate_failure_result(
        message: str,
        *,
        original_output: str,
        health_status: Optional[str] = None,
    ) -> dict:
        service_available, current_container_id = _service_state()
        recovery_status = "not_needed" if service_available else "unavailable"
        recovery_output = ""
        recovery_reason = ""

        if (
            previous_running
            and rollback_ref
            and (
                not service_available
                or current_container_id != previous_container_id
                or health_status in {"timeout", "unhealthy"}
            )
        ):
            recovery_override_path: Optional[str] = None
            try:
                recovery_files = _verify_compose_binding()
                _restore_previous_image_tag()
                # Compose must use the exact environment captured from the
                # previously running container, not the newly saved .env values
                # that may have caused the failed replacement.
                project_root = binding["project_root"]
                recovery_dir = os.path.join(project_root, ".agent", "recreate-recovery")
                os.makedirs(recovery_dir, mode=0o700, exist_ok=True)
                try:
                    os.chmod(recovery_dir, 0o700)
                except OSError:
                    pass
                # Do not include request-derived service data in the path. The
                # OS creates the file atomically under the fixed recovery
                # directory, and the open descriptor is restricted before any
                # captured environment is written.
                fd, recovery_override_path = tempfile.mkstemp(
                    prefix="recreate-",
                    suffix=".yml",
                    dir=recovery_dir,
                )
                os.fchmod(fd, 0o600)
                override_rel = os.path.relpath(recovery_override_path, project_root)
                import json

                provenance = json.dumps(
                    {
                        "version": 1,
                        "service": service_name,
                        "transient": override_rel,
                        "base_files": [
                            os.path.join(host_root, name)
                            for name in shlex.split(recovery_files)[1::2]
                        ],
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                with os.fdopen(fd, "w", encoding="utf-8") as recovery_file:
                    yaml.safe_dump(
                        {
                            "services": {
                                service_name: {
                                    "environment": _escape_compose_environment(
                                        previous_environment
                                    ),
                                    "labels": {_RECREATE_PROVENANCE_LABEL: provenance},
                                }
                            }
                        },
                        recovery_file,
                        default_flow_style=False,
                        sort_keys=False,
                    )
                import hashlib

                with open(recovery_override_path, "rb") as private_file:
                    private_hash = hashlib.sha256(private_file.read()).hexdigest()
                recovery_binding = dict(
                    binding,
                    selection="recovery",
                    files=recovery_files,
                    signatures=compose_binding,
                    transient=(override_rel, private_hash),
                )
                recovery_cmd = _compose_bound_command(
                    recovery_binding,
                    "up",
                    "-d",
                    "--force-recreate",
                    "--no-build",
                    "--pull",
                    "never",
                    service_name,
                )
                recovery_code, recovery_output = _run_updater_ephemeral(
                    host_root,
                    env={"PROJECT_ROOT": host_root},
                    command=recovery_cmd,
                    timeout_sec=timeout_sec,
                    prepared_image=updater_tag,
                )
                service_running, _ = _service_state()
                current = last_observed.get("container")
                attrs = getattr(current, "attrs", None) or {}
                recovered_config = attrs.get("Config") or {}
                recovered_environment = recovered_config.get("Env") or []
                recovered_labels = recovered_config.get("Labels") or {}
                restored_files, restored_signatures = _compose_recovery_files(
                    service_name,
                    recovered_labels,
                    project_root,
                    host_root,
                )
                service_available = (
                    recovery_code == 0
                    and service_running
                    and attrs.get("Image") == previous_image_id
                    and recovered_labels.get("com.docker.compose.project") == project
                    and restored_files == recovery_files
                    and restored_signatures == compose_binding
                    and all(
                        value in recovered_environment for value in previous_environment
                    )
                )
                recovery_status = "recovered" if service_available else "failed"
            except Exception as recovery_error:
                recovery_status = "failed"
                recovery_reason = (
                    recovery_error.detail.split(" On the host run:",1)[0]
                    if isinstance(recovery_error, HTTPException)
                    and isinstance(recovery_error.detail, str)
                    else "The recovery could not be verified. Keep calls paused."
                )
            finally:
                if recovery_override_path:
                    try:
                        os.remove(recovery_override_path)
                    except OSError:
                        logger.warning(
                            "Failed to remove temporary recreate recovery file",
                            extra={"service": safe_container_name},
                            exc_info=True,
                        )

        if recovery_status in {"not_needed", "recovered"}:
            _remove_rollback_tag()

        detail = {
            "message": message,
            "service": service_name,
            "service_available": service_available,
            "recovery_status": recovery_status,
            "error_output": "",
            "recovery_output": "",
            "recovery_reason": recovery_reason,
            "diagnostic_code": (
                "readiness_failed" if health_status else "compose_start_failed"
            ),
        }
        logger.error(
            "Compose recreate failed",
            extra={
                "service": safe_container_name,
                "service_available": service_available,
                "recovery_status": recovery_status,
            },
        )
        restored = recovery_status == "recovered"
        settings_pending = None
        try:
            _verify_compose_operation_binding(binding)
            settings_pending = True
        except HTTPException:
            pass
        inspection = _compose_inspection_command(
            binding, service_name, metadata_only=settings_pending is not True
        )
        detail.update(
            {
                "status": "warning",
                "success": False,
                "method": "docker-compose",
                "health_status": health_status or "not_checked",
                "host_command": "",
                "inspection_command": inspection,
                "settings_pending": settings_pending,
                "remediation": "Before another settings-loading restart, undo the recent edits in the same settings page and save, or review and correct them. Keep calls paused until Connection Check and the service state have been checked.",
            }
        )
        if restored:
            detail["message"] = (
                ("The new engine" if service_name == "ai_engine" else "The new service")
                + " did not become ready within "
                + str(config["health_timeout"])
                + " seconds, so AVA put the previous image back."
                if health_status
                else "The service could not start with the new configuration, so AVA put the previous image back."
            )
        elif recovery_status == "failed":
            detail["message"] = (
                "AVA could not verify that the previous service was put back. Keep calls paused. Inspect the service before taking another action."
            )
        else:
            detail["message"] = (
                "AVA could not apply the new configuration. The existing service is still running."
                if service_available
                else "AVA could not start this service. Inspect its state and review the saved settings before retrying."
            )
        return detail

    try:
        compose_prefix = _verify_compose_binding(forward=True) + " "
    except HTTPException:
        _remove_rollback_tag()
        raise
    cmd = _compose_service_command(
        service_name, build=False, recreate=True, binding=binding
    )
    code, out = _run_updater_ephemeral(
        host_root,
        env={"PROJECT_ROOT": host_root},
        command=cmd,
        timeout_sec=timeout_sec,
        prepared_image=updater_tag,
    )
    if code != 0:
        return await _recreate_failure_result(
            "Failed to apply environment changes with Docker Compose",
            original_output=out or "",
        )

    if not _service_state()[0]:
        return await _recreate_failure_result(
            "Docker Compose returned successfully but the replacement service is not running",
            original_output=out or "",
        )

    health_status = "skipped"
    if health_check:
        health_status = await _poll_health(
            service_name,
            timeout_seconds=config["health_timeout"],
        )
    if health_status in {"timeout", "unhealthy"}:
        return await _recreate_failure_result(
            "The new service did not become ready within its readiness window",
            original_output=out or "",
            health_status=health_status,
        )

    _remove_rollback_tag()
    return {
        "status": "success",
        "method": "docker-compose",
        "output": (out or "").strip() or "Service recreated",
        "health_status": health_status,
        "recovery_status": "not_needed",
        "service_available": _service_state()[0],
    }


async def _poll_health(service_name: str, timeout_seconds: int = 30) -> str:
    """
    Poll a health endpoint until it returns success or timeout.
    
    Returns: "healthy", "unhealthy", or "timeout"
    """
    import httpx
    import asyncio
    from urllib.parse import urlparse
    
    start_time = asyncio.get_event_loop().time()
    poll_interval = 2  # seconds between polls
    last_status_code = None

    health_urls = {
        "ai_engine": "http://127.0.0.1:15000/ready",
        "admin_ui": None,
        "local_ai_server": None,
    }
    health_url = health_urls.get(service_name)
    if not health_url:
        return "skipped"

    parsed = urlparse(health_url)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "") not in {"127.0.0.1", "localhost"}:
        logger.error("Refusing to poll non-local health URL for %s", _sanitize_for_log(service_name))
        return "timeout"
    
    logger.info(
        "Polling health for %s at %s (timeout: %ss)",
        _sanitize_for_log(service_name),
        _sanitize_for_log(health_url),
        timeout_seconds,
    )
    
    async with httpx.AsyncClient(timeout=5.0) as client:
        while True:
            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed >= timeout_seconds:
                # If we got responses but they were non-200, return unhealthy
                # If we never connected, return timeout
                if last_status_code is not None and last_status_code != 200:
                    logger.warning(
                        "Health check unhealthy for %s: last status %s",
                        _sanitize_for_log(service_name),
                        last_status_code,
                    )
                    return "unhealthy"
                logger.warning(
                    "Health check timeout for %s after %ss",
                    _sanitize_for_log(service_name),
                    timeout_seconds,
                )
                return "timeout"
            
            try:
                resp = await client.get(health_url)
                last_status_code = resp.status_code
                if resp.status_code == 200:
                    logger.info(
                        "Health check passed for %s after %.1fs",
                        _sanitize_for_log(service_name),
                        elapsed,
                    )
                    return "healthy"
                else:
                    logger.debug(f"Health check returned {resp.status_code}, retrying...")
            except httpx.ConnectError:
                logger.debug(f"Health check connection failed, retrying...")
            except Exception as e:
                logger.debug(f"Health check error: {e}, retrying...")
            
            await asyncio.sleep(poll_interval)


def _caller_policy_matches(data: dict) -> bool:
    """A successful legacy reload may have silently discarded this entire section."""
    from src.config.caller_verification import CallerVerificationConfig

    try:
        current = _read_merged_config_dict_for_system()
        actual = data.get("caller_policy_revision")
        if actual is None and "caller_verification" not in current:
            return True
        policy = current.get("caller_verification", {})
        if "$" in str(policy):
            from .config import _temporary_dotenv, settings
            from src.config.loaders import load_yaml_with_local_override
            with _temporary_dotenv(settings.ENV_PATH):
                policy = load_yaml_with_local_override(settings.CONFIG_PATH).get("caller_verification", {})
        expected = CallerVerificationConfig.model_validate(policy)
        return actual == expected.revision()
    except Exception:
        # Never echo a failed YAML parse or invalid policy via the reload proxy.
        return False


@router.post("/containers/ai_engine/reload")
async def reload_ai_engine():
    """
    Hot-reload AI Engine configuration without restarting the container.
    This reloads ai-agent.yaml changes ONLY. 
    
    NOTE: .env changes are NOT applied by hot-reload because the AI Engine reads
    credentials from os.environ at startup (via security.py inject_* functions).
    For .env changes, use /containers/ai_engine/restart with recreate=true (force-recreates the container).
    
    Returns restart_required=True if:
    - New providers need to be added (hot-reload can't add new providers)
    - AI Engine's /reload endpoint signals "reload deferred" or "restart needed"
    
    This endpoint does NOT detect .env changes - callers must track that separately.
    """
    try:
        import httpx
        env = os.getenv("HEALTH_CHECK_AI_ENGINE_URL")
        candidates = []
        if env:
            candidates.append(env.replace("/health", "/reload"))
        candidates.extend(
            [
                "http://127.0.0.1:15000/reload",
                "http://ai-engine:15000/reload",
                "http://ai_engine:15000/reload",
            ]
        )
        # Dedupe
        seen = set()
        urls = []
        for u in candidates:
            u = (u or "").strip()
            if u and u not in seen:
                seen.add(u)
                urls.append(u)

        # The engine's /reload handler requires localhost OR a valid HEALTH_API_TOKEN.
        # In Docker Compose admin_ui reaches ai_engine over service DNS (not localhost),
        # so attach the token (mirrors the /sessions/stats proxy) or reload is rejected.
        headers = {}
        token = _get_health_api_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        resp = None
        async with httpx.AsyncClient(timeout=10.0) as client:
            for url in urls:
                try:
                    logger.info(f"Sending reload request to AI Engine at {url}")
                    resp = await client.post(url, headers=headers)
                    break
                except httpx.ConnectError:
                    continue
        if resp is None:
            raise HTTPException(status_code=503, detail="AI Engine is not reachable")
        
        if resp.status_code == 200:
            data = resp.json()
            if not await asyncio.to_thread(_caller_policy_matches, data):
                raise HTTPException(409, "Caller policy not confirmed. Check engine version and saved settings.")
            changes = data.get("changes", [])
            # Prefer the engine's shared classification. Keep marker detection
            # only as a compatibility fallback for older engine versions.
            restart_required = data.get("restart_required")
            if restart_required is None:
                restart_required = any(
                    any(marker in str(c).lower() for marker in ("restart needed", "restart required", "reload deferred"))
                    for c in changes
                )
                
            if restart_required:
                return {
                    "status": "partial",
                    "message": "Config updated but some changes require a restart to fully apply",
                    "caller_policy_revision": data.get("caller_policy_revision"),
                    "changes": changes,
                    "restart_required": True,
                    "apply_required": False,
                    "recommended_apply_method": "restart",
                    "tool_generation": data.get("tool_generation"),
                    "tool_config_hash": data.get("tool_config_hash"),
                }
                
            return {
                "status": "success",
                "message": data.get("message", "Configuration reloaded"),
                "caller_policy_revision": data.get("caller_policy_revision"),
                "changes": changes,
                "restart_required": False,
                "apply_required": False,
                "recommended_apply_method": "none",
                "tool_generation": data.get("tool_generation"),
                "tool_config_hash": data.get("tool_config_hash"),
            }
        
        if resp.status_code == 409:
            # Engine refused to hot-apply restart-only transport keys; nothing
            # was mutated. Surface it as the usual "restart required" outcome.
            data = resp.json()
            return {
                "status": "partial",
                "message": data.get(
                    "message",
                    "Transport changes require an AI Engine restart and were not applied",
                ),
                "changes": data.get("changed_keys", []),
                "restart_required": True,
                "apply_required": True,
                "recommended_apply_method": "restart",
            }

        raise HTTPException(
            status_code=resp.status_code,
            detail=f"AI Engine reload failed: {resp.text}"
        )
    except httpx.ConnectError:
        raise HTTPException(
            status_code=503,
            detail="AI Engine is not running. Start it first."
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error reloading AI Engine: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def _collect_system_metrics() -> dict:
    """Non-blocking psutil sampling. Called inline on the event-loop thread so that
    cpu_percent(interval=None) keeps a stable per-thread sampling baseline (see /metrics)."""
    # interval=None is non-blocking, returns usage since last call
    cpu_percent = psutil.cpu_percent(interval=None)
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage('/')

    return {
        "cpu": {
            "percent": cpu_percent,
            "count": psutil.cpu_count()
        },
        "memory": {
            "total": memory.total,
            "available": memory.available,
            "percent": memory.percent,
            "used": memory.used
        },
        "disk": {
            "total": disk.total,
            "used": disk.used,
            "free": disk.free,
            "percent": disk.percent
        }
    }


@router.get("/metrics")
async def get_system_metrics():
    try:
        # Deliberately NOT offloaded to asyncio.to_thread: psutil.cpu_percent(interval=None)
        # keeps its sampling baseline per-thread, so running it on the shared executor would
        # let different worker threads report 0.0 / averages over inconsistent intervals.
        # The sampling is non-blocking (sub-ms), so the event-loop thread is its stable home.
        return _collect_system_metrics()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


_DOCKER_STATS_TIMEOUT_SEC = 3.0


def _parse_docker_time(value):
    """Docker ISO-8601 (nanoseconds, Z or offset) -> aware datetime; None for unset/invalid."""
    from datetime import datetime

    if not isinstance(value, str) or not value or value.startswith("0001-01-01"):
        return None
    match = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})?$", value)
    if not match:
        return None
    frac = (match.group(2) or "0")[:6].ljust(6, "0")
    tz = match.group(3) or "+00:00"
    try:
        return datetime.fromisoformat(f"{match.group(1)}.{frac}{'+00:00' if tz == 'Z' else tz}")
    except ValueError:
        return None


def _docker_overview_snapshot(container) -> dict:
    """Blocking Docker SDK reads for one container; runs off the event loop. Never copies
    environment, mounts, labels or healthcheck output."""
    attrs = container.attrs or {}
    state = attrs.get("State") or {}
    try:
        image_created_at = (container.image.attrs or {}).get("Created")
    except Exception:
        image_created_at = None
    health = (state.get("Health") or {}).get("Status")
    finished_at = state.get("FinishedAt")
    started_at = state.get("StartedAt")
    return {
        "id": container.id,
        "name": container.name,
        "image": _safe_container_image_name(container),
        "image_created_at": image_created_at,
        "state": state.get("Status") or container.status,
        "health": health if health in ("healthy", "unhealthy", "starting") else None,
        "started_at": started_at if _parse_docker_time(started_at) else None,
        "restart_count": int(attrs.get("RestartCount") or 0),
        "last_exit": (
            {"code": state.get("ExitCode"), "oom_killed": bool(state.get("OOMKilled")), "finished_at": finished_at}
            if _parse_docker_time(finished_at)
            else None
        ),
    }


def _collect_docker_overview_containers() -> list:
    """Blocking Docker SDK listing; runs off the event loop."""
    client = docker.from_env()
    return [(c, _docker_overview_snapshot(c)) for c in client.containers.list(all=True)]


async def _docker_overview_stats(container) -> Optional[dict]:
    try:
        raw = await asyncio.wait_for(
            asyncio.to_thread(container.stats, stream=False), timeout=_DOCKER_STATS_TIMEOUT_SEC
        )
        cpu, pre, mem = raw.get("cpu_stats") or {}, raw.get("precpu_stats") or {}, raw.get("memory_stats") or {}
        cpu_delta = (cpu.get("cpu_usage") or {}).get("total_usage", 0) - (pre.get("cpu_usage") or {}).get("total_usage", 0)
        system_delta = (cpu.get("system_cpu_usage") or 0) - (pre.get("system_cpu_usage") or 0)
        online = cpu.get("online_cpus") or len((cpu.get("cpu_usage") or {}).get("percpu_usage") or []) or 1
        cpu_percent = round(cpu_delta / system_delta * online * 100.0, 1) if system_delta > 0 and cpu_delta >= 0 else 0.0
        mem_stats = mem.get("stats") or {}
        inactive = mem_stats.get("inactive_file", mem_stats.get("total_inactive_file", 0)) or 0
        usage = mem.get("usage")
        return {
            "cpu_percent": cpu_percent,
            "memory_bytes": max(int(usage) - int(inactive), 0) if usage is not None else None,
            "memory_limit_bytes": mem.get("limit"),
        }
    except Exception:
        logger.debug("Docker stats unavailable for %s", getattr(container, "name", "<unknown>"), exc_info=True)
        return None


def _last_successful_update_at() -> Optional[str]:
    """finished_at of the newest successful update job (updater job records); blocking file reads."""
    import glob

    newest = None
    for path in glob.glob(os.path.join(_updates_jobs_dir(), "*.json")):
        try:
            job, _state_path, _log_path = _read_update_job(os.path.splitext(os.path.basename(path))[0])
        except Exception:
            continue
        when = _parse_docker_time(job.get("finished_at")) if job.get("status") == "success" else None
        if when and (newest is None or when > newest[0]):
            newest = (when, job["finished_at"])
    return newest[1] if newest else None


def _running_release() -> dict:
    version = str(_detect_project_version(os.getenv("PROJECT_ROOT", "/app/project")).get("version") or "unknown")
    return {"version": version[1:] if version.startswith("v") else version, "updated_at": _last_successful_update_at()}


@router.get("/docker/overview")
async def get_docker_overview():
    """One round trip for the Docker page: host, calls in progress, release and containers."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    try:
        # Inline on the loop thread, as /metrics does (psutil per-thread cpu baseline).
        m = _collect_system_metrics()
        host = {
            "cpu_percent": m["cpu"]["percent"], "cpu_count": m["cpu"]["count"],
            "memory_total_bytes": m["memory"]["total"], "memory_used_bytes": m["memory"]["used"],
            "memory_percent": m["memory"]["percent"],
            "disk_total_bytes": m["disk"]["total"], "disk_used_bytes": m["disk"]["used"],
            "disk_free_bytes": m["disk"]["free"], "disk_percent": m["disk"]["percent"],
        }
    except Exception:
        logger.debug("Host metrics unavailable for docker overview", exc_info=True)
        host = None

    listing, calls, release = await asyncio.gather(
        asyncio.to_thread(_collect_docker_overview_containers),
        _check_active_calls(),
        asyncio.to_thread(_running_release),
        return_exceptions=True,
    )
    if isinstance(listing, BaseException):
        logger.warning("Docker overview: Docker unavailable: %s", listing)
        raise HTTPException(status_code=503, detail="Docker is not reachable from the Admin UI")
    if isinstance(calls, BaseException):
        calls = {"active_calls": 0, "reachable": False}
    if isinstance(release, BaseException):
        release = {"version": "unknown", "updated_at": None}

    stats = await asyncio.gather(*[
        _docker_overview_stats(c) if snap["state"] == "running" else asyncio.sleep(0, None)
        for c, snap in listing
    ])
    release_at = _parse_docker_time(release.get("updated_at"))
    containers = []
    for (_c, snap), stat in zip(listing, stats):
        image_at = _parse_docker_time(snap["image_created_at"])
        started = _parse_docker_time(snap["started_at"])
        containers.append({
            **snap,
            "image_older_than_release": bool(image_at and release_at and image_at < release_at),
            "uptime_seconds": max(int((now - started).total_seconds()), 0) if started and snap["state"] == "running" else None,
            "cpu_percent": stat["cpu_percent"] if stat else None,
            "memory_bytes": stat["memory_bytes"] if stat else None,
            "memory_limit_bytes": stat["memory_limit_bytes"] if stat else None,
            "stats_available": stat is not None,
        })

    return {
        "sampled_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": host,
        "calls_in_progress": calls.get("active_calls") if calls.get("reachable") else None,
        "calls_in_progress_known": bool(calls.get("reachable")),
        "running_release": release,
        "containers": containers,
    }


@router.get("/docker/disk-usage")
async def get_docker_disk_usage():
    return await asyncio.to_thread(_docker_disk_usage)


def _docker_disk_usage():
    """
    Get Docker disk usage breakdown (images, containers, build cache, volumes).
    This helps identify what's consuming disk space.
    """
    import subprocess
    
    try:
        # Run docker system df to get disk usage
        result = subprocess.run(
            ["docker", "system", "df", "-v", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=30
        )
        
        if result.returncode != 0:
            # Fallback to non-JSON format
            result = subprocess.run(
                ["docker", "system", "df"],
                capture_output=True,
                text=True,
                timeout=30
            )
            
            if result.returncode != 0:
                raise HTTPException(status_code=500, detail="Docker disk usage is unavailable")

            # Parse the text output
            lines = result.stdout.strip().split('\n')
            usage = {
                "images": {"total": 0, "active": 0, "size": "0B", "reclaimable": "0B"},
                "containers": {"total": 0, "active": 0, "size": "0B", "reclaimable": "0B"},
                "volumes": {"total": 0, "active": 0, "size": "0B", "reclaimable": "0B"},
                "build_cache": {"total": 0, "active": 0, "size": "0B", "reclaimable": "0B"},
            }
            
            for line in lines[1:]:  # Skip header
                parts = line.split()
                if len(parts) >= 5:
                    type_name = parts[0].lower()
                    if type_name == "images":
                        usage["images"] = {
                            "total": int(parts[1]) if parts[1].isdigit() else 0,
                            "active": int(parts[2]) if parts[2].isdigit() else 0,
                            "size": parts[3],
                            "reclaimable": parts[4] if len(parts) > 4 else "0B"
                        }
                    elif type_name == "containers":
                        usage["containers"] = {
                            "total": int(parts[1]) if parts[1].isdigit() else 0,
                            "active": int(parts[2]) if parts[2].isdigit() else 0,
                            "size": parts[3],
                            "reclaimable": parts[4] if len(parts) > 4 else "0B"
                        }
                    elif type_name == "local" and len(parts) > 1 and parts[1].lower() == "volumes":
                        usage["volumes"] = {
                            "total": int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0,
                            "active": int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0,
                            "size": parts[4] if len(parts) > 4 else "0B",
                            "reclaimable": parts[5] if len(parts) > 5 else "0B"
                        }
                    elif type_name == "build":
                        usage["build_cache"] = {
                            "total": int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0,
                            "active": int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0,
                            "size": parts[4] if len(parts) > 4 else "0B",
                            "reclaimable": parts[5] if len(parts) > 5 else "0B"
                        }
            
            return usage
        
        # Parse JSON output and transform to expected format
        import json
        data = json.loads(result.stdout)
        
        # Transform the verbose JSON format to our expected structure
        def format_bytes(size_bytes):
            """Convert bytes to human readable string."""
            if size_bytes == 0:
                return "0B"
            for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
                if abs(size_bytes) < 1024.0:
                    return f"{size_bytes:.1f}{unit}"
                size_bytes /= 1024.0
            return f"{size_bytes:.1f}PB"
        
        # Calculate totals from the detailed JSON data
        images = data.get("Images", []) or []
        containers = data.get("Containers", []) or []
        volumes = data.get("Volumes", []) or []
        build_cache = data.get("BuildCache", []) or []
        
        def parse_size(size_str):
            """Parse size string like '10.2GB' to bytes."""
            if not size_str or size_str == "0B":
                return 0
            try:
                # Check longer units first to avoid "GB" matching "B"
                units = [('TB', 1024**4), ('GB', 1024**3), ('MB', 1024**2), ('KB', 1024), ('B', 1)]
                size_upper = size_str.upper()
                for unit, multiplier in units:
                    if size_upper.endswith(unit):
                        return float(size_str[:-len(unit)]) * multiplier
                return float(size_str)
            except:
                return 0
        
        def safe_int(val, default=0):
            """Safely convert value to int."""
            if val is None:
                return default
            try:
                return int(val)
            except (ValueError, TypeError):
                return default
        
        # Calculate image stats
        img_total_size = sum(parse_size(img.get("Size", "0B")) for img in images)
        img_reclaimable = sum(parse_size(img.get("Size", "0B")) for img in images if safe_int(img.get("Containers")) == 0)
        img_active = sum(1 for img in images if safe_int(img.get("Containers")) > 0)
        
        # Calculate container stats  
        cont_total_size = sum(parse_size(c.get("Size", "0B")) for c in containers)
        cont_reclaimable = sum(parse_size(c.get("Size", "0B")) for c in containers if c.get("State") != "running")
        cont_active = sum(1 for c in containers if c.get("State") == "running")
        
        # Calculate volume stats
        vol_total_size = sum(parse_size(v.get("Size", "0B")) for v in volumes)
        vol_active = sum(1 for v in volumes if safe_int(v.get("Links")) > 0)
        
        # Calculate build cache stats
        bc_total_size = sum(parse_size(bc.get("Size", "0B")) for bc in build_cache)
        bc_reclaimable = sum(parse_size(bc.get("Size", "0B")) for bc in build_cache if bc.get("InUse") == "false")
        bc_active = sum(1 for bc in build_cache if bc.get("InUse") == "true")
        
        return {
            "images": {
                "total": len(images),
                "active": img_active,
                "size": format_bytes(img_total_size),
                "reclaimable": format_bytes(img_reclaimable)
            },
            "containers": {
                "total": len(containers),
                "active": cont_active,
                "size": format_bytes(cont_total_size),
                "reclaimable": format_bytes(cont_reclaimable)
            },
            "volumes": {
                "total": len(volumes),
                "active": vol_active,
                "size": format_bytes(vol_total_size),
                "reclaimable": "0B"  # Volumes shouldn't be auto-reclaimed
            },
            "build_cache": {
                "total": len(build_cache),
                "active": bc_active,
                "size": format_bytes(bc_total_size),
                "reclaimable": format_bytes(bc_reclaimable)
            }
        }
        
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=500, detail="Timeout getting Docker disk usage")
    except Exception as e:
        logger.error(f"Error getting Docker disk usage: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class PruneRequest(BaseModel):
    prune_build_cache: bool = True
    prune_images: bool = False  # Dangerous - only unused images
    prune_containers: bool = False  # Stopped containers only
    prune_volumes: bool = False  # Very dangerous - data loss


@router.get("/docker/prune")
async def docker_prune_status():
    from services import docker_cleanup
    try:
        return {"job": await docker_cleanup.bounded_io(docker_cleanup.latest)}
    except BlockingIOError:
        raise HTTPException(409, detail="Cleanup progress storage is busy. Retry shortly.") from None
    except asyncio.TimeoutError:
        raise HTTPException(503, detail="Cleanup progress storage timed out. Reconnecting is safe.") from None
    except OSError:
        raise HTTPException(503, detail="Cleanup progress storage is unavailable. Retry after restoring access.") from None


@router.post("/docker/prune", status_code=202)
async def prune_docker_resources(request: PruneRequest):
    from services import docker_cleanup
    if request.prune_volumes:
        raise HTTPException(422, detail="Volume cleanup is protected")
    resources = [name for name, selected in (
        ("build_cache", request.prune_build_cache), ("images", request.prune_images),
        ("containers", request.prune_containers),
    ) if selected]
    if not resources:
        raise HTTPException(422, detail="Select at least one cleanup resource")
    try:
        return {"job": await docker_cleanup.bounded_io(docker_cleanup.start, resources)}
    except BlockingIOError:
        raise HTTPException(409, detail="Cleanup is finishing. Retry shortly.") from None
    except asyncio.TimeoutError:
        raise HTTPException(504, detail="Cleanup request is still being checked. Recheck status before retrying.") from None
    except OSError:
        raise HTTPException(503, detail="Cleanup progress storage is unavailable. No new cleanup was started.") from None


@router.get("/health")
@policy(cap("config.read"))
async def system_health_response(principal: Principal = Depends(get_principal)):
    health = await get_system_health()
    if principal.is_admin:
        return health
    return {name: {"status": "connected" if item.get("status") == "connected" else "error"}
            for name, item in health.items() if name in {"ai_engine", "local_ai_server"} and isinstance(item, dict)}


async def get_system_health():
    """
    Aggregate health status from Local AI Server and AI Engine.
    """
    def _dedupe_preserve_order(items: List[str]) -> List[str]:
        seen = set()
        out: List[str] = []
        for item in items:
            if not item or item in seen:
                continue
            seen.add(item)
            out.append(item)
        return out

    async def check_local_ai():
        try:
            import websockets
            import json
            import asyncio
            from settings import get_setting
            
            env_uri = ((await asyncio.to_thread(_dotenv_value, "HEALTH_CHECK_LOCAL_AI_URL")) or "").strip()
            if not env_uri:
                env_uri = (os.getenv("HEALTH_CHECK_LOCAL_AI_URL") or "").strip()
            candidates = (
                [env_uri]
                if env_uri
                else _dedupe_preserve_order([
                    "ws://127.0.0.1:8765",
                    "ws://local_ai_server:8765",
                    "ws://local-ai-server:8765",
                    "ws://host.docker.internal:8765",
                ])
            )

            last_error: Optional[str] = None
            errors_by_uri: dict = {}
            for uri in candidates:
                logger.debug("Checking Local AI at %s", uri)
                try:
                    # open_timeout=5 (was 2.5): same rationale as the
                    # ai_engine HTTP probe — localhost handshake can hit ~1s
                    # under audio-processing load, so 2.5s was too tight.
                    # See sibling comment in check_ai_engine.
                    async with websockets.connect(uri, open_timeout=5.0, proxy=None) as websocket:
                        logger.debug("Local AI connected, sending status...")
                        auth_token = (get_setting("LOCAL_WS_AUTH_TOKEN", os.getenv("LOCAL_WS_AUTH_TOKEN", "")) or "").strip()
                        if auth_token:
                            await websocket.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                            raw = await asyncio.wait_for(websocket.recv(), timeout=5)
                            auth_data = json.loads(raw)
                            if auth_data.get("type") != "auth_response" or auth_data.get("status") != "ok":
                                raise RuntimeError(f"Local AI auth failed: {auth_data}")
                        await websocket.send(json.dumps({"type": "status"}))
                        logger.debug("Local AI sent, waiting for response...")
                        response = await asyncio.wait_for(websocket.recv(), timeout=5)
                        logger.debug("Local AI response: %s...", response[:100])
                        data = json.loads(response)
                        if data.get("type") == "status_response":
                            # Prefer explicit fields from local-ai-server (v2 protocol), fallback to heuristics.
                            kroko = data.get("kroko") or {}
                            kokoro = data.get("kokoro") or {}

                            kroko_embedded = bool(kroko.get("embedded", False))
                            kroko_port = kroko.get("port")

                            kokoro_mode = (kokoro.get("mode") or "local").lower()
                            kokoro_voice = kokoro.get("voice")

                            # Back-compat for older payloads that didn't include structured metadata
                            if not kokoro_voice:
                                tts_display = data.get("models", {}).get("tts", {}).get("display") or ""
                                if "(" in tts_display and ")" in tts_display:
                                    kokoro_voice = tts_display.split("(")[1].rstrip(")")

                            data["kroko_embedded"] = kroko_embedded
                            data["kroko_port"] = kroko_port
                            data["kokoro_mode"] = kokoro_mode
                            data["kokoro_voice"] = kokoro_voice

                            silero = data.get("silero")
                            if not isinstance(silero, dict):
                                silero = {}
                            data["silero_language"] = silero.get("language")
                            data["silero_speaker"] = silero.get("speaker")
                            data["silero_model_id"] = silero.get("model_id")
                            
                            return {
                                "status": "connected",
                                "details": data,
                                "probe": {
                                    "selected": uri,
                                    "attempted": candidates,
                                    "errors": errors_by_uri,
                                }
                                ,
                                "warning": None,
                            }
                        else:
                            last_error = "Invalid response type"
                except Exception as e:
                    last_error = f"{type(e).__name__}: {str(e)}"
                    errors_by_uri[uri] = last_error
                    continue

            # Prefer an actionable error for the configured URL (if set),
            # otherwise for localhost (most common on host-network installs).
            preferred_error = None
            if env_uri:
                preferred_error = errors_by_uri.get(env_uri)
            if not preferred_error:
                preferred_error = errors_by_uri.get("ws://127.0.0.1:8765")
            if not preferred_error:
                preferred_error = last_error

            return {
                "status": "error",
                "details": {"error": preferred_error or "Unreachable"},
                "probe": {
                    "selected": None,
                    "attempted": candidates,
                    "errors": errors_by_uri,
                    "error": preferred_error or "Unreachable",
                }
            }
        except Exception as e:
            logger.debug("Local AI Check Error: %s: %s", type(e).__name__, str(e))
            return {
                "status": "error",
                "details": {"error": f"{type(e).__name__}: {str(e)}"},
            }

    async def check_ai_engine():
        try:
            import httpx
            env_url = ((await asyncio.to_thread(_dotenv_value, "HEALTH_CHECK_AI_ENGINE_URL")) or "").strip()
            if not env_url:
                env_url = (os.getenv("HEALTH_CHECK_AI_ENGINE_URL") or "").strip()
            candidates = (
                [env_url]
                if env_url
                else _dedupe_preserve_order([
                    "http://127.0.0.1:15000/health",
                    "http://ai_engine:15000/health",
                    "http://ai-engine:15000/health",
                    "http://host.docker.internal:15000/health",
                ])
            )

            # connect=5s (was 1.5s): the engine's event loop can be blocked
            # for >1s during heavy call traffic / audio processing, which made
            # localhost TCP connects fluctuate close to or past the 1.5s
            # ceiling. Hitting that ceiling makes /api/system/health return
            # `ai_engine.status: error`, which the dashboard's 2-strike
            # debounce eventually surfaces as a red "Error" badge even though
            # the engine is functionally healthy. 5s leaves plenty of headroom
            # without masking a genuine outage (the engine still has to refuse
            # for 5s+ to flip red, and any real failure mode pushes far past
            # that). Investigate why localhost connects are slow in a
            # follow-up — see dashboard topology discussion in PR #395+.
            timeout = httpx.Timeout(5.0, connect=5.0)
            last_error: Optional[str] = None

            async with httpx.AsyncClient(timeout=timeout) as client:
                for url in candidates:
                    logger.debug("Checking AI Engine at %s", url)
                    try:
                        resp = await client.get(url)
                        logger.debug("AI Engine response: %s", resp.status_code)
                        if resp.status_code == 200:
                            return {
                                "status": "connected",
                                "details": resp.json(),
                                "probe": {
                                    "selected": url,
                                    "attempted": candidates,
                                }
                                ,
                                "warning": None,
                            }
                        last_error = f"HTTP {resp.status_code}"
                    except Exception as e:
                        last_error = f"{type(e).__name__}: {str(e)}"
                        continue

            return {
                "status": "error",
                "details": {"error": last_error or "Unreachable"},
                "probe": {
                    "selected": None,
                    "attempted": candidates,
                    "error": last_error or "Unreachable",
                }
            }
        except Exception as e:
            logger.debug("AI Engine Check Error: %s: %s", type(e).__name__, str(e))
            return {
                "status": "error",
                "details": {"error": f"{type(e).__name__}: {str(e)}"},
            }

    import asyncio
    from src.knowledge.mount import compare_mounts
    from services.knowledge_startup import admin_observation
    local_ai, ai_engine, admin_mount = await asyncio.gather(
        check_local_ai(), check_ai_engine(), asyncio.to_thread(admin_observation)
    )
    engine_details = ai_engine.get("details")
    engine_mount = engine_details.pop("knowledge_mount", None) if isinstance(engine_details, dict) else None
    ai_engine["knowledge_check"] = compare_mounts(admin_mount, engine_mount)

    return {
        "local_ai_server": local_ai,
        "ai_engine": ai_engine
    }


@router.get("/sessions")
async def get_active_sessions():
    """
    Get active call sessions from AI Engine for topology visualization.
    Returns list of active calls with provider and pipeline info.
    """
    try:
        data = await _fetch_ai_engine_sessions_stats()
        if data:
            from services.topology import session_details
            return session_details({**data, "reachable": True}, include_calls=True, include_names=False)
    except Exception as e:
        logger.debug("Could not fetch active sessions: %s", e)
    
    return {"active_calls": 0, "sessions": [], "reachable": False}


def _collect_directory_health() -> dict:
    """
    Synchronous directory/symlink checks plus a filesystem write-probe. Blocking —
    must run off the event loop (I7).

    Check health of directories required for audio playback.
    Returns status of media directory, symlink, and permissions.
    """
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    ast_media_dir = os.getenv("AST_MEDIA_DIR", "")
    in_docker = bool(os.path.exists("/.dockerenv") or os.getenv("DOCKER_CONTAINER", ""))
    
    # Expected paths
    host_media_root = os.path.join(project_root, "asterisk_media")
    host_media_dir = os.path.join(project_root, "asterisk_media", "ai-generated")
    asterisk_sounds_link = "/var/lib/asterisk/sounds/ai-generated"
    container_media_dir = "/mnt/asterisk_media/ai-generated"
    
    checks = {
        "media_dir_configured": {
            "status": "unknown",
            "configured_path": ast_media_dir,
            "expected_path": container_media_dir,
            "message": ""
        },
        "host_directory": {
            "status": "unknown",
            "path": container_media_dir if in_docker else host_media_dir,
            "media_root": host_media_root,
            "media_root_is_symlink": False,
            "media_root_symlink_target": None,
            "media_root_resolved": None,
            "paths_checked": [host_media_dir, container_media_dir],
            "exists": False,
            "writable": False,
            "message": ""
        },
        "asterisk_symlink": {
            "status": "unknown",
            "path": asterisk_sounds_link,
            "exists": False,
            "target": None,
            "valid": False,
            "message": ""
        }
    }
    
    # Check 1: AST_MEDIA_DIR configured
    if ast_media_dir:
        if "ai-generated" in ast_media_dir:
            checks["media_dir_configured"]["status"] = "ok"
            checks["media_dir_configured"]["message"] = "Correctly configured"
        else:
            checks["media_dir_configured"]["status"] = "warning"
            checks["media_dir_configured"]["message"] = "Missing 'ai-generated' subdirectory in path"
    else:
        checks["media_dir_configured"]["status"] = "error"
        checks["media_dir_configured"]["message"] = "AST_MEDIA_DIR not set in environment"
    
    # Check 2: Host directory exists and is writable
    try:
        broken_media_root = False
        if os.path.islink(host_media_root):
            checks["host_directory"]["media_root_is_symlink"] = True
            try:
                checks["host_directory"]["media_root_symlink_target"] = os.readlink(host_media_root)
            except OSError:
                checks["host_directory"]["media_root_symlink_target"] = None
            checks["host_directory"]["media_root_resolved"] = os.path.realpath(host_media_root)

            # If the symlink target is missing, report an actionable error.
            if not os.path.exists(checks["host_directory"]["media_root_resolved"] or ""):
                # In Docker, the symlink may point to a host path that is not present inside the container,
                # even though the actual media volume is mounted at /mnt/asterisk_media.
                if in_docker and os.path.exists("/mnt/asterisk_media"):
                    checks["host_directory"]["status"] = "warning"
                    checks["host_directory"]["message"] = (
                        "asterisk_media is a symlink but the container cannot verify its target path. "
                        "This can be normal when Docker mounts the resolved host directory at /mnt/asterisk_media. "
                        "If you see missing audio directories after a reboot, verify the host mount persists and restart containers."
                    )
                else:
                    checks["host_directory"]["status"] = "error"
                    checks["host_directory"]["message"] = (
                        "asterisk_media is a symlink but its target is missing. "
                        "This commonly happens after a reboot when the external media mount did not come up. "
                        "Ensure the mount is persisted on the host (e.g., /etc/fstab or a systemd mount unit), "
                        "then restart containers (or rerun preflight.sh on the host)."
                    )
                    broken_media_root = True

        # Prefer checking the mounted media volume path from inside containers.
        path_to_check = container_media_dir if in_docker else host_media_dir
        if not broken_media_root and os.path.exists(path_to_check):
            checks["host_directory"]["exists"] = True
            # Test write permission. /directories runs offloaded (concurrent), so the probe
            # filename must be unique per request — a shared name lets one request remove the
            # file another just wrote, falsely reporting the directory as not writable.
            test_file = os.path.join(path_to_check, f".write_test.{os.getpid()}.{uuid.uuid4().hex}")
            try:
                with open(test_file, "w") as f:
                    f.write("test")
                os.remove(test_file)
                checks["host_directory"]["writable"] = True
                if checks["host_directory"]["status"] != "warning":
                    checks["host_directory"]["status"] = "ok"
                    checks["host_directory"]["message"] = "Directory exists and is writable"
            except PermissionError:
                checks["host_directory"]["status"] = "error"
                checks["host_directory"]["message"] = "Directory exists but not writable"
        elif not broken_media_root:
            checks["host_directory"]["status"] = "error"
            if in_docker:
                checks["host_directory"]["message"] = f"Directory does not exist (checked: {path_to_check})"
            else:
                checks["host_directory"]["message"] = "Directory does not exist"
    except Exception as e:
        checks["host_directory"]["status"] = "error"
        checks["host_directory"]["message"] = f"Error checking directory: {str(e)}"
    
    # Check 3: Asterisk symlink
    # Note: When running in Docker, we can't verify the symlink because
    # /var/lib/asterisk/sounds is on the host and not mounted into the container.
    # If the other checks pass, assume symlink is OK (user can verify with test call).
    try:
        if os.path.islink(asterisk_sounds_link):
            checks["asterisk_symlink"]["exists"] = True
            target = os.readlink(asterisk_sounds_link)
            checks["asterisk_symlink"]["target"] = target
            
            # Check if target contains the project path or is correct
            if host_media_dir in target or target == host_media_dir:
                checks["asterisk_symlink"]["valid"] = True
                checks["asterisk_symlink"]["status"] = "ok"
                checks["asterisk_symlink"]["message"] = f"Symlink valid → {target}"
            else:
                checks["asterisk_symlink"]["status"] = "warning"
                checks["asterisk_symlink"]["message"] = f"Symlink points to {target}, expected {host_media_dir}"
        elif os.path.exists(asterisk_sounds_link):
            checks["asterisk_symlink"]["exists"] = True
            # If running on host and it's a mount point, treat as OK (bind mount mode).
            if not in_docker and os.path.ismount(asterisk_sounds_link):
                checks["asterisk_symlink"]["status"] = "ok"
                checks["asterisk_symlink"]["valid"] = True
                checks["asterisk_symlink"]["message"] = "Bind mount present (Asterisk can read generated audio)"
            else:
                checks["asterisk_symlink"]["status"] = "warning"
                checks["asterisk_symlink"]["message"] = "Path exists but is not a symlink"
        elif in_docker:
            # Running in Docker - can't verify symlink but if other checks pass, assume OK
            checks["asterisk_symlink"]["status"] = "ok"
            checks["asterisk_symlink"]["message"] = "Cannot verify from Docker (symlink is on host)"
            checks["asterisk_symlink"]["docker_note"] = True
        else:
            checks["asterisk_symlink"]["status"] = "error"
            checks["asterisk_symlink"]["message"] = "Symlink does not exist"
    except Exception as e:
        checks["asterisk_symlink"]["status"] = "error"
        checks["asterisk_symlink"]["message"] = f"Error checking symlink: {str(e)}"
    
    # Calculate overall health
    statuses = [c["status"] for c in checks.values()]
    if all(s == "ok" for s in statuses):
        overall = "healthy"
    elif any(s == "error" for s in statuses):
        overall = "error"
    else:
        overall = "warning"
    
    return {
        "overall": overall,
        "checks": checks
    }


@router.get("/directories")
async def get_directory_health():
    """Offload the blocking directory checks/write-probe off the event loop (I7)."""
    return await asyncio.to_thread(_collect_directory_health)


@router.post("/directories/fix")
async def fix_directory_issues():
    from services.config_actor import run_actor_io
    return await run_actor_io(_fix_directory_issues)


def _fix_directory_issues():
    """
    Attempt to fix directory permission and symlink issues.
    Note: Symlink creation requires host access - use preflight.sh for that.
    """
    import subprocess
    
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    host_media_root = os.path.join(project_root, "asterisk_media")
    host_media_dir = os.path.join(project_root, "asterisk_media", "ai-generated")
    asterisk_sounds_link = "/var/lib/asterisk/sounds/ai-generated"
    in_docker = bool(os.path.exists("/.dockerenv") or os.getenv("DOCKER_CONTAINER", ""))
    
    fixes_applied = []
    errors = []
    manual_steps = []

    desired_gid = 995
    try:
        env_gid = (_dotenv_value("ASTERISK_GID") or "").strip()
        if env_gid.isdigit():
            desired_gid = int(env_gid)
    except Exception:
        desired_gid = 995
    desired_uid = 1000

    path_to_fix = "/mnt/asterisk_media/ai-generated" if in_docker else host_media_dir
    
    # If asterisk_media is a symlink to a missing target (common after reboot with external mounts),
    # auto-fix inside the container cannot repair it.
    try:
        if os.path.islink(host_media_root):
            resolved = os.path.realpath(host_media_root)
            if not os.path.exists(resolved):
                # Inside Docker, the symlink may point to a host path that isn't present in the container.
                # If the media volume is mounted at /mnt/asterisk_media, don't hard-fail on this probe.
                if in_docker and os.path.exists("/mnt/asterisk_media"):
                    logger.debug(
                        "asterisk_media symlink target not visible inside container; ignoring (resolved=%s)",
                        resolved,
                    )
                else:
                    errors.append(
                        f"asterisk_media points to missing target: {host_media_root} -> {resolved}"
                    )
                    manual_steps.append(
                        "Ensure your external media mount persists across reboots (e.g., /etc/fstab or systemd mount unit), then restart containers."
                    )
                    manual_steps.append("Run on host: sudo ./preflight.sh --apply-fixes")
                    return {
                        "success": False,
                        "fixes_applied": fixes_applied,
                        "errors": errors,
                        "manual_steps": manual_steps,
                        "restart_required": False,
                    }
    except Exception:
        logger.debug("Failed to inspect asterisk_media symlink target", exc_info=True)

    # Prefer applying permission fixes on the host via Docker when running inside a container.
    # This avoids discrepancies between container-visible paths and host bind-mount resolution.
    if in_docker:
        try:
            client = docker.from_env()
            container = client.containers.get("admin_ui")
            mounts = container.attrs.get("Mounts", []) or []
            host_project_path = None
            for m in mounts:
                if m.get("Destination") == "/app/project":
                    host_project_path = m.get("Source")
                    break

            if host_project_path:
                script = f"""
set -eu
mkdir -p /project/asterisk_media/ai-generated
chown {desired_uid}:{desired_gid} /project/asterisk_media /project/asterisk_media/ai-generated || true
chmod 2750 /project/asterisk_media /project/asterisk_media/ai-generated || true
echo "media permissions fixed"
"""
                output = client.containers.run(
                    "alpine:latest",
                    command=["sh", "-c", script],
                    volumes={host_project_path: {"bind": "/project", "mode": "rw"}},
                    remove=True,
                )
                msg = (output.decode().strip() if output else "").strip()
                if msg:
                    fixes_applied.append(msg)
            else:
                manual_steps.append("Could not detect host project path for /app/project mount (admin_ui)")
        except Exception:
            logger.debug("Failed to apply host-side media permission fix via Docker", exc_info=True)
            manual_steps.append("Run on host: sudo ./preflight.sh --apply-fixes")
    
    # Fix 1: Create directory if missing
    try:
        os.makedirs(path_to_fix, exist_ok=True)
        fixes_applied.append(f"Ensured directory exists: {path_to_fix}")
    except Exception as e:
        errors.append(f"Failed to create directory: {str(e)}")
    
    # Fix 2: Permissions are best applied on the host via preflight/install to keep
    # Asterisk + containers aligned. Avoid chmod here (CodeQL flags group/world bits).
    manual_steps.append("For permission alignment, run on host: sudo ./preflight.sh --apply-fixes")
    
    # Fix 3: Symlink - can only be done from host, not container
    if in_docker:
        # Check if symlink already exists on host via mounted path
        # The symlink is on the host at /var/lib/asterisk/sounds which isn't mounted
        manual_steps.append(
            f"Run on host: sudo ln -sf {host_media_dir} {asterisk_sounds_link}"
        )
        manual_steps.append(
            f"Or run: ./preflight.sh --apply-fixes"
        )
    else:
        # Running on host - can create symlink directly
        try:
            if os.path.islink(asterisk_sounds_link):
                os.unlink(asterisk_sounds_link)
                fixes_applied.append(f"Removed old symlink: {asterisk_sounds_link}")
            elif os.path.exists(asterisk_sounds_link):
                errors.append(f"Cannot fix: {asterisk_sounds_link} exists and is not a symlink")
            
            if not os.path.exists(asterisk_sounds_link):
                os.symlink(host_media_dir, asterisk_sounds_link)
                fixes_applied.append(f"Created symlink: {asterisk_sounds_link} → {host_media_dir}")
        except PermissionError:
            try:
                result = subprocess.run(
                    ["sudo", "ln", "-sf", host_media_dir, asterisk_sounds_link],
                    capture_output=True,
                    text=True,
                    timeout=10
                )
                if result.returncode == 0:
                    fixes_applied.append(f"Created symlink with sudo: {asterisk_sounds_link} → {host_media_dir}")
                else:
                    errors.append(f"Failed to create symlink with sudo: {result.stderr}")
            except Exception as e:
                errors.append(f"Failed to create symlink: {str(e)}")
        except Exception as e:
            errors.append(f"Failed to manage symlink: {str(e)}")
    
    # Fix 4: Update .env if needed
    env_file = os.path.join(project_root, ".env")
    try:
        result = upsert_env_vars(
            env_file,
            {"AST_MEDIA_DIR": "/mnt/asterisk_media/ai-generated"},
            header="Auto-fix: media directory",
        )
        if result.added_keys:
            fixes_applied.append("Added AST_MEDIA_DIR to .env (requires container restart)")
        elif result.updated_keys:
            fixes_applied.append("Updated AST_MEDIA_DIR in .env (requires container restart)")
    except Exception as e:
        errors.append(f"Failed to update .env: {str(e)}")
    
    return {
        "success": len(errors) == 0,
        "fixes_applied": fixes_applied,
        "errors": errors,
        "manual_steps": manual_steps if manual_steps else None,
        "restart_required": any("restart" in f.lower() for f in fixes_applied)
    }


# =============================================================================
# Platform Detection API (AAVA-126)
# =============================================================================

class PlatformCheck(BaseModel):
    id: str
    status: str  # ok, warning, error
    message: str
    blocking: bool
    action: dict = None

class PlatformInfo(BaseModel):
    os: dict
    docker: dict
    compose: dict
    project: dict = None
    selinux: dict = None
    directories: dict
    asterisk: dict = None

class PlatformResponse(BaseModel):
    platform: PlatformInfo
    checks: List[PlatformCheck]
    summary: dict


_PLATFORMS_CACHE = None
_PLATFORMS_CACHE_MTIME = None


def _detect_latest_changelog_version(project_root: str) -> Optional[str]:
    """
    Parse the first released Keep-a-Changelog heading from CHANGELOG.md.

    Expected format: `## [X.Y.Z] - YYYY-MM-DD`
    """
    try:
        changelog_path = os.path.join(project_root, "CHANGELOG.md")
        if not os.path.exists(changelog_path):
            return None
        with open(changelog_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw_line in f:
                line = raw_line.strip()
                m = re.match(r"^## \[(\d+\.\d+\.\d+)\]\s*-\s*\d{4}-\d{2}-\d{2}$", line)
                if m:
                    return f"v{m.group(1)}"
    except Exception:
        return None
    return None


def _detect_project_version(project_root: str) -> dict:
    """
    Best-effort project version detection for Admin UI.

    Preference order:
      1) AAVA_PROJECT_VERSION env var (operator override)
      2) git release tag (`git describe --tags --abbrev=0 --match 'v*'`) — the
         authoritative source, consistent with the Updates page (LOW-U1)
      3) CHANGELOG.md latest release heading (`## [X.Y.Z] - YYYY-MM-DD`) — fallback
         when git is unavailable (e.g. tarball install or no checkout)
      4) Parse README.md for a `vX.Y.Z` token
      5) unknown
    """
    override = (os.getenv("AAVA_PROJECT_VERSION") or "").strip()
    if override:
        return {"version": override, "source": "env"}

    # Authoritative: the latest annotated/lightweight release tag, matching the
    # Updates page `deployed_tag` logic. Use --abbrev=0 so we report the clean
    # release version (e.g. "v7.0.0") rather than commit-distance output.
    try:
        # Use -c safe.directory to avoid "dubious ownership" failures on some hosts.
        proc = subprocess.run(
            [
                "git",
                "-c",
                f"safe.directory={project_root}",
                "-C",
                project_root,
                "describe",
                "--tags",
                "--abbrev=0",
                "--match",
                "v*",
            ],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if proc.returncode == 0:
            git_version = (proc.stdout or "").strip()
            if git_version:
                return {"version": git_version, "source": "git"}
    except Exception:
        pass

    # Fallback: CHANGELOG release heading (git unavailable / no tags).
    changelog_version = _detect_latest_changelog_version(project_root)
    if changelog_version:
        return {"version": changelog_version, "source": "changelog"}

    try:
        readme_path = os.path.join(project_root, "README.md")
        if os.path.exists(readme_path):
            with open(readme_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            m = re.search(r"\bv\d+\.\d+\.\d+\b", text)
            if m:
                return {"version": m.group(0), "source": "readme"}
    except Exception:
        pass

    return {"version": "unknown", "source": "unknown"}


def get_basic_system_info() -> dict:
    """Minimal, secret-free system info for the support bundle. Best-effort; never raises."""
    import platform
    info = {"os": platform.platform(), "python": platform.python_version()}
    try:
        project_root = os.getenv("PROJECT_ROOT", "/app/project")
        info["version"] = _detect_project_version(project_root).get("version")
    except Exception:
        info["version"] = None
    return info


def _github_docs_url(path_or_url: Optional[str]) -> Optional[str]:
    if not path_or_url:
        return None
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    base = os.getenv(
        "AAVA_DOCS_BASE_URL",
        "https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/",
    )
    return base.rstrip("/") + "/" + path_or_url.lstrip("/")


def _load_platforms_yaml() -> Optional[dict]:
    global _PLATFORMS_CACHE, _PLATFORMS_CACHE_MTIME

    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    path = os.path.join(project_root, "config", "platforms.yaml")
    if not os.path.exists(path):
        return None

    try:
        mtime = os.path.getmtime(path)
        if _PLATFORMS_CACHE is not None and _PLATFORMS_CACHE_MTIME == mtime:
            return _PLATFORMS_CACHE
    except Exception:
        mtime = None

    try:
        with open(path, "r") as f:
            data = yaml.safe_load(f) or {}
        _PLATFORMS_CACHE = data
        _PLATFORMS_CACHE_MTIME = mtime
        return data
    except Exception:
        return None


def _deep_merge_dict(base: dict, override: dict) -> dict:
    out = dict(base or {})
    for k, v in (override or {}).items():
        if k == "inherit":
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_dict(out.get(k), v)
        else:
            out[k] = v
    return out


def _resolve_platform(platforms: dict, platform_key: str) -> Optional[dict]:
    if not platforms or not platform_key:
        return None
    node = platforms.get(platform_key)
    if not isinstance(node, dict):
        return None

    parent_key = node.get("inherit")
    if parent_key:
        parent = _resolve_platform(platforms, parent_key) or {}
        return _deep_merge_dict(parent, node)
    return dict(node)


def _select_platform_key(platforms: Optional[dict], os_id: str, os_family: str) -> Optional[str]:
    if not platforms:
        return None

    if os_id and os_id in platforms and isinstance(platforms.get(os_id), dict):
        if platforms[os_id].get("name") or platforms[os_id].get("docker"):
            return os_id

    # Find by os_ids membership.
    for key, node in platforms.items():
        if not isinstance(node, dict):
            continue
        ids = node.get("os_ids") or []
        if isinstance(ids, list) and os_id in ids:
            return key

    # Fallback to family base.
    if os_family and os_family in platforms and isinstance(platforms.get(os_family), dict):
        return os_family

    return None


def _detect_os():
    """Detect OS from /etc/os-release or container environment."""
    os_info = {
        "id": "unknown",
        "version": "unknown", 
        "family": "unknown",
        "arch": os.uname().machine,
        "is_eol": False,
        "in_container": os.path.exists("/.dockerenv")
    }
    
    # Try to read host OS info (mounted from host in docker-compose)
    os_release_paths = [
        "/host/etc/os-release",  # Mounted from host
        "/etc/os-release"         # Container's own
    ]
    
    for path in os_release_paths:
        if os.path.exists(path):
            try:
                with open(path) as f:
                    for line in f:
                        if line.startswith("ID="):
                            os_info["id"] = line.split("=")[1].strip().strip('"')
                        elif line.startswith("VERSION_ID="):
                            os_info["version"] = line.split("=")[1].strip().strip('"')
                
                # Determine family
                os_id = os_info["id"]
                if os_id in ["ubuntu", "debian", "linuxmint"]:
                    os_info["family"] = "debian"
                elif os_id in ["centos", "rhel", "rocky", "almalinux", "fedora"]:
                    os_info["family"] = "rhel"
                
                # Check EOL status
                eol_versions = {
                    "ubuntu": ["18.04", "20.04"],
                    "debian": ["9", "10"],
                    "centos": ["7", "8"]
                }
                if os_info["version"] in eol_versions.get(os_id, []):
                    os_info["is_eol"] = True
                
                break
            except Exception:
                pass
    
    return os_info


def _detect_docker():
    """Detect Docker version and mode."""
    # Match docker.from_env() endpoint resolution instead of assuming the
    # rootful default. Docker SDK normalizes an unset/empty DOCKER_HOST to
    # http+unix:///var/run/docker.sock and a configured unix:// endpoint to
    # http+unix://<path>; TCP, SSH, and Windows named-pipe endpoints do not
    # expose local Unix socket metadata.
    docker_host = (os.environ.get("DOCKER_HOST") or "").strip()
    try:
        effective_endpoint = docker.utils.parse_host(docker_host or None)
    except Exception:
        # docker.from_env() will report the malformed endpoint below. Do not
        # reinterpret a non-Unix value as a local filesystem path here.
        effective_endpoint = docker_host or None

    sock_path = None
    if isinstance(effective_endpoint, str) and effective_endpoint.startswith("http+unix://"):
        sock_path = effective_endpoint[len("http+unix://"):]
        # UnixHTTPAdapter applies the same leading-slash compatibility rule for
        # legacy unix://path values. normpath removes harmless duplicate
        # separators without expanding variables or following filesystem links.
        if not sock_path.startswith("/"):
            sock_path = f"/{sock_path}"
        sock_path = os.path.normpath(sock_path)

    socket_present = bool(sock_path and os.path.exists(sock_path))
    docker_info = {
        "installed": False,
        "reachable": False,
        "version": None,
        "api_version": None,
        "mode": "rootless" if sock_path and "/run/user/" in sock_path else "unknown",
        "status": "error",
        "message": "Docker not detected",
        "socket_present": socket_present,
        "socket_path": sock_path,
        "socket_gid": None,
        "socket_mode": None,
        "process_uid": os.getuid(),
        "process_gid": os.getgid(),
        "process_groups": list(os.getgroups()),
        "cli_present": shutil.which("docker") is not None,
        "is_docker_desktop": False,
        "permission_denied": False,
        "client_adapter_error": False,
        "needs_docker_gid": None,
    }

    if socket_present:
        try:
            st = os.stat(sock_path)
            docker_info["socket_gid"] = int(getattr(st, "st_gid", 0))
            docker_info["socket_mode"] = oct(getattr(st, "st_mode", 0) & 0o777)
            if docker_info["socket_gid"] is not None:
                docker_info["needs_docker_gid"] = docker_info["socket_gid"] not in set(docker_info["process_groups"] or [])
        except Exception:
            pass
    
    try:
        client = docker.from_env()
        version_info = client.version()
        docker_info["installed"] = True
        docker_info["reachable"] = True
        docker_info["version"] = version_info.get("Version", "unknown")
        docker_info["api_version"] = version_info.get("ApiVersion", "unknown")
        docker_info["status"] = "ok"
        docker_info["message"] = None

        # Docker Desktop / Engine metadata (helps Tier-3 messaging)
        try:
            info = client.info()
            operating_system = info.get("OperatingSystem") or ""
            docker_info["operating_system"] = operating_system or None
            docker_info["engine_arch"] = info.get("Architecture") or None
            docker_info["os_type"] = info.get("OSType") or None
            docker_info["is_docker_desktop"] = "Docker Desktop" in operating_system
        except Exception:
            pass
        
        # Check version
        try:
            major = int(docker_info["version"].split(".")[0])
            if major < 20:
                docker_info["status"] = "error"
                docker_info["message"] = "Docker version too old (minimum: 20.10)"
            elif major < 25:
                docker_info["status"] = "warning"
                docker_info["message"] = "Upgrade to Docker 25.x+ recommended"
        except:
            pass
        
        # Detect rootless (check socket path)
        if "rootless" in docker_host or (sock_path and "/run/user/" in sock_path):
            docker_info["mode"] = "rootless"
        else:
            docker_info["mode"] = "rootful"
            
    except Exception as e:
        msg = str(e) if e is not None else "unknown error"
        docker_info["message"] = msg
        docker_info["reachable"] = False

        # Distinguish common "Docker installed but not accessible" cases.
        # In practice this is usually a docker.sock mount/GID mismatch in admin_ui.
        lowered = msg.lower()
        if "permission denied" in lowered or "errno 13" in lowered:
            docker_info["installed"] = docker_info["cli_present"] or docker_info["socket_present"]
            docker_info["status"] = "error"
            docker_info["permission_denied"] = True
            docker_info["message"] = "Docker daemon not accessible from Admin UI (permission denied to docker.sock)"
        elif docker_info["socket_present"] and (
            "not supported url scheme" in lowered
            or "unsupported url scheme" in lowered
            or "http+docker" in lowered
        ):
            # Docker SDK 7.0 combined with Requests 2.32+ fails before it can
            # contact an otherwise healthy Unix socket.  Treat that as an
            # Admin UI client/runtime problem, not as evidence that Docker is
            # absent from the host.
            docker_info["installed"] = True
            docker_info["status"] = "error"
            docker_info["client_adapter_error"] = True
            docker_info["message"] = (
                "Admin UI Docker client cannot use the configured Docker endpoint "
                "(incompatible Docker SDK/Requests adapter)"
            )
    
    return docker_info


def _detect_compose():
    """Detect Docker Compose version."""
    import subprocess
    
    compose_info = {
        "installed": False,
        "version": None,
        "type": "unknown",
        "status": "error",
        "message": "Docker Compose not detected"
    }

    def _parse_version(text: str) -> str:
        import re

        if not text:
            return ""
        text = text.strip()
        # Common outputs:
        # - "v2.24.6"
        # - "2.24.6"
        # - "Docker Compose version v2.24.6"
        m = re.search(r"\bv?(\d+\.\d+\.\d+)\b", text)
        return m.group(1) if m else ""

    def _classify_version(version: str) -> None:
        # version is normalized to "X.Y.Z"
        try:
            parts = version.split(".")
            major = int(parts[0])
            minor = int(parts[1]) if len(parts) > 1 else 0
        except Exception:
            return

        if major > 2:
            # Compose may report major versions >2 depending on packaging; treat as modern.
            return
        if major == 2:
            if minor < 20:
                compose_info["status"] = "warning"
                compose_info["message"] = "Upgrade to Compose 2.20+ recommended"
        elif major == 1:
            compose_info["status"] = "error"
            compose_info["message"] = "Compose v1 is EOL and unsupported"

    # Method 1 (preferred): Infer host Compose version from Docker container labels.
    # Compose is client-side; the most reliable way to learn the *host* Compose version
    # (when running Admin UI inside a container) is the version label attached to
    # containers created by Compose on the host.
    #
    # Note: this reflects the Compose version used to create/recreate the current stack.
    try:
        client = docker.from_env()
        versions = []
        for container in client.containers.list():
            labels = container.labels or {}
            v = (labels.get("com.docker.compose.version") or "").strip().lstrip("v")
            if v:
                versions.append(v)

        if versions:
            # If multiple versions exist, pick the most common.
            from collections import Counter

            version = Counter(versions).most_common(1)[0][0]
            compose_info["installed"] = True
            compose_info["version"] = version
            compose_info["type"] = "host_label"
            compose_info["status"] = "ok"
            compose_info["message"] = None
            _classify_version(version)
            return compose_info
    except Exception:
        pass

    # Method 2: Use the same compose command resolution we use for operations (container CLI).
    try:
        compose_cmd = get_docker_compose_cmd()
        # First try `version --short` (supported by docker compose and docker-compose v2)
        result = subprocess.run(
            compose_cmd + ["version", "--short"],
            capture_output=True, text=True, timeout=5
        )
        out = (result.stdout or "").strip()
        if result.returncode != 0 or not out:
            # Fall back to full `version` output and parse.
            result = subprocess.run(
                compose_cmd + ["version"],
                capture_output=True, text=True, timeout=5
            )
            out = (result.stdout or "") + "\n" + (result.stderr or "")

        version = _parse_version(out)
        if version:
            compose_info["installed"] = True
            compose_info["version"] = version
            compose_info["status"] = "ok"
            compose_info["message"] = None

            # Type
            if len(compose_cmd) >= 2 and compose_cmd[-1] == "compose":
                compose_info["type"] = "plugin"
            else:
                # docker-compose binary can be v1 or v2
                compose_info["type"] = "standalone"

            _classify_version(version)
            return compose_info
    except Exception:
        # Compose CLI not available inside container (or docker not in PATH).
        pass
    
    return compose_info


def _detect_selinux():
    """Detect SELinux status."""
    selinux_info = {
        "present": False,
        "mode": None,
        "tools_installed": False
    }
    
    # Check if SELinux is present
    if os.path.exists("/sys/fs/selinux"):
        selinux_info["present"] = True

        # Prefer kernel-provided status (works even if getenforce isn't installed).
        try:
            enforce_path = "/sys/fs/selinux/enforce"
            if os.path.exists(enforce_path):
                with open(enforce_path, "r") as f:
                    val = f.read().strip()
                selinux_info["mode"] = "enforcing" if val == "1" else "permissive"
        except Exception:
            pass
        
        # Get mode
        try:
            import subprocess
            result = subprocess.run(["getenforce"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                selinux_info["mode"] = result.stdout.strip().lower()
        except:
            pass
        
        # Check if semanage is available
        try:
            import subprocess
            result = subprocess.run(["which", "semanage"], capture_output=True, timeout=5)
            selinux_info["tools_installed"] = result.returncode == 0
        except:
            pass
    
    return selinux_info


def _detect_directories():
    """Check required directories."""
    media_dir = os.environ.get("AST_MEDIA_DIR", "/mnt/asterisk_media/ai-generated")
    in_container = os.path.exists("/.dockerenv")
    
    # When running in container, check if media dir is mounted
    # The path inside container may differ from host path
    container_media_path = "/app/media" if in_container else media_dir
    
    # Also check the actual configured path
    paths_to_check = [media_dir, container_media_path, "/mnt/asterisk_media/ai-generated"]
    
    exists = False
    writable = False
    actual_path = media_dir
    
    for path in paths_to_check:
        if os.path.exists(path):
            exists = True
            writable = os.access(path, os.W_OK)
            actual_path = path
            break
    
    # If in container and no local path found, check via Docker client
    if in_container and not exists:
        try:
            client = docker.from_env()
            # Check if there's a volume mount for media
            for container in client.containers.list():
                if container.name in ["ai_engine", "admin_ui"]:
                    mounts = container.attrs.get("Mounts", [])
                    for mount in mounts:
                        if "asterisk_media" in mount.get("Source", "") or "ai-generated" in mount.get("Source", ""):
                            # Volume is mounted on host
                            exists = True
                            writable = True  # Assume writable if mounted
                            actual_path = mount.get("Source", media_dir)
                            break
        except:
            pass
    
    dir_info = {
        "media": {
            "path": actual_path,
            "exists": exists,
            "writable": writable,
            "status": "ok" if (exists and writable) else "warning",
            "in_container": in_container
        }
    }
    
    return dir_info


def _detect_asterisk():
    """Detect Asterisk installation."""
    asterisk_info = {
        "detected": False,
        "version": None,
        "config_dir": None,
        "freepbx": {
            "detected": False,
            "version": None
        }
    }
    
    # Check common paths
    asterisk_paths = ["/etc/asterisk", "/usr/local/etc/asterisk"]
    for path in asterisk_paths:
        if os.path.exists(path) and os.path.exists(os.path.join(path, "asterisk.conf")):
            asterisk_info["detected"] = True
            asterisk_info["config_dir"] = path
            break
    
    # Check for Asterisk binary
    try:
        import subprocess
        result = subprocess.run(["asterisk", "-V"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            asterisk_info["version"] = result.stdout.strip()
    except:
        pass
    
    # Check for FreePBX
    if os.path.exists("/etc/freepbx.conf") or os.path.exists("/etc/sangoma/pbx"):
        asterisk_info["freepbx"]["detected"] = True
        try:
            import subprocess
            result = subprocess.run(["fwconsole", "-V"], capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                asterisk_info["freepbx"]["version"] = result.stdout.strip()
        except:
            pass
    
    return asterisk_info


def _check_port(port: int, is_own_port: bool = False) -> dict:
    """Check if a port is in use and by what."""
    import socket
    
    result = {
        "port": port,
        "in_use": False,
        "is_own_port": is_own_port,
        "status": "ok"
    }
    
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            connect_result = s.connect_ex(('localhost', port))
            result["in_use"] = (connect_result == 0)
    except:
        pass
    
    # If it's our own port (admin-ui on 3003), it's expected to be in use
    if is_own_port and result["in_use"]:
        result["status"] = "ok"  # Expected
    elif result["in_use"]:
        result["status"] = "warning"
    
    return result


def _preflight_admin_inspection() -> str:
    # These checks run precisely when Docker authority may be unavailable.
    # Enumerate client contexts only; do not query an unverified daemon.
    return _compose_labels_host_command(
        "admin_ui", {}, os.getenv("PROJECT_ROOT", "/app/project")
    )


def _build_checks(os_info, docker_info, compose_info, selinux_info, dir_info, asterisk_info, platform_cfg: Optional[dict]) -> List[dict]:
    """Build list of checks with status and actions."""
    checks = []
    docker_cfg = (platform_cfg or {}).get("docker", {}) if isinstance(platform_cfg, dict) else {}
    compose_cfg = (platform_cfg or {}).get("compose", {}) if isinstance(platform_cfg, dict) else {}
    selinux_cfg = (platform_cfg or {}).get("selinux", {}) if isinstance(platform_cfg, dict) else {}
    firewall_cfg = (platform_cfg or {}).get("firewall", {}) if isinstance(platform_cfg, dict) else {}

    # Architecture check
    if os_info["arch"] != "x86_64":
        if docker_info.get("is_docker_desktop"):
            checks.append({
                "id": "architecture",
                "status": "warning",
                "message": f"Architecture: {os_info['arch']} (Tier 3 best-effort on Docker Desktop; production requires x86_64 Linux)",
                "blocking": False,
                "action": None
            })
        else:
            checks.append({
                "id": "architecture",
                "status": "error",
                "message": f"Unsupported architecture: {os_info['arch']} (x86_64 required)",
                "blocking": True,
                "action": None
            })
    else:
        checks.append({
            "id": "architecture",
            "status": "ok",
            "message": f"Architecture: {os_info['arch']}",
            "blocking": False,
            "action": None
        })

    # Tier 3 note (Docker Desktop): common source of confusion is "running but not reachable" due to networking differences.
    if docker_info.get("is_docker_desktop"):
        checks.append({
            "id": "tier3_docker_desktop",
            "status": "warning",
            "message": "Docker Desktop detected (Tier 3 best-effort). If services are running but show as unreachable, set HEALTH_CHECK_* URLs and ensure DOCKER_SOCK is correct.",
            "blocking": False,
            "action": {
                "type": "link",
                "label": "Troubleshooting (Tier 3 / Docker Desktop)",
                "value": _github_docs_url("docs/TROUBLESHOOTING_GUIDE.md"),
            }
        })

    # OS EOL check
    if os_info["is_eol"]:
        checks.append({
            "id": "os_eol",
            "status": "warning",
            "message": f"{os_info['id']} {os_info['version']} is EOL or nearing EOL",
            "blocking": False,
            "action": {
                "type": "link",
                "label": "Upgrade Guide",
                "value": "https://docs.docker.com/engine/install/"
            }
        })

    # Docker check
    if not docker_info["installed"]:
        docs_url = _github_docs_url(docker_cfg.get("aava_docs")) or "https://docs.docker.com/engine/install/"
        # Distinguish "not installed" vs "not reachable from Admin UI" (rootless socket mount is a common cause).
        if not docker_info.get("socket_present", True):
            checks.append({
                "id": "docker_socket",
                "status": "error",
                "message": "Docker socket is not accessible to Admin UI. Inspect the recorded stack and selected environment file on the host before correcting DOCKER_SOCK and recreating Admin.",
                "blocking": True,
                "action": {
                    "type": "command",
                    "label": "List Docker contexts (no daemon connection)",
                    "value": _preflight_admin_inspection(),
                    "docs_url": _github_docs_url(docker_cfg.get("rootless_docs")) or _github_docs_url("docs/contributing/references/CROSS_PLATFORM_PLAN.md"),
                    "docs_label": "Rootless Docker docs",
                }
            })
        else:
            install_cmd = (docker_cfg.get("install_cmd") or "curl -fsSL https://get.docker.com | sh").strip()
            checks.append(
                {
                    "id": "docker_installed",
                    "status": "error",
                    "message": "Docker not detected by Admin UI",
                    "blocking": True,
                    "action": {
                        "type": "command",
                        "label": "Install Docker",
                        "value": install_cmd,
                        "docs_url": docs_url,
                        "docs_label": "AAVA installation docs",
                    },
                }
            )
    elif docker_info.get("permission_denied"):
        socket_path = docker_info.get("socket_path")
        quoted_socket_path = shlex.quote(str(socket_path)) if socket_path else None
        socket_gid = docker_info.get("socket_gid")
        permission_commands = (
            [
                f"ls -ln -- {quoted_socket_path}",
                f"stat -c '%g' -- {quoted_socket_path}",
            ]
            if quoted_socket_path
            else []
        ) + [_preflight_admin_inspection()]
        checks.append(
            {
                "id": "docker_socket_perms",
                "status": "error",
                "message": (
                    "Admin UI cannot access Docker socket (permission denied). "
                    f"Socket gid={docker_info.get('socket_gid')}, process groups={docker_info.get('process_groups')}. "
                    f"After inspecting the recorded environment file, review DOCKER_GID={docker_info.get('socket_gid')} there. Restore Docker access before requesting a verified recreation."
                ),
                "blocking": True,
                "action": {
                    "type": "command",
                    "label": "Inspect the local socket and list Docker contexts",
                    "value": "\n".join(permission_commands),
                    "docs_url": _github_docs_url("docs/TROUBLESHOOTING_GUIDE.md"),
                    "docs_label": "Troubleshooting guide",
                },
            }
        )
    elif docker_info.get("client_adapter_error"):
        checks.append({
            "id": "docker_client_adapter",
            "status": "error",
            "message": docker_info["message"] + ". Inspect the recorded stack before rebuilding; AVA cannot verify its project, files or environment while Docker access is unavailable.",
            "blocking": True,
            "action": {
                "type": "command",
                "label": "List Docker contexts before restoring access",
                "value": _preflight_admin_inspection(),
                "docs_url": _github_docs_url("docs/INSTALLATION.md"),
                "docs_label": "AAVA installation docs",
            },
        })
    elif docker_info["status"] == "error":
        docs_url = _github_docs_url(docker_cfg.get("aava_docs")) or "https://docs.docker.com/engine/install/"
        start_cmd = docker_cfg.get("start_cmd") or "sudo systemctl start docker"
        rootless_start_cmd = docker_cfg.get("rootless_start_cmd")
        checks.append({
            "id": "docker_version",
            "status": "error",
            "message": docker_info["message"],
            "blocking": True,
            "action": {
                "type": "command",
                "label": "Start Docker (or upgrade if needed)",
                "value": start_cmd,
                "rootless_value": rootless_start_cmd,
                "docs_url": docs_url,
                "docs_label": "AAVA installation docs",
            }
        })
    elif docker_info["status"] == "warning":
        checks.append({
            "id": "docker_version",
            "status": "warning",
            "message": docker_info["message"],
            "blocking": False,
            "action": None
        })
    else:
        checks.append({
            "id": "docker_version",
            "status": "ok",
            "message": f"Docker {docker_info['version']}",
            "blocking": False,
            "action": None
        })

    # Compose check
    if not compose_info["installed"]:
        docs_url = _github_docs_url(compose_cfg.get("aava_docs")) or "https://docs.docker.com/compose/install/"
        install_cmd = (compose_cfg.get("install_cmd") or "sudo apt-get install -y docker-compose-plugin").strip()
        checks.append({
            "id": "compose_installed",
            "status": "error",
            "message": "Docker Compose not installed",
            "blocking": True,
            "action": {
                "type": "command",
                "label": "Install Docker Compose",
                "value": install_cmd,
                "docs_url": docs_url,
                "docs_label": "AAVA installation docs",
            }
        })
    elif compose_info["status"] == "error":
        docs_url = _github_docs_url(compose_cfg.get("aava_docs")) or "https://docs.docker.com/compose/install/"
        upgrade_cmd = (compose_cfg.get("upgrade_cmd") or compose_cfg.get("install_cmd") or "").strip()
        checks.append({
            "id": "compose_version",
            "status": "error",
            "message": compose_info["message"],
            "blocking": True,
            "action": {
                "type": "command",
                "label": "Upgrade Docker Compose",
                "value": upgrade_cmd or "sudo apt-get update && sudo apt-get install -y docker-compose-plugin",
                "docs_url": docs_url,
                "docs_label": "AAVA installation docs",
            }
        })
    elif compose_info["status"] == "warning":
        checks.append({
            "id": "compose_version",
            "status": "warning",
            "message": compose_info["message"],
            "blocking": False,
            "action": None
        })
    else:
        checks.append({
            "id": "compose_version",
            "status": "ok",
            "message": f"Docker Compose {compose_info['version']}",
            "blocking": False,
            "action": None
        })

    # Media directory check
    media = dir_info["media"]
    if not media["exists"]:
        checks.append({
            "id": "media_directory",
            "status": "warning",
            "message": f"Media directory missing: {media['path']}",
            "blocking": False,
            "action": {
                "type": "command",
                "label": "Create Directory",
                "value": f"sudo mkdir -p {media['path']} && sudo chown -R $(id -u):$(id -g) {media['path']}",
                "rootless_value": f"mkdir -p {media['path']}",
                "docs_url": _github_docs_url((platform_cfg or {}).get("docker", {}).get("aava_docs")) or _github_docs_url("docs/INSTALLATION.md"),
                "docs_label": "Media directory docs",
            }
        })
    elif not media["writable"]:
        checks.append({
            "id": "media_directory",
            "status": "warning",
            "message": f"Media directory not writable: {media['path']}",
            "blocking": False,
            "action": {
                "type": "command",
                "label": "Fix Permissions",
                "value": f"sudo chown -R $(id -u):$(id -g) {media['path']}",
                "rootless_value": None,
                "docs_url": _github_docs_url((platform_cfg or {}).get("docker", {}).get("aava_docs")) or _github_docs_url("docs/INSTALLATION.md"),
                "docs_label": "Media directory docs",
            }
        })
    else:
        checks.append({
            "id": "media_directory",
            "status": "ok",
            "message": f"Media directory: {media['path']}",
            "blocking": False,
            "action": None
        })

    # SELinux check
    if selinux_info["present"] and selinux_info["mode"] == "enforcing":
        if not selinux_info["tools_installed"]:
            docs_url = _github_docs_url(selinux_cfg.get("aava_docs")) or _github_docs_url("docs/INSTALLATION.md")
            install_cmd = (selinux_cfg.get("tools_install_cmd") or "sudo dnf install -y policycoreutils-python-utils").strip()
            checks.append({
                "id": "selinux",
                "status": "warning",
                "message": "SELinux enforcing but semanage not installed",
                "blocking": False,
                "action": {
                    "type": "command",
                    "label": "Install SELinux Tools",
                    "value": install_cmd,
                    "docs_url": docs_url,
                    "docs_label": "SELinux docs",
                }
            })
        else:
            docs_url = _github_docs_url(selinux_cfg.get("aava_docs")) or _github_docs_url("docs/INSTALLATION.md")
            context_cmd_tmpl = selinux_cfg.get("context_cmd") or "sudo semanage fcontext -a -t container_file_t '{path}(/.*)?'"
            restore_cmd_tmpl = selinux_cfg.get("restore_cmd") or "sudo restorecon -Rv {path}"
            ctx_cmd = context_cmd_tmpl.format(path=media["path"])
            restore_cmd = restore_cmd_tmpl.format(path=media["path"])
            checks.append({
                "id": "selinux",
                "status": "warning",
                "message": "SELinux enforcing - context fix may be needed",
                "blocking": False,
                "action": {
                    "type": "command",
                    "label": "Fix SELinux Context",
                    "value": f"{ctx_cmd} && {restore_cmd}",
                    "docs_url": docs_url,
                    "docs_label": "SELinux docs",
                }
            })
    elif selinux_info["present"]:
        checks.append({
            "id": "selinux",
            "status": "ok",
            "message": f"SELinux: {selinux_info['mode'] or 'disabled'}",
            "blocking": False,
            "action": None
        })

    # Port check - port 3003 is admin-ui's own port, so it's expected to be in use
    port_check = _check_port(3003, is_own_port=True)
    # Only show port check if it's NOT in use (which would be unexpected for admin-ui)
    # or skip entirely since this is admin-ui's port
    # We'll show a success message instead
    checks.append({
        "id": "port_3003",
        "status": "ok",
        "message": "Admin UI port 3003 active",
        "blocking": False,
        "action": None
    })

    # Asterisk check
    if asterisk_info["detected"]:
        checks.append({
            "id": "asterisk",
            "status": "ok",
            "message": f"Asterisk config: {asterisk_info['config_dir']}",
            "blocking": False,
            "action": None
        })
        if asterisk_info["freepbx"]["detected"]:
            checks.append({
                "id": "freepbx",
                "status": "ok",
                "message": f"FreePBX: {asterisk_info['freepbx']['version'] or 'detected'}",
                "blocking": False,
                "action": None
            })

    return checks


def _compute_platform() -> dict:
    """
    Synchronous platform detection. Blocking — runs several subprocesses
    (`asterisk -V`, `fwconsole -V`, `getenforce`, …) each with timeout=5 plus
    Docker SDK socket calls, so it must be invoked off the event loop (I7).
    """
    os_info = _detect_os()
    docker_info = _detect_docker()
    compose_info = _detect_compose()
    selinux_info = _detect_selinux()
    dir_info = _detect_directories()
    asterisk_info = _detect_asterisk()
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    project_info = _detect_project_version(project_root)

    platforms = _load_platforms_yaml()
    platform_key = _select_platform_key(platforms, os_info.get("id"), os_info.get("family"))
    platform_cfg = _resolve_platform(platforms or {}, platform_key) if platform_key else None
    if isinstance(platform_cfg, dict):
        platform_cfg["_key"] = platform_key

    checks = _build_checks(os_info, docker_info, compose_info, selinux_info, dir_info, asterisk_info, platform_cfg)

    from services.admin_state import connection_check
    checks.append(connection_check())
    from services import pairing_checks
    checks.append(pairing_checks.connection_check())
    from services import call_ava_routes
    checks.append(call_ava_routes.connection_check())

    # Build summary
    passed = sum(1 for c in checks if c["status"] == "ok")
    warnings = sum(1 for c in checks if c["status"] == "warning")
    errors = sum(1 for c in checks if c["status"] == "error")
    blocking = sum(1 for c in checks if c.get("blocking", False))

    return {
        "platform": {
            "os": os_info,
            "docker": docker_info,
            "compose": compose_info,
            "project": project_info,
            "selinux": selinux_info,
            "directories": dir_info,
            "asterisk": asterisk_info,
            "platform_key": platform_key,
        },
        "checks": checks,
        "summary": {
            "total_checks": len(checks),
            "passed": passed,
            "warnings": warnings,
            "errors": errors,
            "blocking_errors": blocking,
            "ready": blocking == 0
        }
    }


# I7: /platform is the heaviest dashboard endpoint (subprocesses + Docker SDK) and the
# dashboard re-polls it every ~5s. The TTL must exceed that poll interval, otherwise a
# single steady poller misses the cache on every request and recomputes anyway. At 10s a
# consecutive 5s poll is served from cache (≈halving the compute rate) while still surfacing
# real config drift within ~10s; /preflight forces a fresh recompute when immediacy matters.
# Single global slot keyed by nothing; guarded by a monotonic timestamp. A lock makes the
# refresh single-flight: when _compute_platform is slower than the poll interval, concurrent
# callers await one in-progress computation instead of each launching their own
# Docker/subprocess probes (cache stampede) under exactly the slow conditions it protects.
_PLATFORM_CACHE_TTL_SECONDS = 10.0
_platform_cache: Optional[dict] = None
_platform_cache_ts: float = 0.0
_platform_cache_lock = asyncio.Lock()


def _reset_platform_cache() -> None:
    """Invalidate the /platform TTL cache (used by tests)."""
    global _platform_cache, _platform_cache_ts
    _platform_cache = None
    _platform_cache_ts = 0.0


@router.get("/platform")
async def get_platform(force: bool = False):
    """
    Get platform detection and check results.
    AAVA-126: Cross-Platform Support

    I7: detection blocks the event loop, so it runs in a thread and is served from
    a short TTL cache. `force=True` bypasses the cache (used by /preflight).
    """
    global _platform_cache, _platform_cache_ts

    def _fresh() -> bool:
        return (
            not force
            and _platform_cache is not None
            and (time.monotonic() - _platform_cache_ts) < _PLATFORM_CACHE_TTL_SECONDS
        )

    if _fresh():
        return _platform_cache

    # Single-flight: only one coroutine recomputes; others wait and then read the slot.
    async with _platform_cache_lock:
        # Re-check after acquiring — a concurrent caller may have just refreshed it.
        if _fresh():
            return _platform_cache
        result = await asyncio.to_thread(_compute_platform)
        _platform_cache = result
        _platform_cache_ts = time.monotonic()
        return result


@router.post("/preflight")
async def run_preflight():
    """
    Re-run preflight checks and return fresh results.
    AAVA-126: Cross-Platform Support
    """
    # Same as GET /platform but explicitly named for clarity — always fresh,
    # never served from the TTL cache.
    return await get_platform(force=True)


class ContainerAction(BaseModel):
    containers: List[str] = None  # None = all


def _selected_compose_services(action: Optional[ContainerAction]) -> List[str]:
    selected = action.containers if action and action.containers else []
    if len(selected) > 100 or any(
        not isinstance(name, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name)
        for name in selected
    ):
        raise HTTPException(
            400,
            "Choose service names from this stack; command options are not service names.",
        )
    return selected


@router.post("/containers/start")
async def start_containers(action: ContainerAction = None):
    binding = _compose_operation_binding()
    command = _compose_bound_command(
        binding,
        "up",
        "-d",
        "--no-build",
        "--pull",
        "never",
        *_selected_compose_services(action)
    )
    code, out = _run_updater_ephemeral(
        binding["host_root"],
        env={"PROJECT_ROOT": binding["host_root"]},
        command=command,
        timeout_sec=120,
    )
    return {"success": code == 0, "output": out}


@router.post("/containers/stop")
async def stop_containers(action: ContainerAction = None):
    binding = _compose_operation_binding()
    command = _compose_bound_command(
        binding, "stop", *_selected_compose_services(action)
    )
    code, out = _run_updater_ephemeral(
        binding["host_root"],
        env={"PROJECT_ROOT": binding["host_root"]},
        command=command,
        timeout_sec=120,
    )
    return {"success": code == 0, "output": out}


@router.post("/containers/restart-all")
async def restart_all_containers():
    await asyncio.to_thread(_validate_websocket_restart_environment, recreate=True)
    binding = _compose_operation_binding()
    command = _compose_bound_command(binding, "restart")
    code, out = _run_updater_ephemeral(
        binding["host_root"],
        env={"PROJECT_ROOT": binding["host_root"]},
        command=command,
        timeout_sec=120,
    )
    return {"success": code == 0, "output": out}


class AriTestRequest(BaseModel):
    host: str
    port: int = 8088
    username: str
    password: Optional[str] = None
    scheme: str = "http"
    ssl_verify: bool = True  # Set to False for self-signed certs


class AriExtensionStatusResponse(BaseModel):
    success: bool
    source: str = "unknown"  # device_state | endpoint | error
    status: str = "unknown"  # available | busy | unknown
    state: str = ""
    device_state_id: str = ""
    endpoint_tech: str = ""
    endpoint_resource: str = ""
    error: str = ""


_ALLOWED_ARI_TECHS = {"PJSIP", "SIP", "IAX2", "DAHDI", "LOCAL"}


def _normalize_ari_tech(value: str) -> str:
    tech = (value or "").strip().upper()
    if not tech or tech == "AUTO":
        return ""
    if tech not in _ALLOWED_ARI_TECHS:
        return ""
    return tech


def _ari_env_settings() -> dict:
    """
    Resolve ARI connection settings.

    Prefer the on-disk `.env` file (always up-to-date after wizard/UI saves)
    so the admin_ui never needs a container recreate just to pick up new ARI
    credentials.  Fall back to container environment variables for anything
    not yet written to `.env`.
    """
    host = (_dotenv_value("ASTERISK_HOST") or os.environ.get("ASTERISK_HOST") or "127.0.0.1").strip()
    scheme = (_dotenv_value("ASTERISK_ARI_SCHEME") or os.environ.get("ASTERISK_ARI_SCHEME") or "http").strip()
    port_raw = (_dotenv_value("ASTERISK_ARI_PORT") or os.environ.get("ASTERISK_ARI_PORT") or "8088").strip()
    user = (
        _dotenv_value("ASTERISK_ARI_USERNAME")
        or _dotenv_value("ARI_USERNAME")
        or os.environ.get("ASTERISK_ARI_USERNAME")
        or os.environ.get("ARI_USERNAME")
        or ""
    ).strip()
    password = (
        _dotenv_value("ASTERISK_ARI_PASSWORD")
        or _dotenv_value("ARI_PASSWORD")
        or os.environ.get("ASTERISK_ARI_PASSWORD")
        or os.environ.get("ARI_PASSWORD")
        or ""
    ).strip()
    ssl_verify_raw = (_dotenv_value("ASTERISK_ARI_SSL_VERIFY") or os.environ.get("ASTERISK_ARI_SSL_VERIFY") or "true").strip().lower()
    ssl_verify = ssl_verify_raw not in ("0", "false", "no", "off")
    try:
        port = int(port_raw)
    except Exception:
        port = 8088

    return {
        "host": host,
        "scheme": scheme,
        "port": port,
        "username": user,
        "password": password,
        "ssl_verify": ssl_verify,
    }


def _extract_device_state_id(dial_string: str, device_state_tech: str, extension_key: str) -> str:
    s = (dial_string or "").strip()
    if s:
        m = re.search(r"(?i)\b(PJSIP|SIP|IAX2|DAHDI|LOCAL)\s*/\s*(\d+)\b", s)
        if m:
            tech = str(m.group(1)).upper()
            num = str(m.group(2))
            return f"{tech}/{num}"
    tech = _normalize_ari_tech(device_state_tech)
    key = (extension_key or "").strip()
    if tech and key.isdigit():
        return f"{tech}/{key}"
    return ""


def _extract_endpoint(dial_string: str, device_state_tech: str, extension_key: str) -> tuple[str, str]:
    s = (dial_string or "").strip()
    if s:
        m = re.search(r"(?i)\b(PJSIP|SIP|IAX2|DAHDI|LOCAL)\s*/\s*(\d+)\b", s)
        if m:
            tech = str(m.group(1)).upper()
            num = str(m.group(2))
            return (tech, num)
    tech = _normalize_ari_tech(device_state_tech)
    key = (extension_key or "").strip()
    if tech and key.isdigit():
        return (tech, key)
    return ("", "")


def _classify_device_state(state: str) -> str:
    s = (state or "").strip().upper()
    if s in ("NOT_INUSE",):
        return "available"
    if s in ("INUSE", "BUSY", "RINGING", "RINGINUSE", "ONHOLD"):
        return "busy"
    if not s:
        return "unknown"
    if s in ("UNAVAILABLE", "UNKNOWN", "INVALID"):
        return "unknown"
    # Be conservative for unrecognized states.
    return "unknown"


@router.post("/test-ari")
async def test_ari_connection(request: AriTestRequest):
    """Test connection to Asterisk ARI endpoint"""
    import httpx
    
    password = request.password
    if password is None:
        from dotenv import dotenv_values
        from services.saved_ari import saved_ari_password
        from settings import ENV_PATH

        password = saved_ari_password(
            dotenv_values(ENV_PATH), host=request.host, port=request.port, scheme=request.scheme,
            username=request.username, ssl_verify=request.ssl_verify,
        )
    try:
        from services.admin_destinations import ari_base, service_get, ProviderValidationError

        response = await service_get(
            ari_base(request.host, request.port, request.scheme), "/ari/asterisk/info",
            auth=(request.username, password), timeout=10.0,
            verify=request.ssl_verify if request.scheme == "https" else True,
        )
        if response.status_code == 200:
            data = response.json()
            return {
                "success": True,
                "message": "Successfully connected to Asterisk ARI",
                "asterisk_version": data.get("system", {}).get("version", "Unknown"),
                "build": data.get("build", {})
            }
        elif response.status_code == 401:
            return {
                "success": False,
                "error": "Authentication failed - check username and password"
            }
        elif response.status_code == 403:
            return {
                "success": False,
                "error": "Access forbidden - check ARI user permissions"
            }
        else:
            return {
                "success": False,
                "error": f"Unexpected response: HTTP {response.status_code}"
            }
    except ProviderValidationError:
        return {"success": False, "error": "Check the service hostname, port and scheme. Public endpoints require verified HTTPS."}
    except httpx.ConnectError as e:
        logger.debug("ARI connection error", exc_info=True)
        error_str = str(e).lower()
        # Check for SSL-specific errors
        if "ssl" in error_str or "certificate" in error_str:
            return {
                "success": False,
                "error": "SSL certificate error - try disabling 'Verify SSL Certificate' for self-signed certs."
            }
        return {
            "success": False,
            "error": f"Connection refused - is Asterisk running at {request.host}:{request.port}?"
        }
    except httpx.ConnectTimeout:
        return {
            "success": False,
            "error": f"Connection timeout - check if {request.host}:{request.port} is reachable"
        }
    except Exception as e:
        logger.debug("ARI connection failed", exc_info=True)
        error_str = str(e).lower()
        # Check for SSL-specific errors in generic exceptions
        if "ssl" in error_str or "certificate" in error_str or "verify" in error_str:
            return {
                "success": False,
                "error": "SSL certificate verification failed - uncheck 'Verify SSL Certificate' for self-signed certs or hostname mismatches."
            }
        return {
            "success": False,
            "error": "Connection failed - check host/port/scheme and credentials."
        }


@router.get("/ari/endpoints")
async def ari_endpoint_discovery():
    """Read-only candidates from the configured ARI server; never alters calls."""
    from services.ari_endpoint_discovery import discover_endpoints

    connection_settings = await asyncio.to_thread(_ari_env_settings)
    return await discover_endpoints(connection_settings)


@router.get("/ari/extension-status", response_model=AriExtensionStatusResponse)
async def ari_extension_status(key: str = "", device_state_tech: str = "auto", dial_string: str = ""):
    """
    Low-complexity helper for the Admin UI:
    check the current ARI device state (preferred) or endpoint state (fallback)
    for a configured internal extension.
    """
    import httpx
    extension_key = (key or "").strip()
    settings = _ari_env_settings()
    if not settings.get("username") or not settings.get("password"):
        return AriExtensionStatusResponse(success=False, source="error", status="unknown", error="Missing ARI credentials in environment (.env).")

    device_state_id = _extract_device_state_id(dial_string, device_state_tech, extension_key)
    endpoint_tech, endpoint_resource = _extract_endpoint(dial_string, device_state_tech, extension_key)

    if not device_state_id and not (endpoint_tech and endpoint_resource):
        return AriExtensionStatusResponse(
            success=False,
            source="error",
            status="unknown",
            error="Unable to derive device state id from dial string or tech/key.",
        )

    verify = settings["ssl_verify"] if settings["scheme"] == "https" else True
    base = f"{settings['scheme']}://{settings['host']}:{settings['port']}/ari"

    async with httpx.AsyncClient(timeout=8.0, verify=verify) as client:
        if device_state_id:
            try:
                # Keep URL constant to avoid request-derived path construction.
                resp = await client.get(f"{base}/deviceStates", auth=(settings["username"], settings["password"]))
                if resp.status_code == 200:
                    data = resp.json() or []
                    if isinstance(data, list):
                        match = next(
                            (
                                item
                                for item in data
                                if str((item or {}).get("name") or "") == device_state_id
                            ),
                            None,
                        )
                        if isinstance(match, dict):
                            state = str(match.get("state") or "")
                            return AriExtensionStatusResponse(
                                success=True,
                                source="device_state",
                                status=_classify_device_state(state),
                                state=state,
                                device_state_id=device_state_id,
                                endpoint_tech=endpoint_tech,
                                endpoint_resource=endpoint_resource,
                            )
            except Exception:
                logger.debug("ARI device state query failed", exc_info=True)

        if endpoint_tech and endpoint_resource:
            try:
                # Keep URL constant to avoid request-derived path construction.
                resp = await client.get(f"{base}/endpoints", auth=(settings["username"], settings["password"]))
                if resp.status_code == 200:
                    data = resp.json() or []
                    if isinstance(data, list):
                        match = next(
                            (
                                item
                                for item in data
                                if str((item or {}).get("technology") or "").upper() == endpoint_tech
                                and str((item or {}).get("resource") or "") == endpoint_resource
                            ),
                            None,
                        )
                        if isinstance(match, dict):
                            state = str(match.get("state") or "")
                            # Endpoint state is not "availability"; be conservative.
                            status = "unknown"
                            if state.strip().lower() in ("online", "reachable", "registered"):
                                status = "available"
                            return AriExtensionStatusResponse(
                                success=True,
                                source="endpoint",
                                status=status,
                                state=state,
                                device_state_id=device_state_id,
                                endpoint_tech=endpoint_tech,
                                endpoint_resource=endpoint_resource,
                            )
            except Exception:
                logger.debug("ARI endpoint query failed", exc_info=True)

    return AriExtensionStatusResponse(
        success=False,
        source="error",
        status="unknown",
        device_state_id=device_state_id,
        endpoint_tech=endpoint_tech,
        endpoint_resource=endpoint_resource,
        error="Unable to retrieve device state or endpoint state from ARI.",
    )


# =============================================================================
# Updates API (UI-driven agent update)
# =============================================================================

_UPDATER_IMAGE_REPO = "asterisk-ai-voice-agent-updater"
_UPDATER_IMAGE_LOCK = None
_UPDATE_JOB_LOCK = threading.Lock()
_UPDATES_STATUS_CACHE: dict = {"checked_at": 0.0, "data": None, "checked_remote": False}
_UPDATES_STATUS_CACHE_TTL_SEC = 600  # 10 minutes
_UPDATES_STATUS_CACHE_LOCK = None
_UPDATE_RUNNING_STATUSES = {"starting", "running"}
_UPDATE_TERMINAL_STATUSES = {"success", "failed", "validation_failed", "cancelled"}
_UPDATE_STALE_AFTER_SEC = 60 * 60


def _updater_remote_image_repo() -> str:
    """
    Return the remote registry/repo for the updater image.

    Default matches our GHCR naming convention for other published images.
    """
    explicit = (os.getenv("AAVA_UPDATER_IMAGE_REMOTE") or "").strip()
    if explicit:
        return explicit
    owner = (os.getenv("AAVA_GHCR_OWNER") or "hkjarral").strip().lower()
    return f"ghcr.io/{owner}/{_UPDATER_IMAGE_REPO}"


def _updater_lock():
    global _UPDATER_IMAGE_LOCK
    if _UPDATER_IMAGE_LOCK is None:
        import threading
        _UPDATER_IMAGE_LOCK = threading.Lock()
    return _UPDATER_IMAGE_LOCK


def _update_job_lock():
    return _UPDATE_JOB_LOCK


def _updates_status_cache_lock():
    global _UPDATES_STATUS_CACHE_LOCK
    if _UPDATES_STATUS_CACHE_LOCK is None:
        import threading
        _UPDATES_STATUS_CACHE_LOCK = threading.Lock()
    return _UPDATES_STATUS_CACHE_LOCK


_CLI_INSTALL_PATH_RE = re.compile(r"^/[A-Za-z0-9._+@=-]+(?:/[A-Za-z0-9._+@=-]+)*$")


def _validate_cli_install_path(path: Optional[str]) -> Optional[str]:
    p = (path or "").strip()
    if not p:
        return None
    if "\x00" in p or not _CLI_INSTALL_PATH_RE.fullmatch(p):
        raise HTTPException(
            status_code=400,
            detail="Invalid CLI install path. Use an absolute path with simple path characters only.",
        )
    if "/../" in p or p.endswith("/..") or "/./" in p or p.endswith("/."):
        raise HTTPException(status_code=400, detail="Invalid CLI install path")
    return p


def _validate_update_local_changes(value: Optional[str]) -> str:
    mode = (value or "ask").strip().lower()
    if mode not in {"ask", "retain", "overwrite", "abort"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid local changes policy. Use ask, retain, overwrite, or abort.",
        )
    return mode


def _updates_jobs_dir() -> str:
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    return os.path.join(project_root, ".agent", "updates", "jobs")


def _updates_dir() -> str:
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    return os.path.join(project_root, ".agent", "updates")


def _updater_image_status_path() -> str:
    return os.path.join(_updates_dir(), "updater-image-status.json")


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_updater_image_status(
    *,
    status: str,
    phase: str,
    image: str,
    message: str,
    detail_tail: Optional[list[str]] = None,
    started_at: Optional[str] = None,
    finished_at: Optional[str] = None,
) -> None:
    try:
        import json

        path = _updater_image_status_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        existing: dict = {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    existing = json.load(f) or {}
            except Exception:
                existing = {}
        payload = {
            **existing,
            "status": status,
            "phase": phase,
            "image": image,
            "message": message,
            "updated_at": _now_iso(),
        }
        if started_at is not None:
            payload["started_at"] = started_at
        elif not payload.get("started_at") or status == "running":
            payload["started_at"] = existing.get("started_at") or _now_iso()
        if finished_at is not None:
            payload["finished_at"] = finished_at
        elif status in {"success", "error"}:
            payload["finished_at"] = _now_iso()
        if detail_tail is not None:
            payload["detail_tail"] = detail_tail[-40:]
        import threading
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except Exception:
        logger.debug("Failed to write updater image status", exc_info=True)


def _read_updater_image_status() -> dict:
    import json

    path = _updater_image_status_path()
    if not os.path.exists(path):
        return {"status": "idle", "phase": "idle", "message": "Updater image has not been prepared yet"}
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f) or {}
    except Exception:
        return {"status": "unknown", "phase": "unknown", "message": "Updater image status is unavailable"}
    payload.setdefault("status", "unknown")
    payload.setdefault("phase", "unknown")
    payload.setdefault("message", "")
    if payload.get("status") == "running":
        try:
            if time.time() - os.path.getmtime(path) > _UPDATE_STALE_AFTER_SEC:
                payload["status"] = "error"
                payload["phase"] = "stale"
                payload["message"] = "Updater image preparation appears stale"
                payload.setdefault("finished_at", _now_iso())
        except Exception:
            pass
    return payload


def _parse_update_dt(s: Optional[str]):
    if not s:
        return None
    try:
        from datetime import datetime

        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def _is_update_job_stale(job: dict, *, state_path: Optional[str] = None, log_path: Optional[str] = None) -> bool:
    status = str((job or {}).get("status") or "").lower()
    if status not in _UPDATE_RUNNING_STATUSES:
        return False

    candidates: list[float] = []
    try:
        st = _parse_update_dt(job.get("heartbeat_at") or job.get("started_at"))
        if st is not None:
            candidates.append(st.timestamp())
    except Exception:
        pass
    for p in (log_path, state_path):
        if p:
            try:
                if os.path.exists(p):
                    candidates.append(os.path.getmtime(p))
            except Exception:
                pass
    if not candidates:
        return False
    return (time.time() - max(candidates)) > _UPDATE_STALE_AFTER_SEC


def _read_update_job(job_id: str) -> tuple[dict, str, str]:
    jobs_dir = _updates_jobs_dir()
    state_path = os.path.join(jobs_dir, f"{job_id}.json")
    log_path = os.path.join(jobs_dir, f"{job_id}.log")

    import json

    job: dict
    if os.path.exists(state_path):
        try:
            import stat
            metadata = os.lstat(state_path)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1024 * 1024:
                raise ValueError("Unsupported update record")
            with open(state_path, "rb") as f:
                raw = f.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("Oversized update record")
            job = json.loads(raw)
            if (not isinstance(job, dict) or job.get("job_id", job_id) != job_id
                    or not isinstance(job.get("status"), str) or not job["status"]):
                raise ValueError("Unrecognized update record")
            # Reject non-JSON numbers and invalid Unicode before either hashing
            # or serializing the public projection.
            json.dumps(job, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except Exception:
            job = {"job_id": job_id, "status": "unknown", "record_unavailable": True,
                   "recovery_guide": "UPGRADE_7_7_6.md#unreadable-update-record"}
    else:
        job = {"job_id": job_id, "status": "running"}
    job.setdefault("job_id", job_id)
    job["control_version"] = update_job_control.state_hash(job)
    # Runner evidence is a current server observation, never saved authority.
    job.pop("runner_reconciliation", None)
    job["recorded_status"] = job.get("status")

    if _is_update_job_stale(job, state_path=state_path, log_path=log_path):
        job = {
            **job,
            "status": "stale",
            "stale": True,
            "failure_reason": "job heartbeat/log output stopped before completion",
        }
    return job, state_path, log_path


def _unfinished_update_message(job: dict) -> str:
    return (
        f"Update job {job.get('job_id') or 'unknown'} has not finished. "
        "1. Open System → Updates → Recent Runs and follow that job. "
        "2. If it stopped making progress, choose Cancel this update and allow rollback. "
        "AVA checks that the updater has stopped. A job still marked Starting needs 10 quiet minutes first."
    )
def _needs_update_reconciliation(job: dict, explicit: bool) -> bool:
    status = str(job.get("recorded_status") or job.get("status") or "unknown").lower()
    if job.get("record_unavailable") or status in _UPDATE_TERMINAL_STATUSES:
        return False
    if explicit or status == "starting":
        return True
    if status == "running":
        heartbeat = _parse_update_dt(job.get("heartbeat_at"))
        try:
            age = time.time() - heartbeat.timestamp()
            return heartbeat.tzinfo is None or not 0 <= age <= 30
        except (AttributeError, ValueError, OverflowError, OSError):
            return True
    return False


def _find_active_update_job() -> Optional[dict]:
    import glob

    jobs_dir = _updates_jobs_dir()
    if not os.path.isdir(jobs_dir):
        return None

    for state_path in sorted(glob.glob(os.path.join(jobs_dir, "*.json")), key=os.path.getmtime, reverse=True):
        job_id = os.path.splitext(os.path.basename(state_path))[0]
        job, _state, log_path = _read_update_job(job_id)
        if str(job.get("recorded_status") or job.get("status") or "unknown").lower() not in _UPDATE_TERMINAL_STATUSES:
            return job
    return None


# Allow an optional registry host with port prefix (e.g. "registry.example.com:5000/...").
_DOCKER_IMAGE_REF_RE = re.compile(
    r"^(?:[a-z0-9]+(?:[._-][a-z0-9]+)*:[0-9]+/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
    r"(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9][A-Za-z0-9._-]{0,127})?$"
)


def _validate_docker_image_ref(ref: str) -> str:
    r = (ref or "").strip()
    if not r or r.startswith("-") or any(c.isspace() for c in r) or "\x00" in r:
        raise ValueError("invalid docker image ref")
    if not _DOCKER_IMAGE_REF_RE.fullmatch(r):
        raise ValueError("invalid docker image ref")
    return r


def _run_docker(args: list[str], *, cwd: Optional[str] = None, timeout_sec: int = 60) -> tuple[int, str]:
    """
    Run Docker CLI and return (exit_code, combined_output).
    """
    if not args or any((not isinstance(a, str) or a == "" or "\x00" in a or any(c.isspace() for c in a)) for a in args):
        raise ValueError("invalid docker args")
    try:
        proc = subprocess.run(
            ["docker", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env=os.environ.copy(),
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return int(proc.returncode), out
    except subprocess.TimeoutExpired as e:
        out = (getattr(e, "stdout", "") or "") + (getattr(e, "stderr", "") or "")
        return 124, out or "timeout"
    except Exception as e:
        return 1, str(e)


def _run_docker_with_updater_status(
    args: list[str],
    *,
    cwd: Optional[str] = None,
    timeout_sec: int = 60,
    image: str,
    phase: str,
    message: str,
) -> tuple[int, str]:
    """
    Run Docker CLI while persisting a small progress/tail file for the Updates UI.
    """
    if not args or any((not isinstance(a, str) or a == "" or "\x00" in a or any(c.isspace() for c in a)) for a in args):
        raise ValueError("invalid docker args")

    import selectors

    started = _now_iso()
    tail: list[str] = []
    _write_updater_image_status(
        status="running",
        phase=phase,
        image=image,
        message=message,
        detail_tail=tail,
        started_at=started,
    )
    try:
        command = ["docker", *args]
        if args[0] == "build":
            from pathlib import Path
            runner = Path("/usr/local/bin/aava-compose-build")
            if not runner.is_file():  # backend development outside its image
                runner = Path(__file__).resolve().parents[3] / "cli/internal/buildpolicy/compose-build.sh"
            command = ["bash", str(runner), "--docker-build", *args[1:]]
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=os.environ.copy(),
            start_new_session=True,
        )
    except Exception as e:
        _write_updater_image_status(
            status="error",
            phase=phase,
            image=image,
            message=f"{message} failed to start",
            detail_tail=[str(e)],
            started_at=started,
            finished_at=_now_iso(),
        )
        return 1, str(e)

    sel = selectors.DefaultSelector()
    if proc.stdout is not None:
        sel.register(proc.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout_sec if timeout_sec else None

    def _append(text: str) -> None:
        for line in text.splitlines():
            if line:
                tail.append(line[-500:])
        del tail[:-40]

    try:
        while True:
            if deadline is not None and time.monotonic() > deadline:
                # The shared runner owns Docker subprocesses; cancel the whole
                # process group so a timed-out build cannot continue in the background.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                rest = ""
                try:
                    rest, _ = proc.communicate(timeout=5)
                except Exception:
                    pass
                _append(rest or "timeout")
                out = "\n".join(tail)
                _write_updater_image_status(
                    status="error",
                    phase=phase,
                    image=image,
                    message=f"{message} timed out",
                    detail_tail=tail,
                    started_at=started,
                    finished_at=_now_iso(),
                )
                return 124, out or "timeout"

            events = sel.select(timeout=0.5)
            for key, _mask in events:
                line = key.fileobj.readline()
                if line:
                    _append(line)
                    _write_updater_image_status(
                        status="running",
                        phase=phase,
                        image=image,
                        message=message,
                        detail_tail=tail,
                        started_at=started,
                    )

            if proc.poll() is not None:
                if proc.stdout is not None:
                    try:
                        _append(proc.stdout.read() or "")
                    except Exception:
                        pass
                break
    finally:
        try:
            sel.close()
        except Exception:
            pass

    code = int(proc.returncode or 0)
    out = "\n".join(tail)
    _write_updater_image_status(
        status="success" if code == 0 else "error",
        phase=phase,
        image=image,
        message=f"{message} complete" if code == 0 else f"{message} failed",
        detail_tail=tail,
        started_at=started,
        finished_at=_now_iso(),
    )
    return code, out


def _is_semver_tag(ref: str) -> bool:
    r = (ref or "").strip()
    if not r:
        return False
    if r.startswith("v"):
        r = r[1:]
    return bool(re.match(r"^[0-9]+\.[0-9]+\.[0-9]+$", r))


def _updater_prefer_pull_ref_for_update_target(ref: str) -> Optional[str]:
    """
    Return a remote updater-image tag only when the update target is a published release.

    Branch/main/custom update paths must build the updater from the checked-out source so
    UI-driven tests exercise updater/CLI changes that are part of the branch under review.
    """
    r = (ref or "").strip()
    if _is_semver_tag(r):
        return r
    return None


def _updater_pull_tags_for_ref(ref: str) -> list[str]:
    """
    Return candidate remote tags for pulling a prebuilt updater image.

    Release workflows publish both vX.Y.Z and X.Y.Z tags; try both plus latest.
    """
    r = (ref or "").strip()
    if not r:
        return ["latest"]
    # For non-version selectors, don't try to synthesize `v<ref>` variants.
    if r in {"latest", "main"}:
        return [r]

    tags: list[str] = [r]
    if _is_semver_tag(r):
        if r.startswith("v"):
            tags.append(r[1:])
        else:
            tags.append("v" + r)
    tags.append("latest")
    # preserve order while de-duping
    seen = set()
    uniq: list[str] = []
    for t in tags:
        if not t or t in seen:
            continue
        seen.add(t)
        uniq.append(t)
    return uniq


def _project_host_root_from_admin_ui_container() -> str:
    """
    Resolve the host path that backs /app/project in the admin_ui container.

    We need a host path because Docker binds are evaluated by the daemon on the host,
    not from inside this container.
    """
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    # Prefer a stable container name. Our compose file uses `container_name: admin_ui`.
    # HOSTNAME can be the host's hostname in some deployments, so it's not reliable.
    explicit_name = (os.getenv("AAVA_ADMIN_UI_CONTAINER_NAME") or "").strip()
    candidates = [c for c in [explicit_name, "admin_ui", (os.getenv("HOSTNAME") or "").strip()] if c]

    try:
        client = docker.from_env()

        c = None
        last_err = None
        for ident in candidates:
            try:
                c = client.containers.get(ident)
                break
            except Exception as e:
                last_err = e
                continue
        if c is None:
            raise last_err or RuntimeError("container lookup failed")

        mounts = c.attrs.get("Mounts", []) or []
        for m in mounts:
            if m.get("Destination") == project_root and m.get("Type") == "bind":
                src = (m.get("Source") or "").strip()
                if src:
                    return src
        raise HTTPException(status_code=500, detail=f"Cannot resolve host mount backing {project_root}")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to resolve project host root: %s", e)
        raise HTTPException(status_code=500, detail="Failed to resolve project host root")


def _docker_sock_host_path_from_admin_ui_container() -> str:
    """
    Resolve the host path that backs /var/run/docker.sock in the admin_ui container.

    Some deployments mount a non-standard Docker socket path (via DOCKER_SOCK in `.env`).
    When starting updater containers, we must mount the *host* socket path.
    """
    explicit_name = (os.getenv("AAVA_ADMIN_UI_CONTAINER_NAME") or "").strip()
    candidates = [c for c in [explicit_name, "admin_ui", (os.getenv("HOSTNAME") or "").strip()] if c]

    try:
        client = docker.from_env()

        c = None
        last_err = None
        for ident in candidates:
            try:
                c = client.containers.get(ident)
                break
            except Exception as e:
                last_err = e
                continue
        if c is None:
            raise last_err or RuntimeError("container lookup failed")

        mounts = c.attrs.get("Mounts", []) or []
        for m in mounts:
            if m.get("Destination") == "/var/run/docker.sock" and m.get("Type") == "bind":
                src = (m.get("Source") or "").strip()
                if src:
                    return src
    except Exception:
        # Fall back to the default path; most hosts use /var/run/docker.sock (or a symlink).
        pass

    return "/var/run/docker.sock"


def _ensure_updater_image(host_project_root: str) -> None:
    """
    Ensure the updater image exists locally; build it on-demand from the project checkout.
    """
    raise RuntimeError("_ensure_updater_image requires a tag; use _ensure_updater_image_for_sha")


def _current_project_head_sha() -> Optional[str]:
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    try:
        # Prefer git when available, but fall back to reading `.git/HEAD` directly because
        # the admin_ui container may not include the git binary.
        import shutil
        if shutil.which("git"):
            proc = subprocess.run(
                ["git", "-c", f"safe.directory={project_root}", "-C", project_root, "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=1.5,
                # The current checkout identity cannot come from an unrelated
                # Git directory/index/config supplied by the process environment.
                env={**{k:v for k,v in os.environ.items() if not k.startswith("GIT_")},
                     "GIT_OPTIONAL_LOCKS":"0", "GIT_CONFIG_NOSYSTEM":"1", "GIT_CONFIG_GLOBAL":os.devnull},
            )
            if proc.returncode == 0:
                sha = (proc.stdout or "").strip()
                if sha:
                    return sha

        def _read_text(path: str) -> Optional[str]:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
            except Exception:
                return None

        def _resolve_gitdir(root: str) -> Optional[str]:
            git_path = os.path.join(root, ".git")
            if os.path.isdir(git_path):
                return git_path
            if os.path.isfile(git_path):
                # Worktree/submodule style: `.git` file contains `gitdir: <path>`
                raw = _read_text(git_path) or ""
                raw = raw.strip()
                if raw.startswith("gitdir:"):
                    gd = raw.split(":", 1)[1].strip()
                    if not gd:
                        return None
                    if not os.path.isabs(gd):
                        gd = os.path.normpath(os.path.join(root, gd))
                    return gd
            return None

        def _read_packed_ref(gitdir: str, ref: str) -> Optional[str]:
            import os
            packed = _read_text(os.path.join(gitdir, "packed-refs"))
            if not packed:
                return None
            for line in packed.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("^"):
                    continue
                parts = line.split()
                if len(parts) != 2:
                    continue
                sha, name = parts
                if name == ref:
                    return sha
            return None

        gitdir = _resolve_gitdir(project_root)
        if not gitdir:
            return None

        head = (_read_text(f"{gitdir}/HEAD") or "").strip()
        if not head:
            return None
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            if not ref:
                return None
            ref_path = os.path.join(gitdir, ref)
            sha = (_read_text(ref_path) or "").strip()
            if sha:
                return sha
            return _read_packed_ref(gitdir, ref)
        return head
    except Exception:
        pass
    return None


def _updater_image_tag_for_sha(sha: Optional[str]) -> str:
    if not sha:
        return f"{_UPDATER_IMAGE_REPO}:latest"
    return f"{_UPDATER_IMAGE_REPO}:sha-{sha[:12]}"


def _git_available() -> bool:
    return bool(shutil.which("git"))


def _resolve_update_ref_sha(ref: str) -> Optional[str]:
    """
    Resolve an update target ref to a commit SHA in the mounted project checkout.

    Branch/main updater images must be built from the target ref, not from the currently
    deployed checkout. This helper keeps that path best-effort but deterministic.
    """
    r = (ref or "").strip()
    if not r or not _git_available():
        return None
    build_root = os.getenv("PROJECT_ROOT", "/app/project")
    safe_dir = f"safe.directory={build_root}"

    fetch_specs = []
    if not _is_semver_tag(r):
        fetch_specs.append(f"refs/heads/{r}:refs/remotes/origin/{r}")
    fetch_specs.append(r)
    for spec in fetch_specs:
        try:
            proc = subprocess.run(
                ["git", "-c", safe_dir, "-C", build_root, "fetch", "-q", "origin", spec],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode == 0:
                break
        except Exception:
            continue

    candidates = [
        f"refs/remotes/origin/{r}",
        f"origin/{r}",
        f"refs/heads/{r}",
        r,
        "FETCH_HEAD",
    ]
    for candidate in candidates:
        try:
            proc = subprocess.run(
                ["git", "-c", safe_dir, "-C", build_root, "rev-parse", "--verify", f"{candidate}^{{commit}}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            continue
        if proc.returncode == 0:
            sha = (proc.stdout or "").strip()
            if re.fullmatch(r"[0-9a-fA-F]{40}", sha):
                return sha.lower()
    return None


def _materialize_git_archive_context(build_root: str, ref: str, sha: str) -> str:
    import tarfile
    import tempfile

    contexts_root = os.path.join(build_root, ".agent", "updates", "build-contexts")
    os.makedirs(contexts_root, exist_ok=True)
    context_dir = tempfile.mkdtemp(prefix=f"updater-{sha[:12]}-", dir=contexts_root)
    archive_path = os.path.join(context_dir, ".source.tar")
    safe_dir = f"safe.directory={build_root}"
    try:
        with open(archive_path, "wb") as f:
            subprocess.run(
                ["git", "-c", safe_dir, "-C", build_root, "archive", "--format=tar", sha],
                stdout=f,
                stderr=subprocess.PIPE,
                text=False,
                timeout=90,
                check=True,
            )
        root_abs = os.path.abspath(context_dir)
        with tarfile.open(archive_path, "r") as tar:
            for member in tar.getmembers():
                member_name = os.path.normpath(member.name)
                if (
                    member_name in ("", ".")
                    or os.path.isabs(member.name)
                    or member_name == ".."
                    or member_name.startswith(f"..{os.sep}")
                ):
                    raise RuntimeError(f"unsafe path in git archive for {ref}")
                target = os.path.abspath(os.path.join(context_dir, member_name))
                if target != root_abs and not target.startswith(root_abs + os.sep):
                    raise RuntimeError(f"unsafe path in git archive for {ref}")

                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                    continue
                if member.isfile():
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    src = tar.extractfile(member)
                    if src is None:
                        raise RuntimeError(f"invalid file in git archive for {ref}")
                    with src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(target, member.mode & 0o777)
                    continue
                if member.issym():
                    link_target = member.linkname or ""
                    link_abs = os.path.abspath(os.path.join(os.path.dirname(target), link_target))
                    if os.path.isabs(link_target) or (
                        link_abs != root_abs and not link_abs.startswith(root_abs + os.sep)
                    ):
                        raise RuntimeError(f"unsafe symlink in git archive for {ref}")
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    os.symlink(link_target, target)
                    continue
                raise RuntimeError(f"unsupported entry in git archive for {ref}")
        os.remove(archive_path)
        return context_dir
    except Exception:
        shutil.rmtree(context_dir, ignore_errors=True)
        raise


def _ensure_updater_image_for_sha(
    host_project_root: str,
    tag: str,
    *,
    require_local_source: bool = False,
    source_ref: Optional[str] = None,
    source_sha: Optional[str] = None,
) -> str:
    lock = _updater_lock()
    with lock:
        try:
            # `host_project_root` is used for bind mounts when *running* updater containers, but for
            # building the updater image we must use a path that exists inside this container.
            if not host_project_root:
                raise HTTPException(
                    status_code=500,
                    detail=f"Invalid project root for updater build: {host_project_root!r}",
                )

            client = docker.from_env()
            try:
                image = client.images.get(tag)
                labels = getattr(image, "labels", None) or {}
                if not require_local_source or (
                    labels.get("aava.updater.source") in {"local", "ref"}
                    and (not source_sha or labels.get("aava.updater.sha") == source_sha)
                ):
                    _write_updater_image_status(
                        status="success",
                        phase="cached",
                        image=tag,
                        message="Updater image is already available",
                        detail_tail=[],
                        finished_at=_now_iso(),
                    )
                    return tag
            except Exception:
                pass

            # Updates measure resources at API admission, before any helper pull/build.
            # This builder also serves restarts and Local AI rebuilds, whose supported
            # hosts must not inherit the Web update-only Docker/storage requirements.
            build_root = os.getenv("PROJECT_ROOT", "/app/project")
            build_context = build_root
            cleanup_context: Optional[str] = None
            source_label = "local"
            if source_ref:
                if not source_sha:
                    raise HTTPException(status_code=500, detail=f"Failed to resolve updater source ref: {source_ref}")
                build_context = _materialize_git_archive_context(build_root, source_ref, source_sha)
                cleanup_context = build_context
                source_label = "ref"
            # Avoid docker-py image build streaming decode issues by using Docker CLI.
            # Always use host networking to avoid restricted bridge DNS/egress environments.
            logger.info(
                "Building updater image: %s (context=%s, network=host)",
                _sanitize_for_log(tag),
                _sanitize_for_log(build_context),
            )
            safe_tag = _validate_docker_image_ref(tag)
            args = [
                "build",
                "--label",
                f"aava.updater.source={source_label}",
            ]
            # Version metadata and the built-in binary share the identical build ARG.
            # Resolve it from the actual build context, never the selected ref name.
            cli_version = "dev"
            try:
                with open(os.path.join(build_context, "admin_ui/backend/main.py"), "r", encoding="utf-8") as stream:
                    version_source = stream.read(256 * 1024 + 1)
                from services.upgrade_prep_gate import extract_source_version
                if len(version_source) <= 256 * 1024:
                    cli_version = extract_source_version(version_source) or "dev"
                    if cli_version == "dev":
                        with open(os.path.join(build_context, "src/__init__.py"), "r", encoding="utf-8") as stream:
                            version_metadata = stream.read(16384 + 1)
                        if len(version_metadata) <= 16384:
                            cli_version = extract_source_version(version_source, version_metadata) or "dev"
            except OSError:
                pass
            actual_source_sha = source_sha or _current_project_head_sha()
            args.extend(["--build-arg", f"AAVA_CLI_VERSION={cli_version}",
                         "--build-arg", f"AAVA_SOURCE_SHA={actual_source_sha or 'unknown'}"])
            if actual_source_sha:
                args.extend(["--label", f"aava.updater.sha={actual_source_sha}"])
            if source_ref:
                args.extend(["--label", f"aava.updater.ref={source_ref}", "--label", f"aava.updater.sha={source_sha}"])
            args.extend(["-f", "updater/Dockerfile", "-t", safe_tag, "."])
            try:
                code, out = _run_docker_with_updater_status(
                    args,
                    cwd=build_context,
                    timeout_sec=1800,
                    image=safe_tag,
                    phase="building",
                    message=f"Building updater image from {source_ref or 'local source'}",
                )
            finally:
                if cleanup_context:
                    shutil.rmtree(cleanup_context, ignore_errors=True)
            if code != 0:
                tail = "\n".join((out or "").splitlines()[-40:]).strip()
                hint = (
                    "Check the builder selected by BUILDX_BUILDER (default: default) with the same Docker identity. "
                    "FROM/registry metadata uses BuildKit daemon networking; RUN downloads use build-step networking. "
                    "Check DNS, proxy, registry credentials/rate limits and available disk space in the failing layer. "
                    "No Docker configuration was changed. Preserve existing daemon settings; schedule any required "
                    "daemon changes/restart with the operator. Retry the update after resolving connectivity."
                )
                if tail:
                    logger.error("Updater build failed (tail):\n%s", tail)
                    raise HTTPException(status_code=500, detail=f"Failed to build updater image:\n{tail}\n\n{hint}")
                raise HTTPException(status_code=500, detail=f"Failed to build updater image.\n\n{hint}")
            return safe_tag
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("Failed to build updater image")
            raise HTTPException(status_code=500, detail="Failed to build updater image") from e


def _ensure_updater_image_for_ref(
    host_project_root: str,
    local_tag: str,
    *,
    prefer_pull_ref: Optional[str],
    allow_build: bool,
    source_ref: Optional[str] = None,
    resolved_source_sha: Optional[str] = None,
) -> str:
    """
    Ensure the updater image exists locally under `local_tag`.

    For stable release tag updates, prefer pulling a published updater image from GHCR,
    and retag it to the local tag used by updater jobs.
    """
    client = docker.from_env()
    if not prefer_pull_ref:
        if allow_build:
            source_sha = resolved_source_sha or (_resolve_update_ref_sha(source_ref or "") if source_ref else None)
            tag = _updater_image_tag_for_sha(source_sha) if source_sha else local_tag
            return _ensure_updater_image_for_sha(
                host_project_root,
                tag,
                require_local_source=True,
                source_ref=source_ref,
                source_sha=source_sha,
            )
        try:
            client.images.get(local_tag)
            _write_updater_image_status(
                status="success",
                phase="cached",
                image=local_tag,
                message="Updater image is already available",
                detail_tail=[],
                finished_at=_now_iso(),
            )
            return local_tag
        except Exception:
            raise HTTPException(status_code=500, detail="Updater image missing and local build is disabled")

    # Best-effort: pull a published updater image (preferred for most installs).
    if prefer_pull_ref:
        try:
            client.images.get(local_tag)
            _write_updater_image_status(
                status="success",
                phase="cached",
                image=local_tag,
                message="Updater image is already available",
                detail_tail=[],
                finished_at=_now_iso(),
            )
            return local_tag
        except Exception:
            pass

        from services.update_preflight import check as check_update_preflight
        check_update_preflight(host_project_root)
        remote_repo = _updater_remote_image_repo()
        for t in _updater_pull_tags_for_ref(prefer_pull_ref):
            remote_ref = _validate_docker_image_ref(f"{remote_repo}:{t}")
            code, out = _run_docker_with_updater_status(
                ["pull", remote_ref],
                timeout_sec=900,
                image=remote_ref,
                phase="pulling",
                message=f"Downloading updater image {remote_ref}",
            )
            if code == 0:
                _write_updater_image_status(
                    status="running",
                    phase="tagging",
                    image=local_tag,
                    message=f"Tagging updater image {remote_ref}",
                    detail_tail=[],
                )
                tag_code, tag_out = _run_docker(["tag", remote_ref, _validate_docker_image_ref(local_tag)], timeout_sec=60)
                if tag_code != 0:
                    tail = "\n".join((tag_out or "").splitlines()[-20:]).strip()
                    _write_updater_image_status(
                        status="error",
                        phase="tagging",
                        image=local_tag,
                        message=f"Failed to tag updater image {remote_ref}",
                        detail_tail=[tail or "docker tag failed"],
                        finished_at=_now_iso(),
                    )
                    raise HTTPException(status_code=500, detail=f"Failed to tag updater image: {tail or 'docker tag failed'}")
                _write_updater_image_status(
                    status="success",
                    phase="ready",
                    image=local_tag,
                    message="Updater image is ready",
                    detail_tail=[],
                    finished_at=_now_iso(),
                )
                logger.info("Pulled updater image: %s -> %s", _sanitize_for_log(remote_ref), _sanitize_for_log(local_tag))
                return local_tag
            logger.warning(
                "Failed to pull updater image %s: %s",
                _sanitize_for_log(remote_ref),
                _sanitize_for_log((out or "").strip().splitlines()[-1:][0] if (out or "").strip().splitlines() else ""),
            )

    if not allow_build:
        raise HTTPException(status_code=500, detail="Updater image missing and local build is disabled")

    return _ensure_updater_image_for_sha(host_project_root, local_tag)


def _pin_retry_runner_image(tag: str) -> str:
    client = docker.from_env(timeout=10)
    try:
        image_id = client.images.get(tag).id
        if not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise HTTPException(409, "The retry runner image identity cannot be verified.")
        return image_id
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def _checkout_owner_command(command: str) -> str:
    """Run trusted Git commands as the observed owner, never repair the checkout.

    Custom ephemeral commands bypass run.sh. Mirror its owner drop using tools
    already in deployed helpers; only the container's HOME/ancestors are prepared.
    """
    body = shlex.quote("set -euo pipefail; " + command)
    return (
        "set -euo pipefail; "
        "case \"${PROJECT_ROOT:-}\" in /*) ;; *) echo 'ERR: unverified project path' >&2; exit 2;; esac; "
        "if [ ! -d \"$PROJECT_ROOT\" ] || [ -L \"$PROJECT_ROOT\" ]; then "
        "echo 'ERR: unverified project directory' >&2; exit 2; fi; "
        "owner=$(stat -c '%u:%g' -- \"$PROJECT_ROOT\" 2>/dev/null "
        "|| stat -f '%u:%g' -- \"$PROJECT_ROOT\"); "
        "[[ \"$owner\" =~ ^[0-9]+:[0-9]+$ ]] || { echo 'ERR: unverified project owner' >&2; exit 2; }; "
        "current=$(id -u):$(id -g); "
        "umask 0022; "
        "if [ \"$current\" = \"$owner\" ]; then "
        f"exec env GIT_OPTIONAL_LOCKS=0 bash --noprofile --norc -c {body}; fi; "
        "if [ \"${current%%:*}\" != 0 ]; then "
        "echo 'ERR: helper user differs from project owner' >&2; exit 2; fi; "
        "command -v gosu >/dev/null; "
        "home=$(mktemp -d /tmp/aava-git-home.XXXXXXXXXX); "
        "chmod 0700 \"$home\"; chown \"$owner\" \"$home\"; "
        "parent=$(dirname \"$PROJECT_ROOT\"); while [ \"$parent\" != / ]; do "
        "if [ -L \"$parent\" ]; then echo 'ERR: unverified project ancestor' >&2; exit 2; fi; "
        "if ! gosu \"$owner\" test -x \"$parent\"; then chmod a+x \"$parent\"; fi; "
        "parent=$(dirname \"$parent\"); done; "
        f"exec gosu \"$owner\" env HOME=\"$home\" GIT_OPTIONAL_LOCKS=0 bash --noprofile --norc -c {body}"
    )


def _run_updater_container(client, image: str, *, pinned=False, verify_identity=False, **kwargs):
    """A qualified immutable helper must never trigger the SDK's implicit pull fallback."""
    if pinned:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("Invalid pinned updater image")
        container = client.containers.create(image, **kwargs)
        if verify_identity and getattr(container, "attrs", {}).get("Image") != image:
            container.remove(force=False)
            raise HTTPException(409, "The created retry runner does not match its verified image; it was not started.")
        container.start()
        return container
    return client.containers.run(image, **kwargs)


def _release_tag_command(value):
    """Fixed release-object fetch/read; never a build, checkout or arbitrary ref."""
    keys = {'operation', 'tag', 'head_sha', 'target_sha'}
    if (not isinstance(value, dict) or set(value) != keys
            or value['operation'] not in ('compare', 'changelog')
            or not isinstance(value['tag'], str) or _parse_semver_tag(value['tag']) is None
            or any(not isinstance(value[key], str) or re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', value[key]) is None
                   for key in ('head_sha', 'target_sha'))):
        raise ValueError('Release comparison requires an exact stable tag and commit identities')
    tag = value['tag']
    body = (
        'unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_NAMESPACE GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS; '
        'cd "$PROJECT_ROOT"; '
        'git -c safe.directory="$PROJECT_ROOT" fetch -q origin '
        + shlex.quote('refs/tags/'+tag+':refs/tags/'+tag) + '; '
        + 'target='+shlex.quote(value['target_sha'])+'; '
        + 'fetched=$(git -c safe.directory="$PROJECT_ROOT" rev-parse --verify '
        + shlex.quote('refs/tags/'+tag+'^{commit}')+'); '
        + '[ "$fetched" = "$target" ] || { echo "Release tag changed while checking; refresh Updates" >&2; exit 2; }; '
    )
    if value['operation'] == 'compare':
        body += ('head='+shlex.quote(value['head_sha'])+'; '
            'git -c safe.directory="$PROJECT_ROOT" cat-file -e "$head^{commit}" >/dev/null 2>&1 || { echo unknown; exit 0; }; '
            'if [ "$head" = "$target" ]; then echo equal; exit 0; fi; '
            'git -c safe.directory="$PROJECT_ROOT" merge-base --is-ancestor "$head" "$target" >/dev/null 2>&1 && { echo behind; exit 0; }; '
            'git -c safe.directory="$PROJECT_ROOT" merge-base --is-ancestor "$target" "$head" >/dev/null 2>&1 && { echo ahead; exit 0; }; '
            'echo diverged; exit 0')
    else:
        body += ('git -c safe.directory="$PROJECT_ROOT" cat-file -e "$target:CHANGELOG.md" >/dev/null 2>&1 || exit 0; '
                 'git -c safe.directory="$PROJECT_ROOT" show "$target:CHANGELOG.md"')
    return _checkout_owner_command(body)


def _updater_transport_failure(error: Exception) -> str:
    """Retain only a remote authority from transport diagnostics, never credentials."""
    from urllib.parse import urlsplit
    hosts = []
    for token in str(error).split():
        try:
            parsed = urlsplit(token.strip("'\"(),"))
            if parsed.scheme in {"http", "https", "ws", "wss", "tcp", "unix"} and parsed.hostname:
                hosts.append(f"{parsed.scheme}://{parsed.hostname}")
        except ValueError:
            continue
    return type(error).__name__ + (" " + ", ".join(dict.fromkeys(hosts)) if hosts else "")


def _run_updater_ephemeral(
    host_project_root: str,
    *,
    env: dict,
    command: Optional[str] = None,
    timeout_sec: int = 30,
    capture_stderr: bool = True,
    prefer_pull_ref: Optional[str] = None,
    allow_build: bool = True,
    prepared_image: Optional[str] = None,
    require_local_image: bool = False,
    resolved_source_sha: Optional[str] = None,
    read_only_remote: bool = False,
    release_tag_read: Optional[dict] = None,
) -> tuple[int, str]:
    """
    Run the updater image as a short-lived container and return (exit_code, stdout/stderr).

    If command is provided, we override the default entrypoint with bash -lc <command>.
    """
    import uuid

    if require_local_image and (not prepared_image or not re.fullmatch(r"sha256:[0-9a-f]{64}", prepared_image)):
        raise HTTPException(409, "Retry requires its verified immutable local runner image.")
    if release_tag_read is not None:
        if command is not None or read_only_remote or (env or {}).get("AAVA_UPDATE_MODE"):
            raise ValueError("Release fetch cannot be combined with another operation")
        command = _release_tag_command(release_tag_read)
    remote_git = read_only_remote or release_tag_read is not None
    if prepared_image:
        tag = _validate_docker_image_ref(prepared_image)
    else:
        sha = _current_project_head_sha()
        tag = _updater_image_tag_for_sha(sha)
        source_ref = None if prefer_pull_ref else (env or {}).get("AAVA_UPDATE_REF")
        tag = _ensure_updater_image_for_ref(
            host_project_root,
            tag,
            prefer_pull_ref=prefer_pull_ref,
            allow_build=allow_build,
            source_ref=source_ref,
            resolved_source_sha=resolved_source_sha,
        )

    env = dict(env or {})
    env.setdefault("BUILDX_BUILDER", os.environ.get("BUILDX_BUILDER") or "default")
    client = docker.from_env(timeout=min(5, timeout_sec)) if remote_git else docker.from_env()
    name = f"aava-update-ephemeral-{uuid.uuid4().hex[:10]}"

    host_docker_sock = _docker_sock_host_path_from_admin_ui_container()
    volumes = {
        # IMPORTANT: mount the project at the same absolute path inside the container as on the host.
        # Docker Compose resolves relative bind mounts on the HOST filesystem, so if we mounted the repo
        # at a different in-container path (e.g. /app/project), compose would hand Docker non-existent
        # host paths like /app/project/src.
        host_project_root: {"bind": host_project_root, "mode": "rw"},
        host_docker_sock: {"bind": "/var/run/docker.sock", "mode": "rw"},
    }

    remote_options = {}
    if remote_git:
        # Discovery runs in the native Linux host network, where Admin already
        # runs. Neither scope needs a Docker socket. Only exact release-object
        # fetch/read operations can write Git metadata; discovery stays read-only.
        # Other ephemeral operations retain their existing networking and mounts.
        queries = {_checkout_owner_command('set -euo pipefail; cd "$PROJECT_ROOT"; git -c safe.directory="$PROJECT_ROOT" ls-remote ' + suffix)
                   for suffix in ('--heads origin', "--tags origin 'refs/tags/v*'")}
        if read_only_remote and (command not in queries or env.get("AAVA_UPDATE_MODE")):
            raise ValueError("Read-only discovery requires a fixed Git query")
        daemon = client.info()
        if daemon.get("OSType") != "linux" or any(name in str(daemon.get("OperatingSystem", "")).lower() for name in ("desktop", "orbstack")):
            raise ValueError("Native Linux discovery is unavailable")
        volumes = {host_project_root: {"bind": host_project_root, "mode": "ro" if read_only_remote else "rw"}}
        remote_options = {"network_mode": "host"}

    # Inherit the daemon's configured resolvers/proxy environment. Public DNS
    # overrides can break private or restricted networks and cannot repair the
    # separate BuildKit daemon's registry/metadata resolution.

    try:
        if command:
            # NOTE: docker-py will split string commands (like a shell), which breaks `bash -lc "<cmd>"`
            # by making only the first token the `-c` argument (often `set`), and the remainder positional args.
            # Always pass the command as a single argv element so bash receives it as one string.
            container = _run_updater_container(
                client, tag,
                pinned=bool(prepared_image and re.fullmatch(r"sha256:[0-9a-f]{64}", prepared_image)),
                verify_identity=require_local_image,
                **remote_options,
                command=[command],
                entrypoint=["bash", "-lc"],
                environment=env,
                volumes=volumes,
                name=name,
                detach=True,
            )
        else:
            container = _run_updater_container(
                client, tag,
                pinned=bool(prepared_image and re.fullmatch(r"sha256:[0-9a-f]{64}", prepared_image)),
                verify_identity=require_local_image,
                environment=env,
                volumes=volumes,
                name=name,
                detach=True,
            )


        wait_error: Optional[Exception] = None
        status = 1
        try:
            result = container.wait(timeout=timeout_sec)
            status = int((result or {}).get("StatusCode", 1))
        except Exception as e:
            # Treat wait timeout/transport issues as a controlled non-zero exit so callers can degrade gracefully.
            wait_error = e
            status = 124
            if remote_git:
                # Streaming logs otherwise follow a still-running ls-remote
                # forever after its wait deadline. Stop the owned query first.
                try:
                    container.kill()
                except Exception:
                    pass

        try:
            # Successful plan responses must remain stdout-only because stdout is JSON.
            # On failure, stderr is the actionable diagnostic and must not be discarded.
            if remote_git:
                raw_logs = bytearray()
                for chunk in container.logs(stdout=True, stderr=True, stream=True, follow=False):
                    raw_logs.extend(chunk[:1024*1024+1-len(raw_logs)])
                    if len(raw_logs)>1024*1024:
                        status = 125
                        raw_logs = bytearray(b"Remote query output exceeded its limit")
                        break
                logs = raw_logs.decode("utf-8", errors="replace")
            else:
                logs = (container.logs(stdout=True, stderr=capture_stderr) or b"").decode("utf-8", errors="replace")
            if status != 0 and not capture_stderr and not remote_git:
                stderr_logs = (container.logs(stdout=False, stderr=True) or b"").decode(
                    "utf-8", errors="replace"
                )
                if stderr_logs:
                    logs = f"{logs.rstrip()}\n{stderr_logs}" if logs.strip() else stderr_logs
        except Exception as log_err:
            if remote_git and status == 0:
                status = 125
            logs = f"[updater] Failed to read logs: {_updater_transport_failure(log_err)}"

        if wait_error is not None:
            extra = f"[updater] Wait failed: {_updater_transport_failure(wait_error)}"
            logs = f"{logs.rstrip()}\n{extra}" if logs else extra

        return status, logs
    finally:
        try:
            c = client.containers.get(name)
            c.remove(force=True)
        except Exception:
            pass


_STABLE_RELEASE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def _parse_semver_tag(tag: str) -> Optional[tuple[int, int, int]]:
    # The whole refname must be a stable release: selected tags are later used
    # in helper commands, and Git refnames may contain shell metacharacters.
    match = _STABLE_RELEASE_TAG.fullmatch(tag or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _select_latest_v_tag(ls_remote_text: str) -> Optional[dict]:
    """
    Parse `git ls-remote --tags origin 'refs/tags/v*'` output and return:
      { "tag": "vX.Y.Z", "sha": "<commit-sha>" }

    Handles annotated tags by preferring peeled `^{}` lines.
    """
    refs: dict[str, dict] = {}
    for line in (ls_remote_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            sha, ref = line.split("\t", 1)
        except Exception:
            continue
        if not ref.startswith("refs/tags/"):
            continue
        name = ref[len("refs/tags/"):]
        peeled = False
        if name.endswith("^{}"):
            name = name[:-3]
            peeled = True
        if not name.startswith("v"):
            continue
        ent = refs.get(name) or {"sha": None, "peeled_sha": None}
        if peeled:
            ent["peeled_sha"] = sha
        else:
            ent["sha"] = sha
        refs[name] = ent

    best = None
    best_ver = None
    for tag, ent in refs.items():
        ver = _parse_semver_tag(tag)
        if not ver:
            continue
        if best_ver is None or ver > best_ver:
            best_ver = ver
            best = {"tag": tag, "sha": ent.get("peeled_sha") or ent.get("sha")}
    if best and best.get("sha"):
        return best
    return None


def _update_ownership_refusal_line(output: Optional[str]) -> Optional[str]:
    """Return only an exact runner ownership diagnostic, never surrounding output."""
    if not isinstance(output, str):
        return None
    match = re.search(
        r"(?:^|\r?\n)(ERR: checkout owner UID [0-9]+ differs from "
        r"(?:Git metadata|updater state) owner UID (?:[0-9]+|unknown) "
        r"at [^\r\n]+; use host CLI recovery)(?:\r?\n|$)",
        output,
    )
    return match.group(1) if match else None


def _update_plan_failure_detail(
    *,
    host_root: str,
    ref: str,
    include_ui: bool,
    checkout: bool,
    updater_output: str,
) -> str:
    """Build an actionable plan error without polluting successful plan JSON."""
    import shlex

    # A precise runner guard is a distinct recovery case. Do not attach the
    # legacy generic command block to it or reclassify unrelated failures.
    ownership_refusal = re.search(
        r"(?:^|\r?\n)(ERR: checkout owner UID [0-9]+ differs from "
        r"(?:Git metadata|updater state) owner UID (?:[0-9]+|unknown) "
        r"at [^\r\n]+; use host CLI recovery)(?:\r?\n|$)",
        updater_output or "",
    )
    if ownership_refusal:
        return ownership_refusal.group(1)
    # The plan CLI can reject the selected build after the preliminary Web
    # probe passed. Never suggest checkout repairs for a resource refusal.
    # Emit only fixed labels and bounded numeric fields, never host paths,
    # command suggestions or any other child output.
    resource = re.search(
        r"(?m)^(?:Error: )?Update resource preview refused before checkout: ([^\r\n]*)",
        (updater_output or "")[:65536],
    )
    if resource:
        reason = resource.group(1)
        for store, pattern in (
            ("external containerd filesystem",
             r"Update preflight: external containerd filesystem .{1,4096}? has ([0-9]{1,10}) GiB available; "
             r"this update needs ([0-9]{1,10}) GiB there\."),
            ("Docker storage",
             r"Docker has ([0-9]{1,10}) GiB free on this server\. This update needs ([0-9]{1,10}) GiB\."),
            ("AVA backup storage",
             r"The disk holding your AVA installation has ([0-9]{1,10}) GiB free\. "
             r"Saving the update backup needs ([0-9]{1,10}) GiB\."),
        ):
            capacity = re.match(pattern, reason)
            if capacity:
                available, required = capacity.groups()
                return (
                    f"Insufficient update storage on {store}. {available} GiB available, {required} GiB required. "
                    "No checkout or update started. Check the affected filesystem on the host, "
                    "preserve rollback images and backups, then refresh the preview."
                )
        return (
            "Update resource check failed before checkout. Review disk space, memory and Docker "
            "access with the installation owner's host CLI preview for the same target."
        )
    # Child diagnostics can contain credentialed origin URLs or private config.
    # Keep the fixed recovery guidance without reflecting source bytes.
    output = _remote_query_failure(1, updater_output)[1]
    quoted_root = shlex.quote(host_root)
    quoted_ref = shlex.quote(ref)
    release_ref = (ref or "").strip()
    if _is_semver_tag(release_ref):
        release_tag = release_ref if release_ref.startswith("v") else f"v{release_ref}"
        version_env = f"AGENT_VERSION={shlex.quote(release_tag)} "
        cli_bootstrap = (
            "(\n"
            "  set -o pipefail\n"
            "  curl -sSL https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/main/scripts/install-cli.sh \\\n"
            f"    | sudo env {version_env}INSTALL_DIR=/usr/local/bin bash\n"
            ') || { echo "Failed to install requested agent CLI; update not attempted" '
            ">&2; exit 2; }\n"
        )
    else:
        cli_bootstrap = (
            f"AAVA_CLI_REF={quoted_ref}\n"
            'AAVA_CLI_SRC="$(mktemp -d)" || { echo "Failed to create temporary CLI '
            'build directory; update not attempted" >&2; exit 2; }\n'
            "aava_cleanup_cli_source() { sudo rm -rf -- \"$AAVA_CLI_SRC\"; }\n"
            "trap 'aava_cleanup_cli_source' EXIT\n"
            "trap 'exit 129' HUP\n"
            "trap 'exit 130' INT\n"
            "trap 'exit 143' TERM\n"
            'AAVA_CLI_REMOTE="$(aava_git ls-remote --get-url origin)" || { '
            'echo "Failed to resolve '
            'checkout origin for CLI source; update not attempted" >&2; exit 2; }\n'
            'git clone --quiet --depth 1 --single-branch --branch "$AAVA_CLI_REF" '
            '-- "$AAVA_CLI_REMOTE" '
            '"$AAVA_CLI_SRC/repo" || { echo "Failed to fetch selected CLI source; '
            'update not attempted" >&2; exit 2; }\n'
            'mkdir -p "$AAVA_CLI_SRC/out" || exit 2\n'
            """if [ -f "$AAVA_CLI_SRC/repo/scripts/build_prepare8_identity.py" ] \
  && [ -f "$AAVA_CLI_SRC/repo/updater/Dockerfile" ] \
  && awk '$0 == "FROM scratch AS cli-artifact" { found=1 } END { exit !found }' "$AAVA_CLI_SRC/repo/updater/Dockerfile"; then
  AAVA_CLI_SOURCE_SHA="$(cd -- "$AAVA_CLI_SRC/repo" && git rev-parse --verify 'HEAD^{commit}')" \
    && AAVA_CLI_SOURCE_VERSION="$(python3 "$AAVA_CLI_SRC/repo/scripts/build_prepare8_identity.py" --root "$AAVA_CLI_SRC/repo" --print-source-release)" \
    && AAVA_CLI_PLATFORM="$(sudo docker version --format '{{.Server.Os}}/{{.Server.Arch}}')" \
    && { [ "$AAVA_CLI_PLATFORM" = linux/amd64 ] || [ "$AAVA_CLI_PLATFORM" = linux/arm64 ]; } \
    && sudo bash "$AAVA_CLI_SRC/repo/cli/internal/buildpolicy/compose-build.sh" --docker-build --platform "$AAVA_CLI_PLATFORM" \
      --target cli-artifact --output "type=local,dest=$AAVA_CLI_SRC/out" \
      --build-arg "AAVA_CLI_VERSION=$AAVA_CLI_SOURCE_VERSION" \
      --build-arg "AAVA_SOURCE_SHA=$AAVA_CLI_SOURCE_SHA" \
      -f "$AAVA_CLI_SRC/repo/updater/Dockerfile" "$AAVA_CLI_SRC/repo" \
    || { echo "Failed to build CLI from selected ref; verify Docker 23+ and BuildKit local output support; update not attempted" >&2; exit 2; }
else
"""
            'sudo docker run --rm -v "$AAVA_CLI_SRC/repo/cli:/src:ro" '
            '-v "$AAVA_CLI_SRC/out:/out" -w /src -e HOME=/tmp '
            '-e GOCACHE=/tmp/go-build -e GOMODCACHE=/tmp/go-mod '
            '-e AAVA_CLI_VERSION="$AAVA_CLI_REF" golang:1.26-bookworm '
            "bash -c 'go mod download && CGO_ENABLED=0 go build -buildvcs=false "
            '-ldflags "-X main.version=$AAVA_CLI_VERSION" -o /out/agent ./cmd/agent\' '
            '|| { echo "Failed to build CLI from selected ref; update not attempted" '
            ">&2; exit 2; }\n"
            'fi\n'
            'sudo install -m 0755 "$AAVA_CLI_SRC/out/agent" /usr/local/bin/agent '
            '|| { echo "Failed to install selected-ref CLI; update not attempted" '
            ">&2; exit 2; }\n"
            'aava_cleanup_cli_source || { echo "Failed to clean temporary CLI source" '
            ">&2; exit 2; }\n"
            "trap - EXIT HUP INT TERM\n"
        )
    checkout_flag = "true" if checkout else "false"
    include_ui_flag = "true" if include_ui else "false"

    return (
        "Failed to compute update plan.\n\n"
        "Updater error:\n"
        f"{output}\n\n"
        "Recovery (run these commands in a host SSH shell):\n"
        f"AAVA_REPO={quoted_root}\n"
        'while [ "$AAVA_REPO" != "/" ] && [ "${AAVA_REPO%/}" != "$AAVA_REPO" ]; do\n'
        '  AAVA_REPO="${AAVA_REPO%/}"\n'
        'done\n'
        'AAVA_RECOVERY_PATCH="$(dirname "$AAVA_REPO")/aava-update-recovery.patch"\n'
        # RHEL/CentOS 7 ships Git 1.8.3, before `git -C`, `remote get-url`,
        # `--absolute-git-dir`, and `--path-format=absolute` existed.
        'aava_git() {\n'
        '  sudo git -c safe.directory="$AAVA_REPO" --git-dir="$AAVA_REPO/.git" '
        '--work-tree="$AAVA_REPO" "$@"\n'
        '}\n'
        'aava_git status --short '
        '|| { echo "Failed to inspect checkout changes; update not attempted" >&2; exit 2; }\n'
        "(\n"
        "  set -o pipefail\n"
        '  aava_git diff --binary --cached '
        '| sudo tee "$AAVA_RECOVERY_PATCH" >/dev/null\n'
        ') || { echo "Failed to preserve staged tracked edits; update not attempted" '
        ">&2; exit 2; }\n"
        "(\n"
        "  set -o pipefail\n"
        '  aava_git diff --binary '
        '| sudo tee -a "$AAVA_RECOVERY_PATCH" >/dev/null\n'
        ') || { echo "Failed to preserve unstaged tracked edits; update not attempted" '
        ">&2; exit 2; }\n"
        f"{cli_bootstrap}"
        'sudo /usr/local/bin/agent version || { echo "Installed agent CLI is not '
        'runnable; update not attempted" >&2; exit 2; }\n'
        'AAVA_UID="$(sudo stat -c \'%u\' "$AAVA_REPO")" || { '
        'echo "Failed to read checkout owner UID; update not attempted" >&2; exit 2; }\n'
        'AAVA_GID="$(sudo stat -c \'%g\' "$AAVA_REPO")" || { '
        'echo "Failed to read checkout owner GID; update not attempted" >&2; exit 2; }\n'
        'if sudo test -L "$AAVA_REPO/.git" || ! sudo test -d "$AAVA_REPO/.git"; then\n'
        '  echo "Refusing automatic repair for linked, symlinked, or missing .git '
        'metadata; inspect ownership manually" >&2\n'
        "  exit 2\n"
        "fi\n"
        'AAVA_EXPECTED_GIT_DIR="$(sudo realpath -e "$AAVA_REPO/.git")" || exit 2\n'
        'aava_resolve_git_path() {\n'
        '  case "$1" in\n'
        '    /*) sudo realpath -e -- "$1" ;;\n'
        '    *) sudo realpath -e -- "$AAVA_REPO/$1" ;;\n'
        '  esac\n'
        '}\n'
        'AAVA_GIT_DIR_RAW="$(aava_git rev-parse --git-dir)" || exit 2\n'
        'AAVA_GIT_DIR="$(aava_resolve_git_path "$AAVA_GIT_DIR_RAW")" || exit 2\n'
        'if [ "$AAVA_GIT_DIR" != "$AAVA_EXPECTED_GIT_DIR" ]; then\n'
        '  printf \'Refusing Git metadata repair outside %s (gitdir=%s)\\n\' '
        '"$AAVA_EXPECTED_GIT_DIR" "$AAVA_GIT_DIR" >&2\n'
        "  exit 2\n"
        "fi\n"
        'sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_EXPECTED_GIT_DIR" || exit 2\n'
        'if sudo test -L "$AAVA_REPO/.agent"; then\n'
        '  echo "Refusing symlinked .agent state" >&2\n'
        '  exit 2\n'
        'fi\n'
        'if sudo test -e "$AAVA_REPO/.agent"; then\n'
        '  if ! sudo test -d "$AAVA_REPO/.agent"; then\n'
        '    echo "Refusing non-directory .agent state" >&2\n'
        '    exit 2\n'
        '  fi\n'
        '  sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_REPO/.agent" || { echo "Failed to repair .agent ownership; '
        'update not attempted" >&2; exit 2; }\n'
        "fi\n"
        "(\n"
        "  set -o pipefail\n"
        '  aava_git ls-files -z | while IFS= read -r -d \'\' AAVA_TRACKED; do\n'
        '    case "$AAVA_TRACKED" in\n'
        '      ""|/*|../*|*/../*|*/..) echo "Refusing unsafe tracked path: '
        '$AAVA_TRACKED" >&2; exit 2 ;;\n'
        '    esac\n'
        '    AAVA_TRACKED_PATH="$AAVA_REPO/$AAVA_TRACKED"\n'
        '    AAVA_TRACKED_PARENT="${AAVA_TRACKED_PATH%/*}"\n'
        '    while [ "$AAVA_TRACKED_PARENT" != "$AAVA_REPO" ]; do\n'
        '      if sudo test -L "$AAVA_TRACKED_PARENT"; then\n'
        '        printf \'Refusing symlinked tracked parent: %s '
        '(restore the directory or inspect local changes before retrying)\\n\' '
        '"$AAVA_TRACKED_PARENT" >&2\n'
        '        exit 2\n'
        '      fi\n'
        '      AAVA_TRACKED_PARENT="${AAVA_TRACKED_PARENT%/*}"\n'
        '    done\n'
        '    AAVA_TRACKED_PARENT="${AAVA_TRACKED_PATH%/*}"\n'
        '    while [ "$AAVA_TRACKED_PARENT" != "$AAVA_REPO" ]; do\n'
        '      if sudo test -e "$AAVA_TRACKED_PARENT"; then\n'
        '        printf \'%s\\0\' "$AAVA_TRACKED_PARENT"\n'
        '      fi\n'
        '      AAVA_TRACKED_PARENT="${AAVA_TRACKED_PARENT%/*}"\n'
        '    done\n'
        '    if sudo test -e "$AAVA_TRACKED_PATH" || '
        'sudo test -L "$AAVA_TRACKED_PATH"; then\n'
        '      printf \'%s\\0\' "$AAVA_TRACKED_PATH"\n'
        '    fi\n'
        '  done | sort -zu | sudo xargs -0 -r chown --no-dereference '
        '"$AAVA_UID:$AAVA_GID" --\n'
        ') || { echo "Failed to repair tracked checkout ownership; update not attempted" '
        '>&2; exit 2; }\n'
        'AAVA_SETPRIV="$(command -v setpriv)" || { '
        'echo "setpriv is required; install util-linux and retry" >&2; exit 2; }\n'
        'AAVA_GROUPS="$(sudo -u "#$AAVA_UID" -g "#$AAVA_GID" id -G 2>/dev/null '
        '| tr \' \' \',\')" || AAVA_GROUPS="$AAVA_GID"\n'
        'AAVA_GROUPS="${AAVA_GROUPS:-$AAVA_GID}"\n'
        'if sudo test -S /var/run/docker.sock; then\n'
        '  AAVA_DOCKER_GID="$(sudo stat -c \'%g\' /var/run/docker.sock)" || exit 2\n'
        '  case ",${AAVA_GROUPS}," in\n'
        '    *,"${AAVA_DOCKER_GID}",*) ;;\n'
        '    *) AAVA_GROUPS="${AAVA_GROUPS},${AAVA_DOCKER_GID}" ;;\n'
        "  esac\n"
        "fi\n"
        "(\n"
        '  AAVA_TRAVERSAL_STATE="$(mktemp)" || exit 2\n'
        '  AAVA_TEMP_HOME=\n'
        "  aava_restore_traversal() {\n"
        "    AAVA_RESTORE_STATUS=0\n"
        '    while IFS="$(printf \'\\t\')" read -r AAVA_MODE AAVA_PARENT; do\n'
        '      if [ -n "$AAVA_PARENT" ]; then\n'
        '        sudo chmod "$AAVA_MODE" -- "$AAVA_PARENT" || AAVA_RESTORE_STATUS=2\n'
        "      fi\n"
        '    done < "$AAVA_TRAVERSAL_STATE"\n'
        '    if [ -n "$AAVA_TEMP_HOME" ]; then\n'
        '      sudo rm -rf -- "$AAVA_TEMP_HOME" || AAVA_RESTORE_STATUS=2\n'
        '    fi\n'
        '    rm -f -- "$AAVA_TRAVERSAL_STATE"\n'
        '    return "$AAVA_RESTORE_STATUS"\n'
        "  }\n"
        '  trap \'AAVA_EXIT=$?; aava_restore_traversal || AAVA_EXIT=$?; exit "$AAVA_EXIT"\' EXIT\n'
        "  trap 'exit 129' HUP\n"
        "  trap 'exit 130' INT\n"
        "  trap 'exit 143' TERM\n"
        '  AAVA_TEMP_HOME="$(sudo mktemp -d /tmp/aava-update-home.XXXXXXXXXX)" || exit 2\n'
        '  sudo chmod 0700 "$AAVA_TEMP_HOME" || exit 2\n'
        '  sudo chown "$AAVA_UID:$AAVA_GID" "$AAVA_TEMP_HOME" || exit 2\n'
        '  AAVA_HOME="$AAVA_TEMP_HOME"\n'
        '  AAVA_PARENT="$(dirname "$AAVA_REPO")"\n'
        '  while [ "$AAVA_PARENT" != "/" ]; do\n'
        '    if ! sudo "$AAVA_SETPRIV" --reuid="$AAVA_UID" --regid="$AAVA_GID" '
        '--groups="$AAVA_GROUPS" test -x "$AAVA_PARENT"; then\n'
        '      AAVA_MODE="$(sudo stat -c \'%a\' "$AAVA_PARENT")" || exit 2\n'
        '      printf \'%s\\t%s\\n\' "$AAVA_MODE" "$AAVA_PARENT" '
        '>> "$AAVA_TRAVERSAL_STATE" || exit 2\n'
        '      sudo chmod o+x -- "$AAVA_PARENT" || exit 2\n'
        "    fi\n"
        '    AAVA_PARENT="$(dirname "$AAVA_PARENT")"\n'
        "  done\n"
        f"  sudo \"$AAVA_SETPRIV\" --reuid=\"$AAVA_UID\" --regid=\"$AAVA_GID\" "
        f"--groups=\"$AAVA_GROUPS\" /usr/bin/env HOME=\"$AAVA_HOME\" /bin/sh -c "
        f"'cd \"$1\" && shift && exec \"$@\"' sh \"$AAVA_REPO\" "
        f"/usr/local/bin/agent update --ref {quoted_ref} "
        f"--checkout={checkout_flag} "
        f"--include-ui={include_ui_flag} --local-changes=retain --self-update=false\n"
        ")\n\n"
        "Use --local-changes=overwrite only after preserving any local source edits. "
        "Only .git/.agent plus Git-tracked paths and their parents are repaired; untracked "
        "files are untouched and temporary parent traversal is restored."
    )


def _remote_query_failure(code, output):
    """Classify fixed evidence; never return remote URLs, credentials or stderr."""
    text = (output or "")[:65536].lower()
    if code == 124:
        return "timeout", "The update-source check timed out on the host network. Check the server's connection, then retry."
    if "could not resolve" in text or "temporary failure in name resolution" in text:
        return "resolver_unavailable", "The server could not resolve the update source on the host network. Check the server's DNS configuration, then retry."
    if any(value in text for value in ("authentication failed", "permission denied (publickey)", "could not read username", "repository not found")):
        return "authentication_failed", "The update source refused access. Check this installation's origin and Git credentials on the server."
    if any(value in text for value in ("failed to connect", "network is unreachable", "connection timed out", "connection refused")):
        return "connection_unavailable", "The server could not connect to the update source on the host network. Check routing and the server firewall, then retry."
    return "remote_unavailable", "The update source could not be checked. Check origin access from the installation owner's host shell, then retry."


class UpdateStatusResponse(BaseModel):
    local: dict
    running: Optional[dict] = None
    local_status_available: bool = True
    stable_diverged: bool = False
    remote: Optional[dict] = None
    update_available: Optional[bool] = None
    changelog_latest: Optional[str] = None
    error: Optional[str] = None
    remote_diagnostic: Optional[str] = None


def _extract_changelog_section(changelog_md: str, version: str) -> Optional[str]:
    """
    Extract the Keep-a-Changelog section for a given version (e.g., "5.2.4").
    Returns markdown (including the header) or None if not found.
    """
    if not changelog_md:
        return None
    v = (version or "").strip()
    if v.startswith("v"):
        v = v[1:]
    if not v:
        return None

    lines = changelog_md.splitlines()
    start_idx = None
    pat = f"## [{v}]"
    for i, line in enumerate(lines):
        if line.strip().startswith(pat):
            start_idx = i
            break
    if start_idx is None:
        return None
    end_idx = None
    for j in range(start_idx + 1, len(lines)):
        if lines[j].startswith("## ["):
            end_idx = j
            break
    block = "\n".join(lines[start_idx:end_idx]).strip()
    return block or None


@router.get("/updates/status", response_model=UpdateStatusResponse)
async def updates_status(check_remote: bool = False, build_updater: bool = False, force: bool = False):
    """
    Return update status for the Updates UI.

    IMPORTANT:
    - By default, this endpoint does NOT build the updater image and does NOT contact the remote.
    - The Updates page opts in by setting `check_remote=true` (and optionally `build_updater=true`).
    """
    running = await asyncio.to_thread(update_observations.admin_build)
    project_root = os.getenv("PROJECT_ROOT", "/app/project")

    async def unavailable(reason):
        head = await asyncio.to_thread(_current_project_head_sha)
        local = await asyncio.to_thread(update_observations.checkout, project_root, head)
        return UpdateStatusResponse(local=local, running=running, error=reason, local_status_available=False)

    if not build_updater and not check_remote:
        return await unavailable("Not checked")

    # Cache (best-effort)
    try:
        import time

        now = time.time()
        with _updates_status_cache_lock():
            cached = _UPDATES_STATUS_CACHE.get("data")
            checked_at = float(_UPDATES_STATUS_CACHE.get("checked_at") or 0.0)
            cached_remote = bool(_UPDATES_STATUS_CACHE.get("checked_remote"))
        if not force and cached and (now - checked_at) < _UPDATES_STATUS_CACHE_TTL_SEC:
            if not check_remote or cached_remote:
                head = await asyncio.to_thread(_current_project_head_sha)
                if head and head == cached["local"]["head_sha"]:
                    return UpdateStatusResponse(running=running, **cached)
    except Exception:
        logger.debug("Failed to read updates status cache", exc_info=True)

    try:
        host_root = await asyncio.to_thread(_project_host_root_from_admin_ui_container)
    except Exception:
        return await unavailable("Cannot locate the installation mount. Check Admin container access.")

    try:
        code, out = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_checkout_owner_command(
                "set -euo pipefail; "
                "cd \"$PROJECT_ROOT\"; "
                "git -c safe.directory=\"$PROJECT_ROOT\" rev-parse --abbrev-ref HEAD; "
                "git -c safe.directory=\"$PROJECT_ROOT\" rev-parse HEAD; "
                # describe --dirty refreshes/replaces the index, even with
                # optional locks disabled. Preserve the index itself as well as
                # running commands with the checkout owner's identity.
                "description=$(git -c safe.directory=\"$PROJECT_ROOT\" describe --tags --always); "
                "dirty=0; "
                "if git -c safe.directory=\"$PROJECT_ROOT\" diff-index --cached --no-ext-diff --no-textconv --quiet HEAD --; then :; "
                "else code=$?; [ \"$code\" -eq 1 ] || exit \"$code\"; dirty=1; fi; "
                # --quiet can flag stale stat data, and --numstat can list
                # unchanged binary files. Patch output compares content/modes.
                "unstaged=$(git -c safe.directory=\"$PROJECT_ROOT\" diff-files -p --no-ext-diff --no-textconv --); "
                "[ -z \"$unstaged\" ] || dirty=1; "
                "if [ \"$dirty\" -eq 1 ]; then printf '%s-dirty\\n' \"$description\"; "
                "else printf '%s\\n' \"$description\"; fi; "
                "git -c safe.directory=\"$PROJECT_ROOT\" describe --tags --abbrev=0 --match 'v*' 2>/dev/null || true"
            ),
            timeout_sec=30,
            prefer_pull_ref="latest",
            allow_build=bool(build_updater),
        )
    except HTTPException:
        return await unavailable("Updater helper unavailable. Check the updater image and Docker access.")
    except Exception as exc:
        # Docker errors may include credentials, filesystem paths or registry URLs.
        if "bridge" in str(exc).lower() or "docker0" in str(exc).lower():
            return await unavailable("Updater container could not start on the Docker bridge. Run agent doctor.")
        return await unavailable("Could not run the updater status container. Check Docker access and run agent doctor.")

    if code != 0:
        return await unavailable("Updater could not read the local checkout. Check Git access and index integrity.")

    lines = [l.strip() for l in (out or "").splitlines() if l.strip()]
    if len(lines) < 3:
        return await unavailable("Updater returned an invalid Git status.")

    branch = lines[0]
    head_sha = lines[1]
    describe = lines[2]
    deployed_tag = lines[3] if len(lines) >= 4 and lines[3] else None
    if branch == "HEAD":
        branch = "detached"

    if not check_remote:
        payload = {
            "local": {"branch": branch, "head_sha": head_sha, "describe": describe, "deployed_tag": deployed_tag},
            "remote": None,
            "update_available": None,
            "changelog_latest": None,
            "error": None,
        }
        try:
            import time

            with _updates_status_cache_lock():
                _UPDATES_STATUS_CACHE["checked_at"] = time.time()
                _UPDATES_STATUS_CACHE["data"] = payload
                _UPDATES_STATUS_CACHE["checked_remote"] = False
        except Exception:
            logger.debug("Failed to write updates status cache", exc_info=True)
        return UpdateStatusResponse(running=running, **payload)

    # Remote v* tags
    try:
        code2, out2 = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_checkout_owner_command(
                "set -euo pipefail; "
                "cd \"$PROJECT_ROOT\"; "
                "git -c safe.directory=\"$PROJECT_ROOT\" ls-remote --tags origin 'refs/tags/v*'"
            ),
            read_only_remote=True,
            timeout_sec=15,
            prefer_pull_ref="latest",
            allow_build=bool(build_updater),
        )
    except HTTPException:
        code2, out2 = 1, ""
    except Exception:
        code2, out2 = 1, ""
    if code2 != 0:
        payload = {
            "local": {"branch": branch, "head_sha": head_sha, "describe": describe, "deployed_tag": deployed_tag},
            "remote": None,
            "update_available": None,
            "changelog_latest": None,
            "error": _remote_query_failure(code2, out2)[1],
            "remote_diagnostic": _remote_query_failure(code2, out2)[0],
        }
        try:
            import time

            with _updates_status_cache_lock():
                _UPDATES_STATUS_CACHE["checked_at"] = time.time()
                _UPDATES_STATUS_CACHE["data"] = payload
                _UPDATES_STATUS_CACHE["checked_remote"] = True
        except Exception:
            logger.debug("Failed to write updates status cache", exc_info=True)
        return UpdateStatusResponse(running=running, **payload)

    latest = _select_latest_v_tag(out2 or "")
    if not latest:
        payload = {
            "local": {"branch": branch, "head_sha": head_sha, "describe": describe, "deployed_tag": deployed_tag},
            "remote": None,
            "update_available": None,
            "changelog_latest": None,
            "error": "No v* tags found on remote",
        }
        try:
            import time

            with _updates_status_cache_lock():
                _UPDATES_STATUS_CACHE["checked_at"] = time.time()
                _UPDATES_STATUS_CACHE["data"] = payload
                _UPDATES_STATUS_CACHE["checked_remote"] = True
        except Exception:
            logger.debug("Failed to write updates status cache", exc_info=True)
        return UpdateStatusResponse(running=running, **payload)

    tag = latest["tag"]
    tag_sha = latest["sha"]

    release_objects = dict(tag=tag, head_sha=head_sha, target_sha=tag_sha)

    try:
        code3, out3 = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            release_tag_read=dict(release_objects, operation="compare"),
            timeout_sec=20,
            prefer_pull_ref="latest",
            allow_build=bool(build_updater),
        )
    except (HTTPException, docker.errors.DockerException, OSError):
        code3, out3 = 1, ""
    relation = (out3 or "").strip().splitlines()[-1].strip() if code3 == 0 and (out3 or "").strip() else "unknown"

    if relation == "equal":
        update_available = False
        error = None
    elif relation == "behind":
        update_available = True
        error = None
    elif relation == "ahead":
        update_available = False
        error = None
    elif relation == "diverged":
        update_available = None
        error = "Local branch diverged from latest release (run plan for details)"
    else:
        update_available = None
        error = ("Comparison needs the release tag fetched to this installation. " + _remote_query_failure(code3, out3)[1]
                 if code3 != 0 else "The fetched release could not be compared with this checkout. Refresh Updates and check the installation owner's Git checkout.")

    changelog_latest = None
    try:
        code4, out4 = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            release_tag_read=dict(release_objects, operation="changelog"),
            timeout_sec=20,
            prefer_pull_ref="latest",
            allow_build=bool(build_updater),
        )
        if code4 == 0 and (out4 or "").strip():
            changelog_latest = _extract_changelog_section(out4, tag)
    except Exception:
        changelog_latest = None

    payload = {
        "local": {"branch": branch, "head_sha": head_sha, "describe": describe, "deployed_tag": deployed_tag},
        "remote": {"latest_tag": tag, "latest_tag_sha": tag_sha},
        "stable_diverged": relation == "diverged",
        "update_available": update_available,
        "changelog_latest": changelog_latest,
        "error": error,
    }
    try:
        import time

        with _updates_status_cache_lock():
            _UPDATES_STATUS_CACHE["checked_at"] = time.time()
            _UPDATES_STATUS_CACHE["data"] = payload
            _UPDATES_STATUS_CACHE["checked_remote"] = True
    except Exception:
        logger.debug("Failed to write updates status cache", exc_info=True)
    return UpdateStatusResponse(running=running, **payload)


class UpdatePlanResponse(BaseModel):
    plan: dict


# Latest successful preview per (ref, include_ui), read by /updates/impact. In-memory only.
_update_previews: "OrderedDict[tuple, dict]" = OrderedDict()
_UPDATE_PREVIEWS_MAX = 8


def _remember_update_preview(ref: str, include_ui: bool, plan: dict) -> None:
    key = (ref, bool(include_ui))
    _update_previews.pop(key, None)
    _update_previews[key] = {
        "services": list(dict.fromkeys(
            [s for s in (plan.get("services_rebuild") or []) if isinstance(s, str)]
            + [s for s in (plan.get("services_restart") or []) if isinstance(s, str)])),
        "current_branch": plan.get("current_branch") if isinstance(plan.get("current_branch"), str) else None,
    }
    while len(_update_previews) > _UPDATE_PREVIEWS_MAX:
        _update_previews.popitem(last=False)


class UpdateBranchesResponse(BaseModel):
    branches: list[str]
    error: Optional[str] = None
    remote_diagnostic: Optional[str] = None


@router.get("/updates/branches", response_model=UpdateBranchesResponse)
async def updates_branches(build_updater: bool = False):
    """
    Return the list of remote branches on origin for the Updates UI dropdown.
    """
    host_root = _project_host_root_from_admin_ui_container()

    try:
        code, out = await asyncio.to_thread(
            _run_updater_ephemeral,
            host_root,
            env={"PROJECT_ROOT": host_root},
            command=_checkout_owner_command(
                "set -euo pipefail; "
                "cd \"$PROJECT_ROOT\"; "
                "git -c safe.directory=\"$PROJECT_ROOT\" ls-remote --heads origin"
            ),
            read_only_remote=True,
            timeout_sec=20,
            prefer_pull_ref="latest",
            allow_build=bool(build_updater),
        )
    except HTTPException:
        code, out = 1, ""
    if code != 0:
        return UpdateBranchesResponse(branches=[], error=_remote_query_failure(code, out)[1], remote_diagnostic=_remote_query_failure(code, out)[0])

    branches: list[str] = []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            _sha, ref = line.split("\t", 1)
        except Exception:
            continue
        if not ref.startswith("refs/heads/"):
            continue
        name = ref[len("refs/heads/") :].strip()
        if not name:
            continue
        branches.append(name)

    branches = sorted(set(branches))
    return UpdateBranchesResponse(branches=branches, error=None)


from services.update_preflight import forecast as capacity_forecast
from contextvars import ContextVar
_resolved_update_target = ContextVar('resolved_update_target', default=None)


@router.get("/updates/plan", response_model=UpdatePlanResponse)
@capacity_forecast
async def updates_plan(
    ref: str = "main",
    include_ui: bool = False,
    checkout: bool = True,
    local_changes: str = "ask",
    retry_job_id: Optional[str] = None,
):
    """
    Return a pre-update plan from `agent update --plan --plan-json`.
    """
    host_root = _project_host_root_from_admin_ui_container()

    ref = _validate_git_ref(ref)
    local_changes = _validate_update_local_changes(local_changes)
    from services.update_preflight import preview as preview_update_preflight
    from services import upgrade_prep_gate
    target = _resolved_update_target.get()
    if target is None or target['ref'] != ref:
        target = await upgrade_prep_gate.update_target(os.getenv("PROJECT_ROOT", "/app/project"), ref)
    resources = await asyncio.to_thread(preview_update_preflight, host_root,
        context=(ref, include_ui, checkout, local_changes),
        source_commit=_current_project_head_sha(), target_commit=target["commit"])
    prepared_image = None
    bridge = await upgrade_prep_gate.bridge_required(os.getenv("PROJECT_ROOT", "/app/project"), target)
    if bridge:
        prepared_image = target.get("source_helper_image_id")
        if not prepared_image:
            source_commit = await _update_docker_io(_current_project_head_sha)
            helper = await _update_docker_io(upgrade_prep_gate.source_helper, source_commit)
            if helper is not None:
                prepared_image = helper["image_id"]
        if not prepared_image:
            # Keep the exact target visible without inventing a successful plan.
            return UpdatePlanResponse(plan={
                "target_version": target["version"], "target_commit": target["commit"],
                "planning_status": "unavailable", "preparation_required": True,
                "preparation_message": upgrade_prep_gate.UNAVAILABLE,
            })

    retry_binding = None
    retry_image = None
    if retry_job_id is not None:
        from services import update_build_retry as build_retry
        root = os.getenv("PROJECT_ROOT", "/app/project")
        status = build_retry.availability(root, retry_job_id, _current_project_head_sha())
        if not status["available"]:
            raise HTTPException(409, status["reason"])
        retry_binding = RetryBinding(**status["binding"])
        try:
            source = build_retry.validate(root, retry_binding, _current_project_head_sha())
            if ref != source.get("ref") or include_ui != bool(source.get("include_ui")) or checkout or local_changes != "abort":
                raise build_retry.Refusal("Retry uses the recorded ref and components with checkout disabled and local changes aborted.")
            await asyncio.to_thread(build_retry.require_remote_target, root, ref, retry_binding.target_sha)
        except build_retry.Refusal as e:
            raise HTTPException(409, str(e)) from e
        # Pin helper preparation to the failed commit; never build a newer ref
        # merely to discover that this retry is stale.
        retry_image = await asyncio.to_thread(_ensure_updater_image_for_sha, host_root,
            _updater_image_tag_for_sha(retry_binding.target_sha), require_local_source=True,
            source_ref=retry_binding.target_sha, source_sha=retry_binding.target_sha)
        retry_image = await asyncio.to_thread(_pin_retry_runner_image, retry_image)

    env = {
        "PROJECT_ROOT": host_root,
        "BUILDX_BUILDER": os.environ.get("BUILDX_BUILDER") or "default",
        "AAVA_UPDATE_MODE": "plan",
        "AAVA_UPDATE_INCLUDE_UI": "true" if include_ui else "false",
        "AAVA_UPDATE_REMOTE": "origin",
        "AAVA_UPDATE_REF": ref,
        "AAVA_UPDATE_RESOLVED_SHA": target["commit"] or "",
        "AAVA_UPDATE_CHECKOUT": "true" if checkout else "false",
        "AAVA_UPDATE_LOCAL_CHANGES": local_changes,
    }
    if retry_binding is not None:
        import json
        env["AAVA_UPDATE_RETRY_BINDING"] = json.dumps(retry_binding.model_dump(), separators=(",", ":"))
        check_code, check_output = await asyncio.to_thread(_run_updater_ephemeral, host_root,
            env=env, command='cd "$PROJECT_ROOT" && exec /usr/local/bin/agent update-retry-check', timeout_sec=30,
            prepared_image=retry_image, require_local_image=True)
        if check_code != 0:
            ownership_refusal = _update_ownership_refusal_line(check_output)
            if ownership_refusal:
                raise HTTPException(409, ownership_refusal)
            raise HTTPException(409, "The prepared runner cannot verify this exact failed-build retry. Use host recovery or a new normal update preview.")
    # Capture stdout only so JSON output isn't polluted by installer/self-update hints on stderr.
    code, out = await asyncio.to_thread(
        _run_updater_ephemeral,
        host_root,
        env=env,
        timeout_sec=120,
        capture_stderr=False,
        prefer_pull_ref=_updater_prefer_pull_ref_for_update_target(ref),
        allow_build=True,
        resolved_source_sha=target["commit"],
        prepared_image=retry_image or prepared_image,
        require_local_image=retry_binding is not None,
    )
    if code != 0 and retry_binding is not None:
        ownership_refusal = _update_ownership_refusal_line(out)
        if ownership_refusal:
            raise HTTPException(409, ownership_refusal)
        raise HTTPException(409, "Retry preview no longer matches the failed build. No checkout or application build was started; use a new normal update preview.")
    if code != 0:
        raise HTTPException(
            status_code=500,
            detail=_update_plan_failure_detail(
                host_root=host_root,
                ref=ref,
                include_ui=include_ui,
                checkout=checkout,
                updater_output=out,
            ),
        )

    import json
    try:
        plan = json.loads(out)
        plan["target_version"] = target["version"]
        plan["target_commit"] = target["commit"]
        plan.setdefault("resource_preflight", {"capacity": resources.get("capacity"), "warnings": resources.get("warnings", [])})
    except Exception:
        raise HTTPException(status_code=500, detail="Updater returned invalid JSON")
    try:
        active = await _check_active_calls()
        plan["active_calls"] = int(active.get("active_calls") or 0)
        plan["active_calls_reachable"] = bool(active.get("reachable"))
    except Exception:
        plan["active_calls"] = None
        plan["active_calls_reachable"] = False
    if retry_binding is not None:
        try:
            build_retry.validate_plan(retry_binding, plan)
            build_retry.validate(root, retry_binding, _current_project_head_sha())
        except build_retry.Refusal as e:
            raise HTTPException(409, str(e)) from e
        plan["retry_binding"] = retry_binding.model_dump()
        plan["retry_runner_image"] = retry_image
    else:
        _remember_update_preview(ref, include_ui, plan)
    plan["preparation_required"] = bridge
    return UpdatePlanResponse(plan=plan)


async def _update_submission_preliminary():
    """Only defer unavailable external proof until the exact target is resolved."""
    from services.update_preflight import check as check_update_preflight
    await asyncio.to_thread(check_update_preflight, _project_host_root_from_admin_ui_container(), preliminary=True)


async def _update_submission_preflight():
    """Measure resources before creating the submission-control lease."""
    from services.update_preflight import check as check_update_preflight
    await asyncio.to_thread(check_update_preflight, _project_host_root_from_admin_ui_container())


class UpdateRunRequest(BaseModel):
    include_ui: bool = False
    ref: str = "main"
    checkout: bool = True
    local_changes: str = "ask"
    update_cli_host: bool = True
    cli_install_path: Optional[str] = None
    force_active_calls: bool = False
    retry: Optional[RetryBinding] = None


class UpdateRunResponse(BaseModel):
    job_id: str


def _write_update_job_marker(job_id: str, payload: dict) -> None:
    import json
    import threading

    jobs_dir = _updates_jobs_dir()
    os.makedirs(jobs_dir, exist_ok=True)
    state_path = os.path.join(jobs_dir, f"{job_id}.json")
    tmp = f"{state_path}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, state_path)
    directory_fd = os.open(jobs_dir, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


async def _finish_update_io(work):
    """Finish bounded SDK work even if a request disconnects repeatedly."""
    while True:
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            if work.cancelled():
                raise


async def _update_docker_io(function, *args, discard=None, **kwargs):
    # Keep the caller's lease/client alive until its worker has actually ended.
    # No detached task may later launch a runner or use an already closed client.
    work = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        try:
            value = await _finish_update_io(work)
            if discard is not None:
                await _finish_update_io(asyncio.create_task(asyncio.to_thread(discard, value)))
        except Exception:
            pass
        raise


def _close_update_client(client):
    if hasattr(client, "close"):
        try:
            client.close()
        except Exception:
            pass


def _record_runner_daemon(job_id: str, daemon_id: str) -> None:
    """Bind new reservations before launch, while the submission lease is held."""
    from pathlib import Path
    path = Path(_updates_jobs_dir()) / (job_id + ".json")
    payload = update_job_control.read_job(path, job_id)
    if not isinstance(daemon_id, str) or not daemon_id:
        raise RuntimeError("Cannot verify runner daemon identity")
    payload["runner_daemon_id"] = daemon_id
    _write_update_job_marker(job_id, payload)


async def _prepare_update_runner_client(job_id: str):
    probe = await _update_docker_io(docker.from_env, timeout=2, discard=_close_update_client)
    try:
        observed = await _update_docker_io(probe.info)
        daemon_id = observed.get("ID")
        if not isinstance(daemon_id, str) or not daemon_id:
            raise RuntimeError("Cannot verify runner daemon identity")
    finally:
        await _update_docker_io(_close_update_client, probe)
    # A short readiness-probe timeout must not govern create/start. Those SDK
    # requests use their ordinary timeout, including after an image build.
    client = await _update_docker_io(docker.from_env, discard=_close_update_client)
    try:
        launch_daemon = await _update_docker_io(client.info)
        if launch_daemon.get("ID") != daemon_id:
            raise RuntimeError("Runner Docker daemon changed before launch")
        await _update_docker_io(_record_runner_daemon, job_id, daemon_id)
        return client
    except BaseException:
        await _update_docker_io(_close_update_client, client)
        raise


def _reserve_update_job(job_id=None, payload=None):
    """Keep the local lock and durable spool I/O together in one worker."""
    with _update_job_lock():
        active_job = _find_active_update_job()
        if active_job:
            raise HTTPException(409,
                f"Another update job is already running: {active_job.get('job_id') or 'unknown'}")
        if payload is not None:
            _write_update_job_marker(job_id, payload)



def _mark_update_job_failed(job_id: str, reason: str, *, status: str = "failed", exit_code: int = 1) -> None:
    import json
    from datetime import datetime, timezone

    jobs_dir = _updates_jobs_dir()
    state_path = os.path.join(jobs_dir, f"{job_id}.json")
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            payload = json.load(f) or {}
    except Exception:
        payload = {"job_id": job_id}
    payload.update(
        {
            "job_id": job_id,
            "status": status,
            "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "exit_code": exit_code,
            "failure_reason": reason,
        }
    )
    try:
        _write_update_job_marker(job_id, payload)
    except Exception:
        logger.debug("Failed to mark update job failed", exc_info=True)


@router.post("/updates/run", response_model=UpdateRunResponse)
@update_job_control.serialized_submission(before_lease=_update_submission_preliminary)
async def updates_run(body: UpdateRunRequest):
    host_root = _project_host_root_from_admin_ui_container()
    host_docker_sock = _docker_sock_host_path_from_admin_ui_container()
    sha = _current_project_head_sha()
    tag = _updater_image_tag_for_sha(sha)
    ref = _validate_git_ref(body.ref or "main")
    local_changes = _validate_update_local_changes(body.local_changes)
    cli_path = _validate_cli_install_path(body.cli_install_path)
    from services import upgrade_prep_gate
    replay_job_id = await upgrade_prep_gate.replay_update(os.getenv("PROJECT_ROOT", "/app/project"), body.model_dump())
    if replay_job_id:
        return UpdateRunResponse(job_id=replay_job_id)
    target = await upgrade_prep_gate.update_target(os.getenv("PROJECT_ROOT", "/app/project"), ref)
    preparation = await upgrade_prep_gate.admit_update(os.getenv("PROJECT_ROOT", "/app/project"), target, body.model_dump())
    if preparation and preparation.get("replay_job_id"):
        return UpdateRunResponse(job_id=preparation["replay_job_id"])
    if preparation:
        target = dict(target, source_helper_image_id=preparation["updater_image_id"])
    await _update_docker_io(_reserve_update_job)
    retry_image = None
    target_token = _resolved_update_target.set(target)
    try:
        if body.retry is not None:
            from services import update_build_retry as build_retry
            try:
                source = build_retry.validate(os.getenv("PROJECT_ROOT", "/app/project"), body.retry, sha)
                if ref != source.get("ref") or body.include_ui != bool(source.get("include_ui")) or body.checkout or local_changes != "abort" or body.force_active_calls or body.update_cli_host or body.cli_install_path:
                    raise build_retry.Refusal("Retry must retain the recorded ref/components, stop on local changes, and keep checkout, host CLI changes and active-call override disabled.")
                preview = await updates_plan(ref=ref, include_ui=body.include_ui, checkout=False,
                    local_changes="abort", retry_job_id=body.retry.source_job_id)
                build_retry.validate_plan(body.retry, preview.plan)
                if preview.plan.get("retry_binding") != body.retry.model_dump():
                    raise build_retry.Refusal("The reviewed retry binding changed.")
                retry_image = preview.plan["retry_runner_image"]
            except build_retry.Refusal as e:
                raise HTTPException(409, str(e)) from e
        else:
            preview = await updates_plan(ref=ref, include_ui=body.include_ui, checkout=body.checkout, local_changes=local_changes)
    finally:
        _resolved_update_target.reset(target_token)
    from services.update_preflight import check as check_update_preflight
    await asyncio.to_thread(check_update_preflight, host_root, preview.plan.get("services_rebuild", []), source_commit=sha, target_commit=target["commit"])
    job_id = uuid.uuid4().hex

    try:
        from datetime import datetime, timezone

        log_path = os.path.join(_updates_jobs_dir(), f"{job_id}.log")
        payload = {
            "job_id": job_id,
            "status": "starting",
            "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": None,
            "include_ui": bool(body.include_ui),
            "exit_code": None,
            "log_path": log_path,
            "ref": ref,
            "checkout": bool(body.checkout),
            "local_changes": local_changes,
            "update_cli_host": bool(body.update_cli_host),
            "cli_install_path": cli_path,
            "repo_root": host_root,
            "force_active_calls": bool(body.force_active_calls),
        }
        if body.retry is not None:
            build_retry.validate(os.getenv("PROJECT_ROOT", "/app/project"), body.retry, _current_project_head_sha())
            payload["retry"] = body.retry.model_dump()
            payload["retry_from_job_id"] = body.retry.source_job_id
        if preparation:
            payload.update(preparation)
        payload["resolved_target_commit"] = target["commit"]
        await _update_docker_io(_reserve_update_job, job_id, payload)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to reserve update job: %s", e)
        raise HTTPException(status_code=500, detail="Failed to reserve update job")
    # Stable releases can use published updater images; branch/main/custom targets build
    # the updater from local source so branch-specific updater changes are exercised.
    prefer_pull = _updater_prefer_pull_ref_for_update_target(ref)
    try:
        if retry_image is not None:
            tag = retry_image
        elif preparation:
            # The major-hop gate qualified this source helper by immutable ID.
            # Target code is applied by SHA; it never replaces the admitting tool.
            tag = _validate_docker_image_ref(preparation["updater_image_id"])
        else:
            tag = await asyncio.to_thread(
                _ensure_updater_image_for_ref,
                host_root,
                tag,
                prefer_pull_ref=prefer_pull,
                allow_build=True,
                source_ref=None if prefer_pull else ref,
                resolved_source_sha=target["commit"],
            )
    except HTTPException as e:
        await _update_docker_io(_mark_update_job_failed, job_id, str(e.detail))
        raise
    except Exception as e:
        logger.exception("Failed to prepare updater image: %s", e)
        await _update_docker_io(_mark_update_job_failed, job_id, "Failed to prepare updater image")
        raise HTTPException(status_code=500, detail="Failed to prepare updater image") from e

    name = f"aava-update-{job_id[:12]}"

    volumes = {
        host_root: {"bind": host_root, "mode": "rw"},
        host_docker_sock: {"bind": "/var/run/docker.sock", "mode": "rw"},
    }
    # Use the already validated ref.
    env = {
        "PROJECT_ROOT": host_root,
        "BUILDX_BUILDER": os.environ.get("BUILDX_BUILDER") or "default",
        "AAVA_UPDATE_MODE": "run",
        "AAVA_UPDATE_JOB_ID": job_id,
        "AAVA_UPDATE_INCLUDE_UI": "true" if body.include_ui else "false",
        "AAVA_UPDATE_REMOTE": "origin",
        "AAVA_UPDATE_REF": ref,
        "AAVA_UPDATE_RESOLVED_SHA": target["commit"],
        "AAVA_UPDATE_CHECKOUT": "true" if body.checkout else "false",
        "AAVA_UPDATE_LOCAL_CHANGES": local_changes,
        "AAVA_UPDATE_UPDATE_CLI_HOST": "true" if body.update_cli_host else "false",
        "AAVA_UPDATE_BUILD_CLI_FROM_SOURCE": "true",
        "AAVA_UPDATE_FORCE_ACTIVE_CALLS": "true" if body.force_active_calls else "false",
    }
    if body.retry is not None:
        import json
        env["AAVA_UPDATE_RETRY_BINDING"] = json.dumps(body.retry.model_dump(), separators=(",", ":"))
    if preparation:
        env["AAVA_UPDATE_PREP_RECORD_ID"] = preparation["prep_record_id"]
        env["AAVA_UPDATE_PREP_MODE"] = preparation["prep_mode"]
    if cli_path:
        env["AAVA_UPDATE_CLI_INSTALL_PATH"] = cli_path

    try:
        client = await _prepare_update_runner_client(job_id)
    except Exception:
        await _update_docker_io(_mark_update_job_failed, job_id, "Failed to verify runner daemon before launch")
        raise HTTPException(status_code=500, detail="Failed to verify runner daemon before launch; no runner was requested") from None

    try:
        await _update_docker_io(_run_updater_container,
            client, tag,
            pinned=bool(preparation or body.retry is not None),
            verify_identity=body.retry is not None,
            environment=env,
            volumes=volumes,
            name=name,
            detach=True,
            auto_remove=True,
        )
    except HTTPException as error:
        # Immutable-image mismatch is proved before start, so this is a
        # definite failed launch rather than an unknown Docker receipt.
        await _update_docker_io(_mark_update_job_failed, job_id, str(error.detail))
        raise
    except Exception:
        logger.warning("Update runner receipt is uncertain for job %s", job_id)
        raise HTTPException(
            status_code=503,
            detail=f"Runner startup is unconfirmed for job {job_id}. Follow this job in System → Updates → Recent Runs before any retry. The existing reservation is retained until actual completion or verified cancellation.",
        ) from None
    finally:
        await _update_docker_io(_close_update_client, client)

    return UpdateRunResponse(job_id=job_id)


def _rollback_source_probe(job: dict) -> dict:
    """Fresh exact local branch read; no fetch, no shared cache, no fallback."""
    sha = job.get("pre_update_sha")
    branch = job.get("pre_update_branch")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return {"available": False, "_kind": "missing"}
    result = {"available": False, "expected_sha": sha}
    if (not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}", branch)
        or ".." in branch or "//" in branch or branch.endswith(("/", "."))
        or any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))):
        return {**result, "_kind": "missing"}
    root = os.getenv("PROJECT_ROOT", "/app/project")
    try:
        # The closed branch grammar above excludes every revision operator.
        # Preserve the commit-type proof in the one exact Git read.
        proc = subprocess.run(["git", "-c", f"safe.directory={root}", "-C", root,
            "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"],
            capture_output=True, text=True, timeout=1.5)
        actual = (proc.stdout or "").strip()
        if proc.returncode or not re.fullmatch(r"[0-9a-f]{40}", actual):
            raise ValueError("unavailable branch")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {**result, "_kind": "unavailable"}
    if actual != sha:
        return {**result, "actual_sha": actual, "_kind": "mismatch"}
    return {**result, "available": True, "actual_sha": actual}


def _rollback_source_result(job, probe, newest):
    from services.rollback_guidance import refusal
    result = {key: value for key, value in probe.items() if key != "_kind"}
    result["reason"] = ("The saved version matches this backup. AVA will check again before restoring it."
        if result["available"] else refusal(job, probe.get("_kind"), newest))
    return result


def _rollback_source_status(job: dict) -> dict:
    """Write guard ALWAYS reads Git afresh; never consumes read-path caches."""
    from services.rollback_guidance import newest_update
    probe = _rollback_source_probe(job)
    newest = None if probe["available"] else newest_update(os.getenv("PROJECT_ROOT", "/app/project"))
    return _rollback_source_result(job, probe, newest)


def _rollback_source_for_read(job, branch_cache, newest):
    """A bounded cache owned only by this single HTTP read request."""
    branch, sha = job.get("pre_update_branch"), job.get("pre_update_sha")
    key = (branch, sha) if isinstance(branch, str) and isinstance(sha, str) else None
    if key is not None and key in branch_cache:
        probe = branch_cache[key]
    else:
        probe = _rollback_source_probe(job)
        if key is not None and len(branch_cache) < 25:
            branch_cache[key] = probe
    return _rollback_source_result(job, probe, newest)


class UpdateRollbackRequest(BaseModel):
    from_job_id: str
    force_active_calls: bool = False


class UpdateRollbackResponse(BaseModel):
    job_id: str


@router.post("/updates/rollback", response_model=UpdateRollbackResponse)
@update_job_control.serialized_submission(before_lease=_update_submission_preflight)
async def updates_rollback(body: UpdateRollbackRequest):
    """
    Roll back to the pre-update branch + restore config from the backup captured by a prior update job.

    This starts a detached updater container with `AAVA_UPDATE_MODE=rollback`.
    """
    host_root = _project_host_root_from_admin_ui_container()
    host_docker_sock = _docker_sock_host_path_from_admin_ui_container()
    sha = _current_project_head_sha()
    tag = _updater_image_tag_for_sha(sha)

    from_job_id_raw = (body.from_job_id or "").strip()
    if not from_job_id_raw:
        raise HTTPException(status_code=400, detail="from_job_id is required")
    try:
        from_job_id = uuid.UUID(from_job_id_raw).hex
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid from_job_id format")

    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    jobs_dir = os.path.join(project_root, ".agent", "updates", "jobs")
    src_state_path = os.path.join(jobs_dir, f"{from_job_id}.json")
    if not os.path.exists(src_state_path):
        raise HTTPException(status_code=404, detail="Source update job not found")

    import json
    from datetime import datetime, timezone

    src_job = {}
    try:
        with open(src_state_path, "r", encoding="utf-8") as f:
            src_job = json.load(f) or {}
    except Exception:
        src_job = {}

    if not isinstance(src_job, dict):
        src_job = {}

    include_ui = bool(src_job.get("include_ui"))
    pre_update_branch = src_job.get("pre_update_branch")
    pre_update_branch = pre_update_branch.strip() if isinstance(pre_update_branch, str) else None
    backup_dir_rel = src_job.get("backup_dir_rel")
    backup_dir_rel = backup_dir_rel.strip() if isinstance(backup_dir_rel, str) else None
    update_cli_host = bool(src_job.get("update_cli_host", True))
    cli_install_path = _validate_cli_install_path(src_job.get("cli_install_path"))
    force_active_calls = bool(body.force_active_calls)
    from services.update_preflight import check as check_update_preflight
    saved_plan = src_job.get("plan") or {}
    rollback_services = [service for service in saved_plan.get("services_rebuild", ())
                         if include_ui or service != "admin_ui"]
    restarts = [service for service in saved_plan.get("services_restart", ())
                if include_ui or service != "admin_ui"]
    if not rollback_services and not restarts:
        rollback_services = ["ai_engine"] + (["admin_ui"] if include_ui else [])
        try:
            def local_ai_exists():
                client = docker.from_env(timeout=2)
                try:
                    existing = client.containers.list(all=True,
                        filters={"label": "com.docker.compose.service=local_ai_server"})
                    return any(any(mount.get("Source") == host_root for mount in container.attrs.get("Mounts", []))
                               or container.attrs.get("Config", {}).get("Labels", {}).get("com.docker.compose.project.working_dir") == host_root
                               for container in existing)
                finally:
                    close = getattr(client, "close", None)
                    if close is not None:
                        close()
            if await _update_docker_io(local_ai_exists) or "local_ai_server" in (src_job.get("pre_update_running_services") or []):
                rollback_services.append("local_ai_server")
        except Exception as error:
            raise HTTPException(409, "Cannot verify the previous version's images. Check the Docker connection on Home, then retry.") from error
    await asyncio.to_thread(check_update_preflight, host_root, rollback_services)

    source_status = await asyncio.to_thread(_rollback_source_status, src_job)
    if not source_status["available"]:
        raise HTTPException(status_code=409, detail=source_status["reason"])
    job_id = uuid.uuid4().hex

    try:
        log_path = os.path.join(jobs_dir, f"{job_id}.log")
        payload = {
            "job_id": job_id,
            "type": "rollback",
            "rollback_from_job_id": from_job_id,
            "status": "starting",
            "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "finished_at": None,
            "include_ui": include_ui,
            "update_cli_host": update_cli_host,
            "cli_install_path": cli_install_path,
            "exit_code": None,
            "log_path": log_path,
            "repo_root": host_root,
            "force_active_calls": force_active_calls,
        }
        if source_status.get("expected_sha"):
            payload["pre_update_sha"] = source_status["expected_sha"]
        if pre_update_branch:
            payload["ref"] = pre_update_branch
            payload["pre_update_branch"] = pre_update_branch
        if backup_dir_rel:
            payload["backup_dir_rel"] = backup_dir_rel
        await _update_docker_io(_reserve_update_job, job_id, payload)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to reserve rollback job: %s", e)
        raise HTTPException(status_code=500, detail="Failed to reserve rollback job")

    try:
        tag = await asyncio.to_thread(_ensure_updater_image_for_ref, host_root, tag, prefer_pull_ref=None, allow_build=True)
    except HTTPException as e:
        await _update_docker_io(_mark_update_job_failed, job_id, str(e.detail))
        raise
    except Exception as e:
        logger.exception("Failed to prepare updater image for rollback: %s", e)
        await _update_docker_io(_mark_update_job_failed, job_id, "Failed to prepare updater image")
        raise HTTPException(status_code=500, detail="Failed to prepare updater image") from e

    name = f"aava-rollback-{job_id[:12]}"

    volumes = {
        host_root: {"bind": host_root, "mode": "rw"},
        host_docker_sock: {"bind": "/var/run/docker.sock", "mode": "rw"},
    }
    env = {
        "PROJECT_ROOT": host_root,
        "BUILDX_BUILDER": os.environ.get("BUILDX_BUILDER") or "default",
        "AAVA_UPDATE_MODE": "rollback",
        "AAVA_UPDATE_JOB_ID": job_id,
        "AAVA_UPDATE_ROLLBACK_FROM_JOB": from_job_id,
        # Prefer the include_ui setting from the source job as a fallback for older jobs.
        "AAVA_UPDATE_INCLUDE_UI": "true" if include_ui else "false",
        "AAVA_UPDATE_UPDATE_CLI_HOST": "true" if update_cli_host else "false",
        "AAVA_UPDATE_BUILD_CLI_FROM_SOURCE": "true",
        "AAVA_UPDATE_FORCE_ACTIVE_CALLS": "true" if force_active_calls else "false",
    }
    if cli_install_path:
        env["AAVA_UPDATE_CLI_INSTALL_PATH"] = cli_install_path

    try:
        client = await _prepare_update_runner_client(job_id)
    except Exception:
        await _update_docker_io(_mark_update_job_failed, job_id, "Failed to verify runner daemon before launch")
        raise HTTPException(status_code=500, detail="Failed to verify runner daemon before launch; no runner was requested") from None

    try:
        await _update_docker_io(client.containers.run,
            tag,
            environment=env,
            volumes=volumes,
            name=name,
            detach=True,
            auto_remove=True,
        )
    except Exception:
        logger.warning("Rollback runner receipt is uncertain for job %s", job_id)
        raise HTTPException(
            status_code=503,
            detail=f"Runner startup is unconfirmed for job {job_id}. Follow this job in System → Updates → Recent Runs before any retry. The existing reservation is retained until actual completion or verified cancellation.",
        ) from None
    finally:
        await _update_docker_io(_close_update_client, client)

    return UpdateRollbackResponse(job_id=job_id)


class UpdateJobResponse(BaseModel):
    job: dict
    log_tail: Optional[str] = None


class UpdateCancelRequest(BaseModel):
    expected_state: str


@router.post("/updates/jobs/{job_id}/cancel", response_model=UpdateJobResponse)
@policy(ADMIN)
async def updates_cancel(job_id: str, body: UpdateCancelRequest,
                         person: Principal = Depends(get_principal)):
    """Acknowledge an absent interrupted runner without stopping any process."""
    if person is None or person.kind != "user" or not person.is_admin or person.on_behalf_of is not None:
        raise HTTPException(403, "An authenticated administrator session is required")
    try:
        canonical_id = uuid.UUID(job_id).hex
    except ValueError:
        raise HTTPException(400, "Invalid job_id format") from None
    from pathlib import Path
    client = None
    try:
        root = Path(os.getenv("PROJECT_ROOT", "/app/project"))
        original = update_job_control.read_job(root / ".agent/updates/jobs" / (canonical_id + ".json"), canonical_id)
        host_root = original.get("repo_root")
        if not isinstance(host_root, str) or not os.path.isabs(host_root):
            raise update_job_control.Blocked("This job has no verified installation identity. No job was marked stopped.")
        client = await _update_docker_io(docker.from_env, timeout=2, discard=_close_update_client)
        def cancel_and_audit():
            result = update_job_control.cancel_stopped_job(root, host_root, canonical_id,
                body.expected_state, actor=person.id, client=client)
            logger.info("Update job %s marked stopped by operator %s", canonical_id, _sanitize_for_log(person.name))
            return result
        result = await _update_docker_io(cancel_and_audit)
        return UpdateJobResponse(job=result)
    except update_job_control.Blocked as error:
        raise HTTPException(409, str(error)) from None
    except update_job_control.OutcomeUnknown as error:
        raise HTTPException(503, str(error)) from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(409, "Runner verification is unavailable. Refresh this job; no stopped state was confirmed.") from None
    finally:
        if client is not None:
            await _update_docker_io(_close_update_client, client)


async def _reconcile_update_job(job: dict) -> dict:
    from pathlib import Path
    client = None
    try:
        host_root = job.get("repo_root")
        if not isinstance(host_root, str) or not os.path.isabs(host_root):
            raise ValueError("unverified installation")
        client = await _update_docker_io(docker.from_env, timeout=2, discard=_close_update_client)
        result = await _update_docker_io(
            update_job_control.reconcile_job, Path(os.getenv("PROJECT_ROOT", "/app/project")),
            host_root, job["job_id"], job["control_version"], client=client,
        )
    except Exception:
        result = {"state": "unknown", "can_cancel": False,
                  "detail": "AVA cannot confirm whether this update stopped. Check Docker access and refresh this job."}
    finally:
        if client is not None:
            await _update_docker_io(_close_update_client, client)
    return result


class UpdateJobLogResponse(BaseModel):
    job_id: str
    log: str


class UpdateImageStatusResponse(BaseModel):
    status: dict


def _tail_text_file(path: str, max_lines: int = 250, max_bytes: int = 512 * 1024) -> str:
    """
    Return the last `max_lines` lines of a text file without reading the entire file into memory.
    """
    if max_lines < 1:
        max_lines = 1
    if max_bytes < 4 * 1024:
        max_bytes = 4 * 1024

    try:
        file_size = os.path.getsize(path)
        if file_size <= 0:
            return ""

        with open(path, "rb") as f:
            chunk_size = 32 * 1024
            pos = file_size
            remaining = min(file_size, max_bytes)
            data = b""

            while remaining > 0:
                read_size = min(chunk_size, remaining)
                pos -= read_size
                f.seek(pos)
                chunk = f.read(read_size)
                data = chunk + data
                if data.count(b"\n") >= max_lines + 1:
                    break
                remaining -= read_size

        text = data.decode("utf-8", errors="replace")
        lines = text.splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


class UpdateHistoryItem(BaseModel):
    job: dict


class UpdateHistoryResponse(BaseModel):
    jobs: list[dict]
    cli_receipts: list[dict]


@router.get("/updates/updater-image/status", response_model=UpdateImageStatusResponse)
async def updates_updater_image_status():
    return UpdateImageStatusResponse(status=_read_updater_image_status())


@router.get("/updates/history", response_model=UpdateHistoryResponse)
async def updates_history(limit: int = 10):
    """
    Return the most recent update jobs (summary).

    Independently limit the web control spool and the display-only CLI results.
    """
    if limit < 1:
        limit = 1
    if limit > 25:
        limit = 25

    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    jobs_dir = os.path.join(project_root, ".agent", "updates", "jobs")

    import glob
    import json
    from datetime import datetime

    def _parse_dt(s: Optional[str]) -> Optional[datetime]:
        if not s:
            return None
        try:
            # Most of our timestamps are Zulu ISO.
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None

    items: list[tuple[float, dict]] = []
    for path in glob.glob(os.path.join(jobs_dir, "*.json")):
        job_id = os.path.splitext(os.path.basename(path))[0]
        try:
            job, _state_path, _log_path = _read_update_job(job_id)
        except Exception:
            continue

        # Sort key: finished_at > started_at > mtime.
        st = _parse_dt(job.get("finished_at")) or _parse_dt(job.get("started_at"))
        ts = st.timestamp() if st else os.path.getmtime(path)
        items.append((ts, job))

    items.sort(key=lambda x: x[0], reverse=True)
    from services.rollback_guidance import newest_update
    newest = newest_update(jobs=[job for _, job in items[:25]])
    selected = [j for _, j in items[:limit]]
    branch_cache = {}
    for job in selected:
        if job.get("origin") == "host_cli":
            job["origin"] = "cli"
            job["private_backup"] = job.get("backup_state") == "verified"
        else:
            job["origin"] = "web"
        job["rollback_source"] = await asyncio.to_thread(_rollback_source_for_read, job, branch_cache, newest)
        if isinstance(job.get("build_failure"), dict):
            from services.update_build_retry import availability
            job["build_retry"] = await asyncio.to_thread(availability, project_root, job.get("job_id", ""), _current_project_head_sha())
    try:
        receipts = await asyncio.to_thread(update_observations.cli_history, project_root, limit)
    except OSError:
        # Optional history must not interrupt discovery of an active web job.
        logger.warning("CLI update history is unavailable")
        receipts = []
    return UpdateHistoryResponse(jobs=selected, cli_receipts=receipts)


_ROLLBACK_POINT_COVERS = ["config", "compose"]
_ROLLBACK_POINT_EXCLUDES = "Call history and recordings are not touched."
_DEFAULT_UPDATE_DOWNTIME_SECONDS = 120


def _list_update_job_ids(jobs_dir: str) -> list[str]:
    return [n[:-5] for n in os.listdir(jobs_dir) if n.endswith(".json")]


def _successful_update_jobs() -> list[dict]:
    """Successful update (not rollback) jobs, newest first. Blocking; OSError if unreadable."""
    jobs_dir = _updates_jobs_dir()
    if not os.path.isdir(jobs_dir):
        return []
    found = []
    for job_id in _list_update_job_ids(jobs_dir):
        job, _state_path, _log_path = _read_update_job(job_id)
        if job.get("status") != "success" or job.get("type", "update") != "update":
            continue
        when = _parse_update_dt(job.get("finished_at")) or _parse_update_dt(job.get("started_at"))
        if when is not None:
            found.append((when.timestamp(), job))
    found.sort(key=lambda item: item[0], reverse=True)
    return [job for _, job in found]


def _release_tag_for_sha(sha: str) -> Optional[str]:
    root = os.getenv("PROJECT_ROOT", "/app/project")
    try:
        proc = subprocess.run(
            ["git", "-c", f"safe.directory={root}", "-C", root, "describe", "--tags", "--abbrev=0", "--match", "v*", sha],
            capture_output=True, text=True, timeout=1.5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    tag = (proc.stdout or "").strip()
    return tag if proc.returncode == 0 and _parse_semver_tag(tag) else None


def _rollback_point() -> dict:
    root = os.getenv("PROJECT_ROOT", "/app/project")
    for job in _successful_update_jobs():
        rel, branch, sha = job.get("backup_dir_rel"), job.get("pre_update_branch"), job.get("pre_update_sha")
        if not (isinstance(rel, str) and rel and isinstance(branch, str) and branch.strip()):
            continue
        if os.path.isabs(rel) or ".." in rel.split("/") or not os.path.isdir(os.path.join(root, rel)):
            continue
        tag = _release_tag_for_sha(sha) if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) else None
        return {
            "available": True,
            "job_id": job.get("job_id"),
            "restores_version": tag[1:] if tag else None,
            "restores_ref": branch.strip(),
            "taken_at": job.get("started_at"),
            "covers": list(_ROLLBACK_POINT_COVERS),
            "excludes_note": _ROLLBACK_POINT_EXCLUDES,
        }
    return {"available": False, "job_id": None, "restores_version": None, "restores_ref": None,
            "taken_at": None, "covers": None, "excludes_note": None}


def _expected_update_downtime_seconds() -> int:
    """Last successful update's measured engine restart, rounded up to 30 s; else about 2 minutes."""
    jobs = _successful_update_jobs()
    measured = jobs[0].get("engine_restart_seconds") if jobs else None
    if isinstance(measured, (int, float)) and not isinstance(measured, bool) and measured > 0:
        return int(-(-measured // 30) * 30)
    return _DEFAULT_UPDATE_DOWNTIME_SECONDS


@router.get("/updates/rollback-point")
async def updates_rollback_point():
    """The backup the updater saved for the most recent successful update job."""
    try:
        return await asyncio.to_thread(_rollback_point)
    except Exception:
        logger.warning("Update rollback point unavailable", exc_info=True)
        raise HTTPException(status_code=503, detail="Update status is not available") from None


@router.get("/updates/impact")
async def updates_impact(
    target: Literal["stable", "main", "custom"] = "main",
    ref: Optional[str] = None,
    include_ui: bool = False,
    include_cli: bool = False,
):
    """Read-only summary for the Proceed confirm, from the last matching preview."""
    if target == "main":
        target_ref = "main"
    elif not ref:
        raise HTTPException(status_code=422, detail="ref is required for this target")
    else:
        try:
            target_ref = _validate_git_ref(ref)
        except HTTPException:
            raise HTTPException(status_code=422, detail="Invalid ref") from None
        if target == "stable" and not _parse_semver_tag(target_ref):
            raise HTTPException(status_code=422, detail="Stable target must be a release tag")

    try:
        downtime = await asyncio.to_thread(_expected_update_downtime_seconds)
    except Exception:
        logger.warning("Update history unavailable for impact", exc_info=True)
        raise HTTPException(status_code=503, detail="Update status is not available") from None
    calls, head, release = await asyncio.gather(
        _check_active_calls(),
        asyncio.to_thread(_current_project_head_sha),
        asyncio.to_thread(_running_release),
        return_exceptions=True,
    )
    if isinstance(calls, BaseException):
        calls = {"active_calls": 0, "reachable": False}
    preview = _update_previews.get((target_ref, bool(include_ui)))
    return {
        "target_version": target_ref[1:] if target == "stable" else None,
        "target_source": target,
        "target_ref": target_ref,
        "from_version": None if isinstance(release, BaseException) or release.get("version") == "unknown" else release.get("version"),
        "from_ref": preview["current_branch"] if preview else None,
        "from_commit": head[:7] if isinstance(head, str) and head else None,
        "containers_restarting": list(preview["services"]) if preview else [],
        "calls_in_progress": calls.get("active_calls") if calls.get("reachable") else None,
        "calls_in_progress_known": bool(calls.get("reachable")),
        "rollback_point_taken_first": True,
        "expected_downtime_seconds": downtime,
        "preview_available": preview is not None,
        # D133: never installs optional services; installed ones are refreshed last, non-blocking.
        "optional_services": OPTIONAL_SERVICES_RULE,
    }


def _interruption_journal_matches(root, expected):
    """Observe root-private journal metadata only; never open its contents."""
    import stat
    from pathlib import Path
    from services.upgrade_prep_gate import file_identity
    if (not isinstance(expected,list) or len(expected)!=9
            or any(not isinstance(v,str) or re.fullmatch(r'0|[1-9][0-9]{0,19}',v) is None for v in expected)):
        return False
    descriptors=[]
    try:
        root=Path(root)
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);descriptors.append(fd)
        edges=[]
        for name in ('.agent','updates'):
            before=os.stat(name,dir_fd=fd,follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode) or before.st_mode&2:return False
            child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);descriptors.append(child)
            if file_identity(before)!=file_identity(os.fstat(child)):return False
            edges.append((fd,name,child,before));fd=child
        metadata=os.stat('pending-docker.json',dir_fd=fd,follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink!=1 or metadata.st_mode&0o077 or metadata.st_size>16384:
            return False
        if [str(v) for v in file_identity(metadata)]!=expected:return False
        for parent,name,child,before in edges:
            if file_identity(before)!=file_identity(os.fstat(child)) or file_identity(before)!=file_identity(os.stat(name,dir_fd=parent,follow_symlinks=False)):return False
        return file_identity(os.fstat(descriptors[0]))==file_identity(root.lstat())
    except (OSError,ValueError,TypeError):
        return False
    finally:
        for fd in reversed(descriptors):os.close(fd)


def _validated_interruption_projection(value, host, target, ref, checkout):
    if (not isinstance(value,dict) or type(value.get('version')) is not int or value['version'] != 1
            or value.get('target_sha') != target):
        return None
    for key in ('base_sha','actual_sha'):
        if not isinstance(value.get(key),str) or re.fullmatch(r'[a-f0-9]{40}',value[key]) is None:
            return None
    if value['actual_sha'] != _current_project_head_sha():
        return None
    pending = {}
    for key in ('rebuild','restart'):
        services = value.get(key)
        if (not isinstance(services,list) or len(services)>3 or len(set(services))!=len(services)
                or any(service not in ('ai_engine','admin_ui','local_ai_server') for service in services)):
            return None
        pending[key] = services
    actual = value['actual_sha']
    command = ('cd '+shlex.quote(host)+' && test "$(git --git-dir=.git --work-tree=. rev-parse HEAD)" = '+shlex.quote(actual)
        +' && AAVA_UPDATE_RESOLVED_SHA='+shlex.quote(target)
        +' agent update --remote origin --ref '+shlex.quote(ref)
        +' --checkout='+('true' if checkout else 'false')
        +' --local-changes=abort --rebuild=auto --include-ui=true --self-update=false')
    return dict(source_before=value['base_sha'],source_after=actual,pending_docker=pending,finish_command=command)


def _interrupted_update_observation(root, job):
    """Project bound pending work for a failed job, without granting retry authority.

    The journal's command is deliberately ignored. The displayed command is
    reconstructed from validated identities and retains the CLI's own guards.
    """
    import json
    import stat
    from pathlib import Path
    from services.upgrade_prep_gate import file_identity
    if job.get("status") not in ("failed", "validation_failed"):
        return None
    descriptors = []
    try:
        host = _project_host_root_from_admin_ui_container()
        if job.get("repo_root") != host or not isinstance(host, str) or not os.path.isabs(host):
            return None
        target = job.get("resolved_target_commit")
        if not isinstance(target, str) or re.fullmatch(r"[a-f0-9]{40}", target) is None:
            return None
        ref = _validate_git_ref(job.get("ref"))
        checkout = job.get("checkout")
        if type(checkout) is not bool:
            return None
        facts = job.get("interrupted_update_facts")
        if facts is not None:
            if (not isinstance(facts,dict) or set(facts)!={'schema_version','target_commit','source_before','source_after','pending_docker','journal_identity'}
                    or not isinstance(facts.get('pending_docker'),dict) or set(facts['pending_docker'])!={'rebuild','restart'}):
                return None
            # Facts were published by the existing checkout-owner runner into
            # its readable result. Admin never opens a root-private journal.
            value = dict(version=facts['schema_version'],target_sha=facts['target_commit'],
                base_sha=facts['source_before'],actual_sha=facts['source_after'],**facts['pending_docker'])
            if not _interruption_journal_matches(root,facts['journal_identity']):
                return None
            result = _validated_interruption_projection(value, host, target, ref, checkout)
            return result if _interruption_journal_matches(root,facts['journal_identity']) else None
        root = Path(root)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(fd)
        edges = []
        for name in (".agent", "updates"):
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISDIR(before.st_mode) or before.st_mode & 2:
                return None
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            descriptors.append(child)
            if file_identity(before) != file_identity(os.fstat(child)):
                return None
            edges.append((fd, name, child, before))
            fd = child
        name = "pending-docker.json"
        before = os.stat(name,dir_fd=fd,follow_symlinks=False)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > 16384
                or before.st_uid != os.geteuid() or before.st_mode & 0o077):
            return None
        journal = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        descriptors.append(journal)
        if file_identity(before) != file_identity(os.fstat(journal)):
            return None
        raw = os.read(journal,16385)
        from services.upgrade_prep_gate import canonical
        value = canonical('record')._decode(raw)
        if file_identity(before) != file_identity(os.fstat(journal)) or file_identity(before) != file_identity(os.stat(name,dir_fd=fd,follow_symlinks=False)):
            return None
        for parent, name, child, metadata in edges:
            if file_identity(metadata) != file_identity(os.fstat(child)) or file_identity(metadata) != file_identity(os.stat(name,dir_fd=parent,follow_symlinks=False)):
                return None
        if file_identity(os.fstat(descriptors[0])) != file_identity(root.lstat()):
            return None
        return _validated_interruption_projection(value, host, target, ref, checkout)
    except Exception:
        # Optional observation must not hide the durable failed-job result
        # when Docker, Git or a concurrently replaced source is unavailable.
        logger.info("update_recovery_observation=unavailable")
        return None
    finally:
        for descriptor in reversed(descriptors):os.close(descriptor)


@router.get("/updates/jobs/{job_id}", response_model=UpdateJobResponse)
async def updates_job(job_id: str, reconcile: bool = False):
    job_id_raw = (job_id or "").strip()
    if not job_id_raw:
        raise HTTPException(status_code=400, detail="Invalid job_id format")
    try:
        job_id = uuid.UUID(job_id_raw).hex
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid job_id format")
    jobs_dir = _updates_jobs_dir()
    state_path = os.path.join(jobs_dir, f"{job_id}.json")
    log_path = os.path.join(jobs_dir, f"{job_id}.log")

    if not os.path.exists(state_path) and not os.path.exists(log_path):
        raise HTTPException(status_code=404, detail="Update job not found")

    job, _state_path, log_path = _read_update_job(job_id)
    if job.get("record_unavailable"):
        job["runner_reconciliation"] = {"state": "unknown", "can_cancel": False,
            "detail": "This saved update record cannot be read. Keep it and its locks unchanged; follow the host recovery checks."}
    elif _needs_update_reconciliation(job, reconcile):
        observation = await _reconcile_update_job(job)
        if observation.get("state") == "terminal":
            refreshed, _state_path, log_path = _read_update_job(job_id)
            if refreshed.get("recorded_status") == observation.get("status"):
                job = refreshed
            else:
                job["runner_reconciliation"] = {"state": "unknown", "can_cancel": False,
                    "detail": "The saved result changed while AVA checked it. Refresh this job."}
        else:
            job["runner_reconciliation"] = observation

    tail = None
    if os.path.exists(log_path):
        tail = _tail_text_file(log_path, max_lines=250)

    # One fresh commit read per poll; only refusals need bounded dated history.
    job["rollback_source"] = await asyncio.to_thread(_rollback_source_status, job)
    if isinstance(job.get("build_failure"), dict):
        from services.update_build_retry import availability
        job["build_retry"] = await asyncio.to_thread(availability, os.getenv("PROJECT_ROOT", "/app/project"), job_id, _current_project_head_sha())
    # Never reuse a saved/provided projection; this is a current, bounded read.
    job.pop("interrupted_update", None)
    interruption = await _update_docker_io(_interrupted_update_observation, os.getenv("PROJECT_ROOT", "/app/project"), job)
    job.pop("interrupted_update_facts", None)
    if interruption is not None:
        job["interrupted_update"] = interruption
    return UpdateJobResponse(job=job, log_tail=tail)


@router.get("/updates/jobs/{job_id}/log", response_model=UpdateJobLogResponse)
async def updates_job_log(job_id: str):
    job_id_raw = (job_id or "").strip()
    if not job_id_raw:
        raise HTTPException(status_code=400, detail="Invalid job_id format")
    try:
        job_id = uuid.UUID(job_id_raw).hex
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid job_id format")

    jobs_dir = _updates_jobs_dir()
    log_path = os.path.join(jobs_dir, f"{job_id}.log")
    if not os.path.exists(log_path):
        raise HTTPException(status_code=404, detail="Update job log not found")

    max_log_bytes = 5 * 1024 * 1024
    try:
        if os.path.getsize(log_path) > max_log_bytes:
            raise HTTPException(status_code=413, detail="Update job log is too large to return inline")

        def _read_log() -> str:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()

        return UpdateJobLogResponse(job_id=job_id, log=await asyncio.to_thread(_read_log))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to read update job log")


# ============================================================================
# Asterisk Config Discovery (AAVA: Asterisk Setup Page)
# ============================================================================

_COMMON_REQUIRED_MODULES = [
    "res_ari",
    "res_stasis",
    "chan_pjsip",
    "res_http_websocket",
]


def _required_modules_for_transport(transport: str) -> list[str]:
    """Return only the modules needed by the selected media transport."""
    normalized = str(transport or "externalmedia").strip().lower()
    if normalized == "audiosocket":
        return [*_COMMON_REQUIRED_MODULES, "app_audiosocket"]
    if normalized == "websocket":
        return [
            *_COMMON_REQUIRED_MODULES,
            "res_ari_channels",
            "chan_websocket",
            "res_websocket_client",
        ]
    return list(_COMMON_REQUIRED_MODULES)


def _read_merged_config_dict_for_system() -> dict:
    """Read the effective YAML config with the engine's override semantics."""
    from .config import _read_merged_config_dict

    return _read_merged_config_dict()


def _set_websocket_capability(live: dict) -> None:
    """Attach a fail-closed, requested-mode-specific capability result."""
    if live.get("audio_transport") != "websocket":
        return
    try:
        from src.config import media_websocket_capability_reason
        from src.media_transport_capabilities import resolve_media_websocket_control

        version = live.get("asterisk_version")
        requested = live.get("websocket_control_format", "json")
        effective = resolve_media_websocket_control(version, requested)
        live["websocket_effective_control_format"] = effective
        live["websocket_media_supported"] = effective is not None
        live["websocket_media_reason"] = media_websocket_capability_reason(version, requested)
    except Exception:
        live["websocket_media_supported"] = False
        live["websocket_media_reason"] = "Asterisk Media WebSocket compatibility could not be verified."


def _resolve_app_name() -> str:
    """Resolve the ARI app name from YAML config, env, or default."""
    try:
        merged_cfg = _read_merged_config_dict_for_system()

        ast_cfg = merged_cfg.get("asterisk") or {}
        if isinstance(ast_cfg, dict) and ast_cfg.get("app_name"):
            return str(ast_cfg["app_name"]).strip()
    except Exception:
        pass
    return (
        _dotenv_value("ASTERISK_APP_NAME")
        or _dotenv_value("ASTERISK_ARI_APP")
        or os.environ.get("ASTERISK_APP_NAME")
        or os.environ.get("ASTERISK_ARI_APP")
        or "asterisk-ai-voice-agent"
    )


async def _engine_health_payload() -> Optional[dict]:
    """Return the AI engine `/health` JSON object, or None when no candidate answers."""
    import httpx

    env_url = ((await asyncio.to_thread(_dotenv_value, "HEALTH_CHECK_AI_ENGINE_URL")) or "").strip()
    if not env_url:
        env_url = (os.getenv("HEALTH_CHECK_AI_ENGINE_URL") or "").strip()
    candidates: List[str] = []
    for url in (
        env_url,
        "http://127.0.0.1:15000/health",
        "http://ai_engine:15000/health",
        "http://ai-engine:15000/health",
        "http://host.docker.internal:15000/health",
    ):
        if url and url not in candidates:
            candidates.append(url)

    # Split connect/read timeout + transport-level retries so a single RST/jitter on a
    # localhost connect (the engine loop can briefly stall under call load) does not make
    # the whole probe fail and the card flap.
    timeout = httpx.Timeout(3.0, connect=2.0)
    transport = httpx.AsyncHTTPTransport(retries=2)
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            for url in candidates:
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict):
                            return data
                except Exception:
                    continue
    except Exception as e:
        logger.debug("Engine health unavailable: %s", e)
    return None


async def _engine_health_ari_connected() -> Optional[bool]:
    """
    Read the AI engine's authoritative, reconnect-supervised ARI connection state
    from its `/health` endpoint (top-level `ari_connected`).

    This is the same sticky flag the engine derives from its ARI reconnect supervisor
    (`src/ari_client.py`), so it does not flap on a single transient REST hiccup the way
    a fresh per-poll probe to Asterisk's ARI port does.

    Returns:
      - True/False: the engine's reported ARI state
      - None: the engine health was unavailable (caller should fall back to a direct probe)
    """
    data = await _engine_health_payload()
    val = data.get("ari_connected") if data else None
    # 200 but the field is missing/invalid (schema drift): don't assert "disconnected" —
    # signal unknown so the caller falls back to the direct probe instead of mis-reporting.
    return val if isinstance(val, bool) else None


async def _probe_asterisk_ari(settings: dict, live: dict) -> None:
    """
    Direct ARI probe to Asterisk (fallback when the engine's ARI state is unavailable).

    Mutates `live` in place: sets `ari_reachable`, `asterisk_version`, `uptime`,
    `last_reload`, `modules`, and `app_registered`.

    Hardened vs. a single throwaway request: a retrying transport plus a split
    connect/read timeout so a single connect RST/jitter (e.g. FreePBX "Apply Config"
    briefly dropping the ARI HTTP listener) doesn't yield a spurious `False`.
    """
    import httpx

    host = settings["host"]
    base_url = f"{settings['scheme']}://{host}:{settings['port']}"
    verify = settings["ssl_verify"] if settings["scheme"] == "https" else True
    auth = (settings["username"], settings["password"])

    timeout = httpx.Timeout(5.0, connect=3.0)
    transport = httpx.AsyncHTTPTransport(retries=2, verify=verify)

    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            # 1. Asterisk info
            try:
                resp = await client.get(f"{base_url}/ari/asterisk/info", auth=auth)
                if resp.status_code == 200:
                    data = resp.json()
                    live["ari_reachable"] = True
                    live["asterisk_version"] = (data.get("system") or {}).get("version")
                    live["uptime"] = (data.get("status") or {}).get("startup_time")
                    live["last_reload"] = (data.get("status") or {}).get("last_reload_time")
            except Exception:
                pass

            if not live["ari_reachable"]:
                return

            # 2. Modules check
            try:
                resp = await client.get(f"{base_url}/ari/asterisk/modules", auth=auth)
                if resp.status_code == 200:
                    all_modules = resp.json()
                    for req_mod in _required_modules_for_transport(
                        live.get("audio_transport", "externalmedia")
                    ):
                        matched = None
                        for m in all_modules:
                            name = m.get("name", "")
                            if req_mod in name:
                                matched = m
                                break
                        if matched:
                            live["modules"][req_mod] = matched.get("status", "Unknown")
                        else:
                            live["modules"][req_mod] = "Not Found"
            except Exception:
                pass

            # 3. App registration check
            try:
                # Let Asterisk close TLS after the final response. Otherwise
                # tearing down the HTTPX pool can produce SSL_shutdown errors.
                if settings["scheme"] == "https":
                    client.headers["Connection"] = "close"
                resp = await client.get(f"{base_url}/ari/applications", auth=auth)
                if resp.status_code == 200:
                    apps = resp.json()
                    app_name = live["app_name"]
                    # The app list was authoritatively determined — record that so callers
                    # don't override a genuine "not registered" result with an assumption.
                    live["_app_registration_checked"] = True
                    for app in apps:
                        if app.get("name") == app_name:
                            live["app_registered"] = True
                            break
            except Exception:
                pass

    except Exception as e:
        logger.debug("Live ARI checks failed: %s", e)


@router.get("/asterisk-status")
async def asterisk_status():
    """
    Combined Asterisk config status for the Admin UI Asterisk Setup page.

    Returns:
      - mode: "local" or "remote" based on ASTERISK_HOST
      - manifest: contents of data/asterisk_status.json (from preflight.sh) or null
      - live: real-time ARI checks (info, modules, app registration)

    `live.ari_reachable` prefers the engine's sticky, reconnect-supervised ARI state
    (engine `/health` → `ari_connected`) so it does not flap on a single transient
    probe failure. It falls back to a hardened direct ARI probe only when the engine
    health is unavailable.
    """
    import asyncio
    import json as _json

    # `.env` reads inside _ari_env_settings() (_dotenv_value ×6) are synchronous disk
    # I/O — keep them off the event loop per the "never block the event loop" rule.
    settings = await asyncio.to_thread(_ari_env_settings)
    host = settings["host"]

    # Determine mode
    mode = "local" if await is_local_ari(host) else "remote"

    # --- Read preflight manifest ---
    manifest = None
    project_root = os.getenv("PROJECT_ROOT", "/app/project")
    manifest_path = os.path.join(project_root, "data", "asterisk_status.json")
    try:
        if os.path.exists(manifest_path):
            with open(manifest_path, "r") as f:
                manifest = _json.load(f)
    except Exception as e:
        logger.debug("Could not read asterisk manifest: %s", e)

    # --- Live ARI checks ---
    live = {
        "ari_reachable": False,
        "asterisk_version": None,
        "uptime": None,
        "last_reload": None,
        "app_registered": False,
        "app_name": await asyncio.to_thread(_resolve_app_name),
        "audio_transport": "externalmedia",
        "modules": {},
    }
    try:
        merged_config = await asyncio.to_thread(_read_merged_config_dict_for_system)
        if isinstance(merged_config, dict):
            live["websocket_control_format"] = (merged_config.get("websocket_media") or {}).get("control_format", "json")
        # Engine precedence is YAML first (defaults.py setdefault), env only as fallback.
        configured_transport = merged_config.get("audio_transport") if isinstance(merged_config, dict) else None
        if not configured_transport:
            configured_transport = _dotenv_value("AUDIO_TRANSPORT") or os.getenv("AUDIO_TRANSPORT")
        if configured_transport in {"externalmedia", "audiosocket", "websocket"}:
            live["audio_transport"] = configured_transport
    except Exception:
        logger.debug("Could not resolve selected audio transport for module checks", exc_info=True)

    has_probe_creds = bool(settings.get("username") and settings.get("password"))

    # I3: prefer the engine's authoritative, reconnect-supervised ARI state. The engine
    # already exposes it on /health, so the top-bar pill and the topology row read one
    # truth instead of re-deriving connectivity from a flappy throwaway REST call. This
    # is consulted BEFORE the direct-probe credential gate: the engine's own ARI
    # connection is the source of truth even when THIS service has no ARI probe creds.
    engine_ari = await _engine_health_ari_connected()
    if engine_ari is not None:
        live["ari_reachable"] = engine_ari
        if engine_ari:
            # Enrich the card with version/module/app detail via the direct probe when we
            # have credentials (best-effort; a probe failure must not flip the sticky
            # reachability the engine just confirmed).
            if has_probe_creds:
                try:
                    await _probe_asterisk_ari(settings, live)
                except Exception as e:
                    logger.debug("ARI enrichment probe failed (engine reports connected): %s", e)
            # An engine-confirmed ARI WebSocket means its Stasis app is registered, so a
            # missing/failed enrichment probe must not render a false "Not Registered".
            # But if the probe *did* authoritatively check /ari/applications, preserve its
            # result — it may legitimately disprove registration (e.g. the configured app
            # name changed without an engine restart, so the engine is connected under the
            # old app). Only assume registered when the probe didn't determine the list.
            if not live.pop("_app_registration_checked", False) and not live["app_registered"]:
                live["app_registered"] = True
            live["ari_reachable"] = True
        _set_websocket_capability(live)
        return {"mode": mode, "manifest": manifest, "live": live}

    # Fallback: engine health unavailable. Use the hardened direct probe when we have
    # credentials; otherwise reachability is undeterminable and stays False.
    if not has_probe_creds:
        _set_websocket_capability(live)
        return {"mode": mode, "manifest": manifest, "live": live}
    await _probe_asterisk_ari(settings, live)
    live.pop("_app_registration_checked", None)  # internal signal — keep out of the response
    _set_websocket_capability(live)
    return {"mode": mode, "manifest": manifest, "live": live}


def _saved_transport_status() -> dict:
    """Saved transport block, listener and secret presence; never a secret value."""
    merged = _read_merged_config_dict_for_system()
    transport = merged.get("audio_transport") or _dotenv_value("AUDIO_TRANSPORT") or os.getenv("AUDIO_TRANSPORT")
    if transport not in {"externalmedia", "audiosocket", "websocket"}:
        transport = "externalmedia"
    saved = {"transport": transport, "listener": None, "control_format": None, "output_pacing": None}
    secret = {"env_var": None, "present_in_saved_env": False}
    tls_enabled = False
    if transport == "websocket":
        from src.config import WebSocketMediaConfig

        try:
            ws = WebSocketMediaConfig.model_validate(merged.get("websocket_media") or {})
        except Exception:
            ws = None
        if ws is not None:
            saved.update(listener=f"{ws.bind_host}:{ws.port}", control_format=ws.control_format,
                         output_pacing=ws.output_pacing)
            tls_enabled = ws.tls.enabled
            if ws.auth.required:
                key = ws.auth.password_env
                secret = {"env_var": key, "present_in_saved_env": bool((_dotenv_value(key) or "").strip())}
    else:
        section = merged.get(transport if transport == "audiosocket" else "external_media") or {}
        host = section.get("host" if transport == "audiosocket" else "rtp_host") or "127.0.0.1"
        port = section.get("port" if transport == "audiosocket" else "rtp_port") or (
            8090 if transport == "audiosocket" else 18080)
        saved["listener"] = f"{host}:{port}"
    return {"saved": saved, "secret": secret, "tls_enabled": tls_enabled}


def _running_transport_status(health: dict) -> dict:
    transport = health.get("audio_transport")
    ws = health.get("websocket_media") or {}
    running = {"transport": transport, "listener": None, "listener_bound": None,
               "control_format": None, "output_pacing": None}
    if transport == "websocket":
        address = ws.get("address")
        if isinstance(address, (list, tuple)) and len(address) == 2:
            running["listener"] = f"{address[0]}:{address[1]}"
        running.update(listener_bound=bool(ws.get("listening")),
                       control_format=ws.get("effective_control_format"), output_pacing=ws.get("output_pacing"))
    elif transport == "audiosocket":
        block = health.get("audiosocket") or {}
        if block.get("port"):
            running["listener"] = f"{block.get('bind_host')}:{block.get('port')}"
        running["listener_bound"] = bool(block.get("listening"))
    elif transport == "externalmedia":
        block = health.get("external_media") or {}
        if block.get("rtp_port"):
            running["listener"] = f"{block.get('bind_host')}:{block.get('rtp_port')}"
        running["listener_bound"] = bool(health.get("rtp_server_running"))
    return running


def _transport_differences(saved: dict, running: dict, requested_control: Optional[str]) -> list:
    def split(listener):
        host, _, port = (listener or "").rpartition(":")
        return host or None, port or None

    pairs = [("transport", saved["transport"], running["transport"])]
    if running["listener"] is not None:
        (saved_host, saved_port), (run_host, run_port) = split(saved["listener"]), split(running["listener"])
        pairs += [("listener_host", saved_host, run_host), ("listener_port", saved_port, run_port)]
    if saved["transport"] == running["transport"] == "websocket":
        pairs += [("control_format", saved["control_format"], requested_control),
                  ("output_pacing", saved["output_pacing"], running["output_pacing"])]
    return [{"field": field, "saved": a, "running": b} for field, a, b in pairs
            if b is not None and a != b]


@router.get("/transport-status")
async def get_transport_status():
    """Saved vs running media transport, Asterisk version gate, module probe and secret presence."""
    from src.media_transport_capabilities import resolve_media_websocket_control

    status = await asyncio.to_thread(_saved_transport_status)
    saved = status["saved"]
    health = await _engine_health_payload()
    ws = (health or {}).get("websocket_media") or {}
    running = _running_transport_status(health) if health else None
    differences = _transport_differences(saved, running, ws.get("requested_control_format")) if running else []

    version = ws.get("asterisk_version") or None
    gate = "unknown"
    if version:
        gate = "passed" if resolve_media_websocket_control(version, saved["control_format"] or "json") else "failed"

    if saved["transport"] != "websocket":
        modules = {"required": [], "found": [], "probe": "not_applicable"}
    elif health is None or not ws.get("module_inventory_available"):
        modules = None
    else:
        required = _required_modules_for_transport("websocket")
        absent = set(ws.get("missing_modules") or []) | set(ws.get("non_running_modules") or [])
        modules = {"required": required, "found": [m for m in required if m not in absent],
                   "probe": "ok" if ws.get("modules_ready") and not absent else "failed"}

    return {
        "saved": saved,
        "running": running,
        "saved_matches_running": (not differences) if running else None,
        "differences": differences,
        "asterisk": {"version": version, "media_ws_gate": gate},
        "modules": modules,
        "secret": status["secret"],
        "tls_enabled": status["tls_enabled"],
    }


_CONFIG_STATE_SAFE_FALLBACK = {
    "running_config_hash": None,
    "disk_config_hash": None,
    "apply_required": False,
    "restart_required": False,
    "recommended_apply_method": "none",
    "apply_plan": [],
    "disk_config_valid": True,
    "engine_reachable": False,
}


@router.get("/config-state")
async def get_config_state():
    """
    Proxy GET /config/state from the AI Engine health server.

    Returns the engine's config reconciliation state so the Admin UI frontend
    can show a "restart required" banner without reaching the engine directly.

    On any failure (engine down, timeout, non-200, bad JSON) returns a safe
    fallback with restart_required=false so the banner never false-alarms when
    the engine is simply unreachable.
    """
    import httpx

    engine_url = os.getenv("AI_ENGINE_HEALTH_URL", "http://localhost:15000")
    url = engine_url.rstrip("/") + "/config/state"

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            logger.warning(
                "Engine /config/state returned HTTP %s; using safe fallback",
                resp.status_code,
            )
            return _CONFIG_STATE_SAFE_FALLBACK
        data = resp.json()
        data["engine_reachable"] = True
        if data.get("disk_config_valid") and not await asyncio.to_thread(_caller_policy_matches, data):
            data["caller_policy_confirmed"] = False
            data["apply_required"] = True
            if not data.get("restart_required"):
                data["recommended_apply_method"] = "hot_reload"
        return data
    except Exception as exc:
        logger.debug("Engine /config/state unreachable (%s: %s); using safe fallback", type(exc).__name__, exc)
        return _CONFIG_STATE_SAFE_FALLBACK


@router.get("/connection-check")
@policy(cap("config.read"))
async def connection_check_response(principal: Principal = Depends(get_principal)):
    from services.connection_check import report
    return await report()
