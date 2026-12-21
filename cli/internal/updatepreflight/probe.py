"""Bounded update planning checks. Stdlib only; also embedded in the CLI.

Budgets are conservative planning allowances, not universal build minima. No
image, builder cache, stopped container, or recovery image is removed here.
"""

import argparse
import ast
try:
    from contextvars import ContextVar
except ImportError:
    # This probe is synchronous; Python 3.6 hosts need per-thread nesting only.
    import threading

    class ContextVar:
        def __init__(self, name, *, default=None):
            self.default = default
            self.local = threading.local()

        def get(self):
            return getattr(self.local, 'value', self.default)

        def set(self, value):
            token = [self, threading.get_ident(), hasattr(self.local, 'value'), self.get(), False]
            self.local.value = value
            return token

        def reset(self, token):
            if token[0] is not self or token[1] != threading.get_ident() or token[4]:
                raise ValueError('Invalid or already used context token')
            token[4] = True
            if token[2]:
                self.local.value = token[3]
            else:
                del self.local.value
import hashlib
import json
import os
import re
import stat
import socket
import struct
import subprocess
import sys
import tempfile
import uuid

G = 1024**3

# Keep source out of argv: per-argument exec limits can be smaller than ARG_MAX.
STDIN_BOOTSTRAP = "import sys; EMBEDDED_SOURCE=sys.stdin.read(); exec(compile(EMBEDDED_SOURCE, '<aava-update-preflight>', 'exec'))"
# lxcfs reports the reader's memory cgroup even through a bind mount. Limit
# this single Python process before loading the probe, leaving RAM visible.
MEASURE_BOOTSTRAP = (
    "import resource; "
    "limits = resource.getrlimit(resource.RLIMIT_AS); "
    "cap = min([64 * 1024**2] + [v for v in limits if v != resource.RLIM_INFINITY]); "
    "resource.setrlimit(resource.RLIMIT_AS, (cap, cap)); "
    + STDIN_BOOTSTRAP
)


class Refusal(Exception):
    pass


class NetworkTableMountError(Refusal):
    """The runtime could not bind a procfs socket table before helper startup."""


class ExternalEvidenceUnavailable(Refusal):
    """External store proof is absent/stale, never a measured capacity failure."""


_allow_unverified_external = ContextVar("allow_unverified_external", default=False)
_profile_target = ContextVar("profile_target", default=None)


class LocalExternalEvidenceUnavailable(ExternalEvidenceUnavailable):
    """Local daemon identity passed, but its private evidence needs a helper."""


def declared_version(raw, read_metadata):
    """Resolve only a literal or the declared src version, without executing code."""
    tree = ast.parse(raw)
    values = [key.value for node in ast.walk(tree)
              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'FastAPI'
              for key in node.keywords if key.arg == 'version']
    if len(values) != 1:
        raise ValueError('ambiguous application version')
    value = values[0]
    if isinstance(value, ast.Name) and value.id == '__version__':
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == 'src'
                   for alias in node.names if alias.name == '__version__' and alias.asname is None]
        if len(imports) != 1 or any(isinstance(node, ast.Name) and node.id == '__version__' and isinstance(node.ctx, ast.Store) for node in ast.walk(tree)):
            raise ValueError('unverified application version binding')
        metadata = ast.parse(read_metadata())
        assignments = [node for node in metadata.body if isinstance(node, ast.Assign)
                       and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets)]
        if len(assignments) != 1 or len(assignments[0].targets) != 1:
            raise ValueError('ambiguous source version')
        value = assignments[0].value
    text = getattr(value, 's', getattr(value, 'value', None)) if isinstance(value, getattr(ast, 'Str', getattr(ast, 'Constant', ()))) else None
    if not isinstance(text, str) or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', text) is None:
        raise ValueError('unverified application version')
    return text


def committed_version(project, commit):
    if not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
        raise Refusal("Cannot verify the update source release; refresh the update checks.")
    def read(path, maximum):
        result = subprocess.run(["git", "-c", "safe.directory=" + project, "show", commit + ":" + path], cwd=project,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=5)
        if result.returncode or len(result.stdout) > maximum:
            raise Refusal("Cannot verify the update source release; refresh the update checks.")
        return result.stdout
    try:
        return declared_version(read('admin_ui/backend/main.py', 256*1024), lambda: read('src/__init__.py', 4096))
    except (ValueError, SyntaxError):
        raise Refusal("Cannot verify the update source release; refresh the update checks.") from None


def require_major_source_floor(project, source_commit, target_commit):
    """Check immutable versions before measurements can authorize a major hop."""
    if not source_commit or not target_commit:
        return
    target = tuple(int(x) for x in committed_version(project, target_commit).split('.'))
    source = tuple(int(x) for x in committed_version(project, source_commit).split('.'))
    if target[0] >= 8 and source < (7, 7, 7):
        raise Refusal("Update to 7.7.7 first, run Prepare for 8.0, then update to 8.0. Use Updates → Advanced → release/7.7 or `agent update --ref v7.7.7`. Nothing was changed.")


def stepping_stone_hop(project, source_commit=None, target_commit=None):
    """An exemption requires immutable Git objects and the current source HEAD.

    Neither branch names nor caller-supplied version strings establish a hop.
    Missing tools/objects or ambiguous application versions retain strict policy.
    """
    try:
        def git(*args):
            result = subprocess.run(["git", "-c", "safe.directory=" + project, *args], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, universal_newlines=True, timeout=5, cwd=project)
            if result.returncode or len(result.stdout) > 512 * 1024:
                raise ValueError()
            return result.stdout.strip()
        if not all(isinstance(x, str) and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", x)
                   for x in (source_commit, target_commit)):
            return False
        if git("rev-parse", "HEAD") != source_commit:
            return False
        versions = []
        for commit in (source_commit, target_commit):
            if git("rev-parse", "--verify", commit + "^{commit}") != commit:
                return False
            versions.append(committed_version(project, commit))
        # Any 7.7.x stepping stone from 7.7.6 on qualifies; 8.x never does.
        target = [int(part) for part in versions[1].split(".")]
        return versions[0].split(".")[0] == "7" and target[0] == 7 and target[1] == 7 and target[2] >= 6
    except (Refusal, OSError, ValueError, SyntaxError, RecursionError, subprocess.SubprocessError):
        return False


# These are the actual build inputs measured on native Linux amd64. They bind
# the smaller allowance to that CPU build, not to a caller's profile name.
MEASURED_CPU_INPUTS = {
    "docker-compose.yml": "922e2bb3d337d3d536e4ef6331f7f499d31d23d9640e78cf147dccb45f1868c0",
    "local_ai_server/Dockerfile": "73b22c911ffead90dda7d27116cc26efd57a6b17d577ad9c275bd496f0a46cda",
    "local_ai_server/requirements.txt": "f055d454d6241fc45b2ddb612934f335412a611e490097b39b53c422365b856c",
    "local_ai_server/requirements-base.txt": "b5ddf4361434cc1b32a39201123a6faa1d28ac44b903bb1aad8f44ba5f5aa4f6",
}
DEFAULT_CPU_ARGS = {"INCLUDE_VOSK": "true", "INCLUDE_SHERPA": "true",
    "INCLUDE_FASTER_WHISPER": "false", "INCLUDE_WHISPER_CPP": "false", "INCLUDE_TONE": "false",
    "INCLUDE_PIPER": "true", "INCLUDE_KOKORO": "true", "INCLUDE_MELOTTS": "false",
    "INCLUDE_SILERO": "false", "INCLUDE_LLAMA": "true", "INCLUDE_KROKO_EMBEDDED": "false"}
ALLOWANCE_SCOPES = {
    "default_cpu": "Conservative allowance for the measured default CPU profile. Existing images and cache are retained; backups and downloaded models need separate space.",
    "unmeasured": "Conservative allowance; GPU, optional and custom Local AI profiles were not measured. Existing images and cache are retained; custom layouts may need additional space.",
    "not_selected": "Conservative allowance for selected Engine/Admin builds. Existing images and cache are retained; backups need separate space.",
}


def installed_build_selection(project):
    """Observe installed siblings; never guess a custom/unknown file selection."""
    result = dict(default=False, services=["ai_engine", "admin_ui"], observed=False)
    try:
        ids = command(["docker", "ps", "-a", "--filter", "label=com.docker.compose.project.working_dir=" + project,
                       "--format", "{{.ID}}"], timeout=3).split()
        if not ids or len(ids) > 128 or any(re.fullmatch(r"[a-f0-9]{12,64}", ident) is None for ident in ids):
            return result
        # Only public Compose labels are requested, never container environment.
        raw = command(["docker", "inspect", "--format", "{{json .Config.Labels}}", *ids], timeout=3)
        if len(raw) > 1024 * 1024:
            return result
        try:
            rows = json.loads(raw)
        except ValueError:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except (Refusal, OSError, ValueError, TypeError, subprocess.SubprocessError):
        return result
    # `docker inspect --format` prints one JSON object per container. Tests may
    # supply the same list shape directly without involving a daemon.
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        return result
    projects = set()
    default = True
    for row in rows:
        if not isinstance(row, dict):
            return result
        configuration = row.get("Config")
        labels = configuration.get("Labels") if isinstance(configuration, dict) else row
        if not isinstance(labels, dict):
            return result
        service = labels.get("com.docker.compose.service")
        if service not in ("ai_engine", "admin_ui", "local_ai_server"):
            continue
        if service == "local_ai_server" and service not in result["services"]:
            result["services"].append(service)
        projects.add(labels.get("com.docker.compose.project"))
        if (labels.get("com.docker.compose.project.working_dir") != project
                or labels.get("com.docker.compose.project.config_files") != project + "/docker-compose.yml"
                or labels.get("com.docker.compose.project.environment_file", project + "/.env") != project + "/.env"):
            default = False
    result["default"] = default and len(projects) == 1 and None not in projects
    result["observed"] = bool(projects)
    return result


def profile_target_files(project, target_commit):
    if not isinstance(target_commit, str) or re.fullmatch(r"[a-f0-9]{40}", target_commit) is None:
        return {}
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    files = {}
    for path in MEASURED_CPU_INPUTS:
        result = subprocess.run(["git", "-c", "safe.directory=" + project,
                                 "show", target_commit + ":" + path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3, env=env, cwd=project)
        if result.returncode or len(result.stdout) > 512 * 1024:
            return {}
        files[path] = result.stdout
    return files


def local_ai_build_profile(project, info, target_commit, selection):
    """Render the immutable target's default build with the installed .env.

    The actual installed selectors must be conventional. GPU/custom/unknown
    selections retain the larger allowance; no caller-supplied profile is used.
    """
    if not selection.get("default") or info.get("OSType") != "linux" or info.get("Architecture") not in ("x86_64", "amd64"):
        return "unmeasured"
    try:
        for name in ("docker-compose.override.yml", "docker-compose.override.yaml", "compose.override.yml", "compose.override.yaml"):
            if os.path.lexists(os.path.join(project, name)):
                return "unmeasured"
        env_path = os.path.join(project, ".env")
        environment_before = os.lstat(env_path)
        if not stat.S_ISREG(environment_before.st_mode):
            return "unmeasured"
        files = profile_target_files(project, target_commit)
        if set(files) != set(MEASURED_CPU_INPUTS) or any(hashlib.sha256(files[path]).hexdigest() != digest for path, digest in MEASURED_CPU_INPUTS.items()):
            return "unmeasured"
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".yml") as source:
            source.write(files["docker-compose.yml"]); source.flush()
            base = ["docker", "compose", "--project-directory", project, "--env-file", env_path, "-f", source.name]
            # Compose resolves dotenv quoting/interpolation itself. Its output
            # stays private in this process and is never copied to the report.
            environment = command(base + ["config", "--environment"], timeout=8)
            if len(environment) > 4 * 1024 * 1024:
                return "unmeasured"
            values = dict(line.split("=", 1) for line in environment.splitlines() if "=" in line)
            if values.get("GPU_AVAILABLE", "false").lower() not in ("false", "0", "no", "", "off"):
                return "unmeasured"
            if any(values.get(name) or os.environ.get(name) for name in ("COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_PROFILES", "DOCKER_DEFAULT_PLATFORM")):
                return "unmeasured"
            raw = command(base + ["config", "--format", "json"], timeout=8)
            if len(raw) > 4 * 1024 * 1024:
                return "unmeasured"
            service = json.loads(raw)["services"]["local_ai_server"]
        environment_after = os.lstat(env_path)
        if (environment_before.st_dev, environment_before.st_ino, environment_before.st_size,
            environment_before.st_mtime_ns, environment_before.st_ctime_ns) != (
            environment_after.st_dev, environment_after.st_ino, environment_after.st_size,
            environment_after.st_mtime_ns, environment_after.st_ctime_ns):
            return "unmeasured"
        build = service["build"]
        if (not isinstance(build, dict) or build.get("dockerfile", "Dockerfile") != "Dockerfile"
                or os.path.normpath(build.get("context", "")) != os.path.join(project, "local_ai_server")
                or build.get("args") != DEFAULT_CPU_ARGS
                or service.get("platform", "linux/amd64") != "linux/amd64"
                or build.get("platforms", ["linux/amd64"]) != ["linux/amd64"]):
            return "unmeasured"
        return "default_cpu"
    except (Refusal, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return "unmeasured"


M = 1024**2
OPTIONAL_LIMITS = {"ava_bot": 0, "ava_agent": 512 * M}
RUNTIME_HEADROOM = 768 * M


def requirements(services, local_ai_profile="unmeasured"):
    # Native amd64 cold builds retained their prior images/cache and peaked at
    # 1.614 GiB for engine, 3.013 GiB for Admin, 6.350 GiB for default CPU Local
    # AI. Default CPU gets 8 GiB (26% above its measured peak); unmeasured
    # GPU/optional/custom profiles retain 16 GiB. This
    # is free-space planning headroom, never a universal build-space guarantee.
    costs = {"ai_engine": 3, "admin_ui": 4, "local_ai_server": 8 if local_ai_profile == "default_cpu" else 16, "ava_bot": 2, "ava_agent": 2}
    if set(services) - costs.keys():
        raise ValueError("Unknown update image set")
    components = [{"name": "build_headroom", "bytes": 2 * G}]
    components += [{"name": name, "bytes": costs[name] * G} for name in sorted(set(services))]
    optional = set(services) & OPTIONAL_LIMITS.keys()
    return {"runtime": sum(OPTIONAL_LIMITS[x] for x in optional) if optional else None,
            "disk": sum(x["bytes"] for x in components),
            "components": components, "local_ai": "local_ai_server" in services,
            "local_ai_profile": local_ai_profile if "local_ai_server" in services else "not_selected",
            "selected_services": sorted(set(services))}


def capacity_report(required, measured):
    backup = measured.get("snapshot_required", 2 * G)
    build = sum(x["bytes"] for x in required.get("components", [])) or required["disk"]
    rows = [dict(kind="docker", mount_point=measured.get("docker_mount", "DockerRootDir"),
                 available_bytes=measured["docker_free"], required_bytes=build + (backup if measured.get("same_filesystem") else 0),
                 backup_bytes=backup if measured.get("same_filesystem") else 0),
            dict(kind="project", mount_point=measured.get("project_mount", "AVA installation"),
                 available_bytes=measured["project_free"], required_bytes=backup, backup_bytes=backup)]
    devices = {}
    for store in measured.get("external_stores", []):
        device = store["device"]
        if device not in devices or store["free"] < devices[device]["free"]:
            devices[device] = store
    for device, store in devices.items():
        extra = backup if device == measured.get("project_device") else 0
        rows.append(dict(kind="containerd", mount_point=store.get("mount_point", "verified external store"),
                         available_bytes=store["free"], required_bytes=build + extra, backup_bytes=extra))
    return dict(components=required.get("components", []), build_required_bytes=build,
                backup_required_bytes=backup, filesystems=rows,
                external_verified=bool(measured.get("external_stores")),
                local_ai_profile=required.get("local_ai_profile", "not_selected"),
                selected_services=required.get("selected_services", []),
                allowance_scope=ALLOWANCE_SCOPES[required.get("local_ai_profile", "not_selected")])


def mount_point(path, raw=None):
    """Resolve a display mount only from the observed namespace's inventory."""
    if raw is None:
        raw = bounded_read("/proc/self/mountinfo", 2 * 1024 * 1024)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    mounts = [line.split()[4] for line in raw.splitlines() if len(line.split()) > 6]
    matches = [x for x in mounts if path == x or path.startswith(x.rstrip("/") + "/")]
    # Escaped mount names are left explicit rather than interpreted as commands.
    return max(matches, key=len) if matches else path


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
    external = measured.get("external_stores", [])
    devices = {}
    for store in external:
        devices[store["device"]] = min(devices.get(store["device"], store["free"]), store["free"])
    for device, available in devices.items():
        need = required["disk"]
        if measured.get("same_filesystem"):
            need -= measured.get("snapshot_required", 2 * G)
        if device == measured.get("project_device"):
            need += measured.get("snapshot_required", 2 * G)
        if available < need:
            raise Refusal(
                f"Update preflight: external containerd filesystem {next((x.get('mount_point', str(device)) for x in external if x['device'] == device), str(device))} has {available // G} GiB available; "
                f"this update needs {(need + G - 1) // G} GiB there. Grow the filesystem that holds /var/lib "
                "(on FreePBX 17 this is the /var logical volume, which also holds the containerd store), then repeat preflight. "
                "Do not move a live store. See docs/BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib. "
                "DockerRootDir free space does not establish containerd capacity; "
                "no build or update started."
            )
    if required.get("runtime") is not None:
        left = measured["mem_available"] - required["runtime"]
        if left < RUNTIME_HEADROOM:
            raise Refusal(
                f"This server has {measured['mem_available'] // M} MiB of memory available. The optional AVA services "
                f"need {required['runtime'] // M} MiB for their limits and must leave {RUNTIME_HEADROOM // M} MiB free, "
                f"so {(required['runtime'] + RUNTIME_HEADROOM) // M} MiB in all. "
                "1. Stop unused programs on the server or add RAM. "
                "2. Retry the optional installation from the AVA Bot page. AVA keeps answering without them."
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
    options = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "universal_newlines": True, "timeout": timeout}
    if input is not None:
        options["input"] = input
    try:
        result = subprocess.run(args, **options)
    except FileNotFoundError:
        raise Refusal("Docker CLI is missing from the environment running this check. Install the matching Docker CLI and Buildx plugin there, then retry.") from None
    if result.returncode:
        # Some runtimes cannot bind this dynamic procfs leaf even when
        # the daemon is live. Only recognize the pre-exec mount error.
        if (args[:2] == ["docker", "run"] and result.returncode == 127
                and "--helper" in args and "measure" in args
                and re.search(r'error mounting "/proc/[1-9][0-9]*/net/unix" to rootfs at '
                              r'"/external/(?:dockerd|containerd)/net/unix".*no such file or directory',
                              (result.stderr or "")[:4096])):
            raise NetworkTableMountError("Cannot mount the daemon socket table.")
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
    external = []
    if external_containerd(info):
        try:
            evidence = read_external_evidence(info["DockerRootDir"] + "/" + EXTERNAL_EVIDENCE, info)
            external = verify_external_runtime(evidence)
        except (ExternalEvidenceUnavailable, FileNotFoundError, PermissionError):
            if not _allow_unverified_external.get():
                raise LocalExternalEvidenceUnavailable(str(external_refusal())) from None
    return {
        "external_stores": external,
        "docker_device": os.stat(sentinel).st_dev,
        "project_device": os.stat(project).st_dev,
        "docker_free": free(sentinel),
        "docker_mount": mount_point(info["DockerRootDir"]),
        "project_mount": mount_point(project),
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



def _host_identity_guidance():
    return (
        "This Docker host's storage identity could not be verified. No capacity result is assumed. "
        "1. On the installation host, run agent update-preflight with the intended components. "
        "2. If its native Docker-process/filesystem checks pass, use the normal guarded host CLI update. "
        "3. If that check also cannot identify the host, keep the installation unchanged and contact support; do not substitute a socket path or another filesystem."
    )


def helper(mode, expected_id, storage_info=None, evidence_digest="", host_project="", host_docker_root=""):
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
    external = []
    if storage_info:
        info = json.loads(storage_info)
        evidence = read_external_evidence("/evidence", info)
        digest = hashlib.sha256(bounded_read("/evidence", 16384)).hexdigest()
        if mode == "storage-discover":
            return {"evidence": evidence, "digest": digest}
        if digest != evidence_digest:
            raise external_refusal()
        external = verify_external_runtime(evidence, "/external")
    m = memory("/meminfo")
    st = os.stat("/project", follow_symlinks=False)
    return {
        "external_stores": external,
        "docker_device": os.stat("/sentinel").st_dev,
        "project_device": os.stat("/project").st_dev,
        "docker_free": free("/sentinel"),
        "docker_mount": mount_point(host_docker_root, bounded_read("/host-mountinfo", 2 * 1024 * 1024)),
        "project_mount": mount_point(host_project, bounded_read("/host-mountinfo", 2 * 1024 * 1024)),
        "project_free": free("/project"),
        "snapshot_required": 2 * G,
        "same_filesystem": os.stat("/sentinel").st_dev == os.stat("/project").st_dev,
        "mem_total": m["MemTotal"],
        "mem_available": m["MemAvailable"],
        "swap_free": m["SwapFree"],
        "project_inode": st.st_ino,
        "project_uid": st.st_uid,
        "project_gid": st.st_gid,
        "spool_exists": os.path.isdir("/project/.agent/updates/jobs"),
    }


def require_web_version(info):
    """Refuse unsupported/unknown Web daemons before any helper or build work."""
    value = info.get("ServerVersion") if isinstance(info, dict) else None
    version = (
        re.fullmatch(
            r"([0-9]{1,3})\.[0-9]{1,3}\.[0-9]{1,5}(?:[-+~][A-Za-z0-9._+~-]{1,48})?", value
        )
        if isinstance(value, str)
        else None
    )
    if version and int(version.group(1)) >= 23:
        return
    installed = f"Docker {value} is installed. " if version else "AVA could not verify the installed Docker version. "
    raise Refusal(
        installed + "Web updates and rollback require Docker 23 or later. "
        "1. Upgrade Docker using https://docs.docker.com/engine/install/ and try again from this page. "
        "2. Or, from the AVA installation directory on the server, run `agent update --plan`, "
        "then `agent update-preflight --services ai_engine,admin_ui` with the components selected by that plan. "
        "If its checks pass, use the normal guarded `agent update`. If any check fails, keep the installation unchanged and follow its instructions."
    )


def measure_web(info, project):
    require_web_version(info)
    def helper_command(args, *, external_proof=False, net_binds=None):
        try:
            try:
                return command(args, input=source)
            except NetworkTableMountError:
                if not net_binds or not external_proof:
                    raise
                # Retry startup once using only those same PIDs' read-only
                # network metadata directories. Never include submounts.
                # The helper still reads only net/unix and verifies both inodes.
                return command([net_binds.get(arg, arg) for arg in args], input=source)
        except Refusal:
            # Only launches which consume the external evidence are classified
            # as unavailable proof. A fresh base measurement still must pass.
            if external_proof:
                raise external_refusal() from None
            raise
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
        raise Refusal("Cannot verify the installed Admin image identity. Check Docker access on Home, then retry; or run the normal host CLI update.")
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
        "--interactive",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        "--entrypoint=python3",
    ]
    bounded = base + ["--memory=64m"]
    mounts = [
        "--mount",
        "type=bind,src=" + project + ",dst=/project,readonly",
        "--mount",
        "type=bind,src=" + info["DockerRootDir"] + "/engine-id,dst=/sentinel,readonly",
        "--mount",
        "type=bind,src=/proc/meminfo,dst=/meminfo,readonly",
        "--mount", "type=bind,src=/proc/1/mountinfo,dst=/host-mountinfo,readonly",
    ]
    original_mounts = list(mounts)
    storage_args = []
    evidence = None
    net_binds = {}
    if external_containerd(info):
        try:
            mounts += ["--mount", "type=bind,src=" + info["DockerRootDir"] + "/" + EXTERNAL_EVIDENCE + ",dst=/evidence,readonly"]
            storage_args = ["--storage-info", json.dumps({key: info[key] for key in ("ID", "DockerRootDir", "Containerd")})]
            discovery = json.loads(helper_command(bounded + ["--user=0:0"] + mounts + [
                image, "-c", STDIN_BOOTSTRAP, "--helper", "storage-discover", "--expected-id", info["ID"],
            ] + storage_args, external_proof=True))
            evidence = validate_external_evidence(discovery["evidence"], info)
            for name in ("dockerd", "containerd"):
                for field in ("stat", "cmdline", "exe"):
                    source_path = evidence[name]["exe_path"] if field == "exe" else "/proc/" + str(evidence[name]["pid"]) + "/" + field
                    mounts += ["--mount", "type=bind,src=" + source_path + ",dst=/external/" + name + "/" + field + ",readonly"]
                proc = evidence[name]
                src = "/proc/" + str(proc["pid"]) + "/net"
                dst = "/external/" + name + "/net"
                leaf = "type=bind,src=" + src + "/unix,dst=" + dst + "/unix,readonly"
                mounts += ["--mount", leaf]
                net_binds[leaf] = "type=bind,src=" + src + ",dst=" + dst + ",bind-recursive=disabled,readonly"
            mounts += ["--mount", "type=bind,src=/proc/sys/kernel/random/boot_id,dst=/external/boot,readonly",
                       "--mount", "type=bind,src=/proc/" + str(evidence["containerd"]["pid"]) + "/mountinfo,dst=/external/mountinfo,readonly"]
            mounts += ["--mount", "type=bind,src=" + evidence["marker"]["path"] + ",dst=/external/marker,readonly"]
            storage_args += ["--storage-evidence-digest", discovery["digest"]]
        except (ExternalEvidenceUnavailable, OSError, ValueError, KeyError):
            if not _allow_unverified_external.get():
                raise external_refusal() from None
            mounts, storage_args, evidence = original_mounts, [], None
    def measurement():
        return json.loads(helper_command(base + ["--user=0:0"] + mounts +
            [image, "-I", "-S", "-c", MEASURE_BOOTSTRAP, "--helper", "measure", "--expected-id", info["ID"],
             "--host-project", project, "--host-docker-root", info["DockerRootDir"]] + storage_args, external_proof=evidence is not None, net_binds=net_binds))
    try:
        measured = measurement()
    except ExternalEvidenceUnavailable:
        if evidence is None or not _allow_unverified_external.get():
            raise
        # A stale proof is retryable only by measuring the base resources anew.
        # Any base helper/identity failure still refuses; no Admin disk fallback.
        mounts, storage_args, evidence = original_mounts, [], None
        measured = measurement()
    if evidence is not None:
        measured["_external_identity"] = evidence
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
                bounded
                + ["--user=" + str(uid) + ":" + str(gid)]
                + group_args
                + ["--mount", "type=bind,src=" + project + ",dst=/project"]
                + [
                    image,
                    "-c",
                    STDIN_BOOTSTRAP,
                    "--helper",
                    "spool" if index == 0 else "spool-only",
                ],
                input=source,
            )
        )
        if index == 0:
            measured["snapshot_required"] = writer.get("snapshot_required", 2 * G)
    return measured


# Versioned, root-generated evidence is an identity record, never a capacity
# cache. Only native rootful overlayfs containerd with live plugin exports is
# covered. Every invocation revalidates processes, relevant mounts and sentinels.
EXTERNAL_EVIDENCE = "aava-external-storage-v1.json"
EXTERNAL_SENTINEL = ".aava-capacity-v1"


def external_containerd(info):
    address = (info.get("Containerd") or {}).get("Address")
    return bool(address and not address.endswith("/docker/containerd/containerd.sock"))


def external_refusal():
    return ExternalEvidenceUnavailable(
        "External containerd capacity is not verified. On the native Linux Docker host, first fetch "
        "`cli/internal/updatepreflight/probe.py` from the target release ref (a 7.7.5 checkout does not "
        "contain it), then from the AVA installation directory run `sudo python3 <downloaded probe.py> "
        "--prepare-external-storage` (root required) and retry. See "
        "docs/UPGRADE_7_7_6.md#prepare-external-storage-before-the-first-hop. Reprepare after Docker "
        "or containerd restarts or storage mount changes. No update/build started; "
        "do not substitute an operator-supplied store path."
    )


def storage_path(path):
    if (not isinstance(path, str) or not path.startswith("/") or path == "/"
            or os.path.normpath(path) != path or any(c in path for c in ",\n\r\t\\")
            or len(path) > 1024):
        raise external_refusal()
    return path


def bounded_read(path, limit=65536):
    with open(path, "rb") as stream:
        value = stream.read(limit + 1)
    if len(value) > limit:
        raise external_refusal()
    return value


def external_plugin_paths(report):
    if len(report) > 1024 * 1024:
        raise external_refusal()
    plugins = {}
    current = None
    exporting = False
    for line in report.splitlines():
        if line.startswith("Type:"):
            current = {"type": line.partition(":")[2].strip(), "exports": {}}
            exporting = False
        elif current is not None and line.startswith("ID:"):
            key = (current["type"], line.partition(":")[2].strip())
            if key in plugins:
                raise external_refusal()
            plugins[key] = current
        elif current is not None and line.startswith("Error:"):
            current["error"] = True
            exporting = False
        elif line.startswith("Exports:"):
            exporting = True
        elif line and not line[0].isspace():
            exporting = False
        elif exporting and line.strip():
            values = line.split(None, 1)
            if len(values) != 2 or values[0] in current["exports"]:
                raise external_refusal()
            current["exports"][values[0]] = values[1].strip()
    roots = []
    for kind, name, field in [
        ("content", "content", "root"),
        ("snapshotter", "overlayfs", "root"),
        ("metadata", "bolt", "path"),
    ]:
        item = plugins.get(("io.containerd." + kind + ".v1", name), {})
        if item.get("error") or field not in item.get("exports", {}):
            raise external_refusal()
        path = storage_path(item["exports"][field])
        if kind == "metadata":
            if os.path.basename(path) != "meta.db":
                raise external_refusal()
            roots.append(storage_path(os.path.dirname(path)))
        else:
            roots.extend([path, path + ("/blobs" if kind == "content" else "/snapshots")])
    if len(set(roots)) != 5:
        raise external_refusal()
    return roots


def private_root_path(path, directory=False):
    # Inspect each component rather than following a symlink in any ancestor.
    storage_path(path)
    current = "/"
    for part in path.strip("/").split("/"):
        current = os.path.join(current, part)
        st = os.lstat(current)
        if st.st_uid != 0 or st.st_mode & 0o022 or stat.S_ISLNK(st.st_mode):
            raise external_refusal()
    if directory and not stat.S_ISDIR(st.st_mode):
        raise external_refusal()
    return st


def process_start(raw):
    try:
        value = raw.rsplit(b")", 1)[1].split()[19].decode("ascii")
        if not value.isdigit():
            raise external_refusal()
        return value
    except (IndexError, ValueError, UnicodeError):
        raise external_refusal() from None


def process_record(pid, name):
    if type(pid) is not int or pid <= 1:
        raise external_refusal()
    prefix = "/proc/" + str(pid)
    if bounded_read(prefix + "/comm", 64).strip() != name.encode("ascii"):
        raise external_refusal()
    exe = os.stat(prefix + "/exe")
    exe_path = storage_path(os.readlink(prefix + "/exe"))
    disk_exe = private_root_path(exe_path)
    if not stat.S_ISREG(disk_exe.st_mode) or (disk_exe.st_dev, disk_exe.st_ino) != (exe.st_dev, exe.st_ino):
        raise external_refusal()
    if exe.st_uid != 0 or exe.st_mode & 0o022 or not stat.S_ISREG(exe.st_mode):
        raise external_refusal()
    raw = bounded_read(prefix + "/stat", 4096)
    start = process_start(raw)
    return {"pid": pid, "start": start,
            "cmdline": hashlib.sha256(bounded_read(prefix + "/cmdline")).hexdigest(),
            "exe_device": exe.st_dev, "exe_inode": exe.st_ino, "exe_path": exe_path}


def listening_socket(raw, path):
    matches = []
    for line in raw.decode("utf-8").splitlines()[1:]:
        fields = line.split()
        if len(fields) == 8 and fields[3:6] == ["00010000", "0001", "01"] and os.path.realpath(fields[7]) == path:
            matches.append(fields[6])
    if len(matches) != 1 or not matches[0].isdigit():
        raise external_refusal()
    return matches[0]


def socket_fd(pid, inode):
    matches = []
    with os.scandir("/proc/" + str(pid) + "/fd") as directory:
        for index, entry in enumerate(directory):
            if index >= 1024:
                raise external_refusal()
            try:
                if os.readlink(entry.path) == "socket:[" + inode + "]":
                    matches.append(entry.name)
            except FileNotFoundError:
                continue
    if len(matches) != 1 or not matches[0].isdigit():
        raise external_refusal()
    return int(matches[0])


def native_peer(path, name):
    path = os.path.realpath(storage_path(path))
    private_root_path(os.path.dirname(path), directory=True)
    st = os.lstat(path)
    if st.st_uid != 0 or st.st_mode & 0o002 or not stat.S_ISSOCK(st.st_mode) or not hasattr(socket, "SO_PEERCRED"):
        raise external_refusal()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(path)
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != 0:
        raise external_refusal()
    if pid == 1 and name == "dockerd":
        # Socket activation is accepted only when native root systemd owns the
        # listener and the resolved dockerd demonstrably holds that same socket.
        exe = os.stat("/proc/1/exe")
        if (bounded_read("/proc/1/comm", 64).strip() != b"systemd"
                or os.path.basename(os.readlink("/proc/1/exe")) != "systemd"
                or exe.st_uid != 0 or exe.st_mode & 0o022):
            raise external_refusal()
        main_pid = command(["systemctl", "show", "docker.service", "-p", "MainPID", "--value"]).strip()
        if not main_pid.isdigit():
            raise external_refusal()
        pid = int(main_pid)
    process = process_record(pid, name)
    inode = listening_socket(bounded_read("/proc/" + str(pid) + "/net/unix", 2 * 1024 * 1024), path)
    process["socket"] = {"path": path, "inode": inode, "fd": socket_fd(pid, inode)}
    return process


def docker_endpoint():
    endpoint = os.environ.get("DOCKER_HOST") if not os.environ.get("DOCKER_CONTEXT") else None
    endpoint = endpoint or json.loads(command([
        "docker", "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}",
    ]))
    if not isinstance(endpoint, str) or not endpoint.startswith("unix://"):
        raise external_refusal()
    return storage_path(endpoint[7:])


def storage_mounts(raw, roots):
    selected = []
    for line in raw.decode("utf-8").splitlines():
        fields = line.split()
        if len(fields) < 10 or "-" not in fields:
            raise external_refusal()
        mount = fields[4]
        if any(mount == path or path.startswith(mount.rstrip("/") + "/")
               or mount.startswith(path + "/") for path in roots):
            if "\\" in mount:
                raise external_refusal()
            # Unknown submounts below the verified roots need separate proof.
            if any(mount.startswith(path + "/") for path in roots) and mount not in roots:
                raise external_refusal()
            selected.append(fields[2:])
    if not selected:
        raise external_refusal()
    return hashlib.sha256(json.dumps(selected, sort_keys=True).encode()).hexdigest()


def live_external_identity(info):
    if info.get("Driver") != "overlayfs" or ["driver-type", "io.containerd.snapshotter.v1"] not in info.get("DriverStatus", []):
        raise external_refusal()
    dockerd = native_peer(docker_endpoint(), "dockerd")
    containerd = native_peer((info.get("Containerd") or {}).get("Address"), "containerd")
    namespaces = [os.stat("/proc/" + str(proc["pid"]) + "/ns/net") for proc in (dockerd, containerd)]
    host_ns = os.stat("/proc/self/ns/net")
    if any((item.st_dev, item.st_ino) != (host_ns.st_dev, host_ns.st_ino) for item in namespaces):
        raise external_refusal()
    root = storage_path(info["DockerRootDir"])
    private_root_path(root, directory=True)
    for proc in (dockerd, containerd):
        actual = os.stat("/proc/" + str(proc["pid"]) + "/root" + root)
        local = os.stat(root)
        if (actual.st_dev, actual.st_ino) != (local.st_dev, local.st_ino):
            raise external_refusal()
    return dockerd, containerd


def prepare_external_storage(info):
    if os.geteuid() != 0 or not external_containerd(info) or os.path.exists("/.dockerenv"):
        raise external_refusal()
    check_builder()
    dockerd, containerd = live_external_identity(info)
    address = info["Containerd"]["Address"]
    report = command(["ctr", "--address", address, "plugins", "ls", "-d"])
    roots = external_plugin_paths(report)
    mount_path = "/proc/" + str(containerd["pid"]) + "/mountinfo"
    mounts = storage_mounts(bounded_read(mount_path, 2 * 1024 * 1024), roots)
    stores = []
    for path in roots:
        st = private_root_path(path, directory=True)
        actual = os.stat("/proc/" + str(containerd["pid"]) + "/root" + path)
        if (actual.st_dev, actual.st_ino) != (st.st_dev, st.st_ino):
            raise external_refusal()
        stores.append({"path": path, "device": st.st_dev, "inode": st.st_ino})
    # Never place files in containerd-managed content/snapshot/metadata trees.
    # This RC covers only stores on the same filesystem as this fixed private
    # administrative location; other layouts remain explicitly unsupported.
    marker_dir = "/var/lib/aava-update-storage"
    if any(marker_dir == root or marker_dir.startswith(root + "/") for root in roots):
        raise external_refusal()
    private_root_path("/var/lib", directory=True)
    try:
        os.mkdir(marker_dir, 0o700)
        os.chmod(marker_dir, 0o700)
    except FileExistsError:
        pass
    st = private_root_path(marker_dir, directory=True)
    if any(item["device"] != st.st_dev for item in stores):
        raise external_refusal()
    marker_path = marker_dir + "/" + hashlib.sha256(info["ID"].encode()).hexdigest() + ".capacity"
    try:
        fd = os.open(marker_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    except FileExistsError:
        pass
    else:
        os.fchmod(fd, 0o400)
        os.fsync(fd)
        os.close(fd)
    marker_st = private_root_path(marker_path)
    if not stat.S_ISREG(marker_st.st_mode) or marker_st.st_size != 0 or marker_st.st_dev != st.st_dev:
        raise external_refusal()
    marker = {"path": marker_path, "device": marker_st.st_dev, "inode": marker_st.st_ino}
    if live_external_identity(info) != (dockerd, containerd) or storage_mounts(bounded_read(mount_path, 2 * 1024 * 1024), roots) != mounts:
        raise external_refusal()
    if external_plugin_paths(command(["ctr", "--address", address, "plugins", "ls", "-d"])) != roots:
        raise external_refusal()
    evidence = {"version": 1, "engine_id": info["ID"], "docker_root": info["DockerRootDir"],
                "address": address, "boot": bounded_read("/proc/sys/kernel/random/boot_id", 128).decode().strip(),
                "dockerd": dockerd, "containerd": containerd, "stores": stores, "marker": marker, "mounts": mounts}
    destination = info["DockerRootDir"] + "/" + EXTERNAL_EVIDENCE
    temporary = destination + "." + uuid.uuid4().hex
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
    try:
        os.fchmod(fd, 0o400)
        with os.fdopen(fd, "w") as stream:
            json.dump(evidence, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"evidence": destination, "stores": len(stores), "capacity_cached": False}


def validate_external_evidence(value, info):
    try:
        if (set(value) != {"version", "engine_id", "docker_root", "address", "boot", "dockerd", "containerd", "stores", "marker", "mounts"}
                or value["version"] != 1 or value["engine_id"] != info["ID"]
                or value["docker_root"] != info["DockerRootDir"] or value["address"] != info["Containerd"]["Address"]
                or not external_containerd(info) or len(value["stores"]) != 5):
            raise external_refusal()
        for proc in (value["dockerd"], value["containerd"]):
            if (set(proc) != {"pid", "start", "cmdline", "exe_device", "exe_inode", "exe_path", "socket"}
                    or type(proc["pid"]) is not int or proc["pid"] <= 1
                    or not re.fullmatch(r"[0-9]+", proc["start"])
                    or not re.fullmatch(r"[a-f0-9]{64}", proc["cmdline"])):
                raise external_refusal()
            storage_path(proc["exe_path"])
            sock = proc["socket"]
            if (set(sock) != {"path", "inode", "fd"} or type(sock["fd"]) is not int
                    or sock["fd"] < 0 or sock["fd"] >= 1048576 or not re.fullmatch(r"[0-9]+", sock["inode"])):
                raise external_refusal()
            storage_path(sock["path"])
        if not re.fullmatch(r"[a-f0-9]{64}", value["mounts"]) or not re.fullmatch(r"[a-f0-9-]{36}", value["boot"]):
            raise external_refusal()
        for item in value["stores"]:
            if (set(item) != {"path", "device", "inode"} or type(item["device"]) is not int
                    or type(item["inode"]) is not int or item["device"] < 0 or item["inode"] <= 0
                    or not storage_path(item["path"])):
                raise external_refusal()
        if len({item["path"] for item in value["stores"]}) != 5:
            raise external_refusal()
        marker = value["marker"]
        expected_marker = "/var/lib/aava-update-storage/" + hashlib.sha256(info["ID"].encode()).hexdigest() + ".capacity"
        if (set(marker) != {"path", "device", "inode"} or marker["path"] != expected_marker
                or type(marker["device"]) is not int or type(marker["inode"]) is not int or marker["inode"] <= 0
                or any(item["device"] != marker["device"] for item in value["stores"])):
            raise external_refusal()
    except (KeyError, TypeError, ValueError):
        raise external_refusal() from None
    return value


def read_external_evidence(path, info):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        item = os.fstat(fd)
        if item.st_uid != 0 or item.st_mode & 0o022 or not stat.S_ISREG(item.st_mode) or item.st_size > 16384:
            raise external_refusal()
        with os.fdopen(fd, "rb", closefd=False) as stream:
            value = json.loads(stream.read(16385))
    finally:
        os.close(fd)
    return validate_external_evidence(value, info)


def verify_external_runtime(evidence, prefix=""):
    # prefix is an internal helper layout, never a user-selected filesystem.
    boot = prefix + "/boot" if prefix else "/proc/sys/kernel/random/boot_id"
    if bounded_read(boot, 128).decode().strip() != evidence["boot"]:
        raise external_refusal()
    for name in ("dockerd", "containerd"):
        proc = evidence[name]
        base = prefix + "/" + name if prefix else "/proc/" + str(proc["pid"])
        raw = bounded_read(base + "/stat", 4096)
        if process_start(raw) != proc["start"]:
            raise external_refusal()
        if hashlib.sha256(bounded_read(base + "/cmdline")).hexdigest() != proc["cmdline"]:
            raise external_refusal()
        exe = os.stat(base + "/exe")
        if not prefix:
            disk_exe = os.stat(proc["exe_path"], follow_symlinks=False)
            if (disk_exe.st_dev, disk_exe.st_ino) != (exe.st_dev, exe.st_ino):
                raise external_refusal()
        if (exe.st_dev, exe.st_ino) != (proc["exe_device"], proc["exe_inode"]):
            raise external_refusal()
        net_path = base + "/net/unix"
        if listening_socket(bounded_read(net_path, 2 * 1024 * 1024), proc["socket"]["path"]) != proc["socket"]["inode"]:
            raise external_refusal()
    roots = [item["path"] for item in evidence["stores"]]
    mount_path = prefix + "/mountinfo" if prefix else "/proc/" + str(evidence["containerd"]["pid"]) + "/mountinfo"
    if storage_mounts(bounded_read(mount_path, 2 * 1024 * 1024), roots) != evidence["mounts"]:
        raise external_refusal()
    item = evidence["marker"]
    path = prefix + "/marker" if prefix else item["path"]
    st = os.stat(path, follow_symlinks=False)
    if (st.st_uid != 0 or st.st_mode & 0o022 or not stat.S_ISREG(st.st_mode)
            or st.st_size != 0 or (st.st_dev, st.st_ino) != (item["device"], item["inode"])):
        raise external_refusal()
    inventory = bounded_read(mount_path, 2 * 1024 * 1024)
    return [{"device": st.st_dev, "free": free(path), "mount_point": mount_point(root, inventory)} for root in roots]


def measure_external_host(info, project):
    # Docker-group users can query the native socket but normally cannot read
    # the root-owned engine-id/evidence or stat /proc/root/exe. A helper can read
    # those files, but only accept its result after independent local identity
    # checks; a remote daemon with an identically named checkout is insufficient.
    endpoint = os.path.realpath(docker_endpoint())
    if not hasattr(socket, "SO_PEERCRED"):
        raise external_refusal()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(2)
        peer.connect(endpoint)
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != 0 or pid < 1:
        raise external_refusal()
    comm = bounded_read("/proc/" + str(pid) + "/comm", 64).strip()
    if comm != b"dockerd" and not (pid == 1 and comm == b"systemd"):
        raise external_refusal()
    measured = measure_web(info, project)
    if not measured.get("_external_identity") and _allow_unverified_external.get():
        return measured
    evidence = validate_external_evidence(measured.pop("_external_identity", None), info)
    if (bounded_read("/proc/sys/kernel/random/boot_id", 128).decode().strip() != evidence["boot"]
            or evidence["dockerd"]["socket"]["path"] != endpoint
            or (pid > 1 and pid != evidence["dockerd"]["pid"])):
        raise external_refusal()
    local_project = os.stat(project, follow_symlinks=False)
    if (local_project.st_dev, local_project.st_ino) != (measured["project_device"], measured["project_inode"]):
        raise external_refusal()
    for name in ("dockerd", "containerd"):
        proc = evidence[name]
        base = "/proc/" + str(proc["pid"])
        if (process_start(bounded_read(base + "/stat", 4096)) != proc["start"]
                or hashlib.sha256(bounded_read(base + "/cmdline")).hexdigest() != proc["cmdline"]
                or listening_socket(bounded_read(base + "/net/unix", 2 * 1024 * 1024), proc["socket"]["path"]) != proc["socket"]["inode"]):
            raise external_refusal()
    return measured


def check_storage_shape(info):
    if info.get("Driver") not in {"overlay2", "overlayfs", "fuse-overlayfs"}:
        raise Refusal(
            "Update preflight: this Docker storage driver is not covered by the planning allowance. Verify build and snapshot capacity on the actual storage backend before using the normal host recovery procedure."
        )
    if external_containerd(info) and (info.get("Driver") != "overlayfs" or ["driver-type", "io.containerd.snapshotter.v1"] not in info.get("DriverStatus", [])):
        raise Refusal("Update preflight: external containerd snapshotter/driver identity is unsupported or unknown. Have the Docker host administrator verify the snapshotter and driver configuration, then retry. No update started.")



def run(project, services, source_commit=None, target_commit=None, preliminary=False):
    local_project = os.environ.get("PROJECT_ROOT", project) if os.environ.get("AAVA_PREFLIGHT_WEB") == "1" else project
    if not preliminary:
        require_major_source_floor(local_project, source_commit, target_commit)
    profile_token = _profile_target.set(target_commit)
    token = _allow_unverified_external.set(preliminary or stepping_stone_hop(local_project, source_commit, target_commit))
    try:
        measured = _run(project, services, preliminary)
        if not preliminary and _allow_unverified_external.get() and not stepping_stone_hop(local_project, source_commit, target_commit):
            raise Refusal("Update source changed during resource measurement; refresh the plan before updating.")
        return measured
    finally:
        _allow_unverified_external.reset(token)
        _profile_target.reset(profile_token)


def _run(project, services, preliminary=False):
    web = os.environ.get("AAVA_PREFLIGHT_WEB") == "1"
    if web:
        info = json.loads(command(["docker", "info", "--format", "{{json .}}"]))
        require_web_version(info)
        check_builder()
    else:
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
            elif external_containerd(info):
                measured = measure_external_host(info, project)
            elif isinstance(error, Refusal):
                raise
            else:
                raise Refusal(_host_identity_guidance()) from error
    measured.pop("_external_identity", None)
    if external_containerd(info) and not measured.get("external_stores"):
        if not _allow_unverified_external.get():
            raise external_refusal()
        measured["warnings"] = [
            "External containerd capacity is not verified. Capacity is unknown, not sufficient. " +
            ("This preliminary check does not authorize an update; the resolved target must pass final preflight before backup or checkout."
             if preliminary else "This verified 7.x to 7.7.x hop may proceed. Before the 8.0 hop, from the AVA installation directory run `sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage` as root; repeat after Docker/containerd restart or mount changes.")]
    local_project = os.environ.get("PROJECT_ROOT", project) if web else project
    selection = installed_build_selection(project) if services == ["installed"] or "local_ai_server" in services else None
    if services == ["installed"]:
        if not selection.get("observed"):
            raise Refusal("The installed service selection could not be observed. Capacity for optional Local AI is unknown; refresh the checks before planning a build.")
        services = selection["services"]
    profile = local_ai_build_profile(local_project, info, _profile_target.get(), selection) if "local_ai_server" in services else "not_selected"
    required = requirements(services, profile)
    measured["capacity"] = capacity_report(required, measured)
    if measured.get("same_filesystem"):
        required["disk"] += measured.get("snapshot_required", 2 * G)
    try:
        assess(required, measured)
    except Refusal as error:
        components = ", ".join(x["name"] + " " + str(x["bytes"] // G) + " GiB" for x in required["components"])
        refusal = Refusal(str(error) + " Conservative build allowance: " + components +
                      "; backup allowance " + str((measured.get("snapshot_required", 2 * G) + G - 1) // G) +
                      " GiB (added on a shared filesystem). See docs/BUILD_TROUBLESHOOTING.md before starting.")
        refusal.measured = {"capacity": measured["capacity"], "warnings": measured.get("warnings", [])}
        raise refusal from None
    if os.environ.get("AAVA_PREFLIGHT_WEB") != "1":
        check_spool(project)
    return measured


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project")
    parser.add_argument("--helper", choices=["measure", "spool", "spool-only", "storage-discover"])
    parser.add_argument("--expected-id", default="")
    parser.add_argument("--services", default="")
    parser.add_argument("--phase", choices=["preliminary", "final"], default="final", help=argparse.SUPPRESS)
    parser.add_argument("--source-commit")
    parser.add_argument("--target-commit")
    parser.add_argument("--prepare-external-storage", action="store_true")
    parser.add_argument("--storage-info", default="")
    parser.add_argument("--host-project", default="")
    parser.add_argument("--host-docker-root", default="")
    parser.add_argument("--storage-evidence-digest", default="")
    args = parser.parse_args()
    try:
        if args.helper:
            print(json.dumps(helper(args.helper, args.expected_id, args.storage_info, args.storage_evidence_digest, args.host_project, args.host_docker_root)))
            return 0
        if args.prepare_external_storage:
            print(json.dumps({"ok": True, "prepared": prepare_external_storage(json.loads(command(["docker", "info", "--format", "{{json .}}"]))) }))
            return 0
        if not args.project:
            raise Refusal("Installation project path is required")
        print(
            json.dumps(
                {
                    "ok": True,
                    "measured": run(
                        args.project, [s for s in args.services.split(",") if s], args.source_commit, args.target_commit, args.phase == "preliminary"
                    ),
                }
            )
        )
    except Refusal as e:
        print(json.dumps({"ok": False, "detail": str(e), **({"measured": e.measured} if hasattr(e, "measured") else {})}))
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired):
        print(json.dumps({"ok": False, "detail": "Docker host capacity or job-directory access could not be verified. Check the installation host and retry."}))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
