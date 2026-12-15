"""Create a verified stopped-install recovery copy. Default is read-only planning."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import hashlib
import http.client
import struct
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True

if __package__:
    from . import common, volumes, backup_receipt
else:
    import common
    import volumes
    import backup_receipt

_VOLUME_MAX_ENTRIES = volumes.MAX_ENTRIES
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_SELECTORS = (
    "COMPOSE_FILE",
    "COMPOSE_PROJECT_NAME",
    "COMPOSE_PROFILES",
    "COMPOSE_PATH_SEPARATOR",
)


_PROC_ROOT = Path('/proc')


def _proc_comm(path):
    with path.open('r') as stream:
        value = stream.read(65)
    if len(value) > 64:
        raise ValueError('Unbounded process name')
    return value.strip()


def _listener_inode(path):
    with (_PROC_ROOT / 'net/unix').open('r') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('Unbounded Unix socket table')
    lines = raw.splitlines()
    if not lines or lines[0].split() != ['Num','RefCount','Protocol','Flags','Type','St','Inode','Path']:
        raise ValueError('Invalid Unix socket table')
    selected = str(path.resolve(strict=True))
    matches = []
    for line in lines[1:]:
        fields = line.split(None, 7)
        if (len(fields) not in (7, 8) or not re.fullmatch(r'[0-9a-fA-F]+:', fields[0])
                or any(not re.fullmatch(r'[0-9a-fA-F]{8}', value) for value in fields[1:4])
                or not re.fullmatch(r'[0-9a-fA-F]{4}', fields[4])
                or not re.fullmatch(r'[0-9a-fA-F]{2}', fields[5])
                or not re.fullmatch(r'[0-9]{1,20}', fields[6])):
            raise ValueError('Invalid Unix socket entry')
        if (len(fields) == 8 and fields[7].startswith('/')
                and os.path.realpath(fields[7]) == selected
                and int(fields[2], 16) == 0 and int(fields[3], 16) & 0x10000
                and int(fields[4], 16) == 1 and int(fields[5], 16) == 1):
            matches.append(fields[6])
    if len(matches) != 1 or int(matches[0]) <= 0:
        raise ValueError('Ambiguous Unix listener')
    return matches[0]


def _dockerd_peer_pid(path, pid, uid):
    """Keep direct peers; prove PID1 socket activation by the kernel listener inode."""
    try:
        if type(pid) is not int or pid <= 0:
            raise ValueError('Invalid peer')
        comm = _proc_comm(_PROC_ROOT / str(pid) / 'comm')
        if comm == 'dockerd':
            return pid
        if pid != 1 or uid != 0 or comm != 'systemd':
            raise ValueError('Foreign peer')
        # Filesystem inode only witnesses pathname replacement; it is NEVER
        # compared with the kernel socket inode from /proc/net/unix.
        before = path.stat()
        canonical = str(path.resolve(strict=True))
        inode = _listener_inode(path)
        holders = {}
        deadline = time.monotonic() + 3
        with os.scandir(str(_PROC_ROOT)) as processes:
            for count, entry in enumerate(processes):
                if count >= 65536 or time.monotonic() > deadline:
                    raise ValueError('Process observation exceeded bounds')
                if not re.fullmatch(r'[1-9][0-9]{0,9}', entry.name) or not entry.is_dir(follow_symlinks=False):
                    continue
                process = Path(entry.path)
                try:
                    if _proc_comm(process / 'comm') != 'dockerd':
                        continue
                    with os.scandir(str(process / 'fd')) as files:
                        for number, descriptor in enumerate(files):
                            if number >= 65536 or time.monotonic() > deadline:
                                raise ValueError('Descriptor observation exceeded bounds')
                            try:
                                link = os.readlink(descriptor.path)
                            except FileNotFoundError:
                                continue
                            if link == 'socket:[' + inode + ']':
                                holders[int(entry.name)] = Path(descriptor.path)
                except FileNotFoundError:
                    continue
        if len(holders) != 1:
            raise ValueError('Ambiguous dockerd holder')
        daemon_pid, descriptor = next(iter(holders.items()))
        after = path.stat()
        if (str(path.resolve(strict=True)) != canonical
                or (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
                or _listener_inode(path) != inode
                or _proc_comm(_PROC_ROOT / str(daemon_pid) / 'comm') != 'dockerd'
                or os.readlink(str(descriptor)) != 'socket:[' + inode + ']'):
            raise ValueError('Socket ownership changed')
        return daemon_pid
    except (OSError, ValueError):
        raise common.Refused('The selected socket is a forwarder/proxy, not a proven local Docker daemon.') from None


class Runtime:
    """Fixed local Docker/Git/file operations; no network client, shell, pull or build."""

    def __init__(self):
        self.install = None
        self.host = None
        self._daemon_pid = None

    def docker(self, *args, timeout=120):
        return common.run(["docker"] + list(args), cwd=self.install, timeout=timeout)

    def docker_json(self, *args):
        try:
            return json.loads(self.docker(*args).decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise common.Refused(
                "Docker returned an unrecognized observation."
            ) from exc

    def receipt_issuer(self, plan):
        """Qualify actual host/container UID mapping; never infer it from a label."""
        rows = [row for row in plan["services"] if row["name"] == "admin_ui"]
        if (len(rows) != 1 or not sys.platform.startswith("linux")
                or type(self._daemon_pid) is not int or self._daemon_pid <= 0):
            raise backup_receipt.Unavailable()
        # Docker State.Pid is meaningful here only in the caller's PID namespace.
        # This daemon PID came from the local peer or proven inherited-listener holder.
        try:
            caller_ns = os.readlink("/proc/self/ns/pid")
            daemon_ns = os.readlink("/proc/" + str(self._daemon_pid) + "/ns/pid")
            if not re.fullmatch(r"pid:\[[0-9]+\]", caller_ns) or caller_ns != daemon_ns:
                raise backup_receipt.Unavailable()
        except OSError:
            raise backup_receipt.Unavailable() from None
        ident = rows[0]["container_id"]
        before = self.docker_json("inspect", ident)
        if not isinstance(before, list) or len(before) != 1:
            raise backup_receipt.Unavailable()
        row = before[0]
        state = row.get("State", {})
        pid = state.get("Pid")
        labels = row.get("Config", {}).get("Labels", {})
        if (row.get("Id") != ident or row.get("Image") != rows[0]["image_id"]
                or not state.get("Running") or type(pid) is not int or pid <= 0
                or labels.get("com.docker.compose.service") != "admin_ui"
                or labels.get("com.docker.compose.project") != plan["installation"]["project"]):
            raise backup_receipt.Unavailable()
        mounts = [mount for mount in row.get("Mounts", []) if mount.get("Destination") == "/app/project"]
        if (len(mounts) != 1 or mounts[0].get("Type") != "bind"
                or mounts[0].get("Source") != plan["installation"]["path"]):
            raise backup_receipt.Unavailable()

        def proc(name):
            with open("/proc/" + str(pid) + "/" + name, "r", encoding="ascii") as stream:
                value = stream.read(16385)
            if len(value) > 16384:
                raise backup_receipt.Unavailable()
            return value

        status = dict(line.split(":", 1) for line in proc("status").splitlines() if ":" in line)
        issuer = backup_receipt.issuer_from_maps(os.geteuid(), os.getegid(),
            int(status["Uid"].split()[1]), int(status["Gid"].split()[1]), proc("uid_map"), proc("gid_map"))
        after = self.docker_json("inspect", ident)
        daemon = self.docker_json("info", "--format", "{{json .}}")
        identity = lambda item: tuple(item.get("State", {}).get(key) for key in
            ("Pid", "StartedAt", "Running", "Paused", "Restarting", "Dead")) + (item.get("RestartCount"),)
        if (not isinstance(after, list) or len(after) != 1
                or identity(after[0]) != identity(row) or after[0].get("Mounts") != row.get("Mounts")
                or after[0].get("Config") != row.get("Config") or after[0].get("Image") != row.get("Image")
                or daemon.get("ID") != plan["installation"]["daemon_id"]):
            raise backup_receipt.Unavailable()
        return issuer

    def compose(self, plan, *args):
        setup = plan["installation"]
        command = [
            "compose",
            "--project-directory",
            setup["path"],
            "--project-name",
            setup["project"],
        ]
        for name in setup["compose_files"]:
            command += ["--file", str(Path(setup["path"]) / name)]
        return self.docker(*(command + list(args)))

    def local_daemon(self):
        if not sys.platform.startswith("linux"):
            raise common.Refused(
                "Run this tool on the Linux Docker host. For another layout, see Community and support in README.md."
            )
        host = os.environ.get("DOCKER_HOST")
        if host and os.environ.get("DOCKER_CONTEXT"):
            raise common.Refused(
                "Ambiguous Docker selectors; choose one reviewed local context."
            )
        if not host:
            host = self.docker_json(
                "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"
            )
        if (
            not isinstance(host, str)
            or not host.startswith("unix:///")
            or "?" in host
            or "#" in host
        ):
            raise common.Refused(
                "Recovery requires the actual local Unix Docker socket; remote Docker is not supported."
            )
        path = Path(host[len("unix://") :])
        if not path.is_absolute() or not stat.S_ISSOCK(path.stat().st_mode):
            raise common.Refused("The selected local Docker socket cannot be verified.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(3)
            peer.connect(str(path))
            if not hasattr(socket, "SO_PEERCRED"):
                raise common.Refused("Local Docker peer identity is unavailable.")
            pid, uid, gid = struct.unpack(
                "3i",
                peer.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
                ),
            )
        self._daemon_pid = _dockerd_peer_pid(path, pid, uid)
        self.host = host
        info = self.docker_json("info", "--format", "{{json .}}")
        if (
            not isinstance(info, dict)
            or not info.get("ID")
            or info.get("OSType") != "linux"
        ):
            raise common.Refused(
                "The selected Linux Docker daemon cannot be identified."
            )
        return host, info["ID"]

    def volume_usage(self, names):
        socket_path = self.host[len("unix://") :]

        class LocalConnection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.settimeout(10)
                self.sock.connect(socket_path)

        connection = LocalConnection("localhost", timeout=10)
        try:
            connection.request("GET", "/system/df", headers={"Connection": "close"})
            response = connection.getresponse()
            body = response.read(64 * 1024 * 1024 + 1)
            if response.status != 200 or len(body) > 64 * 1024 * 1024:
                raise common.Refused("Named-volume capacity cannot be verified.")
            result = json.loads(body.decode("utf-8"))
            found = {}
            for row in result.get("Volumes", []):
                if row.get("Name") in names:
                    size = (row.get("UsageData") or {}).get("Size")
                    if type(size) is not int or not 0 <= size <= volumes.MAX_BYTES:
                        raise common.Refused(
                            "A named-volume size is unknown or outside the supported bound."
                        )
                    found[row["Name"]] = size
            if set(found) != set(names):
                raise common.Refused(
                    "Not every actual named volume has verified capacity evidence."
                )
            return found
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise common.Refused(
                "Local named-volume capacity could not be read."
            ) from exc
        finally:
            connection.close()

    def observe(self, install):
        self.install = install
        identity = common.git_identity(install)
        host, daemon_id = self.local_daemon()
        check_host_storage(install)
        common.check_no_active_updates(install)
        config = self.docker_json(
            "compose", "--project-directory", str(install), "config", "--format", "json"
        )
        project = config.get("name")
        configured = config.get("services")
        if (
            not isinstance(project, str)
            or not _NAME.fullmatch(project)
            or not isinstance(configured, dict)
        ):
            raise common.Refused(
                "The actual Compose project and services could not be resolved."
            )
        ids = (
            self.docker(
                "compose", "--project-directory", str(install), "ps", "-a", "-q"
            )
            .decode()
            .split()
        )
        if (
            not ids
            or len(ids) > 1000
            or any(not re.fullmatch("[0-9a-f]{12,64}", value) for value in ids)
        ):
            raise common.Refused(
                "A bounded installed Compose container set is required."
            )
        containers = self.docker_json("inspect", *ids)
        if not isinstance(containers, list) or len(containers) != len(ids):
            raise common.Refused(
                "Docker did not return the exact installed container set."
            )
        files = None
        services = []
        volumes = {}
        verified_restored = {}
        orphan_rows = []
        for row in containers:
            labels = row.get("Config", {}).get("Labels") or {}
            name = labels.get("com.docker.compose.service")
            if labels.get(
                "com.docker.compose.project"
            ) != project or not _NAME.fullmatch(name or ""):
                raise common.Refused(
                    "Container/project ownership does not match this installation."
                )
            selected_env = labels.get("com.docker.compose.project.environment_file")
            if selected_env and selected_env != str(install / ".env"):
                raise common.Refused(
                    "A custom Compose environment file needs a separately verified persistent restart mapping before backup."
                )
            working = labels.get("com.docker.compose.project.working_dir")
            if not working or Path(working).resolve() != install:
                raise common.Refused(
                    "Compose labels identify another installation directory."
                )
            config_files = labels.get(
                "com.docker.compose.project.config_files", ""
            ).split(",")
            checked = []
            for value in config_files:
                path = Path(value)
                if not path.is_absolute():
                    path = install / path
                if (
                    not path.is_file()
                    or path.is_symlink()
                    or not common.inside(path.resolve(), install)
                ):
                    raise common.Refused(
                        "Compose file outside this installation needs separate recovery mapping."
                    )
                checked.append(str(path.relative_to(install)))
            if name not in configured:
                stopped_preserved_signature(row)
                orphan_rows.append((row, checked))
                continue
            if not checked or files is not None and files != checked:
                raise common.Refused(
                    "Actual containers disagree about the Compose file set."
                )
            files = checked
            image = row.get("Image")
            image_name = row.get("Config", {}).get("Image")
            if (
                not _IMAGE_ID.fullmatch(image or "")
                or not isinstance(image_name, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,300}", image_name)
            ):
                raise common.Refused(
                    "Exact image IDs and normal image references are required."
                )
            expected = configured[name].get("image")
            if expected:
                if expected != image_name:
                    raise common.Refused(
                        "The running image name differs from the normal Compose restart mapping."
                    )
            else:
                # Config --images SERVICE also includes network/dependency images. For a
                # build-only Compose v2 service, bind the single implicit project-service name.
                implicit = project + "-" + name
                normalize = lambda value: (
                    value
                    if "@" in value or ":" in value.rsplit("/", 1)[-1]
                    else value + ":latest"
                )
                observed = (
                    self.docker(
                        "compose",
                        "--project-directory",
                        str(install),
                        "config",
                        "--images",
                        name,
                    )
                    .decode()
                    .split()
                )
                if (
                    not configured[name].get("build")
                    or normalize(image_name) != normalize(implicit)
                    or normalize(implicit)
                    not in {normalize(value) for value in observed}
                ):
                    raise common.Refused(
                        "The implicit Compose build image cannot be bound to its exact normal restart name."
                    )
            state = row.get("State") or {}
            if (
                state.get("Status") not in ("running", "exited", "created")
                or state.get("Restarting")
                or state.get("Paused")
            ):
                raise common.Refused(
                    "An ambiguous/restarting container must be resolved before making a recovery copy."
                )
            dependency = configured[name].get("depends_on") or {}
            if not isinstance(dependency, (dict, list)):
                raise common.Refused("Compose service dependencies are unrecognized.")
            dependencies = set(dependency)
            namespace_dependencies = set()
            for key in ("network_mode", "ipc", "pid"):
                mode = configured[name].get(key, "")
                if isinstance(mode, str) and mode.startswith("service:"):
                    owner = mode.partition(":")[2]
                    if not _NAME.fullmatch(owner):
                        raise common.Refused(
                            "A service namespace dependency is ambiguous."
                        )
                    dependencies.add(owner)
                    namespace_dependencies.add(owner)
                elif isinstance(mode, str) and mode.startswith("container:"):
                    raise common.Refused(
                        "External container namespace ownership needs a separate recovery plan."
                    )
            if any(
                not isinstance(value, str) or not _NAME.fullmatch(value)
                for value in dependencies
            ):
                raise common.Refused("A service dependency is ambiguous.")
            services.append(
                dict(
                    {
                        "name": name,
                        "container_id": row["Id"],
                        "image_id": image,
                        "image_name": image_name,
                        "running": state.get("Running") is True,
                    },
                    dependencies=sorted(dependencies),
                    namespace_dependencies=sorted(namespace_dependencies),
                )
            )
            inspect_mounts(
                self,
                install,
                row,
                volumes,
                host,
                identity=identity,
                daemon_id=daemon_id,
                project=project,
                config=config,
                verified_restored=verified_restored,
            )
        if len({row["name"] for row in services}) != len(services):
            raise common.Refused(
                "Duplicate service containers require a reviewed recovery plan."
            )
        helper = next(
            (row["image_id"] for row in services if row["name"] == "admin_ui"), None
        )
        if helper is None:
            raise common.Refused(
                "The installed Admin image is required for the recovery metadata."
            )
        plan = {
            "schema_version": 2,
            "installation": {
                "path": str(install),
                "source_sha": identity["sha"],
                "branch": identity["branch"],
                "project": project,
                "compose_files": files,
                "compose_environment": {
                    key: os.environ[key] for key in _SELECTORS if key in os.environ
                },
                "docker_host": host,
                "daemon_id": daemon_id,
            },
            "services": sorted(services, key=lambda row: row["name"]),
            "prior_running": sorted(row["name"] for row in services if row["running"]),
            "volumes": sorted(volumes.values(), key=lambda row: row["logical"]),
            "helper_image_id": helper,
            "source_copy": "install",
            "image_archive": "images.tar",
            "inventory": "inventory.json",
        }
        if os.environ.get("COMPOSE_ENV_FILES"):
            raise common.Refused(
                "A custom Compose environment-file selector needs a separately verified restart plan."
            )
        references = common.model_image_references(config, project)
        saved = {row["name"]: row for row in services}
        plan["compose_images"] = [
            {
                "service": name,
                "image_name": reference,
                "image_id": (
                    saved[name]["image_id"]
                    if name in saved
                    else common.inspect_local_image(host, reference)
                ),
            }
            for name, reference in sorted(references.items())
        ]
        common.compose_image_targets(plan)
        plan["startup_order"] = common.startup_order(
            plan["services"], plan["prior_running"]
        )
        if orphan_rows:
            plan["preserved_stopped"] = preserved_stopped(
                self, install, identity, host, daemon_id, project, files, orphan_rows
            )
        check_other_writers(self, plan)
        for volume in plan["volumes"]:
            declaration = (config.get("volumes") or {}).get(volume["logical"]) or {}
            if not isinstance(declaration, dict):
                raise common.Refused(
                    "External volume ownership requires a separate reviewed recovery mapping."
                )
            if declaration.get("external") and (
                verified_restored.get(volume["logical"]) != volume["original_name"]
                or declaration.get("name") != volume["original_name"]
                or declaration.get("external") is not True
                or set(declaration) - {"name", "external"}
            ):
                raise common.Refused(
                    "External volume ownership requires a separate reviewed recovery mapping."
                )
        volume_sizes = (
            self.volume_usage({v["original_name"] for v in plan["volumes"]})
            if plan["volumes"]
            else {}
        )
        plan["volume_estimated_bytes"] = volume_sizes
        entries = common.tree_inventory(install)
        if os.geteuid() != 0 and any(
            e["uid"] != os.geteuid()
            or e["gid"] not in set(os.getgroups() + [os.getegid()])
            for e in entries
        ):
            raise common.Refused(
                "This operator cannot preserve all recorded owners/groups. On standard system Docker, open a root shell with sudo -i and preview again. For rootless Docker, keep the same daemon and follow Community and support in README.md."
            )
        image_rows = self.docker_json(
            "image",
            "inspect",
            *sorted(
                {row["image_id"] for row in services}
                | set(common.compose_image_targets(plan).values())
            ),
        )
        if not isinstance(image_rows, list) or {
            row.get("Id") for row in image_rows
        } != (
            {row["image_id"] for row in services}
            | set(common.compose_image_targets(plan).values())
        ):
            raise common.Refused(
                "The exact original image set is unavailable locally; no pull is permitted."
            )
        plan["interrupted_backup_binding"] = _interrupted_binding(
            plan, config, containers, entries, image_rows
        )
        plan["source_bytes"] = sum(entry.get("size", 0) for entry in entries)
        plan["storage_requirements"] = {
            "source_copy_bytes": plan["source_bytes"],
            "volume_archive_data_bytes": sum(volume_sizes.values()),
            "image_archive_bytes": sum(row.get("Size", 0) for row in image_rows),
            "source_metadata_reserve_bytes": len(entries) * 4096,
            "volume_tar_metadata_reserve_bytes": len(plan["volumes"]) * _VOLUME_MAX_ENTRIES * 8192,
            "safety_reserve_bytes": 256 * 1024 * 1024,
        }
        plan["required_bytes"] = sum(plan["storage_requirements"].values())
        plan["temporary_bytes"] = max(
            common.sqlite_workspace_bytes(install, entries),
            2 * max(volume_sizes.values(), default=0),
        ) + 256 * 1024 * 1024
        return plan

    def verify_identity(self, plan):
        host, daemon = self.local_daemon()
        if (host, daemon) != (
            plan["installation"]["docker_host"],
            plan["installation"]["daemon_id"],
        ):
            raise common.Refused("The selected Docker daemon changed.")
        preserved = plan.get("preserved_stopped") or []
        selected_ids = [row["container_id"] for row in plan["services"]]
        if preserved:
            expected_ids = set(selected_ids) | {
                row["container_id"] for row in preserved
            }
            current = (
                self.docker(
                    "ps",
                    "-a",
                    "--no-trunc",
                    "-q",
                    "--filter",
                    "label=com.docker.compose.project="
                    + plan["installation"]["project"],
                )
                .decode()
                .split()
            )
            if len(current) != len(expected_ids) or set(current) != expected_ids:
                raise common.Refused(
                    "The project writer/container set changed; preserved services cannot be silently excluded."
                )
            all_rows = self.docker_json("inspect", *sorted(expected_ids))
            if {row.get("Id") for row in all_rows} != expected_ids or len(
                all_rows
            ) != len(expected_ids):
                raise common.Refused(
                    "Preserved stopped-container identity is unavailable."
                )
            by_id = {row["Id"]: row for row in all_rows}
            for saved in preserved:
                observed = stopped_preserved_signature(by_id[saved["container_id"]])
                if observed != saved["binding"]:
                    raise common.Refused(
                        "A preserved service changed or may have run. Keep it separate and review the restore record."
                    )
                for proof in saved["restore_proofs"]:
                    for field in ("transaction", "result"):
                        path = Path(proof[field])
                        if (
                            path.is_symlink()
                            or not path.is_file()
                            or common.digest(path) != proof[field + "_sha256"]
                        ):
                            raise common.Refused(
                                "A preserved-service recovery proof changed."
                            )
                    if (
                        common.git_identity(Path(proof["preserved_post_upgrade"]))[
                            "sha"
                        ]
                        != proof["preserved_source_sha"]
                    ):
                        raise common.Refused(
                            "The separately retained post-upgrade source changed."
                        )
            rows = [by_id[identifier] for identifier in selected_ids]
        else:
            rows = self.docker_json(
                "inspect", *[row["container_id"] for row in plan["services"]]
            )
            if {row.get("Id") for row in rows} != {
                row["container_id"] for row in plan["services"]
            }:
                raise common.Refused("The installed container set changed.")
        expected = {row["container_id"]: row for row in plan["services"]}
        for row in rows:
            saved = expected[row["Id"]]
            if (
                row.get("Image") != saved["image_id"]
                or row.get("Config", {}).get("Image") != saved["image_name"]
            ):
                raise common.Refused(
                    "An installed image changed during recovery preparation."
                )
        return rows

    def assert_idle(self, plan):
        rows = self.verify_identity(plan)
        expected = {row["container_id"]: row["running"] for row in plan["services"]}
        if any(
            (row.get("State", {}).get("Running") is True) != expected[row["Id"]]
            for row in rows
        ):
            raise common.Refused(
                "The running service set changed before the call check."
            )
        values = common.engine_idle_counts(self.docker, plan["services"])
        if any(values.values()):
            raise common.Refused(
                "Calls, playbacks or provider sessions are active. Keep new calls blocked, let them finish and plan again."
            )
        return values

    def prove_interrupted_selection(self, plan):
        return common.prove_no_updaters(
            self.docker,
            Path(plan["installation"]["path"]),
            plan["installation"]["daemon_id"],
        )

    def stop(self, plan):
        self.assert_idle(plan)
        ids = [row["container_id"] for row in plan["services"] if row["running"]]
        if ids:
            self.docker("stop", *ids)

    def verify_stopped(self, plan):
        rows = self.verify_identity(plan)
        if any(
            row.get("State", {}).get("Running")
            or row.get("State", {}).get("Restarting")
            for row in rows
        ):
            raise common.Refused(
                "AVA writers have not all stopped; no copy was accepted."
            )
        check_other_writers(self, plan)

    def copy_install(self, source, target):
        common.run(["cp", "-a", "--", str(source), str(target)], timeout=1800)

    def volume_inventory(self, volume, helper_image_id):
        return volumes.helper_inventory(self, volume, helper_image_id)

    def volume_export(self, volume, helper_image_id, target):
        return volumes.helper_export(self, volume, helper_image_id, target)

    def save_volumes(self, plan, target):
        if plan["volumes"]:
            self.verify_stopped(plan)
            volumes.save(self, plan, target)
            self.verify_stopped(plan)

    def validate_saved_source(self, plan, target):
        """Check captured files against the image evidence before certification."""
        source = target / "install"
        args = [
            "compose",
            "--project-directory",
            str(source),
            "-p",
            plan["installation"]["project"],
        ]
        for name in plan["installation"]["compose_files"]:
            args += ["-f", str(source / name)]
        if (source / ".env").exists():
            args += ["--env-file", str(source / ".env")]
        model = self.docker_json(*(args + ["config", "--format", "json"]))
        expected = common.model_image_references(model, plan["installation"]["project"])
        recorded = {row["service"]: row["image_name"] for row in plan["compose_images"]}
        normalize = lambda rows: {
            name: common.image_reference_key(ref) for name, ref in rows.items()
        }
        if normalize(expected) != normalize(recorded):
            raise common.Refused(
                "The captured source changed its Compose image references; no complete backup was certified. Plan again with stable files."
            )
        for row in plan["compose_images"]:
            if (
                row["image_id"] is None
                and common.inspect_local_image(
                    plan["installation"]["docker_host"], row["image_name"]
                )
                is not None
            ):
                raise common.Refused(
                    "An optional image appeared while copying; no complete backup was certified. Plan again with stable image names."
                )

    def save_images(self, plan, target):
        self.verify_stopped(plan)
        # Docker itself writes the archive; no shell redirect or image pull is used.
        self.docker(
            "image",
            "save",
            "--output",
            str(target),
            *sorted(
                {row["image_id"] for row in plan["services"]}
                | set(common.compose_image_targets(plan).values())
            ),
            timeout=1800,
        )
        if not target.is_file() or target.stat().st_size == 0:
            raise common.Refused("The saved image archive is missing or empty.")

    def resume(self, plan):
        # Retain exact container IDs, but start namespace/dependency owners first.
        by_name = {row["name"]: row for row in plan["services"]}
        failed = []
        for name in common.startup_order(plan["services"], plan["prior_running"]):
            service = by_name[name]
            rows = {row["Id"]: row for row in self.verify_identity(plan)}
            dependencies = set(service.get("dependencies", [])) & set(
                plan["prior_running"]
            )
            if any(
                not rows[by_name[owner]["container_id"]].get("State", {}).get("Running")
                for owner in dependencies
            ):
                failed.append(name)
                continue
            try:
                if not rows[service["container_id"]].get("State", {}).get("Running"):
                    self.docker("start", service["container_id"])
            except common.Refused:
                # A lost Docker response is not proof that start failed; observe that same ID.
                pass
            observed = {row["Id"]: row for row in self.verify_identity(plan)}[
                service["container_id"]
            ]
            state = observed.get("State", {})
            if (
                state.get("Running") is not True
                or state.get("Restarting")
                or state.get("Paused")
            ):
                failed.append(name)
        if failed:
            raise common.Refused(
                "Some original services did not resume: "
                + ", ".join(failed)
                + ". Keep calls blocked and follow Community and support in README.md."
            )

    def verify_resumed(self, plan):
        rows = self.verify_identity(plan)
        expected = {row["container_id"]: row["running"] for row in plan["services"]}
        if any(
            (row.get("State", {}).get("Running") is True) != expected[row["Id"]]
            for row in rows
        ):
            raise common.Refused(
                "The exact original running/stopped service set was not restored. Keep calls blocked and follow Community and support in README.md."
            )


def stopped_preserved_signature(row):
    """Bind a non-restarting exited object, not just a familiar service name."""
    state = row.get("State") or {}
    host = row.get("HostConfig") or {}
    policy = host.get("RestartPolicy") or {}
    if state.get("Status") != "exited" or any(
        state.get(key) is not False
        for key in ("Running", "Paused", "Restarting", "Dead")
    ):
        raise common.Refused(
            "An unconfigured service is active or its stopped state is unknown; no backup may exclude it."
        )
    if (
        policy.get("Name") not in ("no", "unless-stopped")
        or type(policy.get("MaximumRetryCount")) is not int
        or policy["MaximumRetryCount"] != 0
        or host.get("AutoRemove") is not False
    ):
        raise common.Refused(
            "An unconfigured service could restart or disappear; its preservation needs review."
        )
    if any(
        not isinstance(state.get(key), str) or not 1 <= len(state[key]) <= 100
        for key in ("StartedAt", "FinishedAt")
    ):
        raise common.Refused("Preserved-service lifecycle timestamps are unknown.")
    config = row.get("Config") or {}
    labels = config.get("Labels") or {}
    name = labels.get("com.docker.compose.service")
    if (
        not _NAME.fullmatch(name or "")
        or not re.fullmatch(r"[0-9a-f]{64}", row.get("Id", ""))
        or not _IMAGE_ID.fullmatch(row.get("Image", ""))
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,300}", config.get("Image", "")
        )
    ):
        raise common.Refused("Preserved-service identity is unknown.")
    mounts = row.get("Mounts")
    if not isinstance(mounts, list) or any(
        not isinstance(m, dict)
        or m.get("Type") not in ("bind", "volume", "tmpfs")
        or not isinstance(m.get("Destination"), str)
        or type(m.get("RW")) is not bool
        for m in mounts
    ):
        raise common.Refused("Preserved-service mount ownership is unknown.")
    return {
        "name": name,
        "container_id": row["Id"],
        "image_id": row["Image"],
        "image_name": config["Image"],
        "state": {
            key: state[key]
            for key in (
                "Status",
                "Running",
                "Paused",
                "Restarting",
                "Dead",
                "StartedAt",
                "FinishedAt",
            )
        },
        "restart_policy": policy,
        "auto_remove": host["AutoRemove"],
        "namespace_modes": {
            key: host.get(key) for key in ("NetworkMode", "IpcMode", "PidMode")
        },
        "labels": {
            key: labels.get(key)
            for key in (
                "com.docker.compose.service",
                "com.docker.compose.project",
                "com.docker.compose.project.working_dir",
                "com.docker.compose.project.config_files",
            )
        },
        "mounts": sorted(
            [
                {
                    key: m.get(key)
                    for key in (
                        "Type",
                        "Name",
                        "Source",
                        "Destination",
                        "RW",
                        "Driver",
                        "Mode",
                        "Propagation",
                    )
                }
                for m in mounts
            ],
            key=lambda m: m["Destination"],
        ),
    }


def preserved_stopped(
    runtime, install, identity, host, daemon_id, project, files, orphan_rows
):
    """Read only bounded private success records; never scan old databases or copies."""
    if len(orphan_rows) > 32:
        raise common.Refused(
            "Too many unconfigured preserved services; follow Community and support in README.md to review the private records."
        )
    wanted = {}
    for row, recorded_files in orphan_rows:
        if recorded_files != files:
            raise common.Refused(
                "Preserved service Compose-file ownership differs from the restored installation."
            )
        signature = stopped_preserved_signature(row)
        if (
            signature["name"] in {v["name"] for v in wanted.values()}
            or signature["container_id"] in wanted
        ):
            raise common.Refused("Preserved-service identity is duplicated.")
        wanted[signature["container_id"]] = dict(
            signature, binding=signature, restore_proofs=[]
        )
    directories = list(install.parent.glob(".ava-restore-*"))
    if len(directories) > 64:
        raise common.Refused(
            "Too many saved service records to verify. Follow Community and support in README.md."
        )
    owners = {0, os.geteuid(), install.stat().st_uid}
    for directory in sorted(directories):
        try:
            info = directory.lstat()
            if (
                directory.is_symlink()
                or not stat.S_ISDIR(info.st_mode)
                or stat.S_IMODE(info.st_mode) & 0o077
                or info.st_uid not in owners
            ):
                continue
            paths = {
                key: directory / (key + ".json") for key in ("transaction", "result")
            }
            if any(
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_uid != info.st_uid
                or stat.S_IMODE(path.stat().st_mode) & 0o077
                for path in paths.values()
            ):
                continue
            transaction = common.read_json(paths["transaction"], 8 * 1024 * 1024)
            result = common.read_json(paths["result"], 8 * 1024 * 1024)
            post = directory / "post-upgrade"
            if (
                not isinstance(transaction, dict)
                or not isinstance(result, dict)
                or transaction.get("installation") != str(install)
                or transaction.get("source_sha") != identity["sha"]
                or transaction.get("preserved_post_upgrade") != str(post)
                or result.get("state") != "restored"
                or result.get("writes_performed") is not True
                or result.get("source_sha") != identity["sha"]
                or result.get("preserved_post_upgrade") != str(post)
                or result.get("recovery_directory") != str(directory)
            ):
                continue
            binding = transaction.get("post_upgrade_binding") or {}
            setup = binding.get("installation") or {}
            if (
                setup.get("path") != str(install)
                or setup.get("project") != project
                or setup.get("docker_host") != host
                or setup.get("daemon_id") != daemon_id
            ):
                continue
            prior = binding.get("services")
            if not isinstance(prior, list) or len(prior) > 1000:
                continue
            matches = []
            for service in prior:
                if not isinstance(service, dict):
                    continue
                selected = wanted.get(service.get("container_id"))
                if (
                    selected is None
                    or service.get("name") != selected["name"]
                    or service.get("image_id") != selected["image_id"]
                    or service.get("image_name") != selected["image_name"]
                ):
                    continue
                current_mounts = {
                    m["Destination"]: m["Name"]
                    for m in selected["mounts"]
                    if m["Type"] == "volume"
                }
                if (
                    service.get("volume_mounts") != current_mounts
                    or selected["restart_policy"]["Name"] == "unless-stopped"
                    and service.get("running") is not True
                ):
                    continue
                matches.append(selected)
            if (
                not matches
                or post.is_symlink()
                or not post.is_dir()
                or common.git_identity(post)["sha"] != binding.get("source_sha")
            ):
                continue
            proof = {key: str(path) for key, path in paths.items()}
            proof.update(
                {key + "_sha256": common.digest(path) for key, path in paths.items()}
            )
            proof.update(
                preserved_post_upgrade=str(post),
                preserved_source_sha=binding["source_sha"],
            )
            for selected in matches:
                selected["restore_proofs"].append(proof)
        except (OSError, common.Refused, ValueError, TypeError, KeyError):
            continue
    if any(not item["restore_proofs"] for item in wanted.values()):
        raise common.Refused(
            "An unconfigured stopped service has no verified successful restore record. Keep it and its data; follow Community and support in README.md and keep the recovery record private."
        )
    # Only inspect separate volume metadata once the exact historical binding matched.
    for row, recorded_files in orphan_rows:
        inspected_volumes = {}
        inspect_mounts(
            runtime,
            install,
            row,
            inspected_volumes,
            host,
            identity=identity,
            daemon_id=daemon_id,
            project=project,
        )
    return sorted(wanted.values(), key=lambda row: row["name"])


def verified_restored_volume(
    install,
    identity,
    host,
    daemon_id,
    project,
    actual,
    labels,
    config=None,
    service_name=None,
    destination=None,
):
    """Prove a remapped recovery volume against the installed project and completed restore."""
    if not (identity and host and daemon_id and project):
        return None
    attempt = labels.get("ava.recovery")
    if not isinstance(attempt, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", attempt
    ):
        return None
    prefix = "ava-recovery-" + attempt + "-"
    if not actual.startswith(prefix):
        return None
    logical_from_name = actual[len(prefix) :]
    if not _NAME.fullmatch(logical_from_name):
        return None
    if labels.get("com.docker.compose.project") not in (None, project):
        return None
    if labels.get("com.docker.compose.volume") not in (None, logical_from_name):
        return None
    directory = install.parent / (".ava-restore-" + attempt)
    try:
        owners = {0, os.geteuid(), install.stat().st_uid}
        info = directory.lstat()
        if (
            directory.parent != install.parent
            or directory.is_symlink()
            or not stat.S_ISDIR(info.st_mode)
            or stat.S_IMODE(info.st_mode) & 0o077
            or info.st_uid not in owners
        ):
            return None
        paths = {key: directory / (key + ".json") for key in ("transaction", "result")}
        if any(
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_uid != info.st_uid
            or path.stat().st_nlink != 1
            or stat.S_IMODE(path.stat().st_mode) & 0o077
            for path in paths.values()
        ):
            return None
        transaction = common.read_json(paths["transaction"], 8 * 1024 * 1024)
        result = common.read_json(paths["result"], 8 * 1024 * 1024)
    except (OSError, common.Refused, ValueError, TypeError):
        return None
    post = directory / "post-upgrade"
    if (
        not isinstance(transaction, dict)
        or not isinstance(result, dict)
        or transaction.get("phase") != "restored"
        or transaction.get("installation") != str(install)
        or transaction.get("source_sha") != identity["sha"]
        or transaction.get("preserved_post_upgrade") != str(post)
        or result.get("state") != "restored"
        or result.get("writes_performed") is not True
        or result.get("source_sha") != identity["sha"]
        or result.get("preserved_post_upgrade") != str(post)
        or result.get("recovery_directory") != str(directory)
    ):
        return None
    binding = transaction.get("post_upgrade_binding")
    setup = binding.get("installation") if isinstance(binding, dict) else None
    if (
        not isinstance(setup, dict)
        or setup.get("path") != str(install)
        or setup.get("project") != project
        or setup.get("docker_host") != host
        or setup.get("daemon_id") != daemon_id
    ):
        return None
    new_volumes = transaction.get("new_volumes")
    volume_mapping = result.get("volume_mapping")
    # Restore journals each physical name before creation. The complete result
    # must agree with that journal, including volumes on stopped services.
    if (
        not isinstance(new_volumes, list)
        or not isinstance(volume_mapping, dict)
        or len(new_volumes) != len(volume_mapping)
        or not all(isinstance(name, str) for name in new_volumes)
        or any(not _NAME.fullmatch(key) or value != prefix + key
               for key, value in volume_mapping.items())
        or set(new_volumes) != set(volume_mapping.values())
        or volume_mapping.get(logical_from_name) != actual
    ):
        return None
    logical = logical_from_name
    if config is not None:
        config_volumes = config.get("volumes") or {}
        vol_def = config_volumes.get(logical)
        if (
            not isinstance(vol_def, dict)
            or set(vol_def) - {"name", "external"}
            or vol_def.get("name") != actual
            or vol_def.get("external") is not True
        ):
            return None
        if not service_name or not destination:
            return None
        svc_cfg = (config.get("services") or {}).get(service_name) or {}
        svc_mounts = [
            m
            for m in (svc_cfg.get("volumes") or [])
            if isinstance(m, dict)
            and m.get("type") == "volume"
            and m.get("target") == destination
        ]
        if len(svc_mounts) != 1 or svc_mounts[0].get("source") != logical:
            return None
    return logical


def inspect_mounts(
    runtime,
    install,
    container,
    volumes,
    host,
    identity=None,
    daemon_id=None,
    project=None,
    config=None,
    verified_restored=None,
):
    mounts = container.get("Mounts") or []
    if any(
        not isinstance(m, dict)
        or not isinstance(m.get("Destination"), str)
        or not m["Destination"].startswith("/")
        for m in mounts
    ):
        raise common.Refused("Mounted storage has no verified destination.")
    destinations = [Path(m["Destination"]) for m in mounts]
    if any(a != b and common.inside(a, b) for a in destinations for b in destinations):
        raise common.Refused(
            "Nested container mounts need a separate reviewed storage plan."
        )
    container_labels = container.get("Config", {}).get("Labels") or {}
    container_project = container_labels.get("com.docker.compose.project")
    service_name = container_labels.get("com.docker.compose.service")
    for mount in mounts:
        kind = mount.get("Type")
        if kind == "volume":
            actual = mount.get("Name")
            if not _NAME.fullmatch(actual or ""):
                raise common.Refused(
                    "Anonymous/unidentified volumes need separate recovery mapping."
                )
            found = runtime.docker_json("volume", "inspect", actual)
            if not isinstance(found, list) or len(found) != 1:
                raise common.Refused("The actual volume could not be inspected.")
            found = found[0]
            vol_labels = found.get("Labels") or {}
            if found.get("Driver") != "local" or found.get("Options"):
                raise common.Refused(
                    "Non-local or custom volume storage needs a separate recovery procedure."
                )
            logical = vol_labels.get("com.docker.compose.volume")
            if (
                not _NAME.fullmatch(logical or "")
                or vol_labels.get("com.docker.compose.project") != container_project
            ):
                logical = verified_restored_volume(
                    install,
                    identity,
                    host,
                    daemon_id,
                    project or container_project,
                    actual,
                    vol_labels,
                    config=config,
                    service_name=service_name,
                    destination=mount.get("Destination"),
                )
                if not logical:
                    raise common.Refused(
                        "Non-local or custom volume storage needs a separate recovery procedure."
                    )
                if verified_restored is not None:
                    verified_restored[logical] = actual
            elif (
                verified_restored is not None
                and vol_labels.get("ava.recovery")
                and isinstance((config or {}).get("volumes"), dict)
                and isinstance(((config or {}).get("volumes") or {}).get(logical), dict)
                and ((config or {}).get("volumes") or {}).get(logical, {}).get("external")
            ):
                verified = verified_restored_volume(
                    install,
                    identity,
                    host,
                    daemon_id,
                    project or container_project,
                    actual,
                    vol_labels,
                    config=config,
                    service_name=service_name,
                    destination=mount.get("Destination"),
                )
                if verified != logical:
                    raise common.Refused(
                        "External recovery mount does not match the verified restore."
                    )
                verified_restored[logical] = actual
            if logical in volumes and volumes[logical]["original_name"] != actual:
                raise common.Refused("Ambiguous logical volume mapping.")
            volumes[logical] = {
                "logical": logical,
                "original_name": actual,
                "archive": "volumes/" + logical + ".tar",
            }
        elif kind == "bind":
            path = Path(mount.get("Source", "")).resolve()
            destination = mount.get("Destination")
            if common.inside(path, install):
                continue
            if (
                destination == "/var/run/docker.sock"
                and path == Path(host[len("unix://") :]).resolve()
                and stat.S_ISSOCK(path.stat().st_mode)
            ):
                continue
            if (
                not mount.get("RW")
                and destination == "/host/etc/os-release"
                and path == Path("/etc/os-release").resolve()
            ):
                continue
            if not mount.get("RW") and destination == "/mnt/asterisk_recordings":
                continue
            raise common.Refused(
                "External writable/private storage needs a separate recovery plan; it cannot be omitted."
            )
        elif kind != "tmpfs":
            raise common.Refused("Unclassified mounted storage needs separate review.")


def check_other_writers(runtime, plan):
    ids = runtime.docker("ps", "-a", "-q").decode().split()
    if len(ids) > 1000:
        raise common.Refused(
            "Container inventory is too large for verified writer coverage."
        )
    if not ids:
        return
    own = {row["container_id"] for row in plan["services"]}
    install = Path(plan["installation"]["path"])
    volume_names = {row["original_name"] for row in plan["volumes"]}
    for row in runtime.docker_json("inspect", *ids):
        if (
            row.get("Id") not in own
            and (row.get("Config", {}).get("Labels") or {}).get(
                "com.docker.compose.project"
            )
            == plan["installation"]["project"]
            and (
                row.get("State", {}).get("Running")
                or row.get("State", {}).get("Restarting")
                or row.get("State", {}).get("Paused")
            )
        ):
            raise common.Refused(
                "An unconfigured project service may be writing. No backup may silently exclude it."
            )
        if row.get("Id") in own or not row.get("State", {}).get("Running"):
            continue
        for mount in row.get("Mounts") or []:
            if not mount.get("RW"):
                continue
            path = Path(mount.get("Source", "/nonexistent")).resolve()
            if (
                mount.get("Name") in volume_names
                or mount.get("Type") == "bind"
                and (common.inside(path, install) or common.inside(install, path))
            ):
                raise common.Refused(
                    "Another container can write these stores. Stop for a separate writer/drain plan."
                )


def check_host_storage(install):
    try:
        text = Path("/proc/self/mountinfo").read_text()
    except OSError as exc:
        raise common.Refused(
            "The local storage/mount layout cannot be verified."
        ) from exc
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 6:
            raise common.Refused("Unrecognized mount evidence.")
        name = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[4])
        if common.inside(Path(name).resolve(), install):
            raise common.Refused(
                "Mounted or nested installation storage needs a separate recovery plan."
            )


TERMINAL_SESSION_ADVICE = (
    "Use tmux or screen on the Docker host before --apply. On Debian/Ubuntu, "
    "install tmux from a root shell: apt-get update && apt-get install tmux. "
    "For the standard root installation, run sudo -i, then tmux new -s ava-upgrade; "
    "after reconnecting, run sudo -i, then tmux attach -t ava-upgrade. "
    "For rootless Docker, stay in the original Docker user's account and keep its socket; "
    "do not switch to root. Alternative: screen -S ava-upgrade, then screen -r ava-upgrade."
)


def operator_notices(plan):
    running = set(plan["prior_running"])
    configured = set(row["name"] for row in plan["services"])
    configured.update(row["service"] for row in plan.get("compose_images", []))
    not_running = sorted(configured - running)
    service_notice = (
        "Backup and restore resume only the services running at backup: "
        + ", ".join(sorted(running))
        + ". This does not prove call readiness."
    )
    if not_running:
        service_notice += " Not running at backup: " + ", ".join(not_running) + "."
    if "ai_engine" not in running:
        service_notice += " ai_engine was not running; restore will not start it. This is not an engine-ready recovery point."
    absent = [
        {"service": row["service"], "image_name": row["image_name"]}
        for row in plan.get("compose_images", [])
        if row["image_id"] is None
    ]
    image_notice = None
    if absent:
        image_notice = (
            "Configured images absent at backup: "
            + ", ".join(
                row["service"] + " (" + row["image_name"] + ")" for row in absent
            )
            + ". If these image names exist later, restore will refuse before changing the installation. "
            "AVA will not delete or substitute those newer images. Arrange a separately verified image recovery plan before upgrading."
        )
    return {
        "engine_running_at_backup": "ai_engine" in running,
        "not_running_at_backup": not_running,
        "service_restore_notice": service_notice,
        "absent_configured_images": absent,
        "image_recovery_limit": image_notice,
    }


def preview(plan, target):
    installation = {
        key: value
        for key, value in plan["installation"].items()
        if key != "compose_environment"
    }
    return {
        "dry_run": True,
        "installation": installation,
        "services": [
            {key: row[key] for key in ("name", "image_id", "image_name", "running")}
            for row in plan["services"]
        ],
        "prior_running": plan["prior_running"],
        "startup_order": plan.get("startup_order", []),
        "named_volumes": len(plan["volumes"]),
        "configured_image_references": plan.get("compose_images", []),
        **operator_notices(plan),
        "preserved_stopped_services": [
            {
                "name": row["name"],
                "container_id": row["container_id"],
                "image_id": row["image_id"],
                "state": "stopped; kept separate, never started or recreated by this backup",
            }
            for row in plan.get("preserved_stopped", [])
        ],
        "source_bytes": plan.get("source_bytes"),
        "verification_timing": "While AVA is stopped, each source and copied file is byte-hashed once; unchanged files reuse fd-bound metadata proofs. A fresh independent full-copy verification runs after services resume. Large models, image archives and volumes can take several minutes; total downtime depends on their size and storage speed.",
        "required_bytes": plan.get("required_bytes", 0),
        "storage_requirements": plan.get("storage_requirements", {}),
        "volume_metadata_reserve_notice": "Before stopping, volume entry counts are unknown. The destination reserve allows up to 100,000 entries per volume at 8,192 bytes each for tar/PAX metadata. This conservative bound can exceed actual metadata; actual inventory is checked again after stopping.",
        "temporary_directory": tempfile.gettempdir(),
        "temporary_required_bytes": plan.get("temporary_bytes", 0),
        "temporary_reserve_notice": "Temporary space reserves the larger of one SQLite verification copy or twice the largest volume (full extraction plus a possible SQLite copy), plus a safety margin. Shared destination/temporary filesystems must hold both reserves.",
        "available_bytes": shutil.disk_usage(str(target.parent)).free,
        "backup": str(target),
        "next_step": "Block new calls in the PBX and let calls finish. Review this plan, then run with --apply interactively. AVA checks live call/session counts again immediately before stopping.",
    }


def _private_fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _interrupted_binding(plan, config, containers, entries, images):
    """Private configuration proof; never store resolved values in the marker."""
    install = Path(plan["installation"]["path"])
    info = install.stat()
    settings = {".env"} | set(plan["installation"]["compose_files"])
    configuration = [
        entry
        for entry in entries
        if entry["path"] in settings
        or entry["path"] == "config"
        or entry["path"].startswith("config/")
    ]
    selected = {row["container_id"]: row["name"] for row in plan["services"]}
    runtime = {}
    for row in containers:
        if row["Id"] not in selected:
            continue
        actual = dict(row.get("Config") or {})
        # Docker assigns this default from the new ID, not from operator settings.
        if actual.get("Hostname") == row["Id"][:12]:
            actual.pop("Hostname")
        runtime[selected[row["Id"]]] = _private_fingerprint(
            {
                "config": actual,
                "host_config": row.get("HostConfig"),
                "mounts": sorted(
                    row.get("Mounts") or [],
                    key=lambda mount: mount.get("Destination", ""),
                ),
            }
        )
    image_tags = {}
    references = {row["image_name"] for row in plan["services"]}
    references.update(row["image_name"] for row in plan.get("compose_images", []))
    for reference in references:
        normalized = reference
        if "@" not in reference and ":" not in reference.rsplit("/", 1)[-1]:
            normalized += ":latest"
        matches = [
            row["Id"]
            for row in images
            if reference == row.get("Id")
            or normalized in (row.get("RepoTags") or [])
            or reference in (row.get("RepoDigests") or [])
        ]
        image_tags[reference] = matches[0] if len(matches) == 1 else None
    return {
        "installation": plan["installation"],
        "directory": [info.st_dev, info.st_ino],
        "config_sha256": _private_fingerprint(
            {"model": config, "files": configuration}
        ),
        "runtime_sha256": runtime,
        "image_tags": image_tags,
    }


def _replacement_witness(plan):
    proof = plan.get("interrupted_backup_binding")
    if not isinstance(proof, dict):
        return None
    names = {row["name"] for row in plan["services"]}
    try:
        info = Path(plan["installation"]["path"]).stat()
    except OSError:
        return None
    expected_tags = {row["image_name"]: row["image_id"] for row in plan["services"]}
    for row in plan.get("compose_images", []):
        reference = row["image_name"]
        if reference in expected_tags and expected_tags[reference] != row["image_id"]:
            return None
        expected_tags[reference] = row["image_id"]
    if (
        proof.get("installation") != plan["installation"]
        or proof.get("directory") != [info.st_dev, info.st_ino]
        or not isinstance(proof.get("config_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", proof["config_sha256"])
        or not isinstance(proof.get("runtime_sha256"), dict)
        or set(proof["runtime_sha256"]) != names
        or any(
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
            for value in proof["runtime_sha256"].values()
        )
        or proof.get("image_tags") != expected_tags
    ):
        return None
    return {
        "installation": plan["installation"],
        "services": [
            {key: value for key, value in row.items() if key != "container_id"}
            for row in plan["services"]
        ],
        "volumes": plan["volumes"],
        "preserved_stopped": plan.get("preserved_stopped", []),
        "compose_images": plan.get("compose_images", []),
        "proof": proof,
    }


def _same_original_services(original, plan):
    current = _service_witness(plan)
    if not isinstance(original, dict) or set(original) != set(current):
        return False
    services = original.get("services")
    if not isinstance(services, dict) or set(services) != set(current["services"]):
        return False
    for name, row in services.items():
        if (
            not isinstance(row, list)
            or len(row) != 3
            or not isinstance(row[0], str)
            or not re.fullmatch(r"[0-9a-f]{64}", row[0])
            or type(row[2]) is not bool
            or row[1:] != current["services"][name][1:]
        ):
            return False
    return (
        original["source"] == current["source"]
        and original["daemon"] == current["daemon"]
    )


def _backup_service_record(plan):
    equivalence = _replacement_witness(plan)
    if equivalence is None:
        return _service_witness(plan)
    return {
        "schema_version": 2,
        "original": _service_witness(plan),
        "equivalence": equivalence,
    }


def _service_witness(plan):
    return {
        "source": plan["installation"]["source_sha"],
        "daemon": plan["installation"]["daemon_id"],
        "services": {
            s["name"]: [s["container_id"], s["image_id"], s["running"]]
            for s in plan["services"]
        },
    }


def _check_interrupted_backup(
    install, plan, accept_interrupted_backup=None, runtime=None
):
    path = common.recovery_lock_path(install)
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        if accept_interrupted_backup is not None:
            raise common.Refused(
                "The selected interrupted backup record is missing. Preview without the option."
            )
        return
    except OSError as error:
        raise common.Refused(
            "The previous backup service record cannot be verified."
        ) from error
    with os.fdopen(fd, "rb") as marker:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != install.stat().st_uid
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise common.Refused("The previous backup service record is not private.")
        raw = marker.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise common.Refused("The previous backup service record is too large.")
    if not raw:
        if accept_interrupted_backup is not None:
            raise common.Refused(
                "The selected interrupted backup record is no longer present. Preview without the option."
            )
        return
    selected = hashlib.sha256(raw).hexdigest()
    try:
        recorded = json.loads(raw)
    except (ValueError, UnicodeError):
        recorded = None
    original = (
        recorded.get("original")
        if isinstance(recorded, dict) and recorded.get("schema_version") == 2
        else recorded
    )
    if accept_interrupted_backup is not None:
        if (
            not re.fullmatch(r"[0-9a-f]{64}", accept_interrupted_backup)
            or accept_interrupted_backup != selected
        ):
            raise common.Refused(
                "The explicitly selected interrupted backup record changed or does not match. Preview its exact current record again."
            )
        equivalence = _replacement_witness(plan)
        if (
            not isinstance(recorded, dict)
            or recorded.get("schema_version") != 2
            or equivalence is None
        ):
            raise common.Refused(
                "This historical record cannot prove the original settings and image tags. Keep calls paused; verify and restore the original recorded containers, or obtain a separately reviewed recovery plan. Do not delete the record."
            )
        if (
            not _same_original_services(original, plan)
            or recorded.get("equivalence") != equivalence
        ):
            raise common.Refused(
                "The interrupted backup's installation, settings, images, storage or original running/stopped service set differs. Keep calls paused and restore that exact recorded configuration; no replacement is authorized."
            )
        common.check_no_active_updates(install)
        if runtime is None:
            raise common.Refused(
                "Live idle proof is required for recreated service selection."
            )
        runtime.prove_interrupted_selection(plan)
        runtime.assert_idle(plan)
        return
    if original != _service_witness(plan) and (
        not isinstance(recorded, dict) or recorded.get("schema_version") != 2
    ):
        raise common.Refused(
            "An interrupted backup has a different original service set, but this historical record "
            "does not prove its settings and image tags. Keep calls paused; restore the exact original "
            "recorded containers or obtain a separately reviewed recovery plan. Do not delete the record."
        )
    expected_record = (
        _backup_service_record(plan)
        if isinstance(recorded, dict) and recorded.get("schema_version") == 2
        else _service_witness(plan)
    )
    if recorded != expected_record:
        raise common.Refused(
            "An interrupted backup has a different original service set. Keep calls paused. "
            "Do not delete the record. After independently restoring the same settings, images and running/stopped services, "
            "preview with --accept-interrupted-backup "
            + selected
            + ". Only a record with complete historical configuration proof can admit recreated IDs."
        )


def publish_completion_receipt(install, target, result, *, runtime, inventory, resumed_at, verified_at):
    """Publish the host tool's own completed proof, never a Web archive check."""
    tool = backup_receipt.load_tool_identity(Path(__file__).resolve().parents[2])
    issuer = runtime.receipt_issuer(result)
    setup = result["installation"]
    environment_files = [".env"] if any(row["path"] == ".env" for row in inventory) else []
    selection = {"daemon_id": setup["daemon_id"], "project": setup["project"],
                 "ordered_compose_files": setup["compose_files"], "ordered_environment_files": environment_files}
    selection["selection_sha256"] = backup_receipt.digest_json({
        **selection, "compose_environment": setup["compose_environment"]})
    selection["prior_runtime_sha256"] = backup_receipt.digest_json({
        "services": _service_witness(result)["services"], "preserved_stopped": result.get("preserved_stopped", [])})
    value = {"schema_version": 1, "kind": "ava_backup_completion", "backup_id": uuid.uuid4().hex,
        "install_path": str(install), "backup_path": str(target), "source_commit": setup["source_sha"],
        "tool": tool, "completed_at": datetime.now(timezone.utc).isoformat(),
        "verified_at": verified_at, "resumed_at": resumed_at,
        "hashes": {"manifest": common.digest(target / "recovery.json"),
                   "inventory": result["inventory_sha256"], "image_archive": result["image_archive_sha256"],
                   "operator_summary": result["operator_summary_sha256"],
                   "volumes": {row["archive"]: row["sha256"] for row in result["volumes"]}},
        "selection": selection, "configuration": backup_receipt.configuration_binding(inventory, selection),
        "issuer": issuer, "verification": "succeeded", "resumption": "succeeded"}
    data = [row for row in inventory if row["path"] == "data" and row["type"] == "directory"]
    if len(data) != 1:
        raise backup_receipt.Unavailable()
    return backup_receipt.publish(install, value,
        data_witness={name: data[0][name] for name in ("uid", "gid", "mode")})


def run(
    install,
    backup,
    apply=False,
    runtime=None,
    prompt=input,
    interactive=None,
    accept_interrupted_backup=None,
):
    install, target = common.checked_paths(install, backup)
    runtime = runtime or Runtime()
    plan = runtime.observe(install)
    _check_interrupted_backup(install, plan, accept_interrupted_backup, runtime)
    common.validate_restore_contract(install, target, plan)
    common.check_workspace_space(target.parent, plan.get("required_bytes", 0), plan.get("temporary_bytes", 0))
    if not apply:
        return preview(plan, target)
    print(json.dumps(preview(plan, target), indent=2, sort_keys=True))
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        raise common.Refused(
            "--apply requires an interactive terminal; do not pipe or paste it."
        )
    if (
        prompt(
            operator_notices(plan)["service_restore_notice"]
            + "\n"
            + "First block new calls using the PBX routing controls and let every current call finish. Type CALLS BLOCKED AND FINISHED: "
        )
        != "CALLS BLOCKED AND FINISHED"
    ):
        raise common.Refused(
            "Call routing/drain was not confirmed; nothing was stopped."
        )
    if prompt(
        "This stops AVA while copying and verifying private data and saved images. Large models can take several minutes. Confirm the exact installation path: "
    ) != str(install):
        raise common.Refused(
            "Installation confirmation did not match; nothing was stopped."
        )
    with common.recovery_lock(install) as lock_fd, common.updater_locks(install):
        common.check_no_active_updates(install)
        # Observe again after consent and locks: daemon/source/containers must match the reviewed plan.
        refreshed = runtime.observe(install)
        identity_keys = (
            "installation",
            "services",
            "prior_running",
            "volumes",
            "helper_image_id",
            "preserved_stopped",
            "compose_images",
            "interrupted_backup_binding",
        )
        if any(refreshed.get(key) != plan.get(key) for key in identity_keys):
            raise common.Refused(
                "Installation changed after review. Plan again before stopping anything."
            )
        plan = refreshed
        _check_interrupted_backup(install, plan, accept_interrupted_backup, runtime)
        common.validate_restore_contract(install, target, plan)
        required = plan.get("required_bytes", 0)
        common.check_workspace_space(target.parent, required, plan.get("temporary_bytes", 0))
        runtime.assert_idle(plan)
        target.mkdir(mode=0o700)
        stopped = False
        try:
            # The private lock survives abrupt process death. A fresh backup
            # must never certify the partially stopped set as the original one.
            with os.fdopen(os.dup(lock_fd), "wb") as marker:
                marker.seek(0)
                marker.truncate()
                marker.write(
                    json.dumps(_backup_service_record(plan), sort_keys=True).encode()
                )
                marker.flush()
                os.fsync(marker.fileno())
                common.sync_directory(install.parent)
            stopped = True  # Even a partially failed stop must attempt exact service resumption.
            with common.deferred_interrupts():
                runtime.stop(plan)
            runtime.verify_stopped(plan)
            with common.inventory_hash_cache():
                before = common.tree_inventory(install)
                runtime.copy_install(install, target / "install")
                common.verify_tree(install, before)
                common.verify_tree(target / "install", before)
                sqlite = common.check_sqlite(target / "install")
                common.verify_tree(target / "install", before)
                runtime.save_volumes(plan, target)
                runtime.save_images(plan, target / "images.tar")
                image_proof = common.verify_image_archive(target / "images.tar", plan)
                runtime.verify_stopped(plan)
                if "compose_images" in plan:
                    runtime.validate_saved_source(plan, target)
                common.verify_tree(install, before)
                common.write_json(
                    target / "inventory.json", {"schema_version": 1, "entries": before}
                )
                summary_file = target / "operator-summary.json"
                common.write_json(
                    summary_file,
                    common.operator_summary(
                        target / "install",
                        plan["installation"]["source_sha"],
                        plan["services"],
                        sqlite,
                    ),
                )
                result = dict(
                    plan,
                    operator_summary_sha256=common.digest(summary_file),
                    complete=True,
                    created_at=datetime.now(timezone.utc).isoformat(),
                    sqlite=sqlite,
                    image_proof=image_proof,
                    inventory_sha256=common.digest(target / "inventory.json"),
                    image_archive_sha256=common.digest(target / "images.tar"),
                )
        except BaseException as exc:
            if isinstance(exc, common.Refused):
                failure = exc
            else:
                failure = common.Refused(
                    "Recovery copy failed; no complete backup should be used. Keep this private partial directory for review."
                )
            raise failure
        finally:
            if stopped:
                try:
                    with common.protected_cleanup():
                        runtime.resume(plan)
                        runtime.verify_resumed(plan)
                        resumed_at = datetime.now(timezone.utc).isoformat()
                        os.ftruncate(lock_fd, 0)
                        os.fsync(lock_fd)
                except BaseException as exc:
                    raise common.Refused(
                        "AVA could not resume its exact prior services. Keep calls blocked, retain the copy and follow Community and support in README.md. No upgrade is authorized."
                    ) from exc
        common.validate_restore_contract(install, target, result, check_archive=True)
        common.write_json(target / "recovery.json", result)
        with common.inventory_hash_cache(enabled=False):
            common.verify_snapshot(target)
        verified_at = datetime.now(timezone.utc).isoformat()
        try:
            publish_completion_receipt(install, target, result, runtime=runtime,
                inventory=before, resumed_at=resumed_at, verified_at=verified_at)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, common.Refused):
            # An older/missing release descriptor or an unsupported mapping
            # cannot invalidate a genuinely verified private recovery copy.
            # Never print exception text, retry the backup or fabricate a record.
            print("The backup was verified, but its page verification record is unavailable. "
                  "Keep the copy; do not rerun the backup merely to publish a record.", file=sys.stderr)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True)
    parser.add_argument("--backup", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="Interactive, verified stop/copy/resume."
    )
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Read-only plan, no source/backup writes (default).",
    )
    parser.add_argument(
        "--accept-interrupted-backup",
        metavar="RECORD_SHA256",
        help="Explicitly select one interrupted record; equivalent recreated services still require live proof.",
    )
    args = parser.parse_args(argv)
    selection = (
        {"accept_interrupted_backup": args.accept_interrupted_backup}
        if args.accept_interrupted_backup is not None
        else {}
    )
    try:
        print(TERMINAL_SESSION_ADVICE, file=sys.stderr)
        if args.apply:

            def interrupted(signum, frame):
                raise common.Refused(
                    "Backup interrupted. Check the original services before retrying in a new folder."
                )

            with common.handling_interrupts(interrupted):
                result = run(args.install, args.backup, apply=True, **selection)
        else:
            result = run(args.install, args.backup, apply=False, **selection)
    except KeyboardInterrupt:
        message = (
            "Backup dry run cancelled. No installation changes were made by this dry run."
            if not args.apply
            else "Backup interrupted. Keep calls blocked and check the original services before retrying."
        )
        print(message, file=sys.stderr)
        return 2
    except (common.Refused, OSError, ValueError) as exc:
        print("Stop: " + str(exc), file=sys.stderr)
        return 2
    if args.apply:
        for database in result["sqlite"]:
            for table, count in sorted(database.get("counts", {}).items()):
                print(
                    "Verified SQLite rows: {} {}={}".format(
                        database["path"], table, count
                    )
                )
        notices = operator_notices(result)
        print(notices["service_restore_notice"])
        if notices["image_recovery_limit"]:
            print(notices["image_recovery_limit"])
        summary_file = Path(args.backup) / "operator-summary.json"
        print("Operator summary (counts and image IDs): " + str(summary_file))
        print(json.dumps(common.read_json(summary_file), indent=2, sort_keys=True))
        print(
            "Recovery copy verified. The exact prior services were resumed. Keep calls blocked until normal readiness is checked. Private backup: "
            + args.backup
        )
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
