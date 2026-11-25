"""Verified local 7.x recovery. Default is a read-only plan, never pasted shell."""

from __future__ import print_function
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import shlex
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True

if __package__:
    from . import common
else:
    import common


class Refused(Exception):
    pass


class RestoreFailed(Refused):
    def __init__(self, recovered, directory):
        self.recovered = recovered
        self.directory = str(directory)
        message = (
            "Restore failed; the post-upgrade source, stable image names and previous running services were recovered."
            if recovered
            else "Restore failed and automatic back-out could not be verified. Keep calls paused; use the preserved recovery record with your server administrator."
        )
        super(RestoreFailed, self).__init__(message)


def _verify(backup):
    try:
        return common.verify_snapshot(backup)
    except Exception:
        raise Refused(
            "The recovery copy could not be verified. No installation change was made."
        )


def _absolute(value):
    p = Path(value)
    if not p.is_absolute() or p != p.resolve():
        raise Refused("Use an absolute path without symlinks.")
    return p


def _state_binding(state):
    return {
        key: state.get(key)
        for key in (
            "installation",
            "services",
            "prior_running",
            "tags",
            "volumes",
            "source_sha",
            "config_fingerprint",
        )
    }


def _copy_signature(root):
    # The shared inventory includes ACL/xattr hashes as well as hidden files,
    # owners, modes and bounded internal links; do not weaken it for staging.
    try:
        return common.tree_inventory(root)
    except common.Refused as error:
        raise Refused(str(error))


@contextmanager
def _updater_lock(install):
    try:
        with common.updater_locks(install):
            yield
    except common.Refused as error:
        raise Refused(str(error))


@contextmanager
def _no_input():
    yield None


def _json(raw):
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise Refused("A local command did not return a verified result.")
    return value


def _archive_tags(path, allowed):
    try:
        with tarfile.open(str(path), "r:*") as archive:
            member = archive.getmember("manifest.json")
            if not member.isfile() or member.size > 2 * 1024 * 1024:
                raise Refused("Unsupported image archive metadata.")
            rows = _json(archive.extractfile(member).read())
            if not isinstance(rows, list) or not rows:
                raise Refused("Unsupported image archive metadata.")
            tags = set()
            for row in rows:
                if not isinstance(row, dict):
                    raise Refused("Unsupported image archive metadata.")
                if row.get("RepoTags"):
                    raise Refused(
                        "Tagged image archives are not supported; use the verified backup tool content-only archive."
                    )
                for tag in row.get("RepoTags") or []:
                    if tag not in allowed:
                        raise Refused(
                            "Image archive contains an unreviewed image name; recovery stopped before changes."
                        )
                    tags.add(tag)
            return tags
    except (OSError, tarfile.TarError, KeyError):
        raise Refused("The saved image archive cannot be verified.")


def _validate(install, backup, m):
    if install == backup or install in backup.parents or backup in install.parents:
        raise Refused("Installation and backup paths overlap.")
    if m.get("schema_version") != 1 or m.get("complete") is not True:
        raise Refused("A complete supported backup is required.")
    binding = m.get("installation", {})
    if binding.get("path") != str(install):
        raise Refused("This backup belongs to a different installation path.")
    if binding.get("project") != "asterisk-ai-voice-agent":
        raise Refused(
            "The 7.x Admin uses project asterisk-ai-voice-agent. This custom project needs a separately verified restart plan."
        )
    files = binding.get("compose_files")
    if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
        raise Refused("Saved Compose file mapping is missing.")
    absolute_files = [
        str(install / Path(x)) if not Path(x).is_absolute() else x for x in files
    ]
    if absolute_files not in (
        [str(install / "docker-compose.yml")],
        [
            str(install / "docker-compose.yml"),
            str(install / "docker-compose.override.yml"),
        ],
    ):
        raise Refused(
            "Explicit additional Compose files need a separately verified persistent recovery mapping."
        )
    environment = binding.get("compose_environment") or {}
    allowed_environment = {
        "COMPOSE_FILE",
        "COMPOSE_PROJECT_NAME",
        "COMPOSE_PROFILES",
        "COMPOSE_PATH_SEPARATOR",
    }
    if (
        not isinstance(environment, dict)
        or set(environment) - allowed_environment
        or any(
            not isinstance(v, str)
            or len(v) > 4096
            or "\x00" in v
            or "\n" in v
            or "\r" in v
            for v in environment.values()
        )
    ):
        raise Refused("Saved Compose environment contains unreviewed selectors.")
    if (
        environment.get("COMPOSE_PROJECT_NAME", binding["project"])
        != binding["project"]
    ):
        raise Refused("Saved project selectors disagree.")
    if environment.get("COMPOSE_FILE") or environment.get("COMPOSE_PROFILES"):
        raise Refused(
            "Explicit Compose files or profiles need a separately verified restart plan."
        )
    if not re.fullmatch(r"[0-9a-f]{40}", binding.get("source_sha", "")):
        raise Refused("The backup source commit is missing or malformed.")
    if m.get("source_copy") != "install" or m.get("image_archive") != "images.tar":
        raise Refused("Unsupported backup paths.")
    if m.get("volumes") and not re.fullmatch(
        r"sha256:[0-9a-f]{64}", m.get("helper_image_id", "")
    ):
        raise Refused("The volume helper image must have an exact recorded ID.")
    services = m.get("services")
    running = m.get("prior_running")
    if (
        not isinstance(services, list)
        or not services
        or not isinstance(running, list)
        or not running
    ):
        raise Refused("A nonempty recorded running service set is required.")
    names = set()
    image_names = {}
    for service in services:
        name = service.get("name", "")
        image_id = service.get("image_id", "")
        image_name = service.get("image_name", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}", name) or name in names:
            raise Refused("The saved service identity is ambiguous.")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise Refused("A saved image ID is not exact.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,300}", image_name):
            raise Refused("A stable image name is missing.")
        if image_name in image_names and image_names[image_name] != image_id:
            raise Refused(
                "Two services require different content under the same image name."
            )
        if image_name.startswith("sha256:") and image_name != image_id:
            raise Refused("Immutable image ID does not match its saved content.")
        image_names[image_name] = image_id
        names.add(name)
    if len(set(running)) != len(running) or not set(running) <= names:
        raise Refused("The saved running service set is ambiguous.")
    try:
        common.startup_order(services, running)
    except Exception:
        raise Refused(
            "The saved running services have an unverified startup dependency."
        )
    _archive_tags(backup / "images.tar", set(image_names))
    return image_names


@contextmanager
def _operation_lock(install):
    try:
        with common.recovery_lock(install):
            yield
    except common.Refused as error:
        raise Refused(str(error))


class InterruptedRestore(Exception):
    pass


def _interrupt(signum, frame):
    raise InterruptedRestore(
        "Recovery interrupted; checking the preserved post-upgrade state."
    )


OVERRIDE_SPANS_CODE = r"""
import json, sys, yaml
text = sys.stdin.buffer.read(1048577).decode('utf-8')
assert len(text.encode('utf-8')) <= 1048576
for token in yaml.scan(text):
    assert not isinstance(token, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken, yaml.tokens.DocumentEndToken))
root = yaml.compose(text, Loader=yaml.SafeLoader)
assert isinstance(root, yaml.nodes.MappingNode) and not root.flow_style
keys = {}
for key, value in root.value:
    assert isinstance(key, yaml.nodes.ScalarNode) and key.value not in keys
    keys[key.value] = value
def span(node):
    return {'start':node.start_mark.index,'end':node.end_mark.index,
            'line':node.start_mark.line,'end_line':node.end_mark.line,
            'end_column':node.end_mark.column,'column':node.start_mark.column}
result = {'length':len(text),'volumes':None}
if 'volumes' in keys:
    node = keys['volumes']
    result['volumes'] = dict(span(node), mapping=isinstance(node,yaml.nodes.MappingNode),
                             flow=bool(getattr(node,'flow_style',False)), children={})
    assert isinstance(node,yaml.nodes.MappingNode)
    for key,value in node.value:
        assert isinstance(key,yaml.nodes.ScalarNode) and key.value not in result['volumes']['children']
        result['volumes']['children'][key.value] = span(value)
print(json.dumps(result))
"""


def override_spans(text, observer):
    if len(text.encode("utf-8")) > 1024 * 1024:
        raise Refused("Existing override is too large for a proved persistent edit.")
    try:
        value = _json(observer(OVERRIDE_SPANS_CODE, text.encode("utf-8")))
        if value.get("length") != len(text):
            raise ValueError()
        return value
    except Exception:
        raise Refused(
            "Existing override cannot be edited without changing its other settings. No installation change was made."
        )


def persistent_override(text, spans, mapping):
    if not text.strip():
        return (
            json.dumps(
                {
                    "volumes": {
                        key: {"external": True, "name": value}
                        for key, value in mapping.items()
                    }
                },
                indent=2,
            )
            + "\n"
        )
    # JSON is valid Compose YAML and round-trips scalar types exactly.
    if text.lstrip().startswith("{"):

        def unique(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError()
                value[key] = item
            return value

        try:
            value = json.loads(text, object_pairs_hook=unique)
            if not isinstance(value, dict) or not isinstance(
                value.get("volumes", {}), dict
            ):
                raise ValueError()
            value.setdefault("volumes", {}).update(
                {key: {"external": True, "name": item} for key, item in mapping.items()}
            )
            return json.dumps(value, indent=2, allow_nan=False) + "\n"
        except (ValueError, TypeError):
            raise Refused("Existing override is not an unambiguous supported mapping.")
    volume = spans.get("volumes")
    edits = []
    if volume is None:
        section = "\nvolumes:\n" + "".join(
            "  " + key + ": " + json.dumps({"external": True, "name": value}) + "\n"
            for key, value in mapping.items()
        )
        return text + section
    if not volume.get("mapping"):
        raise Refused("Existing volume declaration needs administrator review.")
    missing = {
        key: value for key, value in mapping.items() if key not in volume["children"]
    }
    if missing and volume.get("flow"):
        raise Refused(
            "A flow-style volume list needs administrator-reviewed persistent merging."
        )
    for key, name in mapping.items():
        if key not in volume["children"]:
            continue
        item = volume["children"][key]
        start, end = item["start"], item["end"]
        if not (0 <= start <= end <= len(text)):
            raise Refused("Override observation is invalid.")
        replacement = json.dumps({"external": True, "name": name})
        if item["line"] != item["end_line"]:
            replacement += "\n" + " " * item["end_column"]
        edits.append((start, end, replacement))
    if missing:
        at = volume["end"]
        addition = "\n" + "".join(
            " " * volume["column"]
            + key
            + ": "
            + json.dumps({"external": True, "name": value})
            + "\n"
            for key, value in missing.items()
        )
        edits.append((at, at, addition))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text


def _volume_inventory(path):
    rows = []
    seen = set()
    total = 0
    try:
        with tarfile.open(str(path), "r:") as archive:
            for member in archive:
                name = Path(member.name)
                if (
                    name.is_absolute()
                    or ".." in name.parts
                    or member.issym()
                    or member.islnk()
                    or not (member.isfile() or member.isdir())
                ):
                    raise Refused(
                        "Linked or special volume entries need a separate proved recovery plan."
                    )
                normalized = name.as_posix()
                if normalized in seen or len(seen) >= 100000:
                    raise Refused(
                        "Volume archive identity is ambiguous or exceeds its limit."
                    )
                seen.add(normalized)
                total += member.size
                if total > 64 * 1024**3:
                    raise Refused("Volume archive exceeds the qualified recovery size.")
                item = {
                    "path": normalized,
                    "mode": member.mode & 0o7777,
                    "uid": member.uid,
                    "gid": member.gid,
                    "directory": member.isdir(),
                }
                if member.isfile():
                    if member.mode & 0o6000:
                        raise Refused("Privileged volume files need separate review.")
                    stream = archive.extractfile(member)
                    digest = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                    item["sha256"] = digest.hexdigest()
                rows.append(item)
    except (OSError, tarfile.TarError):
        raise Refused("Volume archive could not be observed safely.")
    return {"rows": sorted(rows, key=lambda x: x["path"]), "bytes": total}


VOLUME_RESTORE_CODE = r"""
import hashlib,json,os,pathlib,stat,sys,tarfile
root=pathlib.Path('/saved')
assert not any(root.iterdir())
def check(m):
    name=pathlib.PurePosixPath(m.name)
    assert not name.is_absolute() and '..' not in name.parts
    assert not m.issym() and not m.islnk() and (m.isfile() or m.isdir())
    target=(root/m.name).resolve()
    assert target==root or root in target.parents
    return m
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|',errorlevel=2) as archive:
    archive.extraction_filter=lambda m,d:check(m)
    for member in archive:
        check(member);archive.extract(member,path=root,numeric_owner=True)
rows=[]
for directory,dirs,files in os.walk(root,followlinks=False):
    for name in dirs+files:
        path=pathlib.Path(directory)/name;info=path.lstat();assert not path.is_symlink()
        item={'path':path.relative_to(root).as_posix(),'mode':stat.S_IMODE(info.st_mode),
              'uid':info.st_uid,'gid':info.st_gid,'directory':path.is_dir()}
        if path.is_file():
            h=hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda:stream.read(1048576),b''):h.update(block)
            item['sha256']=h.hexdigest()
        rows.append(item)
# The archive may explicitly carry its root directory; bind it only when expected.
if sys.argv[2]=='root':
    info=root.stat();rows.append({'path':'.','mode':stat.S_IMODE(info.st_mode),'uid':info.st_uid,'gid':info.st_gid,'directory':True})
actual=hashlib.sha256(json.dumps(sorted(rows,key=lambda x:x['path']),sort_keys=True,separators=(',',':')).encode()).hexdigest()
assert actual==sys.argv[1], 'Restored volume did not match the archived bytes/owners/modes'
print('verified')
"""


def _volume_plan(backup, m, runtime, current):
    volumes = m.get("volumes") or []
    if not volumes:
        return {"volumes": [], "override": None, "spans": None, "model": None}
    override = backup / "install/docker-compose.override.yml"
    if (backup / "install/docker-compose.override.yaml").exists():
        raise Refused(
            "Alternate auto-override filename needs a separately proved restart mapping."
        )
    if override.is_symlink():
        raise Refused("Linked Compose overrides cannot be persistently edited safely.")
    original = override.read_text(encoding="utf-8") if override.exists() else ""
    spans = None
    if original.strip() and not original.lstrip().startswith("{"):
        spans = override_spans(
            original, lambda code, data: runtime.observe_override(current, code, data)
        )
    envfile = backup / "install/.env"
    if envfile.exists():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            match = re.match(
                r"^\s*(?:export\s+)?(COMPOSE_FILE|COMPOSE_PROFILES|GPU_AVAILABLE)\s*=\s*(.*)$",
                line,
            )
            if match:
                key, value = match.groups()
                value = value.strip()
                if key in ("COMPOSE_FILE", "COMPOSE_PROFILES") and value not in (
                    "",
                    '""',
                    "''",
                ):
                    raise Refused(
                        "Saved environment selects explicit Compose files/profiles; auto-volume persistence is unverified."
                    )
                if (
                    key == "GPU_AVAILABLE"
                    and "local_ai_server" in m["prior_running"]
                    and value.lower()
                    not in ("", "false", "0", "off", "no", '"false"', "'false'")
                ):
                    raise Refused(
                        "GPU service recreation uses explicit files and cannot retain this automatic volume mapping."
                    )
    model = runtime.render_backup(backup, m)
    definitions = model.get("volumes") or {}
    logicals = set()
    planned = []
    for volume in volumes:
        logical = volume.get("logical", "")
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", logical)
            or logical in logicals
        ):
            raise Refused("Named-volume identity is ambiguous.")
        logicals.add(logical)
        definition = definitions.get(logical)
        if not isinstance(definition, dict) or set(definition) - {"name", "external"}:
            raise Refused(
                "Custom volume drivers/options cannot be persistently remapped by this standard restore."
            )
        if definition.get("name") != volume.get("original_name"):
            raise Refused(
                "The saved Compose volume does not match the archived volume."
            )
        relative = volume.get("archive", "")
        if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise Refused("Unsafe volume archive path.")
        inventory = _volume_inventory(backup / relative)
        planned.append(
            {"logical": logical, "archive": relative, "inventory": inventory}
        )
    used = set()
    for service in model.get("services", {}).values():
        for mount in service.get("volumes") or []:
            if isinstance(mount, dict) and mount.get("type") == "volume":
                used.add(mount.get("source"))
    if not used <= logicals:
        raise Refused("A configured service volume has no reviewed archived mapping.")
    return {"volumes": planned, "override": original, "spans": spans, "model": model}


def _prepare_volumes(stage, plan, runtime, m, attempt):
    mapping = {}
    for volume in plan["volumes"]:
        name = "ava-recovery-" + attempt + "-" + volume["logical"]
        runtime.create_volume(name, volume["logical"], attempt)
        runtime.restore_volume(
            name,
            Path(plan["backup"]) / volume["archive"],
            m["helper_image_id"],
            volume["inventory"],
        )
        mapping[volume["logical"]] = name
    if mapping:
        path = stage / "docker-compose.override.yml"
        reference = path if path.exists() else stage / "docker-compose.yml"
        info = reference.stat()
        value = persistent_override(plan["override"], plan["spans"], mapping)
        temporary = stage / (".ava-volume-override-" + attempt)
        with temporary.open("x", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(str(temporary), stat.S_IMODE(info.st_mode))
        os.chown(str(temporary), info.st_uid, info.st_gid)
        os.replace(str(temporary), str(path))
    return mapping


class Runtime:
    """Native reads/writes; tests replace this gateway, never contact Docker."""

    def __init__(self, manifest):
        self.manifest = manifest
        binding = manifest["installation"]
        self.host = binding["docker_host"]
        if (
            not isinstance(self.host, str)
            or "?" in self.host
            or "#" in self.host
            or "\n" in self.host
            or "\r" in self.host
        ):
            raise Refused("The saved local Docker endpoint is malformed.")
        if not self.host.startswith("unix:///"):
            raise Refused(
                "Only a directly verified local Linux Unix Docker socket is supported."
            )
        self.env = dict(os.environ)
        for key in (
            "DOCKER_CONTEXT",
            "BUILDX_BUILDER",
            "BUILDX_CONFIG",
            "DOCKER_API_VERSION",
            "DOCKER_TLS_VERIFY",
            "DOCKER_CERT_PATH",
            "COMPOSE_FILE",
            "COMPOSE_PROFILES",
        ):
            self.env.pop(key, None)
        for key in list(self.env):
            if key.startswith("COMPOSE_"):
                self.env.pop(key, None)
        self.env["DOCKER_HOST"] = self.host
        self.env["GIT_OPTIONAL_LOCKS"] = "0"
        self.env.update(binding.get("compose_environment") or {})

    def assert_platform(self):
        if not sys.platform.startswith("linux"):
            raise Refused(
                "Run recovery on the Linux Docker host, not a forwarded laptop socket."
            )
        path = self.host[7:]
        if not stat.S_ISSOCK(os.stat(path).st_mode) or not hasattr(
            socket, "SO_PEERCRED"
        ):
            raise Refused("The local Docker socket cannot be verified.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.connect(path)
            pid, _, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
        if (
            pid <= 1
            or Path("/proc/" + str(pid) + "/comm").read_text().strip() != "dockerd"
        ):
            raise Refused(
                "The socket is forwarded or does not lead directly to local dockerd."
            )

    def run(self, args, cwd=None, input_bytes=None, input_file=None, timeout=600):
        try:
            with (
                input_file.open("rb") if input_file is not None else _no_input()
            ) as stream:
                options = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "timeout": timeout,
                }
                if input_bytes is not None:
                    options["input"] = input_bytes
                else:
                    options["stdin"] = (
                        stream if stream is not None else subprocess.DEVNULL
                    )
                p = subprocess.run(
                    args, cwd=str(cwd) if cwd else None, env=self.env, **options
                )
        except (OSError, subprocess.TimeoutExpired):
            raise Refused(
                "A local recovery command failed or timed out; no success is assumed."
            )
        if p.returncode:
            raise Refused("A local recovery command failed; no success is assumed.")
        return p.stdout

    def docker(self, *args):
        return self.run(["docker", "--host", self.host] + list(args))

    def compose(self, state, *args):
        binding = state["installation"]
        return self.run(
            [
                "docker",
                "--host",
                self.host,
                "compose",
                "--project-directory",
                binding["path"],
                "-p",
                binding["project"],
            ]
            + list(args),
            cwd=binding["path"],
        )

    def snapshot(self, install, manifest):
        info = _json(self.docker("info", "--format", "{{json .}}"))
        if (
            info.get("ID") != manifest["installation"]["daemon_id"]
            or info.get("OSType") != "linux"
        ):
            raise Refused("Docker daemon identity changed.")
        ids = (
            self.docker(
                "ps",
                "-aq",
                "--filter",
                "label=com.docker.compose.project="
                + manifest["installation"]["project"],
            )
            .decode()
            .split()
        )
        if not ids or any(not re.fullmatch(r"[0-9a-f]{12,64}", x) for x in ids):
            raise Refused("The current installation containers cannot be identified.")
        rows = _json(self.docker("inspect", *ids))
        services = []
        tags = {}
        seen_services = set()
        expected_files = [str(install / "docker-compose.yml")]
        if (install / "docker-compose.override.yml").exists():
            expected_files.append(str(install / "docker-compose.override.yml"))
        for row in rows:
            labels = row["Config"].get("Labels") or {}
            name = labels.get("com.docker.compose.service")
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", name)
                or name in seen_services
            ):
                raise Refused("Current service identity is missing or duplicated.")
            seen_services.add(name)
            if labels.get("com.docker.compose.project.working_dir") != str(install):
                raise Refused(
                    "A container with this project name belongs to another checkout."
                )
            if labels.get("com.docker.compose.project.config_files", "").split(
                ","
            ) not in (
                [expected_files]
                if row["State"].get("Running")
                else [
                    [str(install / "docker-compose.yml")],
                    [
                        str(install / "docker-compose.yml"),
                        str(install / "docker-compose.override.yml"),
                    ],
                ]
            ):
                raise Refused(
                    "Current container Compose-file ownership does not match this installation."
                )
            service = {
                "name": name,
                "container_id": row["Id"],
                "image_id": row["Image"],
                "image_name": row["Config"]["Image"],
                "running": row["State"]["Running"],
            }
            if row["State"].get("Paused") or row["State"].get("Restarting"):
                raise Refused(
                    "Paused/restarting service state is not safe for recovery."
                )
            service["volume_mounts"] = {
                mount["Destination"]: mount["Name"]
                for mount in row.get("Mounts", [])
                if mount.get("Type") == "volume"
            }
            service["health_port"] = 15000
            for value in row["Config"].get("Env") or []:
                if value.startswith("HEALTH_BIND_PORT="):
                    try:
                        service["health_port"] = int(value.split("=", 1)[1])
                    except ValueError:
                        raise Refused("Engine health port is unverified.")
            services.append(service)
        for service in manifest["services"] + services:
            name = service["image_name"]
            if name.startswith("sha256:") or "@sha256:" in name:
                if service in services:
                    inspected = _json(self.docker("image", "inspect", name))[0]
                    if inspected["Id"] != service["image_id"]:
                        raise Refused(
                            "An immutable current reference does not match its running image."
                        )
                continue
            inspected = _json(self.docker("image", "inspect", name))[0]
            tags[name] = inspected["Id"]
        jobs = install / ".agent/updates/jobs"
        if jobs.exists():
            paths = list(jobs.glob("*.json"))
            if len(paths) > 2000:
                raise Refused("Update journal requires administrator review.")
            for path in paths:
                if path.stat().st_size > 2 * 1024 * 1024:
                    raise Refused("Update journal is unverified.")
                if _json(path.read_bytes()).get("status") in ("starting", "running"):
                    raise Refused(
                        "An update is still recorded as active. Resolve that exact job first."
                    )
        if self.docker("ps", "-q", "--filter", "name=aava-update-").strip():
            raise Refused("An updater container is running.")
        source_sha = (
            self.run(
                ["git", "-c", "safe.directory=" + str(install), "rev-parse", "HEAD"],
                cwd=install,
            )
            .decode()
            .strip()
        )
        fingerprint = hashlib.sha256()
        for path in [
            install / ".env",
            install / "docker-compose.yml",
            install / "docker-compose.override.yml",
        ]:
            if path.exists():
                if path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
                    raise Refused("Configuration path needs review.")
                fingerprint.update(path.name.encode() + b"\0" + path.read_bytes())
        model = _json(
            self.compose(
                {"installation": manifest["installation"]},
                "--profile",
                "*",
                "config",
                "--format",
                "json",
            )
        )
        id_to_name = {service["container_id"]: service["name"] for service in services}
        row_by_id = {row["Id"]: row for row in rows}
        for service in services:
            configured = (model.get("services") or {}).get(service["name"])
            if not isinstance(configured, dict):
                if service["running"]:
                    raise Refused(
                        "A running service is absent from the current Compose configuration."
                    )
                service["dependencies"] = []
                service["namespace_dependencies"] = []
                continue
            if str(configured.get("network_mode", "")).startswith("container:"):
                raise Refused(
                    "A literal container namespace cannot be durably recreated; use a reviewed service namespace."
                )
            dependencies = configured.get("depends_on") or {}
            if not isinstance(dependencies, (dict, list)):
                raise Refused("Service dependency evidence is unavailable.")
            namespace = []
            mode = (
                row_by_id[service["container_id"]]
                .get("HostConfig", {})
                .get("NetworkMode", "")
            )
            if mode.startswith("container:"):
                owner = mode.split(":", 1)[1]
                matches = [
                    name
                    for cid, name in id_to_name.items()
                    if cid == owner or len(owner) >= 12 and cid.startswith(owner)
                ]
                if len(matches) != 1:
                    raise Refused(
                        "A namespace owner is outside this installation or ambiguous."
                    )
                namespace = matches
            service["namespace_dependencies"] = namespace
            service["dependencies"] = sorted(set(dependencies) | set(namespace))
        common.startup_order(services, [s["name"] for s in services if s["running"]])
        volume_ids = sorted(
            {name for service in services for name in service["volume_mounts"].values()}
        )
        return {
            "source_sha": source_sha,
            "config_fingerprint": fingerprint.hexdigest(),
            "installation": dict(manifest["installation"]),
            "services": sorted(services, key=lambda s: s["name"]),
            "prior_running": sorted(s["name"] for s in services if s["running"]),
            "tags": tags,
            "volumes": volume_ids,
            "info": info,
        }

    def preflight(self, install, backup, manifest, current):
        # Restore uses saved images, never builds. Budget image import plus source
        # staging and safety headroom on BOTH actual local storage filesystems.
        size = sum(
            p.stat().st_size
            for p in (backup / "install").rglob("*")
            if p.is_file() and not p.is_symlink()
        )
        image_size = (backup / "images.tar").stat().st_size
        root = current["info"].get("DockerRootDir")
        if not root or not Path(root).is_absolute():
            raise Refused("Docker storage is unverified.")
        for path, need in [
            (install.parent, size + 2 * 1024**3),
            (Path(root), image_size + 2 * 1024**3),
        ]:
            v = os.statvfs(str(path))
            if v.f_bavail * v.f_frsize < need:
                raise Refused(
                    "Insufficient free space for a reversible restore. Expand storage; keep images and backups."
                )
        if manifest.get("volumes"):
            helper = _json(
                self.docker("image", "inspect", manifest["helper_image_id"])
            )[0]
            if helper["Id"] != manifest["helper_image_id"]:
                raise Refused("Exact local volume helper image is unavailable.")
            volume_bytes = sum(
                _volume_inventory(backup / v["archive"])["bytes"]
                for v in manifest["volumes"]
            )
            v = os.statvfs(str(root))
            if v.f_bavail * v.f_frsize < image_size + volume_bytes + 2 * 1024**3:
                raise Refused(
                    "Insufficient storage for new, separately restored volumes."
                )
        for service in manifest["services"]:
            if (
                service["image_name"].startswith("sha256:")
                or "@sha256:" in service["image_name"]
            ):
                actual = _json(self.docker("image", "inspect", service["image_name"]))[
                    0
                ]["Id"]
                if actual != service["image_id"]:
                    raise Refused(
                        "Immutable image reference does not match the saved image."
                    )

    def active_calls(self, state):
        try:
            return max(
                common.engine_idle_counts(self.docker, state["services"]).values()
            )
        except Exception:
            raise Refused(
                "Current engine call/session counts are unknown; no service may be stopped."
            )

    def stop(self, state):
        current = self.snapshot(Path(state["installation"]["path"]), self.manifest)
        selected = list(state["prior_running"])
        if self.active_calls(current) != 0:
            raise Refused(
                "Current calls or provider sessions are active; no service may be stopped."
            )
        order = common.startup_order(current["services"], selected)
        by_name = {service["name"]: service for service in current["services"]}
        for name in reversed(order):
            service = by_name[name]
            if service["running"]:
                self.docker("stop", service["container_id"])
        if selected:
            rows = _json(
                self.docker("inspect", *[by_name[n]["container_id"] for n in selected])
            )
            if any(
                row["State"].get("Running") or row["State"].get("Restarting")
                for row in rows
            ):
                raise Refused("Writers are not all positively stopped.")

    def stop_partial(self, state):
        """Fence only owned, reviewed containers after an incomplete restore.

        Source files and the old engine may not yet exist. Inspect the entire
        project directly; absence/stopped engine is positive non-acceptance, not
        a fabricated zero from an unavailable running engine.
        """
        binding = state["installation"]
        ids = (
            self.docker(
                "ps",
                "-aq",
                "--filter",
                "label=com.docker.compose.project=" + binding["project"],
            )
            .decode()
            .split()
        )
        if any(not re.fullmatch(r"[0-9a-f]{12,64}", value) for value in ids):
            raise Refused("Partial service identities are unverified.")
        if not ids:
            return
        rows = _json(self.docker("inspect", *ids))
        allowed = {service["name"] for service in state["services"]}
        services = []
        seen = set()
        base = str(Path(binding["path"]) / "docker-compose.yml")
        override = str(Path(binding["path"]) / "docker-compose.override.yml")
        for row in rows:
            labels = row["Config"].get("Labels") or {}
            name = labels.get("com.docker.compose.service")
            if (
                name not in allowed
                or name in seen
                or labels.get("com.docker.compose.project.working_dir")
                != binding["path"]
                or labels.get("com.docker.compose.project.config_files", "").split(",")
                not in [[base], [base, override]]
            ):
                raise Refused(
                    "Partial service ownership is not the reviewed installation."
                )
            if row["State"].get("Paused") or row["State"].get("Restarting"):
                raise Refused("Partial service state is not safe to stop.")
            seen.add(name)
            service = {
                "name": name,
                "container_id": row["Id"],
                "running": row["State"].get("Running") is True,
                "health_port": 15000,
            }
            for value in row["Config"].get("Env") or []:
                if value.startswith("HEALTH_BIND_PORT="):
                    try:
                        service["health_port"] = int(value.split("=", 1)[1])
                    except ValueError:
                        raise Refused("Partial engine health port is unverified.")
            services.append(service)
        engines = [service for service in services if service["name"] == "ai_engine"]
        if (
            engines
            and engines[0]["running"]
            and self.active_calls({"services": services}) != 0
        ):
            raise Refused("Calls are active during partial recovery.")
        # Dependents first when present; missing not-yet-created services are
        # deliberately outside this bounded cleanup, not an inspection error.
        expected = {service["name"]: service for service in state["services"]}
        pending = {
            service["name"]: service for service in services if service["running"]
        }
        while pending:
            leaves = [
                name
                for name in pending
                if not any(
                    name in expected[other].get("dependencies", []) for other in pending
                )
            ]
            if not leaves:
                raise Refused("Partial service stop ordering is ambiguous.")
            for name in sorted(leaves):
                self.docker("stop", pending.pop(name)["container_id"])
        observed = _json(self.docker("inspect", *ids))
        if any(
            row["State"].get("Running") or row["State"].get("Restarting")
            for row in observed
        ):
            raise Refused("Partial services are not positively stopped.")

    def load_images(self, path):
        self.docker("image", "load", "-i", str(path))

    def tag(self, image, name):
        self.docker("image", "tag", image, name)

    def start(self, state, services):
        if not services:
            raise Refused("No running service set was recorded.")
        order = common.startup_order(state["services"], services)
        expected = {row["name"]: row for row in state["services"]}
        failed = set()
        for name in order:
            dependencies = set(expected[name].get("dependencies", []))
            if dependencies & failed:
                failed.add(name)
                continue
            try:
                self.compose(
                    state,
                    "up",
                    "-d",
                    "--no-deps",
                    "--no-build",
                    "--pull",
                    "never",
                    "--force-recreate",
                    name,
                )
                self.verify_started(state, expected[name])
            except Exception:
                failed.add(name)
                if not state.get("backout"):
                    raise
        if failed:
            raise Refused(
                "Some previous services could not be restarted; independent services were attempted. Keep calls paused."
            )

    def verify_started(self, state, expected):
        raw = (
            self.docker(
                "ps",
                "-aq",
                "--filter",
                "label=com.docker.compose.project=" + state["installation"]["project"],
                "--filter",
                "label=com.docker.compose.service=" + expected["name"],
            )
            .decode()
            .split()
        )
        if len(raw) != 1:
            raise Refused("Recreated service identity is ambiguous.")
        row = _json(self.docker("inspect", raw[0]))[0]
        labels = row["Config"].get("Labels") or {}
        if (
            labels.get("com.docker.compose.project.working_dir")
            != state["installation"]["path"]
            or row["Image"] != expected["image_id"]
            or row["State"].get("Running") is not True
            or row["State"].get("Paused")
            or row["State"].get("Restarting")
            or row["State"].get("Health", {}).get("Status") == "unhealthy"
        ):
            raise Refused(
                "A restarted service has not proved its exact image and running state."
            )

    def verify(self, state, services):
        current = self.snapshot(Path(state["installation"]["path"]), self.manifest)
        actual = {s["name"]: s for s in current["services"] if s["running"]}
        expected = {s["name"]: s for s in state["services"] if s["name"] in services}
        if set(actual) != set(services) or any(
            actual[n]["image_id"] != expected[n]["image_id"] for n in services
        ):
            raise Refused("Running services do not match the exact saved image IDs.")
        bindings = state.get("volume_bindings")
        if bindings is None:
            bindings = {
                name: service.get("volume_mounts", {})
                for name, service in expected.items()
            }
        if any(
            actual[name].get("volume_mounts", {}) != bindings.get(name, {})
            for name in services
        ):
            raise Refused(
                "Running service volume mappings do not match the reviewed state."
            )
        for name, image in state.get("expected_tags", {}).items():
            if current["tags"].get(name) != image:
                raise Refused(
                    "A stable image name does not match the reviewed content."
                )
        if (
            state.get("expected_source_sha")
            and current["source_sha"] != state["expected_source_sha"]
        ):
            raise Refused("Restored source no longer matches the verified commit.")

    def render_backup(self, backup, manifest):
        root = backup / "install"
        return _json(
            self.run(
                [
                    "docker",
                    "--host",
                    self.host,
                    "compose",
                    "--project-directory",
                    str(root),
                    "-p",
                    manifest["installation"]["project"],
                    "config",
                    "--format",
                    "json",
                ],
                cwd=root,
            )
        )

    def verify_volume_mapping(self, stage, manifest, mapping):
        model = _json(
            self.run(
                [
                    "docker",
                    "--host",
                    self.host,
                    "compose",
                    "--project-directory",
                    str(stage),
                    "-p",
                    manifest["installation"]["project"],
                    "config",
                    "--format",
                    "json",
                ],
                cwd=stage,
            )
        )
        for logical, name in mapping.items():
            value = (model.get("volumes") or {}).get(logical, {})
            if value.get("name") != name or value.get("external") is not True:
                raise Refused(
                    "Normal Compose does not retain the restored volume mapping."
                )

    def observe_override(self, current, code, data):
        admins = [
            s
            for s in current["services"]
            if s["name"] == "admin_ui" and s.get("running")
        ]
        if len(admins) != 1:
            raise Refused(
                "A current local Admin YAML observer is required to preserve an existing override."
            )
        return self.run(
            [
                "docker",
                "--host",
                self.host,
                "exec",
                "-i",
                admins[0]["container_id"],
                "python3",
                "-I",
                "-B",
                "-c",
                code,
            ],
            input_bytes=data,
            timeout=5,
        )

    def create_volume(self, name, logical, attempt):
        existing = (
            self.docker("volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        )
        if name in existing:
            raise Refused("Recovery volume already exists; no contents were changed.")
        got = (
            self.docker("volume", "create", "--label", "ava.recovery=" + attempt, name)
            .decode()
            .strip()
        )
        if got != name:
            raise Refused("New recovery volume identity was not confirmed.")

    @contextmanager
    def restore_helper_scope(self, name, image):
        with tempfile.TemporaryDirectory(prefix="ava-restore-helper-") as directory:
            cidfile = Path(directory) / "container.id"
            nonce = os.urandom(16).hex()
            try:
                yield cidfile, nonce
            finally:
                ids = (
                    self.docker(
                        "ps",
                        "-a",
                        "--no-trunc",
                        "-q",
                        "--filter",
                        "label=org.ava.upgrade-recovery.restore=" + nonce,
                    )
                    .decode()
                    .split()
                )
                if len(ids) > 1 or any(
                    not re.fullmatch(r"[0-9a-f]{64}", cid) for cid in ids
                ):
                    raise Refused(
                        "Temporary restore helper identity is ambiguous; no unrelated container was removed."
                    )
                if ids:
                    cid = ids[0]
                    rows = _json(self.docker("inspect", cid))
                    if not isinstance(rows, list) or len(rows) != 1:
                        raise Refused(
                            "Temporary restore helper identity could not be verified."
                        )
                    row = rows[0]
                    mounts = row.get("Mounts") or []
                    if (
                        row.get("Id") != cid
                        or row.get("Image") != image
                        or (row.get("Config", {}).get("Labels") or {}).get(
                            "org.ava.upgrade-recovery.restore"
                        )
                        != nonce
                        or row.get("HostConfig", {}).get("NetworkMode") != "none"
                        or len(mounts) != 1
                        or mounts[0].get("Type") != "volume"
                        or mounts[0].get("Name") != name
                        or mounts[0].get("Destination") != "/saved"
                        or mounts[0].get("RW") is not True
                        or cidfile.exists()
                        and (cidfile.is_symlink() or cidfile.read_text().strip() != cid)
                    ):
                        raise Refused(
                            "Temporary restore helper scope changed; no container was removed."
                        )
                    self.docker("rm", "--force", cid)

    def restore_volume(self, name, path, image, expected):
        signature = hashlib.sha256(
            json.dumps(expected["rows"], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        root = "root" if any(x["path"] == "." for x in expected["rows"]) else "no-root"
        with self.restore_helper_scope(name, image) as scope:
            cidfile, nonce = scope
            output = self.run(
                [
                    "docker",
                    "--host",
                    self.host,
                    "run",
                    "--pull",
                    "never",
                    "-i",
                    "--network",
                    "none",
                    "--cidfile",
                    str(cidfile),
                    "--label",
                    "org.ava.upgrade-recovery.restore=" + nonce,
                    "--log-driver",
                    "none",
                    "--read-only",
                    "--user",
                    "0:0",
                    "--cap-drop",
                    "ALL",
                    "--cap-add",
                    "CHOWN",
                    "--cap-add",
                    "FOWNER",
                    "--cap-add",
                    "DAC_OVERRIDE",
                    "--security-opt",
                    "no-new-privileges",
                    "--pids-limit",
                    "64",
                    "--memory",
                    "256m",
                    "--entrypoint",
                    "python3",
                    "--mount",
                    "type=volume,src=" + name + ",dst=/saved",
                    image,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    VOLUME_RESTORE_CODE,
                    signature,
                    root,
                ],
                input_file=path,
            )
            if output.strip() != b"verified":
                raise Refused("Restored volume bytes and ownership were not confirmed.")


def _host_engine_recreate_command(binding):
    """Use only the already verified saved host binding, never Admin defaults."""
    install = Path(binding["path"])
    selectors = [
        "COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES",
        "COMPOSE_PATH_SEPARATOR", "DOCKER_CONTEXT", "DOCKER_HOST",
        "DOCKER_TLS_VERIFY", "DOCKER_CERT_PATH", "DOCKER_API_VERSION",
    ]
    command = ["env"]
    for key in selectors:
        command.extend(["-u", key])
    command.extend([
        "docker", "--host", binding["docker_host"], "compose",
        "--project-directory", str(install), "--env-file", str(install / ".env"),
        "-p", binding["project"],
    ])
    for filename in binding["compose_files"]:
        command.extend(["-f", str(install / filename)])
    command.extend([
        "up", "-d", "--no-deps", "--no-build", "--pull", "never",
        "--force-recreate", "ai_engine",
    ])
    return " ".join(shlex.quote(value) for value in command)


def restore(install, backup, apply=False, runtime=None, confirm=None, verifier=None):
    install, backup = _absolute(install), _absolute(backup)
    verifier = verifier or _verify
    m = verifier(backup)
    targets = _validate(install, backup, m)
    runtime = runtime or Runtime(m)
    runtime.assert_platform()
    current = runtime.snapshot(install, m)
    running_tags = {}
    for service in current["services"]:
        name = service["image_name"]
        if (
            service.get("running")
            and not name.startswith("sha256:")
            and "@sha256:" not in name
        ):
            if name in running_tags and running_tags[name] != service["image_id"]:
                raise Refused(
                    "Current running images share one mutable name ambiguously; no change was made."
                )
            running_tags[name] = service["image_id"]
    volume_plan = _volume_plan(backup, m, runtime, current)
    volume_plan["backup"] = str(backup)
    runtime.preflight(install, backup, m, current)
    if runtime.active_calls(current) != 0:
        raise Refused(
            "Calls or provider sessions are active. Keep calls paused and wait."
        )
    plan = {
        "state": "dry_run",
        "source_sha": m["installation"]["source_sha"],
        "services": m["prior_running"],
        "image_ids": [s["image_id"] for s in m["services"]],
        "volume_count": len(m.get("volumes") or []),
        "writes_performed": False,
        "host_engine_recreate_command": _host_engine_recreate_command(m["installation"]),
        "host_restart_warning": (
            "The restored 7.7.5 Admin can drop an override file when an engine "
            "replacement starts but is not ready, then recreate it with different settings. "
            "Until you are back on 8.0, restart services from the host with the full "
            "saved Compose file list and project. Keep calls blocked and check readiness "
            "before reopening calls. After a successful restore, the command below "
            "recreates only ai_engine "
            "using the saved image; it does not build or pull."
        ),
    }
    if not apply:
        return plan
    phrase = "RESTORE " + m["installation"]["source_sha"][:12]
    if confirm is None or not confirm(phrase):
        raise Refused("Recovery was not confirmed; no change was made.")
    with _operation_lock(install), _updater_lock(install):
        verifier(backup)
        fresh = runtime.snapshot(install, m)
        if (
            _state_binding(fresh) != _state_binding(current)
            or runtime.active_calls(fresh) != 0
        ):
            raise Refused("Installation changed after review. Run a new dry-run.")
        runtime.preflight(install, backup, m, fresh)
        work = Path(tempfile.mkdtemp(prefix=".ava-restore-", dir=str(install.parent)))
        work.chmod(0o700)
        stage = work / "restored"
        post = work / "post-upgrade"
        failed = work / "failed-restored"
        stopped = False
        swapped = False
        transaction = {
            "source_sha": m["installation"]["source_sha"],
            "installation": str(install),
            "preserved_post_upgrade": str(post),
            "post_upgrade_binding": _state_binding(current),
            "phase": "prepared",
            "new_volumes": [],
        }
        with (work / "transaction.json").open("x") as record:
            os.chmod(str(work / "transaction.json"), 0o600)
            json.dump(transaction, record, sort_keys=True)
            record.flush()
            os.fsync(record.fileno())
        print(
            "Private recovery record: " + str(work / "transaction.json"),
            file=sys.stderr,
        )
        leases = ExitStack()
        try:
            # cp-a preserves numeric owners and modes, including hidden state.
            subprocess.run(
                ["cp", "-a", str(backup / "install"), str(stage)],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if _copy_signature(backup / "install") != _copy_signature(stage):
                raise Refused(
                    "Staged source/state did not preserve the verified backup."
                )
            volume_mapping = _prepare_volumes(
                stage, volume_plan, runtime, m, work.name[len(".ava-restore-") :]
            )
            if volume_mapping:
                runtime.verify_volume_mapping(stage, m, volume_mapping)
            leases.enter_context(_updater_lock(stage))
            if runtime.active_calls(current) != 0:
                raise Refused(
                    "Calls appeared during staging; no services were stopped."
                )
            stopped = True
            runtime.stop(current)
            os.rename(str(install), str(post))
            swapped = True
            os.rename(str(stage), str(install))
            runtime.load_images(backup / "images.tar")
            for name, image in targets.items():
                if not name.startswith("sha256:") and "@sha256:" not in name:
                    runtime.tag(image, name)
            state = {
                "installation": m["installation"],
                "services": m["services"],
                "prior_running": m["prior_running"],
                "expected_source_sha": m["installation"]["source_sha"],
            }
            bindings = {name: {} for name in m["prior_running"]}
            if volume_mapping:
                for name in bindings:
                    service = (volume_plan["model"].get("services") or {}).get(name, {})
                    for mount in service.get("volumes") or []:
                        if isinstance(mount, dict) and mount.get("type") == "volume":
                            bindings[name][mount["target"]] = volume_mapping[
                                mount["source"]
                            ]
            state["volume_bindings"] = bindings
            state["expected_tags"] = {
                name: image
                for name, image in targets.items()
                if not name.startswith("sha256:") and "@sha256:" not in name
            }
            runtime.start(state, m["prior_running"])
            runtime.verify(state, m["prior_running"])
            result = dict(
                plan,
                state="restored",
                writes_performed=True,
                preserved_post_upgrade=str(post),
                recovery_directory=str(work),
                volume_mapping=volume_mapping,
            )
            (work / "result.json").write_text(json.dumps(result, indent=2) + "\n")
            (work / "result.json").chmod(0o600)
            return result
        except BaseException:
            recovered = not stopped
            if stopped:
                try:
                    if swapped:
                        runtime.stop_partial(
                            {
                                "installation": m["installation"],
                                "services": list(
                                    {
                                        row["name"]: row
                                        for row in current["services"] + m["services"]
                                    }.values()
                                ),
                            }
                        )
                        if install.exists():
                            os.rename(str(install), str(failed))
                        os.rename(str(post), str(install))
                    # Recreate the previously RUNNING IDs first. A pre-existing
                    # :latest may already name a different, unstarted build.
                    for name, image in running_tags.items():
                        runtime.tag(image, name)
                    current["backout"] = True
                    if current["prior_running"]:
                        runtime.start(current, current["prior_running"])
                    runtime.verify(current, current["prior_running"])
                    for name, image in current["tags"].items():
                        runtime.tag(image, name)
                    current["expected_tags"] = dict(current["tags"])
                    runtime.verify(current, current["prior_running"])
                    recovered = True
                except Exception:
                    recovered = False
            result = {
                "state": "failed",
                "post_upgrade_recovered": recovered,
                "recovery_directory": str(work),
            }
            (work / "result.json").write_text(json.dumps(result, indent=2) + "\n")
            (work / "result.json").chmod(0o600)
            raise RestoreFailed(recovered, work)
        finally:
            leases.close()


def check_restored(install, backup, runtime=None):
    """Compare the stopped-copy inventory with the currently restored 7.x install."""
    install, backup = _absolute(install), _absolute(backup)
    manifest = _verify(backup)
    _validate(install, backup, manifest)
    expected = common.operator_summary(
        backup / "install", manifest["installation"]["source_sha"], manifest["services"],
        common.check_sqlite(backup / "install"),
    )
    if "operator_summary_sha256" in manifest and common.read_json(backup / "operator-summary.json") != expected:
        raise Refused("The saved operator summary does not match the verified backup.")
    runtime = runtime or Runtime(manifest)
    runtime.assert_platform()
    current = runtime.snapshot(install, manifest)
    actual = common.operator_summary(
        install, common.git_identity(install)["sha"], current["services"],
        common.live_counts(install, expected["database_counts"]),
    )
    mismatches = [key for key in expected if expected[key] != actual[key]]
    for service in manifest["services"]:
        name = service["image_name"]
        if (service["running"] and not name.startswith("sha256:") and "@sha256:" not in name
                and current["tags"].get(name) != service["image_id"]):
            mismatches.append("saved image tag for " + service["name"])
    if mismatches:
        raise Refused("Restored check differs: " + ", ".join(mismatches) + ". Keep calls paused.")
    return {"matches": True, "verified": actual}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True)
    parser.add_argument("--backup", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--check-restored", action="store_true",
                       help="Compare live source, service images and record counts with the backup.")
    args = parser.parse_args(argv)

    def confirm(phrase):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise Refused("Apply needs an interactive terminal; no piped approval.")
        print(
            "Keep new calls blocked. This restores OLDER accounts/data and retains newer state separately."
        )
        return input("Type " + phrase + " to confirm: ").strip() == phrase

    previous_term = signal.signal(signal.SIGTERM, _interrupt) if args.apply else None
    try:
        if args.check_restored:
            print(json.dumps(check_restored(args.install, args.backup), indent=2))
            return 0
        report = restore(args.install, args.backup, apply=args.apply, confirm=confirm)
        print(json.dumps(report, indent=2))
        print(report["host_restart_warning"], file=sys.stderr)
        print(report["host_engine_recreate_command"], file=sys.stderr)
        return 0
    except (
        Refused,
        common.Refused,
        OSError,
        ValueError,
        InterruptedRestore,
        KeyboardInterrupt,
    ) as error:
        print(
            (
                str(error)
                if isinstance(error, (Refused, common.Refused))
                else "Recovery refused: local paths or backup could not be verified."
            ),
            file=sys.stderr,
        )
        return 2
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)


if __name__ == "__main__":
    sys.exit(main())
