"""Launch one isolated PBX helper and exchange a single private request on attach."""
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import PurePosixPath
import re
import socket
import struct
from threading import Event, Timer
from time import monotonic

import docker
from docker.errors import DockerException, NotFound
from docker.types import LogConfig, Mount


TIME_LIMIT = 60
WIRE_LIMIT = 4 * 1024 * 1024
SOCKET_ONLY = frozenset({"probe_socket", "socket_settings"})
READ_OPS = SOCKET_ONLY | {"detect", "read_target", "read_state", "apps"}
WRITE_OPS = frozenset({"write_dialplan", "write_ari_user", "restore", "check_access"})


@dataclass(frozen=True)
class HostPaths:
    config: str | None
    socket: str


@dataclass(frozen=True)
class HostIds:
    uid: int
    gid: int


class Unavailable(Exception):
    """Carries a fixed public error code only."""


def _safe_source(path):
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        return False
    p = PurePosixPath(path)
    return (str(p) == path and len(p.parts) > 1 and ".." not in p.parts
            and all(ord(c) >= 32 and ord(c) != 127 for c in path))


def _image_id(client, paths):
    explicit = os.getenv("AAVA_ADMIN_UI_CONTAINER_NAME", "").strip()
    candidates = [explicit] if explicit else ["admin_ui", os.getenv("HOSTNAME", "")]
    for name in filter(None, candidates):
        try:
            attrs = client.containers.get(name).attrs
        except NotFound:
            continue
        image = attrs.get("Image", "")
        if attrs.get("State", {}).get("Running") and re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            # The Admin socket may be mounted from a non-standard host path.
            docker_sockets = {"/var/run/docker.sock", "/run/docker.sock"}
            for mount in attrs.get("Mounts", []):
                if mount.get("Destination") in docker_sockets and mount.get("Type") == "bind":
                    source = mount.get("Source")
                    if isinstance(source, str):
                        docker_sockets.add(source)
            for source in map(PurePosixPath, docker_sockets):
                if source == PurePosixPath(paths.socket) or (
                    paths.config and source.is_relative_to(paths.config)
                ):
                    raise Unavailable("unsafe_host_path")
            return image
        break
    raise Unavailable("admin_image_unavailable")


def _read_frames(wire, deadline):
    def exact(count, *, eof=False):
        result = bytearray()
        while len(result) < count:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError()
            wire.settimeout(remaining)
            chunk = wire.recv(min(count - len(result), 65536))
            if not chunk:
                if eof and not result:
                    return None
                raise Unavailable("invalid_helper_response")
            result.extend(chunk)
        return result

    stdout, stderr = bytearray(), bytearray()
    while (header := exact(8, eof=True)) is not None:
        channel, size = struct.unpack(">BxxxI", header)
        if channel not in (1, 2) or len(stdout) + len(stderr) + size > WIRE_LIMIT:
            raise Unavailable("invalid_helper_response")
        (stdout if channel == 1 else stderr).extend(exact(size))
    if stderr:
        if b"No module named pbx_helper" in stderr:
            raise Unavailable("helper_package_missing")
        raise Unavailable("helper_failed")
    try:
        result = json.loads(stdout)
        if type(result) is not dict or type(result.get("ok")) is not bool:
            raise ValueError()
        return result
    except (ValueError, UnicodeError, RecursionError):
        raise Unavailable("invalid_helper_response") from None


def _run(request, paths, ids, read_only):
    op = request.get("op") if isinstance(request, dict) else None
    discovery = op in SOCKET_ONLY if isinstance(op, str) else False
    if (not isinstance(op, str) or op not in READ_OPS | WRITE_OPS
            or read_only is not (op in READ_OPS) or discovery != (paths.config is None)
            or not _safe_source(paths.socket) or (not discovery and not _safe_source(paths.config))
            or any(type(n) is not int or not 0 < n < 2**32 - 1 for n in (ids.uid, ids.gid))):
        raise Unavailable("invalid_request")
    raw = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > WIRE_LIMIT:
        raise Unavailable("invalid_request")
    mounts = [] if discovery else [Mount("/etc/asterisk", paths.config, type="bind", read_only=read_only)]
    mounts.append(Mount("/run/asterisk/asterisk.ctl", paths.socket, type="bind", read_only=True))
    client = container = attachment = None
    complete = False
    timeout = Event()
    watchdog = None
    deadline = monotonic() + TIME_LIMIT
    try:
        client = docker.from_env(timeout=TIME_LIMIT)
        container = client.containers.create(
            image=_image_id(client, paths), entrypoint=["python", "-I", "-m", "pbx_helper"], command=[],
            stdin_open=True, tty=False, network_mode="none", read_only=True, cap_drop=["ALL"],
            user=f"{ids.uid}:{ids.gid}", security_opt=["no-new-privileges"], mounts=mounts,
            tmpfs={"/var/lib/ava-pbx-run": f"rw,nosuid,nodev,noexec,size=8m,mode=0700,uid={ids.uid},gid={ids.gid}"},
            mem_limit="96m", pids_limit=16, auto_remove=True, log_config=LogConfig(type="none"))
        def interrupt():
            timeout.set()
            try:
                container.kill()
            except DockerException:
                pass

        watchdog = Timer(max(0, deadline - monotonic()), interrupt)
        watchdog.daemon = True
        watchdog.start()
        attachment = container.attach_socket(params=dict(stdin=1, stdout=1, stderr=1, stream=1))
        wire = getattr(attachment, "_sock", attachment)
        container.start()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError()
        wire.settimeout(remaining)
        wire.sendall(raw)
        wire.shutdown(socket.SHUT_WR)
        result = _read_frames(wire, deadline)
        if timeout.is_set():
            raise TimeoutError()
        complete = True
        return result
    except (TimeoutError, socket.timeout):
        raise Unavailable("helper_timeout") from None
    except docker.errors.ImageNotFound:
        raise Unavailable("admin_image_unavailable") from None
    except DockerException as exc:
        if timeout.is_set():
            raise Unavailable("helper_timeout") from None
        # Docker error text may contain host paths. Only the stable reason leaves this layer.
        if "bind source path does not exist" in str(exc).lower():
            raise Unavailable("host_path_missing") from None
        raise Unavailable("helper_unavailable") from None
    finally:
        if watchdog is not None:
            watchdog.cancel()
        try:
            if attachment is not None:
                attachment.close()
        finally:
            if container is not None and not complete:
                try:
                    container.kill()
                except DockerException:
                    pass
                try:
                    container.remove(force=True)
                except DockerException:
                    pass
            if client is not None:
                client.close()


async def run_helper(request: dict, *, paths: HostPaths, ids: HostIds, read_only: bool) -> dict:
    try:
        return await asyncio.to_thread(_run, request, paths, ids, read_only)
    except Unavailable as exc:
        return {"ok": False, "error": str(exc)}
    except (OSError, DockerException, TypeError, ValueError):
        return {"ok": False, "error": "helper_unavailable"}
