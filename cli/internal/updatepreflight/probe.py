"""Bounded update planning checks. Stdlib only; also embedded in the CLI.

Budgets are conservative planning allowances, not universal build minima. No
image, builder cache, stopped container, or recovery image is removed here.
"""

import argparse
import json
import os
import re
import stat
import socket
import struct
import subprocess
import sys
import uuid

G = 1024**3


class Refusal(Exception):
    pass


def requirements(services):
    costs = {"ai_engine": 6, "admin_ui": 4, "local_ai_server": 16}
    if set(services) - costs.keys():
        raise ValueError("Unknown update image set")
    return {
        "disk": (2 + sum(costs[x] for x in set(services))) * G,
        "local_ai": "local_ai_server" in services,
    }


def assess(required, measured):
    for key, need in [
        ("docker_free", required["disk"]),
        ("project_free", measured.get("snapshot_required", 2 * G)),
    ]:
        available = measured[key]
        if available < need:
            free_gib = available // G
            needed_gib = (need + G - 1) // G
            if key == "docker_free":
                raise Refusal(
                    f"Docker has {free_gib} GiB free on this server. This update needs {needed_gib} GiB. "
                    "1. Run `docker system df -v` on the Docker host and look for reclaimable build cache. "
                    "2. If there is old reclaimable build cache, run `docker builder prune --filter until=168h` "
                    "and review the confirmation before removing it. "
                    "3. Check the update again. If space is still short, expand the disk shown by "
                    "`docker info --format '{{.DockerRootDir}}'`. Keep service images and backups for rollback."
                )
            raise Refusal(
                f"The disk holding your AVA installation has {free_gib} GiB free. Saving the update backup needs {needed_gib} GiB. "
                "1. From the AVA installation directory, run `df -h .` to identify the disk. "
                "2. Expand that disk or move unrelated files elsewhere, keeping AVA data and backups. "
                "3. Check the update again."
            )
    if required["local_ai"]:
        available = measured["mem_available"] + measured["swap_free"]
        if measured["mem_total"] < 3.5 * G or available < 8 * G:
            raise Refusal(
                f"Local AI needs more memory for this build. The server has {int(available // G)} GiB available "
                f"across RAM and unused swap. It needs 8 GiB combined and at least 3584 MiB of physical RAM "
                f"(this server has {int(measured['mem_total'] // (1024**2))} MiB). "
                "1. Ask your server administrator to add RAM or swap. Additional swap cannot replace the physical RAM requirement. "
                "2. Check the update again before starting it."
            )


def check_spool(project):
    """Probe with the caller's normal identity; never repair or follow links.

    Missing directories are tested in a disposable sibling subtree. A Web caller
    separately checks the expected runner identity and cold-directory ownership.
    """
    project = os.path.abspath(project)
    root = os.open(project, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = root
    try:
        for part in (".agent", "updates", "jobs"):
            try:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
            except FileNotFoundError:
                break
            except OSError as e:
                raise Refusal(
                    "Update preflight: updater spool is a symlink, non-directory or inaccessible. On the installation host, inspect .agent/updates/jobs and give only the normal Admin writer and checkout-owner runner access; do not run the update as root to bypass this check."
                ) from e
            if fd != root:
                os.close(fd)
            fd = next_fd
        name = ".preflight-" + uuid.uuid4().hex
        target = name + "-renamed"
        try:
            handle = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=fd,
            )
            os.close(handle)
            os.rename(name, target, src_dir_fd=fd, dst_dir_fd=fd)
            os.unlink(target, dir_fd=fd)
        except OSError as e:
            for candidate in (name, target):
                try:
                    os.unlink(candidate, dir_fd=fd)
                except OSError:
                    pass
            raise Refusal(
                "Update preflight: the normal writer cannot create and atomically rename a job in .agent/updates/jobs (or its existing parent). On the installation host, give the normal Admin writer and checkout-owner runner shared directory access, then retry; no permission repair was performed."
            ) from e
    finally:
        if fd != root:
            os.close(fd)
        os.close(root)


def check_runner_spool(project):
    owner = os.stat(project, follow_symlinks=False).st_uid
    if owner == 0:
        return  # Matches the normal root-owned-checkout runner path.
    pending = [os.path.join(project, ".agent")]
    count = 0
    while pending:
        path = pending.pop()
        count += 1
        if count > 10000:
            raise Refusal(
                "Updater state exceeds the bounded ownership check; inspect it on the installation host before updating."
            )
        try:
            item = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(item.st_mode) or item.st_uid != owner:
            raise Refusal(
                "Update preflight: updater-state ownership does not match the checkout-owner runner. Inspect .agent on the installation host using the documented host-CLI recovery; no ownership repair was performed."
            )
        if stat.S_ISDIR(item.st_mode):
            with os.scandir(path) as directory:
                for entry in directory:
                    pending.append(entry.path)
                    if count + len(pending) > 10000:
                        raise Refusal(
                            "Updater state exceeds the bounded ownership check; inspect it on the installation host."
                        )


def command(args, timeout=12, *, input=None):
    options = {"capture_output": True, "text": True, "timeout": timeout}
    if input is not None:
        options["input"] = input
    try:
        result = subprocess.run(args, **options)
    except FileNotFoundError:
        raise Refusal("Docker CLI is missing from the environment running this check. Install the matching Docker CLI and Buildx plugin there, then retry.") from None
    if result.returncode:
        if args[:2] == ["docker", "buildx"]:
            error = (result.stderr or "")[:4096].lower()
            if "buildx" in error and ("not a docker command" in error or "unknown command" in error):
                raise Refusal(
                    "Docker Buildx is missing from the environment running this check. "
                    "1. For the host CLI, install Docker's docker-buildx-plugin package for your platform. "
                    "2. For Web updates, install/rebuild the matching AVA Admin/updater image with Buildx; changing only the host does not repair that container. "
                    "3. Run docker buildx version in the same environment and retry."
                )
            raise Refusal("Docker Buildx could not inspect its default worker. 1. Run docker buildx inspect default in the same environment. 2. Check the Docker connection and plugin installation, then retry.")
        raise Refusal(
            "Update preflight could not verify Docker host resources. Run this update directly on the Docker host with Python 3 and access to its daemon; no build or update has started."
        )
    return result.stdout


def snapshot_allowance(project):
    total = 0
    entries = 0
    stack = [
        os.path.join(project, x)
        for x in (
            ".env",
            "config",
            "data/operator",
            "data/call_history.db",
            "data/call_history.db-wal",
            "secrets",
        )
    ]
    while stack:
        path = stack.pop()
        entries += 1
        if entries > 10000:
            raise Refusal(
                "Snapshot inventory exceeds 10000 entries; verify private backup space on the installation host before updating."
            )
        try:
            item = os.lstat(path)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(item.st_mode):
            raise Refusal(
                "Snapshot input contains a symlink; verify the normal private backup paths before updating."
            )
        if stat.S_ISDIR(item.st_mode):
            with os.scandir(path) as directory:
                for entry in directory:
                    stack.append(entry.path)
                    if len(stack) + entries > 10000:
                        raise Refusal(
                            "Snapshot inventory exceeds 10000 entries; verify private backup space before updating."
                        )
        elif stat.S_ISREG(item.st_mode):
            total += item.st_size
        else:
            raise Refusal(
                "Snapshot input is not an ordinary file or directory; verify private backup paths before updating."
            )
    return max(2 * G, 2 * total)


def memory(path):
    with open(path, encoding="ascii") as stream:
        rows = dict(line.split(":", 1) for line in stream if ":" in line)
    return {
        key: int(rows[key].split()[0]) * 1024
        for key in ("MemTotal", "MemAvailable", "SwapFree")
    }


def free(path):
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize


def measure_local(info, project):
    sentinel = os.path.join(info["DockerRootDir"], "engine-id")
    mem_path = "/proc/meminfo"
    try:
        with open(sentinel, encoding="ascii") as stream:
            if stream.read(256).strip() != info["ID"]:
                raise Refusal(
                    "Docker host identity does not match the local filesystem; use direct Docker-host preflight."
                )
    except OSError:
        # Legacy daemons have no engine-id. Only a native Linux dockerd peer,
        # reached through the exact CLI endpoint, proves its mount namespace.
        endpoint = (
            os.environ.get("DOCKER_HOST")
            if not os.environ.get("DOCKER_CONTEXT")
            else None
        )
        endpoint = endpoint or json.loads(
            command(
                [
                    "docker",
                    "context",
                    "inspect",
                    "--format",
                    "{{json .Endpoints.docker.Host}}",
                ]
            )
        )
        if not endpoint.startswith("unix://") or not hasattr(socket, "SO_PEERCRED"):
            raise Refusal(
                "Docker host filesystem is not locally verifiable. Run agent update directly on the Linux Docker host; TCP/forwarded sockets are not host disk evidence."
            )
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(2)
            peer.connect(endpoint[7:])
            pid, _, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
        if pid <= 1:
            raise Refusal(
                "Docker peer process is outside this namespace; use Docker-host CLI preflight."
            )
        with open("/proc/" + str(pid) + "/comm", encoding="ascii") as stream:
            if stream.read(64).strip() != "dockerd":
                raise Refusal(
                    "Docker socket peer is not a directly verifiable dockerd; use Docker-host CLI preflight."
                )
        if not info["DockerRootDir"].startswith("/"):
            raise Refusal("Docker storage path is unknown")
        sentinel = "/proc/" + str(pid) + "/root" + info["DockerRootDir"]
        mem_path = "/proc/" + str(pid) + "/root/proc/meminfo"
        try:
            os.stat(sentinel)
        except PermissionError:
            # Ordinary rootful Docker-group users may read mountinfo but not
            # /proc/<root-pid>/root. Verify the daemon's storage device before
            # measuring the same absolute path in this host namespace.
            root = info["DockerRootDir"]
            with open("/proc/" + str(pid) + "/mountinfo", encoding="utf-8") as stream:
                mountinfo = stream.read(2 * 1024 * 1024 + 1)
            if len(mountinfo) > 2 * 1024 * 1024:
                raise Refusal(
                    "Docker host mount inventory exceeds the verification bound"
                )
            matches = [
                line.split()
                for line in mountinfo.splitlines()
                if len(line.split()) > 6
                and (
                    root == line.split()[4]
                    or root.startswith(line.split()[4].rstrip("/") + "/")
                )
            ]
            if not matches:
                raise Refusal("Docker storage mount could not be verified")
            mount = max(matches, key=lambda fields: len(fields[4]))
            device = os.stat(root).st_dev
            if mount[2] != str(os.major(device)) + ":" + str(os.minor(device)):
                raise Refusal("Docker storage differs from this host filesystem")
            sentinel = root
            mem_path = "/proc/meminfo"
    m = memory(mem_path)
    return {
        "docker_free": free(sentinel),
        "project_free": free(project),
        "snapshot_required": snapshot_allowance(project),
        "same_filesystem": os.stat(sentinel).st_dev == os.stat(project).st_dev,
        "mem_total": m["MemTotal"],
        "mem_available": m["MemAvailable"],
        "swap_free": m["SwapFree"],
    }


def check_builder():
    builder = os.environ.get("BUILDX_BUILDER") or "default"
    if builder != "default":
        raise Refusal(
            "Update preflight: an external/custom build worker is selected. Verify free disk and memory on that worker, or select the ordinary default Docker builder before retrying; daemon free space does not prove worker capacity."
        )
    # buildx inspect has no universally supported format flag. Only the
    # top-level Driver header identifies the builder, before its Nodes section.
    report = command(["docker", "buildx", "inspect", builder])
    headers = report.split("\nNodes:", 1)[0].splitlines()
    drivers = [line.partition(":")[2].strip() for line in headers if line.startswith("Driver:")]
    if drivers != ["docker"]:
        raise Refusal(
            "Update preflight: build worker filesystem is unknown. Select the ordinary default Docker builder or verify resources on the actual worker; no build started."
        )



def _legacy_guidance():
    return (
        "The Web check cannot verify this Docker host's storage identity. No capacity result is assumed. "
        "1. On the installation host, run agent update-preflight with the intended components. "
        "2. If its native Docker-process/filesystem checks pass, use the normal guarded host CLI update. "
        "3. If that check also cannot identify the host, keep the installation unchanged and contact support; do not substitute a socket path or another filesystem."
    )


def measure_overlay(metadata):
    """Legacy Docker proof using only this helper's own immutable overlay.

    The caller inspected the exact created container. Its actual root mount
    must match that inspection's upperdir and device; an ID echo alone is not
    host evidence. No DockerRootDir, host root, PID namespace or socket mount.
    """
    try:
        identifier, upper, root = (metadata[key] for key in ("container_id", "upper_dir", "docker_root"))
        if (
            not re.fullmatch(r"[a-f0-9]{64}", identifier)
            or metadata.get("driver") != "overlay2"
            or not re.fullmatch(r"/[A-Za-z0-9_./-]+", root)
            or os.path.normpath(root) != root
            or not re.fullmatch(re.escape(root) + r"/overlay2/[a-f0-9]{64}/diff", upper)
        ):
            raise ValueError()
        with open("/etc/hostname", encoding="ascii") as stream:
            if stream.read(256).strip() != identifier[:12]:
                raise ValueError()
        with open("/proc/self/mountinfo", encoding="utf-8") as stream:
            report = stream.read(2 * 1024 * 1024 + 1)
        if len(report) > 2 * 1024 * 1024:
            raise ValueError()
        roots = []
        for line in report.splitlines():
            left, separator, right = line.partition(" - ")
            fields, filesystem = left.split(), right.split()
            if len(fields) >= 6 and fields[4] == "/":
                roots.append((fields, filesystem))
        if len(roots) != 1:
            raise ValueError()
        fields, filesystem = roots[0]
        if len(filesystem) != 3 or filesystem[0] != "overlay":
            raise ValueError()
        options = filesystem[2].split(",")
        if [value[9:] for value in options if value.startswith("upperdir=")] != [upper]:
            raise ValueError()
        device = os.stat("/").st_dev
        if fields[2] != str(os.major(device)) + ":" + str(os.minor(device)):
            raise ValueError()
        m = memory("/meminfo")
        project = os.stat("/project", follow_symlinks=False)
        return {
            "verified_container": identifier, "identity_method": "overlay_mount",
            "docker_free": free("/"), "project_free": free("/project"),
            "snapshot_required": 2 * G, "same_filesystem": None,
            # Overlay st_dev cannot establish whether the project shares its
            # backing disk. Charge both allowances until independence is proved.
            "shared_capacity_unknown": True,
            "mem_total": m["MemTotal"], "mem_available": m["MemAvailable"], "swap_free": m["SwapFree"],
            "project_uid": project.st_uid, "project_gid": project.st_gid,
            "spool_exists": os.path.isdir("/project/.agent/updates/jobs"),
        }
    except (OSError, KeyError, TypeError, ValueError):
        raise Refusal(_legacy_guidance()) from None


def _measure_legacy_web(info, project, admin, image, source, base):
    current = os.environ.get("HOSTNAME", "")
    if (not re.fullmatch(r"[a-f0-9]{12,64}", current)
            or not str(admin.get("Id", "")).startswith(current)
            or info.get("Driver") != "overlay2"):
        raise Refusal(_legacy_guidance())
    created = None
    try:
        created = command(
            ["docker", "create", *[arg for arg in base[2:] if arg != "--rm"], "-i", "--name=ava-preflight-" + uuid.uuid4().hex,
             "--user=0:0", "--mount", "type=bind,src=" + project + ",dst=/project,readonly",
             "--mount", "type=bind,src=/proc/meminfo,dst=/meminfo,readonly",
             image, "-c", source, "--helper", "measure-overlay"]
        ).strip()
        if not re.fullmatch(r"[a-f0-9]{64}", created):
            created = None
            raise Refusal(_legacy_guidance())
        rows = json.loads(command(["docker", "inspect", "--type", "container", created]))
        if len(rows) != 1:
            raise Refusal(_legacy_guidance())
        row = rows[0]
        driver = row.get("GraphDriver") or {}
        upper = (driver.get("Data") or {}).get("UpperDir")
        if (row.get("Id") != created or row.get("Image") != image
                or row.get("Config", {}).get("Hostname") != created[:12]
                or driver.get("Name") != "overlay2" or not isinstance(upper, str)):
            raise Refusal(_legacy_guidance())
        metadata = {"container_id": created, "upper_dir": upper,
                    "docker_root": info["DockerRootDir"], "driver": driver["Name"]}
        measured = json.loads(command(["docker", "start", "--attach", "--interactive", created], input=json.dumps(metadata)))
        if measured.get("verified_container") != created or measured.get("identity_method") != "overlay_mount":
            raise Refusal(_legacy_guidance())
        after = json.loads(command(["docker", "info", "--format", "{{json .}}"]))
        if any(after.get(key) != info.get(key) for key in ("ID", "DockerRootDir", "Driver")):
            raise Refusal(_legacy_guidance())
        return measured
    except (OSError, KeyError, TypeError, ValueError, Refusal):
        raise Refusal(_legacy_guidance()) from None
    finally:
        if created is not None:
            command(["docker", "rm", "--force", created])

def helper(mode, expected_id):
    if mode == "measure-overlay":
        raw = sys.stdin.read(4097)
        if len(raw) > 4096:
            raise Refusal(_legacy_guidance())
        return measure_overlay(json.loads(raw))
    if mode in {"spool", "spool-only"}:
        if mode == "spool-only":
            check_runner_spool("/project")
        check_spool("/project")
        return (
            {"snapshot_required": snapshot_allowance("/project")}
            if mode == "spool"
            else {}
        )
    with open("/sentinel", encoding="ascii") as stream:
        if stream.read(256).strip() != expected_id:
            raise Refusal("Docker sentinel identity changed; retry preflight.")
    m = memory("/meminfo")
    st = os.stat("/project", follow_symlinks=False)
    return {
        "docker_free": free("/sentinel"),
        "project_free": free("/project"),
        "snapshot_required": 2 * G,
        "same_filesystem": os.stat("/sentinel").st_dev == os.stat("/project").st_dev,
        "mem_total": m["MemTotal"],
        "mem_available": m["MemAvailable"],
        "swap_free": m["SwapFree"],
        "project_uid": st.st_uid,
        "project_gid": st.st_gid,
        "spool_exists": os.path.isdir("/project/.agent/updates/jobs"),
    }


def measure_web(info, project):
    # Only reuse this running Admin image, by immutable digest. Never pull/build
    # a helper to learn whether pulling/building is safe.
    container = json.loads(
        command(["docker", "inspect", "--type", "container", "admin_ui"])
    )[0]
    local_root = next(
        (
            x.split("=", 1)[1]
            for x in container.get("Config", {}).get("Env", [])
            if x.startswith("PROJECT_ROOT=")
        ),
        "/app/project",
    )
    if container.get("Config", {}).get("Labels", {}).get(
        "com.docker.compose.service"
    ) != "admin_ui" or not any(
        x.get("Source") == project and x.get("Destination") == local_root
        for x in container.get("Mounts", [])
    ):
        raise Refusal(
            "Cannot bind preflight to the running Admin checkout. Use the normal host CLI update."
        )
    image = container["Image"]
    if not image.startswith("sha256:") or len(image) != 71:
        raise Refusal("Cannot verify the installed Admin image identity.")
    for path in (project, info["DockerRootDir"]):
        if not path.startswith("/") or "," in path or "\n" in path:
            raise Refusal(
                "Unsupported Docker mount path; use direct host CLI preflight."
            )
    # __file__ exists in both packaged Admin checkout and the embedded CLI path.
    source = globals().get("EMBEDDED_SOURCE")
    if source is None:
        with open(__file__, encoding="utf-8") as stream:
            source = stream.read()
    base = [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        "--memory=64m",
        "--entrypoint=python3",
    ]
    version = re.match(r"([0-9]{1,3})\.", str(info.get("ServerVersion", "")))
    if version and int(version.group(1)) < 23:
        measured = _measure_legacy_web(info, project, container, image, source, base)
    else:
        mounts = [
            "--mount",
            "type=bind,src=" + project + ",dst=/project,readonly",
            "--mount",
            "type=bind,src=" + info["DockerRootDir"] + "/engine-id,dst=/sentinel,readonly",
            "--mount",
            "type=bind,src=/proc/meminfo,dst=/meminfo,readonly",
        ]
        measured = json.loads(
            command(
                base
                + ["--user=0:0"]
                + mounts
                + [image, "-c", source, "--helper", "measure", "--expected-id", info["ID"]]
            )
        )
    if measured["project_uid"] != 0 and os.getuid() != measured["project_uid"]:
        raise Refusal(
            "Update preflight: the normal Admin UID differs from the non-root checkout owner. The normal runner refuses mixed-owned updater state; use the documented installation-owner host CLI recovery instead of creating a Web job or changing ownership automatically."
        )
    if not measured["spool_exists"] and os.getuid() != measured["project_uid"]:
        raise Refusal(
            "Update preflight: job spool is not prepared for both writers. On the installation host, create .agent/updates/jobs with shared access for the normal Admin UID and checkout owner (including inherited group write), then retry. No ownership or permission repair was performed."
        )
    # No socket or host-wide mount is given to either writer probe.
    for index, (uid, gid, groups) in enumerate(
        [
            (os.getuid(), os.getgid(), os.getgroups()),
            (measured["project_uid"], measured["project_gid"], []),
        ]
    ):
        group_args = [a for group in groups for a in ["--group-add", str(group)]]
        writer = json.loads(
            command(
                base
                + ["--user=" + str(uid) + ":" + str(gid)]
                + group_args
                + ["--mount", "type=bind,src=" + project + ",dst=/project"]
                + [
                    image,
                    "-c",
                    source,
                    "--helper",
                    "spool" if index == 0 else "spool-only",
                ]
            )
        )
        if index == 0:
            measured["snapshot_required"] = writer.get("snapshot_required", 2 * G)
    return measured


def check_storage_shape(info):
    if info.get("Driver") not in {"overlay2", "overlayfs", "fuse-overlayfs"}:
        raise Refusal(
            "Update preflight: this Docker storage driver is not covered by the planning allowance. Verify build and snapshot capacity on the actual storage backend before using the normal host recovery procedure."
        )
    address = (info.get("Containerd") or {}).get("Address")
    if address and not address.endswith("/docker/containerd/containerd.sock"):
        raise Refusal(
            "Update preflight: external containerd storage is not verified by DockerRootDir. Check capacity on the external image store and use host-side recovery; no build started."
        )


def run(project, services):
    check_builder()
    info = json.loads(command(["docker", "info", "--format", "{{json .}}"]))
    check_storage_shape(info)
    if os.environ.get("AAVA_PREFLIGHT_WEB") == "1":
        # A Web refusal must not repeat the same three helpers or fall back to
        # the Admin container's root filesystem.
        measured = measure_web(info, project)
    else:
        try:
            measured = measure_local(info, project)
        except (OSError, KeyError, ValueError, Refusal) as error:
            if os.path.exists("/.dockerenv"):
                measured = measure_web(info, project)
            elif isinstance(error, Refusal):
                raise
            else:
                raise Refusal(_legacy_guidance()) from error
    required = requirements(services)
    if measured.get("same_filesystem") or measured.get("shared_capacity_unknown"):
        required["disk"] += measured.get("snapshot_required", 2 * G)
    assess(required, measured)
    if os.environ.get("AAVA_PREFLIGHT_WEB") != "1":
        check_spool(project)
    return measured


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--helper", choices=["measure", "measure-overlay", "spool", "spool-only"])
    parser.add_argument("--expected-id", default="")
    parser.add_argument("--services", default="")
    args = parser.parse_args()
    try:
        if args.helper:
            print(json.dumps(helper(args.helper, args.expected_id)))
            return 0
        if not args.project:
            raise Refusal("Installation project path is required")
        print(
            json.dumps(
                {
                    "ok": True,
                    "measured": run(
                        args.project, [s for s in args.services.split(",") if s]
                    ),
                }
            )
        )
    except Refusal as e:
        print(json.dumps({"ok": False, "detail": str(e)}))
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired):
        print(json.dumps({"ok": False, "detail": "Docker host capacity or job-directory access could not be verified. Check the installation host and retry."}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
