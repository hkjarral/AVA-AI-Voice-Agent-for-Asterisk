"""Verified local 7.x recovery. Default is a read-only plan, never pasted shell."""

from __future__ import print_function
import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import fcntl
import threading
import time
from datetime import datetime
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
    from . import common, host_command, backup as backup_module
else:
    import common
    import host_command
    import backup as backup_module


class Refused(Exception):
    pass


class RestoreFailed(Refused):
    def __init__(self, recovered, directory, cause=None):
        self.recovered = recovered
        self.directory = str(directory)
        state = (
            "AVA put the pre-attempt installation back. Check its services before reopening calls."
            if recovered
            else "AVA could not verify the back-out. Keep calls paused. In tmux, re-run the same restore with --dry-run, then --apply to retry the back-out. If verification still fails, contact AVA support."
        )
        # Only our operator-safe reasons belong here. Child commands can include credentials.
        reason = (
            str(cause)
            if isinstance(cause, (Refused, InterruptedRestore, common.Refused))
            else "A recovery step was interrupted or failed."
        )
        super().__init__(
            "Restore failed. "
            + reason
            + " "
            + state
            + " Private recovery record: "
            + str(directory / "transaction.json")
        )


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


def _configuration_fingerprint(install):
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
    return fingerprint.hexdigest()


def _temporary_engine_setup(labels, install, expected_files):
    """Recognize only the internal override that Admin appends during back-out."""
    raw = labels.get("org.ava.recreate-recovery")
    if not isinstance(raw, str) or len(raw) > 32768:
        return False
    try:
        proof = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(proof, dict) or set(proof) != {
        "version",
        "service",
        "transient",
        "base_files",
    }:
        return False
    transient = proof["transient"]
    if not (
        type(proof["version"]) is int
        and proof["version"] == 1
        and proof["service"] == "ai_engine"
        and proof["base_files"] == expected_files
        and isinstance(transient, str)
        and re.fullmatch(
            r"\.agent/recreate-recovery/recreate-[A-Za-z0-9_-]{8,64}\.yml", transient
        )
    ):
        return False
    return labels.get("com.docker.compose.project.config_files", "").split(
        ","
    ) == expected_files + [str(install / transient)]


def _temporary_engine_command(install, binding, rows, expected_files):
    # Never infer a command from the transient file or read its private environment.
    paths = [Path(f) for f in expected_files] + [install / ".env"]
    if install.stat().st_mode & 0o002 or any(
        p.resolve() != p or not p.is_file() or p.stat().st_mode & 0o002 for p in paths
    ):
        raise Refused(
            "The engine’s stable Compose or environment files cannot be verified. Keep calls paused and contact AVA support."
        )
    for row in rows:
        labels = row["Config"]["Labels"]
        if labels.get("com.docker.compose.project") != binding["project"] or labels.get(
            "com.docker.compose.project.environment_file"
        ) not in (None, "", str(install / ".env")):
            raise Refused(
                "The current project or environment-file ownership cannot be verified. Keep calls paused and contact AVA support."
            )
        if labels.get("com.docker.compose.service") == "admin_ui":
            continue
        for mount in row.get("Mounts", []):
            if mount.get("Type") == "bind" and mount.get("RW"):
                source = Path(mount.get("Source", ""))
                if not source.is_absolute() or any(
                    common.inside(path, source) for path in paths
                ):
                    raise Refused(
                        "A selected Compose or environment file may be writable by a runtime service. Keep calls paused and contact AVA support."
                    )
    return _host_engine_recreate_command(dict(binding, compose_files=expected_files))


def _copy_signature(root):
    # The shared inventory includes ACL/xattr hashes as well as hidden files,
    # owners, modes and bounded internal links; do not weaken it for staging.
    try:
        return common.tree_inventory(root)
    except common.Refused as error:
        raise Refused(str(error))


@contextmanager
def _updater_lock(install, runtime=None, authoritative_install=None):
    accepted = getattr(runtime, "accept_stale_job", None)
    authority = (
        Path(authoritative_install) if authoritative_install is not None else install
    )
    proof = (
        (
            lambda: runtime._check_update_journal(
                install, locks_held=True, authoritative_install=authority
            )
        )
        if accepted
        else None
    )
    previous = getattr(runtime, "_stale_lease_owner", None)
    try:
        with common.updater_locks(install, verify_active_jobs=proof) as directory_id:
            if accepted:
                runtime._stale_lease_owner = (
                    os.getpid(),
                    threading.get_ident(),
                    tuple(directory_id),
                    str(authority),
                )
            try:
                yield
            finally:
                if accepted:
                    runtime._stale_lease_owner = previous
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


def _validate(install, backup, m, check_archive=True):
    if install == backup or install in backup.parents or backup in install.parents:
        raise Refused("Installation and backup paths overlap.")
    if (
        type(m.get("schema_version")) is not int
        or m.get("schema_version") not in (1, 2)
        or m.get("complete") is not True
    ):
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
    if any(service.get("running") is not (service["name"] in running) for service in services):
        raise Refused("Saved service states disagree with the running service set.")
    if len(set(running)) != len(running) or not set(running) <= names:
        raise Refused("The saved running service set is ambiguous.")
    try:
        common.startup_order(services, running)
    except Exception:
        raise Refused(
            "The saved running services have an unverified startup dependency."
        )
    try:
        if (backup / "install").is_dir():
            common.validate_restore_environment(backup / "install", m)
        image_names.update(common.compose_image_targets(m))
    except common.Refused as error:
        raise Refused(str(error))
    if check_archive:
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
        raise Refused(
            "The existing volume declaration needs review. See Community and support in README.md."
        )
    missing = {
        key: value for key, value in mapping.items() if key not in volume["children"]
    }
    if missing and volume.get("flow"):
        raise Refused(
            "This volume list needs a reviewed merge. See Community and support in README.md."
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
                    and any(s["name"] == "local_ai_server" for s in m["services"])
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


def _prepare_volumes(stage, plan, runtime, m, attempt, work=None, transaction=None):
    mapping = {}
    for volume in plan["volumes"]:
        name = "ava-recovery-" + attempt + "-" + volume["logical"]
        # Journal intent before Docker can create anything, including a command
        # interrupted after creation but before its response reaches us.
        if transaction is not None:
            transaction["new_volumes"].append(name)
            _checkpoint(work, transaction, transaction["phase"])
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


def _stopped_targets(state, manifest):
    saved = {row["name"] for row in manifest["services"]}
    return {row["name"]: row for row in state["services"]
            if not row["running"] and row["name"] in saved}


def _check_stopped_definition(service, configured, model, project):
    """Back-out recreates this stopped container from the current Compose files."""
    name = service["name"]
    reference = common.model_image_references({"services": {name: configured}}, project)[name]
    if common.image_reference_key(reference) != common.image_reference_key(service["image_name"]):
        raise Refused("A stopped service image reference differs from the current Compose configuration.")
    bindings = {}
    definitions = model.get("volumes") or {}
    mounts = configured.get("volumes") or []
    if not isinstance(mounts, list) or not isinstance(definitions, dict):
        raise Refused("Stopped service volume definitions cannot be verified.")
    for mount in mounts:
        if not isinstance(mount, dict):
            raise Refused("Stopped service mount type cannot be verified.")
        if mount.get("type") != "volume":
            continue
        source, target = mount.get("source"), mount.get("target")
        definition = definitions.get(source) if isinstance(source, str) else None
        volume = definition.get("name") if isinstance(definition, dict) else None
        if (not isinstance(target, str) or not target or target in bindings
                or not isinstance(volume, str) or not volume):
            raise Refused("Stopped service volume identity is ambiguous.")
        bindings[target] = volume
    if bindings != service["volume_mounts"]:
        raise Refused("Stopped service volume mappings differ from the current Compose configuration.")


def _verify_stopped(expected, observed):
    actual = {s["name"]: s["image_id"] for s in observed if not s["running"]}
    if any(actual.get(name) != row["image_id"] for name, row in expected.items()):
        raise Refused("Saved stopped containers must be present, stopped and on their exact images.")


class Runtime:
    """Native reads/writes; tests replace this gateway, never contact Docker."""

    def __init__(self, manifest, accept_stale_job=None):
        if accept_stale_job is not None and not re.fullmatch(
            r"[0-9a-f]{32}", accept_stale_job
        ):
            raise Refused(
                "--accept-stale-job requires the exact 32-character lowercase job ID from Recent Runs."
            )
        self.accept_stale_job = accept_stale_job
        self._stale_lease_owner = None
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
            pid, uid, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
        try:
            daemon_pid = backup_module._dockerd_peer_pid(Path(path), pid, uid)
            if daemon_pid <= 1:
                raise common.Refused('Invalid daemon process')
        except common.Refused:
            raise Refused(
                "The socket is forwarded or does not lead directly to local dockerd."
            ) from None
        self._daemon_pid = daemon_pid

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
                p = common.run_subprocess(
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

    def docker_json(self, *args):
        return _json(self.docker(*args))

    def check_other_writers(self, state):
        backup_module.check_other_writers(self, dict(
            state, volumes=[{"original_name": name} for name in state["volumes"]]
        ))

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

    def verify_interrupted_host(self, original, state):
        info = _json(self.docker("info", "--format", "{{json .}}"))
        if (
            info.get("ID") != self.manifest["installation"]["daemon_id"]
            or info.get("OSType") != "linux"
        ):
            raise Refused("The interrupted restore belongs to another Docker daemon.")
        sha = (
            self.run(
                ["git", "-c", "safe.directory=" + str(original), "rev-parse", "HEAD"],
                cwd=original,
            )
            .decode()
            .strip()
        )
        if (
            sha != state["source_sha"]
            or _configuration_fingerprint(original) != state["config_fingerprint"]
        ):
            raise Refused(
                "The preserved checkout no longer matches the interrupted restore."
            )
        if self.docker("ps", "-q", "--filter", "name=aava-update-").strip():
            raise Refused("An updater is still running. Keep calls paused.")

    @contextmanager
    def _readonly_update_leases(self, install):
        held = []
        try:
            for relative in (".agent", ".agent/updates", ".agent/updates/jobs"):
                path = install / relative
                if path.is_symlink() or not path.is_dir():
                    raise Refused(
                        "The update journal directories are not verified; no stale job was accepted."
                    )
            for name in ("control.lock", "update.lock"):
                path = install / ".agent/updates" / name
                try:
                    fd = os.open(
                        str(path),
                        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK,
                    )
                except FileNotFoundError:
                    continue
                held.append(fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise Refused(
                        "An updater lock is linked or unverified; no stale job was accepted."
                    )
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise Refused(
                        "An updater still holds a lock. Wait for normal completion; no stale job was accepted."
                    )
            yield
        finally:
            for fd in reversed(held):
                os.close(fd)

    def _prove_no_updaters(self, install, job_id, authoritative_install=None):
        try:
            return common.prove_no_updaters(
                self.docker,
                install,
                self.manifest["installation"]["daemon_id"],
                job_id=job_id,
                authoritative_install=authoritative_install,
            )
        except common.Refused as error:
            raise Refused(str(error)) from error

    def _check_update_journal(
        self, install, locks_held=False, authoritative_install=None
    ):
        authority = (
            Path(authoritative_install)
            if authoritative_install is not None
            else install
        )
        if str(authority) != self.manifest["installation"]["path"]:
            raise Refused(
                "The stale-job check does not match the authoritative installation path."
            )
        if install.is_symlink() or not install.is_dir():
            raise Refused("The installation path is not a verified directory.")
        for relative in (".agent", ".agent/updates", ".agent/updates/jobs"):
            directory = install / relative
            if not os.path.lexists(str(directory)):
                return
            if directory.is_symlink() or not directory.is_dir():
                raise Refused(
                    "The update journal has a linked or unverified parent directory."
                )
        jobs = install / ".agent/updates/jobs"
        if not jobs.exists():
            return
        if jobs.is_symlink() or not jobs.is_dir():
            raise Refused("The update journal is not a verified directory.")
        paths = list(jobs.glob("*.json"))
        if len(paths) > 2000:
            raise Refused(
                "The update record needs review. See Community and support in README.md."
            )
        active = []
        for path in paths:
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > 2 * 1024 * 1024
            ):
                raise Refused("Update journal is linked or unverified.")
            value = _json(path.read_bytes())
            if not isinstance(value, dict):
                raise Refused("Update journal is malformed.")
            if value.get("status") in {"starting", "running"}:
                active.append((path, value))
        if not active:
            return
        if len(active) != 1 or active[0][1].get("job_id") != self.accept_stale_job:
            raise Refused(
                "An update is still recorded as active. Follow its exact job in Recent Runs. If it has stopped, use --accept-stale-job with that exact ID after reading the guarded recovery requirements; no journal was changed."
            )
        path, job = active[0]
        if (
            path.stem != self.accept_stale_job
            or job.get("repo_root") != str(authority)
            or job.get("type", "update" if job["status"] == "starting" else None)
            not in {"update", "rollback"}
            or job.get("runner_daemon_id", self.manifest["installation"]["daemon_id"])
            != self.manifest["installation"]["daemon_id"]
            or job["status"] == "running"
            and not (job.get("pre_update_branch") and job.get("backup_dir_rel"))
        ):
            raise Refused(
                "The requested job's installation, daemon or interrupted-update provenance is unverified."
            )
        cutoff = time.time() - 600
        for key in ("started_at", "heartbeat_at"):
            raw = job.get(key)
            if raw is None and key == "heartbeat_at":
                continue
            try:
                if not isinstance(raw, str):
                    raise ValueError
                raw = (
                    raw[:-1] + "+0000"
                    if raw.endswith("Z")
                    else re.sub(r"([+-][0-9]{2}):([0-9]{2})$", r"\1\2", raw)
                )
                parsed = None
                for form in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
                    try:
                        parsed = datetime.strptime(raw, form)
                        break
                    except ValueError:
                        pass
                if parsed is None or parsed.timestamp() > cutoff:
                    raise ValueError
            except (ValueError, OverflowError, OSError):
                raise Refused(
                    "This job is recent or its activity time is unverified. Wait for 10 quiet minutes and inspect Recent Runs before retrying."
                )

        def activity():
            observed = {}
            for index, item in enumerate(jobs.iterdir()):
                if index >= 10000:
                    raise Refused("Job activity exceeds the guarded observation limit.")
                if not item.name.startswith(
                    (
                        self.accept_stale_job + ".",
                        ".preflight-" + self.accept_stale_job + ".",
                    )
                ):
                    continue
                info = item.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or info.st_mtime > cutoff
                ):
                    raise Refused(
                        "This job or its logs changed recently. Wait for 10 quiet minutes; no stale job was accepted."
                    )
                observed[item.name] = (
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            return observed

        owner = (
            os.getpid(),
            threading.get_ident(),
            tuple(_directory_identity(install)),
            str(authority),
        )
        own_leases = locks_held or self._stale_lease_owner == owner
        with _no_input() if own_leases else self._readonly_update_leases(install):
            before = activity()
            self._prove_no_updaters(
                install, self.accept_stale_job, authoritative_install=authority
            )
            if activity() != before:
                raise Refused(
                    "This job changed during the check; no stale job was accepted."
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
        temporary_engine = False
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
                if (
                    name == "ai_engine"
                    and row["State"].get("Running") is True
                    and _temporary_engine_setup(labels, install, expected_files)
                ):
                    temporary_engine = True
                else:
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
            services.append(service)
        optional = [
            dict(image_name=name, image_id=image)
            for name, image in common.compose_image_targets(manifest).items()
        ]
        local_tags = set(self.docker(
            "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"
        ).decode().splitlines())
        for service in manifest["services"] + services + optional:
            name = service["image_name"]
            if name.startswith("sha256:") or "@sha256:" in name:
                if service in services:
                    inspected = _json(self.docker("image", "inspect", name))[0]
                    if inspected["Id"] != service["image_id"]:
                        raise Refused(
                            "An immutable current reference does not match its running image."
                        )
                continue
            reference = name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"
            if reference not in local_tags:
                continue  # Saved images are loaded later; absent tags need no back-out.
            inspected = _json(self.docker("image", "inspect", name))[0]
            tags[name] = inspected["Id"]
        self._check_update_journal(install)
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
        fingerprint = _configuration_fingerprint(install)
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
        saved_names = {s["name"] for s in manifest["services"]}
        for service in services:
            configured = (model.get("services") or {}).get(service["name"])
            if not isinstance(configured, dict):
                if service["running"] or service["name"] in saved_names:
                    raise Refused(
                        "A service required for recovery is absent from the current Compose configuration."
                    )
                service["dependencies"] = []
                service["namespace_dependencies"] = []
                continue
            if not service["running"] and service["name"] in saved_names:
                _check_stopped_definition(
                    service, configured, model, manifest["installation"]["project"]
                )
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
        state = {
            "source_sha": source_sha,
            "config_fingerprint": fingerprint,
            "installation": dict(manifest["installation"]),
            "services": sorted(services, key=lambda s: s["name"]),
            "prior_running": sorted(s["name"] for s in services if s["running"]),
            "tags": tags,
            "volumes": volume_ids,
            "info": info,
        }
        if temporary_engine:
            if self.active_calls(state) != 0:
                raise Refused(
                    "The engine is running a temporary recovery setup and has active calls or sessions. Block new calls and allow existing calls to finish before retrying the restore dry run."
                )
            command = _temporary_engine_command(
                install, manifest["installation"], rows, expected_files
            )
            raise Refused(
                "The engine is running a temporary recovery setup from AVA’s last restart attempt. "
                "Whole-install restore cannot safely reproduce that setup. Keep calls paused. "
                "1. Review and fix the setting that failed, then run this command on the server to return the engine to the saved configuration:\n"
                + command
                + "\n2. Run the restore dry run again."
            )
        self.check_other_writers(state)
        return state

    def preflight(self, install, backup, manifest, current):
        # Preserve each allocation's existing reserve, but sum them when source
        # staging and Docker storage consume the same actual filesystem.
        source = backup / "install"
        entries = [
            {"path": str(path.relative_to(source)), "type": "file", "size": path.stat().st_size}
            for path in source.rglob("*")
            if path.is_file() and not path.is_symlink()
        ]
        size = sum(entry["size"] for entry in entries)
        sqlite_bytes = common.sqlite_workspace_bytes(source, entries)
        image_size = (backup / "images.tar").stat().st_size
        root = current["info"].get("DockerRootDir")
        if not root or not Path(root).is_absolute():
            raise Refused("Docker storage is unverified.")
        volume_bytes = 0
        largest_volume = 0
        if manifest.get("volumes"):
            helper = _json(
                self.docker("image", "inspect", manifest["helper_image_id"])
            )[0]
            if helper["Id"] != manifest["helper_image_id"]:
                raise Refused("Exact local volume helper image is unavailable.")
            sizes = [
                _volume_inventory(backup / volume["archive"])["bytes"]
                for volume in manifest["volumes"]
            ]
            volume_bytes = sum(sizes)
            largest_volume = max(sizes)
        devices = {}
        for path, required in (
            (install.parent, size + 2 * 1024**3),
            (Path(root), image_size + volume_bytes + 2 * 1024**3),
            (Path(tempfile.gettempdir()), max(sqlite_bytes, 2 * largest_volume)),
        ):
            info = os.stat(str(path))
            if not stat.S_ISDIR(info.st_mode):
                raise Refused("A recovery storage path is not a verified directory.")
            space = os.statvfs(str(path))
            free = space.f_bavail * space.f_frsize
            previous = devices.get(info.st_dev, {"required": 0, "free": free})
            devices[info.st_dev] = {
                "required": previous["required"] + required,
                "free": min(previous["free"], free),
                "path": str(path),
            }
        for device in devices.values():
            if device["free"] < device["required"]:
                raise Refused(
                    "Insufficient free space for combined recovery storage on filesystem at "
                    + device["path"]
                    + ". Expand storage; keep images, original volumes and backups."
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
        except common.Refused as exc:
            # The shared probe validates endpoint text and emits only fixed,
            # operator-safe reasons. Preserve that configuration guidance.
            raise Refused(str(exc)) from None
        except Exception:
            # This gateway raises restore.Refused rather than common.Refused;
            # never copy arbitrary Docker/child diagnostics into the response.
            raise Refused(
                "Current engine call/session counts are unknown; the health endpoint "
                "configured by HEALTH_BIND_HOST/HEALTH_BIND_PORT or YAML "
                "health.host/health.port could not be checked; no service may be stopped."
            ) from None

    def stop(self, state):
        current = self.snapshot(Path(state["installation"]["path"]), self.manifest)
        if _state_binding(current) != _state_binding(state):
            raise Refused("Installation changed during staging; no services were stopped. Run a new dry-run.")
        selected = list(current["prior_running"])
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
        self.check_other_writers(current)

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
            }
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
        if not services and not state.get("backout"):
            raise Refused("No running service set was recorded.")
        order = common.startup_order(state["services"], services)
        expected = {row["name"]: row for row in state["services"]}
        # Rebind saved stopped containers too. Never create a configured-only
        # optional service or reclaim an unrelated post-upgrade orphan.
        stopped = _stopped_targets(state, self.manifest)
        failed = set()
        for name in order + sorted(stopped):
            dependencies = set(expected[name].get("dependencies", []))
            if dependencies & failed:
                failed.add(name)
                continue
            try:
                self.compose(
                    state,
                    "up",
                    "--no-start" if name in stopped else "-d",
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
            or row["State"].get("Running") is not expected["running"]
            or (not expected["running"] and row["State"].get("Status") not in ("created", "exited"))
            or row["State"].get("Paused")
            or row["State"].get("Restarting")
            or row["State"].get("Health", {}).get("Status") == "unhealthy"
        ):
            raise Refused(
                "A recreated service has not proved its exact image and running state."
            )

    def verify(self, state, services):
        current = self.snapshot(Path(state["installation"]["path"]), self.manifest)
        actual = {s["name"]: s for s in current["services"] if s["running"]}
        expected = {s["name"]: s for s in state["services"] if s["name"] in services}
        if set(actual) != set(services) or any(
            actual[n]["image_id"] != expected[n]["image_id"] for n in services
        ):
            raise Refused("Running services do not match the exact saved image IDs.")
        stopped = _stopped_targets(state, self.manifest)
        _verify_stopped(stopped, current["services"])
        expected.update(stopped)
        actual.update({s["name"]: s for s in current["services"] if s["name"] in stopped})
        bindings = state.get("volume_bindings")
        if bindings is None:
            bindings = {
                name: service.get("volume_mounts", {})
                for name, service in expected.items()
            }
        if any(
            actual[name].get("volume_mounts", {}) != bindings.get(name, {})
            for name in expected
        ):
            raise Refused(
                "Restored service volume mappings do not match the reviewed state."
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

    def remove_volume(self, name, attempt):
        existing = self.docker("volume", "ls", "--format", "{{.Name}}").decode().splitlines()
        if name not in existing:
            return  # An interrupted cleanup may already have removed it.
        rows = _json(self.docker("volume", "inspect", name))
        if (not isinstance(rows, list) or len(rows) != 1
                or rows[0].get("Name") != name
                or (rows[0].get("Labels") or {}).get("ava.recovery") != attempt):
            raise Refused("Staged recovery volume ownership changed; no volume was removed.")
        # Compose back-out only recreates the services that ran before this
        # attempt. A saved-only service can therefore retain a stopped container
        # referencing our volume. Remove that container only with positive
        # attempt-volume, installation, service and saved-image ownership.
        ids = self.docker("ps", "-aq", "--no-trunc", "--filter", "volume=" + name).decode().split()
        if ids:
            services = {service["name"]: service for service in self.manifest["services"]}
            binding = self.manifest["installation"]
            containers = _json(self.docker("inspect", *ids))
            if not isinstance(containers, list) or len(containers) != len(ids):
                raise Refused("Staged volume container references are unverified.")
            for row in containers:
                labels = row.get("Config", {}).get("Labels") or {}
                service = services.get(labels.get("com.docker.compose.service"))
                state = row.get("State") or {}
                if (row.get("Id") not in ids or not service
                        or labels.get("com.docker.compose.project") != binding["project"]
                        or labels.get("com.docker.compose.project.working_dir") != binding["path"]
                        or row.get("Image") != service["image_id"]
                        or any(state.get(key) for key in ("Running", "Restarting", "Paused"))
                        or not any(mount.get("Type") == "volume" and mount.get("Name") == name
                                   for mount in row.get("Mounts") or [])):
                    raise Refused("A staged volume is still referenced by an active or unverified container; no container was removed.")
            for row in containers:
                self.docker("rm", row["Id"])  # no force and no --volumes
        # Never force volume removal: Docker also protects references created
        # concurrently after the ownership check above.
        try:
            self.docker("volume", "rm", name)
        except Exception as exc:
            raise Refused("A staged recovery volume remains in use or could not be removed. Retain the private recovery record and retry back-out.") from exc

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


def _host_engine_recreate_command(binding, generated_override=False):
    """Use only the already verified saved host binding, never Admin defaults."""
    files = list(binding["compose_files"])
    override = Path(binding["path"]) / "docker-compose.override.yml"
    if generated_override and not any(
        Path(binding["path"]) / name == override for name in files
    ):
        files.append("docker-compose.override.yml")
    return host_command.recreate_command(
        str(Path(binding["path"])), binding["project"], binding["docker_host"], files
    )


def _directory_identity(path):
    if path.is_symlink():
        raise Refused("A recovery directory changed into a link.")
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise Refused("A recovery directory was replaced.")
    return [info.st_dev, info.st_ino]


def _save_record(path, value):
    # Keep the last complete record readable across termination or loss of power.
    with tempfile.NamedTemporaryFile(
        dir=str(path.parent), prefix=".record-", delete=False
    ) as temp:
        temp.write((json.dumps(value, sort_keys=True) + "\n").encode("utf-8"))
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name, str(path))
    common.sync_directory(path.parent)


def _checkpoint(work, transaction, phase):
    transaction["phase"] = phase
    _save_record(work / "transaction.json", transaction)


def _manifest_identity(manifest):
    return hashlib.sha256(
        json.dumps(manifest, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _pending_restore(install):
    records = []
    candidates = sorted(install.parent.glob(".ava-restore-*"))
    if len(candidates) > 64:
        raise Refused(
            "Too many retained recovery folders. Ask AVA support to review them."
        )
    for work in candidates:
        if work.is_symlink() or not work.is_dir():
            continue
        journal = work / "transaction.json"
        if not journal.exists():
            continue
        data = common.read_json(journal, 8 * 1024 * 1024)
        if not isinstance(data, dict) or data.get("installation") != str(install):
            continue
        # Old completed copies are retained as evidence; the tool must never
        # reinterpret an old incomplete copy as a new post-upgrade installation.
        if "original_directory_id" not in data:
            result = work / "result.json"
            if result.exists():
                old = common.read_json(result)
                if isinstance(old, dict) and (
                    old.get("state") == "restored"
                    or old.get("post_upgrade_recovered") is True
                ):
                    continue
            raise Refused(
                "An older incomplete restore needs review. Keep calls paused. Private record: "
                + str(journal)
            )
        if (
            work.stat().st_uid != os.geteuid()
            or work.stat().st_mode & 0o077
            or journal.stat().st_uid != os.geteuid()
            or journal.stat().st_mode & 0o077
        ):
            raise Refused(
                "Restore records for this installation must be private and owned by the account running recovery."
            )
        if data.get("phase") == "restored":
            result = common.read_json(work / "result.json")
            if not isinstance(result, dict) or result.get("state") != "restored":
                raise Refused(
                    "A completed restore is missing its verified result. Keep calls paused."
                )
        if data.get("phase") not in {"restored", "backed_out"}:
            records.append((work, data))
    if len(records) > 1:
        raise Refused("Multiple interrupted restores need review. Keep calls paused.")
    return records[0] if records else None


def _backout_directories(install, work, transaction):
    original = transaction["original_directory_id"]
    post = work / "post-upgrade"
    actual = _directory_identity(install)
    preserved = _directory_identity(post)
    if preserved is None:
        if actual != original:
            raise Refused("The original checkout identity cannot be verified.")
    elif preserved != original or (
        actual is not None and actual != transaction.get("staged_directory_id")
    ):
        raise Refused("A checkout at the recovery path has an unverified identity.")
    return actual, preserved


def _cleanup_volumes(runtime, work, transaction):
    attempt = work.name[len(".ava-restore-") :]
    for name in transaction.get("new_volumes", []):
        if not isinstance(name, str) or not re.fullmatch(
            re.escape("ava-recovery-" + attempt + "-")
            + r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", name
        ):
            raise Refused("Staged recovery volume ownership is unverified; retain the private recovery record.")
        runtime.remove_volume(name, attempt)


def _back_out(runtime, manifest, install, work, transaction, resume=False):
    current = dict(transaction["post_upgrade_binding"])
    post, failed = work / "post-upgrade", work / "failed-restored"
    actual, preserved = _backout_directories(install, work, transaction)
    if transaction["phase"] in {"prepared", "staged"}:
        if preserved is not None:
            raise Refused("Original installation identity changed before service stop.")
        _cleanup_volumes(runtime, work, transaction)
        _checkpoint(work, transaction, "backed_out")
        return
    _checkpoint(work, transaction, "backing_out")
    if preserved is not None or resume:
        services = {s["name"]: s for s in current["services"] + manifest["services"]}
        runtime.stop_partial(
            {
                "installation": manifest["installation"],
                "services": list(services.values()),
            }
        )
    if preserved is not None:
        with common.deferred_interrupts():
            if actual is not None:
                if failed.exists() or failed.is_symlink():
                    raise Refused("The preserved failed installation already exists.")
                os.rename(str(install), str(failed))
            os.rename(str(post), str(install))
            common.sync_directory(install.parent)
            common.sync_directory(work)
    # The running image and its former local :latest tag can legitimately differ.
    stopped = _stopped_targets(current, manifest)
    for service in current["services"]:
        name = service["image_name"]
        if (
            (service["running"] or service["name"] in stopped)
            and not name.startswith("sha256:")
            and "@sha256:" not in name
        ):
            runtime.tag(service["image_id"], name)
    current["backout"] = True
    if current["prior_running"] or stopped:
        runtime.start(current, current["prior_running"])
    runtime.verify(current, current["prior_running"])
    for name, image in current["tags"].items():
        runtime.tag(image, name)
    current["expected_tags"] = dict(current["tags"])
    runtime.verify(current, current["prior_running"])
    _cleanup_volumes(runtime, work, transaction)
    _checkpoint(work, transaction, "backed_out")


def _recover_pending(install, backup, manifest, pending, runtime, apply, confirm):
    work, journal = pending
    recorded_job = journal.get("accepted_stale_job")
    supplied_job = getattr(runtime, "accept_stale_job", None)
    if recorded_job is not None and (
        not isinstance(recorded_job, str)
        or not re.fullmatch(r"[0-9a-f]{32}", recorded_job)
    ):
        raise Refused(
            "The interrupted restore's recorded stale-job choice is malformed. Keep calls paused and retain the private record."
        )
    if supplied_job != recorded_job:
        requirement = (
            " --accept-stale-job " + recorded_job
            if recorded_job
            else " without a new stale-job override"
        )
        raise Refused(
            "This interrupted restore requires the same explicit stale-job choice as the original attempt. Preview and apply again"
            + requirement
            + "; no recovery command was dispatched."
        )
    if (
        journal.get("backup") != str(backup)
        or journal.get("manifest_sha256") != _manifest_identity(manifest)
        or journal["post_upgrade_binding"].get("installation")
        != manifest["installation"]
    ):
        raise Refused(
            "An interrupted restore belongs to another backup. Keep calls paused. Private record: "
            + str(work)
        )
    report = {
        "state": "interrupted_restore",
        "phase": journal["phase"],
        "recovery_directory": str(work),
        "writes_performed": False,
        "next_step": "Keep calls paused. Use the same restore command with --apply"
        + (" --accept-stale-job " + recorded_job if recorded_job else "")
        + " to put the pre-attempt installation back.",
    }
    if not apply:
        return report
    if not confirm or not confirm("BACK OUT " + work.name[len(".ava-restore-") :]):
        raise Refused("Back-out was not confirmed.")
    _, preserved = _backout_directories(install, work, journal)
    original = work / "post-upgrade" if preserved is not None else install
    with common.recovery_lock(install, owner_path=original), ExitStack() as locks:
        if _pending_restore(install) != pending:
            raise Refused("The interrupted restore record changed. Preview again.")
        _backout_directories(install, work, journal)
        paths = [original]
        if install != original and install.exists():
            paths.append(install)
        for path in paths:
            locks.enter_context(
                _updater_lock(
                    path,
                    runtime=runtime if path == original and recorded_job else None,
                    authoritative_install=install if path == original else None,
                )
            )
        runtime.verify_interrupted_host(original, journal["post_upgrade_binding"])
        with common.protected_cleanup():
            try:
                _back_out(runtime, manifest, install, work, journal, resume=True)
            except Exception as exc:
                raise RestoreFailed(False, work, exc) from exc
    return {
        "state": "backed_out",
        "writes_performed": True,
        "recovery_directory": str(work),
        "next_step": "Verify the installation that was running before this attempt. Keep calls paused until checked.",
    }


def restore(
    install,
    backup,
    apply=False,
    runtime=None,
    confirm=None,
    verifier=None,
    accept_stale_job=None,
):
    install, backup = _absolute(install), _absolute(backup)
    verifier = verifier or _verify
    m = verifier(backup)
    targets = _validate(install, backup, m)
    runtime = runtime or Runtime(m, accept_stale_job=accept_stale_job)
    runtime.assert_platform()
    pending = _pending_restore(install)
    if pending:
        return _recover_pending(install, backup, m, pending, runtime, apply, confirm)
    _check_image_provenance(backup, m, runtime)
    current = runtime.snapshot(install, m)
    stopped = _stopped_targets(m, m)
    backout_stopped = _stopped_targets(current, m)
    if not set(stopped) <= {s["name"] for s in current["services"]}:
        raise Refused("A saved stopped service is missing from the current installation. Review its recovery separately.")
    if any(row.get("namespace_dependencies") for row in list(stopped.values()) + list(backout_stopped.values())):
        raise Refused("Stopped services with shared network namespaces require a separate recovery plan.")
    running_tags = {}
    for service in current["services"]:
        name = service["image_name"]
        if (
            (service.get("running") or service["name"] in backout_stopped)
            and not name.startswith("sha256:")
            and "@sha256:" not in name
        ):
            name = common.image_reference_key(name)
            if name in running_tags and running_tags[name] != service["image_id"]:
                raise Refused(
                    "Current service images share one mutable name ambiguously; no change was made."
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
        "recreate_without_start": sorted(stopped),
        "image_ids": [s["image_id"] for s in m["services"]],
        "volume_count": len(m.get("volumes") or []),
        "writes_performed": False,
        "host_engine_recreate_command": _host_engine_recreate_command(
            m["installation"], generated_override=bool(volume_plan["volumes"])
        ),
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
    with _operation_lock(install), _updater_lock(install, runtime=runtime):
        if _pending_restore(install):
            raise Refused("Another restore was interrupted. Run a new preview.")
        verifier(backup)
        _check_image_provenance(backup, m, runtime)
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
        transaction = {
            "source_sha": m["installation"]["source_sha"],
            "installation": str(install),
            "preserved_post_upgrade": str(post),
            "post_upgrade_binding": _state_binding(current),
            "phase": "prepared",
            "new_volumes": [],
            "original_directory_id": _directory_identity(install),
            "backup": str(backup),
            "manifest_sha256": _manifest_identity(m),
            "accepted_stale_job": getattr(runtime, "accept_stale_job", None),
        }
        _checkpoint(work, transaction, "prepared")
        common.sync_directory(install.parent)
        print(
            "Private recovery record: " + str(work / "transaction.json"),
            file=sys.stderr,
        )
        leases = ExitStack()
        committed = False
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
                stage, volume_plan, runtime, m, work.name[len(".ava-restore-") :],
                work=work, transaction=transaction
            )
            if volume_mapping:
                runtime.verify_volume_mapping(stage, m, volume_mapping)
            leases.enter_context(_updater_lock(stage))
            if runtime.active_calls(current) != 0:
                raise Refused(
                    "Calls appeared during staging; no services were stopped."
                )
            _check_image_provenance(backup, m, runtime)
            transaction["staged_directory_id"] = _directory_identity(stage)
            _checkpoint(work, transaction, "staged")
            _checkpoint(work, transaction, "stopping")
            with common.deferred_interrupts():
                runtime.stop(current)
            _checkpoint(work, transaction, "swapping")
            with common.deferred_interrupts():
                os.rename(str(install), str(post))
                os.rename(str(stage), str(install))
                common.sync_directory(work)
                common.sync_directory(install.parent)
            _checkpoint(work, transaction, "loading_images")
            with common.deferred_interrupts():
                runtime.load_images(backup / "images.tar")
            _checkpoint(work, transaction, "binding_image_names")
            for name, image in targets.items():
                if not name.startswith("sha256:") and "@sha256:" not in name:
                    with common.deferred_interrupts():
                        runtime.tag(image, name)
            state = {
                "installation": m["installation"],
                "services": m["services"],
                "prior_running": m["prior_running"],
                "expected_source_sha": m["installation"]["source_sha"],
            }
            bindings = {row["name"]: {} for row in m["services"]}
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
            _checkpoint(work, transaction, "starting_services")
            with common.deferred_interrupts():
                runtime.start(state, m["prior_running"])
            _checkpoint(work, transaction, "verifying_services")
            runtime.verify(state, m["prior_running"])
            result = dict(
                plan,
                state="restored",
                writes_performed=True,
                preserved_post_upgrade=str(post),
                recovery_directory=str(work),
                volume_mapping=volume_mapping,
            )
            with common.deferred_interrupts():
                _save_record(work / "result.json", result)
                _checkpoint(work, transaction, "restored")
                committed = True
            return result
        except BaseException as cause:
            if committed:
                return result
            with common.protected_cleanup():
                try:
                    _back_out(runtime, m, install, work, transaction)
                    recovered = True
                except Exception:
                    recovered = False
                result = {
                    "state": "failed",
                    "post_upgrade_recovered": recovered,
                    "recovery_directory": str(work),
                }
                _save_record(work / "result.json", result)
                raise RestoreFailed(recovered, work, cause) from cause
        finally:
            leases.close()


def check_restored(install, backup, runtime=None):
    """Compare the stopped-copy inventory with the currently restored 7.x install."""
    install, backup = _absolute(install), _absolute(backup)
    manifest = _verify(backup)
    _validate(install, backup, manifest)
    expected = common.operator_summary(
        backup / "install",
        manifest["installation"]["source_sha"],
        manifest["services"],
        common.check_sqlite(backup / "install"),
    )
    if (
        "operator_summary_sha256" in manifest
        and common.read_json(backup / "operator-summary.json") != expected
    ):
        raise Refused("The saved operator summary does not match the verified backup.")
    runtime = runtime or Runtime(manifest)
    runtime.assert_platform()
    current = runtime.snapshot(install, manifest)
    actual = common.operator_summary(
        install,
        common.git_identity(install)["sha"],
        current["services"],
        common.live_counts(install, expected["database_counts"]),
    )
    _verify_stopped(_stopped_targets(manifest, manifest), current["services"])
    mismatches = [key for key in expected if expected[key] != actual[key]]
    for service in manifest["services"]:
        name = service["image_name"]
        if (
            not name.startswith("sha256:")
            and "@sha256:" not in name
            and current["tags"].get(name) != service["image_id"]
        ):
            mismatches.append("saved image tag for " + service["name"])
    if mismatches:
        raise Refused(
            "Restored check differs: " + ", ".join(mismatches) + ". Keep calls paused."
        )
    return {"matches": True, "verified": actual}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", required=True)
    parser.add_argument("--backup", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument(
        "--check-restored",
        action="store_true",
        help="Compare live source, service images and record counts with the backup.",
    )
    parser.add_argument(
        "--accept-stale-job",
        metavar="JOB_ID",
        help="Accept only this exact 32-hex interrupted job after 10 quiet minutes, no updater containers and verified exclusive updater locks. Does not cancel or modify the job.",
    )
    args = parser.parse_args(argv)
    if args.check_restored and args.accept_stale_job:
        parser.error("--accept-stale-job applies only to restore --dry-run or --apply")
    guarded_options = (
        {"accept_stale_job": args.accept_stale_job} if args.accept_stale_job else {}
    )

    def confirm(phrase):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise Refused("Apply needs an interactive terminal; no piped approval.")
        print(
            "Keep new calls blocked. This restores OLDER accounts/data and retains newer state separately."
        )
        return input("Type " + phrase + " to confirm: ").strip() == phrase

    try:
        if args.check_restored:
            print(json.dumps(check_restored(args.install, args.backup), indent=2))
            return 0
        if __package__:
            from .backup import TERMINAL_SESSION_ADVICE
        else:
            from backup import TERMINAL_SESSION_ADVICE
        print(TERMINAL_SESSION_ADVICE, file=sys.stderr)
        if args.apply:
            with common.handling_interrupts(_interrupt):
                report = restore(
                    args.install,
                    args.backup,
                    apply=True,
                    confirm=confirm,
                    **guarded_options
                )
        else:
            report = restore(args.install, args.backup, **guarded_options)
        print(json.dumps(report, indent=2))
        if "host_restart_warning" in report:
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
                "Restored check cancelled. No installation changes were made by this check."
                if isinstance(error, KeyboardInterrupt) and args.check_restored
                else "Restore dry run cancelled. No installation changes were made by this dry run."
                if isinstance(error, KeyboardInterrupt)
                and not args.apply
                and not args.check_restored
                else (
                    str(error)
                    if isinstance(error, (Refused, common.Refused))
                    else "Recovery refused: local paths or backup could not be verified."
                )
            ),
            file=sys.stderr,
        )
        return 2


def _check_image_provenance(backup, manifest, runtime):
    """No write, deletion or tag inference for optional services."""
    bindings = manifest.get("compose_images")
    try:
        common.compose_image_targets(manifest)
        if bindings is None:
            # Older copies remain readable, but their saved source must prove
            # every restart image was captured. Never infer absence after 8.0.
            model = runtime.render_backup(backup, manifest)
            expected = common.model_image_references(
                model, manifest["installation"]["project"]
            )
            saved = {s["name"]: s["image_name"] for s in manifest["services"]}
            if set(saved) != set(expected) or any(
                name not in saved
                or common.image_reference_key(saved[name])
                != common.image_reference_key(ref)
                for name, ref in expected.items()
            ):
                raise Refused(
                    "This older backup has incomplete image evidence for an optional service. No change was made. Keep the backup and newer installation; obtain a separately verified image recovery plan."
                )
            return
        model = runtime.render_backup(backup, manifest)
        expected = common.model_image_references(
            model, manifest["installation"]["project"]
        )
        recorded = {s["service"]: s["image_name"] for s in bindings}
        if {
            name: common.image_reference_key(ref) for name, ref in expected.items()
        } != {name: common.image_reference_key(ref) for name, ref in recorded.items()}:
            raise Refused(
                "The saved Compose model does not match its complete image-reference evidence. No change was made."
            )
        for row in bindings:
            if (
                row["image_id"] is None
                and common.inspect_local_image(
                    manifest["installation"]["docker_host"], row["image_name"]
                )
                is not None
            ):
                raise Refused(
                    "An optional image name that was absent at backup now exists. AVA will not reuse or delete the newer image automatically. No change was made; obtain a separately verified image recovery plan."
                )
    except common.Refused as error:
        raise Refused(str(error))


if __name__ == "__main__":
    sys.exit(main())
