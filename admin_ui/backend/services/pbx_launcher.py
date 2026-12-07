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
from time import monotonic, sleep

import docker
from docker.errors import DockerException, NotFound
from docker.types import LogConfig, Mount


TIME_LIMIT = 60
WIRE_LIMIT = 4 * 1024 * 1024
SOCKET_ONLY = frozenset({"probe_socket", "socket_settings", "registrations", "route_match", "endpoint_inspect", "catalog_read", "member_inspect", "member_observe"})
SOCKET_WRITES = frozenset({"endpoint_execute", "member_execute"})
CURATED_WRITES = frozenset({"curated_execute","endpoint_execute", "member_execute"})
READ_OPS = SOCKET_ONLY | {"curated_inspect"} | {"check_extension", "detect", "read_target", "read_state", "apps"}
MUTATIONS = frozenset({"write_dialplan", "write_ari_user", "restore", "cleanup_stage"}) | CURATED_WRITES
WRITE_OPS = MUTATIONS | {"check_access"}
WRITER_LABEL = "org.ava.pbx-writer.run"
FENCE_SECONDS = 2.0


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


def _writer_barrier(kill_run):
    if kill_run is not None and (not isinstance(kill_run, str) or not re.fullmatch("[0-9a-f]{32}", kill_run)):
        raise Unavailable("invalid_request")
    try:
        client = docker.from_env(timeout=3)
    except DockerException:
        raise Unavailable("writing_helper_unverified") from None
    try:
        deadline = monotonic() + FENCE_SECONDS
        while True:
            # all=True also finds a created, paused, restarting or just-exited helper.
            try:
                rows = client.containers.list(all=True, filters={"label": WRITER_LABEL})
            except NotFound:  # auto-remove raced the SDK's detailed inspect
                rows = None
            if rows == []:
                return
            if rows and kill_run is not None:
                for row in rows:
                    cfg = row.attrs.get("Config", {})
                    host = row.attrs.get("HostConfig", {})
                    if ((cfg.get("Labels") or {}).get(WRITER_LABEL) != kill_run
                            or cfg.get("Entrypoint") != ["python", "-I", "-m", "pbx_helper"]
                            or host.get("ReadonlyRootfs") is not True or host.get("NetworkMode") != "none"
                            or "ALL" not in (host.get("CapDrop") or [])):
                        raise Unavailable("other_writing_helper")
                for row in rows:
                    try:
                        row.remove(force=True)
                    except NotFound:
                        pass
                # Removal's response alone is not proof. Re-enumerate below.
            if monotonic() >= deadline:
                raise Unavailable("writing_helper_present")
            sleep(min(0.05, max(0, deadline - monotonic())))
    except DockerException:
        raise Unavailable("writing_helper_unverified") from None
    finally:
        client.close()


async def writer_barrier(*, kill_run=None):
    await asyncio.to_thread(_writer_barrier, kill_run)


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
    discovery = op in SOCKET_ONLY | SOCKET_WRITES if isinstance(op, str) else False
    if (not isinstance(op, str) or op not in READ_OPS | WRITE_OPS
            or read_only is not (op in READ_OPS) or discovery != (paths.config is None)
            or not _safe_source(paths.socket) or (not discovery and not _safe_source(paths.config))
            or any(type(n) is not int or not 0 < n < 2**32 - 1 for n in (ids.uid, ids.gid))):
        raise Unavailable("invalid_request")
    labels = {}
    if op in MUTATIONS:
        run_id = request.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
            raise Unavailable("invalid_request")
        labels = {WRITER_LABEL: run_id}
    raw = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > WIRE_LIMIT:
        raise Unavailable("invalid_request")
    mounts = [] if discovery else [Mount("/etc/asterisk", paths.config, type="bind", read_only=read_only or op in CURATED_WRITES)]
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
            labels=labels, stdin_open=True, tty=False, network_mode="none", read_only=True, cap_drop=["ALL"],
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
        if not isinstance(request, dict) or not isinstance(request.get("op"), str) or request["op"] not in MUTATIONS:
            return await asyncio.to_thread(_run, request, paths, ids, read_only)
        # Cancelling an awaiting request does not stop to_thread. Keep the
        # caller's journal lock until its launcher thread can no longer send stdin.
        work = asyncio.create_task(asyncio.to_thread(_run, request, paths, ids, read_only))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not work.cancelled():
                work.exception()
            raise
    except Unavailable as exc:
        return {"ok": False, "error": str(exc)}
    except (OSError, DockerException, TypeError, ValueError):
        return {"ok": False, "error": "helper_unavailable"}
