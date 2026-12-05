"""Bounded read-only local-volume export and private archive verification."""

import hashlib
from contextlib import contextmanager
import secrets
import shutil
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

if __package__:
    from . import common
else:
    import common

MAX_ENTRIES = 100000
MAX_BYTES = 64 * 1024**3
HELPER_CODE = r"""
import hashlib,json,os,pathlib,stat,sys,tarfile
root=pathlib.Path('/saved')
entries=[];pending=[root];total=0
while pending:
    path=pending.pop();info=path.lstat();mode=stat.S_IMODE(info.st_mode)
    entry={'path':str(path.relative_to(root)) or '.', 'uid':info.st_uid,'gid':info.st_gid,'mode':mode}
    if hasattr(os,'listxattr') and os.listxattr(str(path),follow_symlinks=False):raise ValueError('custom attributes need review')
    if stat.S_ISDIR(info.st_mode):
        entry['type']='directory';pending.extend(sorted(path.iterdir(),reverse=True))
    elif stat.S_ISREG(info.st_mode):
        if mode & 0o6000 or info.st_nlink != 1:raise ValueError('special file ownership/link policy')
        if hasattr(os,'listxattr') and os.listxattr(str(path),follow_symlinks=False):raise ValueError('custom attributes need review')
        total+=info.st_size
        if total>64*1024**3:raise ValueError('volume too large')
        h=hashlib.sha256()
        with path.open('rb')as stream:
            for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
        entry.update(type='file',size=info.st_size,sha256=h.hexdigest())
    else:raise ValueError('links or special files need review')
    if len(os.fsencode(entry['path']))>4096:raise ValueError('path too long')
    entries.append(entry)
    if len(entries)>100000:raise ValueError('too many entries')
entries.sort(key=lambda x:x['path'])
if sys.argv[1]=='inventory':
    print(json.dumps({'schema_version':1,'entries':entries},sort_keys=True))
elif sys.argv[1]=='archive':
    with tarfile.open(fileobj=sys.stdout.buffer,mode='w|',format=tarfile.PAX_FORMAT)as archive:
        for entry in entries:archive.add(str(root/entry['path']),arcname=entry['path'],recursive=False)
else:raise ValueError('unsupported operation')
"""


def helper_args(volume, helper, mode, cidfile=None, nonce=None):
    if (
        mode not in ("inventory", "archive")
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", volume.get("original_name", "")
        )
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", helper)
    ):
        raise common.Refused("The exact volume/helper identity is unverified.")
    scope = []
    if cidfile is not None:
        if not Path(cidfile).is_absolute() or not re.fullmatch(
            r"[0-9a-f]{32}", nonce or ""
        ):
            raise common.Refused("Recovery helper scope is invalid.")
        scope = [
            "--cidfile",
            str(cidfile),
            "--label",
            "org.ava.upgrade-recovery.nonce=" + nonce,
        ]
    return [
        "run",
        "--rm",
        "--log-driver",
        "none",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "DAC_OVERRIDE",
        "--security-opt",
        "no-new-privileges:true",
        "--user",
        "0:0",
        "--label",
        "org.ava.upgrade-recovery=volume-backup-read",
        *scope,
        "--entrypoint",
        "python3",
        "--mount",
        "type=volume,src=" + volume["original_name"] + ",dst=/saved,readonly",
        helper,
        "-I",
        "-S",
        "-B",
        "-c",
        HELPER_CODE,
        mode,
    ]


@contextmanager
def helper_scope(runtime, volume, helper):
    with tempfile.TemporaryDirectory(prefix="ava-volume-helper-") as directory:
        cidfile = Path(directory) / "container.id"
        nonce = secrets.token_hex(16)
        try:
            yield cidfile, nonce
        finally:
            ids = (
                runtime.docker(
                    "ps",
                    "-a",
                    "--no-trunc",
                    "-q",
                    "--filter",
                    "label=org.ava.upgrade-recovery.nonce=" + nonce,
                )
                .decode()
                .split()
            )
            if len(ids) > 1 or any(
                not re.fullmatch(r"[0-9a-f]{64}", cid) for cid in ids
            ):
                raise common.Refused(
                    "Temporary volume-helper identity is ambiguous; no unrelated container was removed."
                )
            if ids:
                cid = ids[0]
                rows = runtime.docker_json("inspect", cid)
                if not isinstance(rows, list) or len(rows) != 1:
                    raise common.Refused(
                        "Temporary volume-helper cleanup could not be verified."
                    )
                row = rows[0]
                labels = row.get("Config", {}).get("Labels") or {}
                mounts = row.get("Mounts") or []
                if (
                    row.get("Id") != cid
                    or row.get("Image") != helper
                    or labels.get("org.ava.upgrade-recovery.nonce") != nonce
                    or labels.get("org.ava.upgrade-recovery") != "volume-backup-read"
                    or row.get("HostConfig", {}).get("NetworkMode") != "none"
                    or len(mounts) != 1
                    or mounts[0].get("Type") != "volume"
                    or mounts[0].get("Name") != volume["original_name"]
                    or mounts[0].get("Destination") != "/saved"
                    or mounts[0].get("RW") is not False
                ):
                    raise common.Refused(
                        "Temporary helper changed scope; no container was removed."
                    )
                if cidfile.exists() and (
                    cidfile.is_symlink() or cidfile.read_text().strip() != cid
                ):
                    raise common.Refused(
                        "Temporary helper receipt changed; no container was removed."
                    )
                runtime.docker("rm", "--force", cid)


def helper_inventory(runtime, volume, helper):
    with helper_scope(runtime, volume, helper) as scope:
        raw = runtime.docker(
            *helper_args(volume, helper, "inventory", *scope), timeout=1800
        )
    if len(raw) > 64 * 1024 * 1024:
        raise common.Refused("Volume inventory exceeded its safety bound.")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise common.Refused(
            "The fixed volume helper returned no verified inventory."
        ) from exc
    validate_inventory(value)
    return value


def helper_export(runtime, volume, helper, target):
    with helper_scope(runtime, volume, helper) as scope:
        command = ["docker"] + helper_args(volume, helper, "archive", *scope)
        with Path(target).open("xb") as destination:
            os.chmod(str(target), 0o600)
            process = subprocess.Popen(
                command,
                cwd=str(runtime.install),
                stdin=subprocess.DEVNULL,
                stdout=destination,
                stderr=subprocess.PIPE,
            )
            try:
                _, error = process.communicate(timeout=1800)
            except BaseException:
                process.kill()
                process.communicate()
                raise
        if process.returncode or not Path(target).stat().st_size:
            raise common.Refused(
                "The fixed volume export failed; no complete recovery copy was declared."
            )


def normal_path(name):
    if not isinstance(name, str) or "\x00" in name or len(os.fsencode(name)) > 4096:
        raise common.Refused("Volume archive path is invalid.")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise common.Refused("Volume archive path escapes its root.")
    return str(path)


def validate_inventory(value):
    if (
        not isinstance(value, dict)
        or type(value.get("schema_version")) is not int
        or value["schema_version"] != 1
        or not isinstance(value.get("entries"), list)
        or not 1 <= len(value["entries"]) <= MAX_ENTRIES
    ):
        raise common.Refused("Volume inventory is unrecognized or exceeds its bound.")
    seen = set()
    total = 0
    for entry in value["entries"]:
        if not isinstance(entry, dict):
            raise common.Refused("Volume inventory entry is invalid.")
        name = normal_path(entry.get("path"))
        if name in seen or name != entry["path"]:
            raise common.Refused("Volume inventory has duplicate/noncanonical paths.")
        seen.add(name)
        for key in ("uid", "gid", "mode"):
            if type(entry.get(key)) is not int or entry[key] < 0:
                raise common.Refused("Volume ownership/mode is unverified.")
        if entry["mode"] > 0o7777 or entry["type"] not in ("file", "directory"):
            raise common.Refused("Volume entry kind or mode needs separate review.")
        if entry["type"] == "file":
            if (
                entry["mode"] & 0o6000
                or type(entry.get("size")) is not int
                or entry["size"] < 0
                or not re.fullmatch(r"[0-9a-f]{64}", entry.get("sha256", ""))
            ):
                raise common.Refused("Volume file metadata is invalid.")
            total += entry["size"]
        if total > MAX_BYTES:
            raise common.Refused("Volume exceeds the supported recovery bound.")
    by_path = {entry["path"]: entry for entry in value["entries"]}
    for name in seen:
        for parent in PurePosixPath(name).parents:
            if (
                str(parent) not in by_path
                or by_path[str(parent)]["type"] != "directory"
            ):
                raise common.Refused(
                    "Volume inventory omits or contradicts a parent directory."
                )
    if (
        "." not in seen
        or next(e for e in value["entries"] if e["path"] == ".")["type"] != "directory"
    ):
        raise common.Refused("Volume inventory lacks its owned root directory.")


def archive_inventory(path):
    entries = []
    seen = set()
    total = 0
    try:
        with tarfile.open(str(path), "r:*") as archive:
            for member in archive:
                name = normal_path(member.name)
                if (
                    name in seen
                    or len(seen) >= MAX_ENTRIES
                    or not (member.isfile() or member.isdir())
                ):
                    raise common.Refused(
                        "Volume archive contains duplicate, linked or special entries."
                    )
                seen.add(name)
                entry = {
                    "path": name,
                    "type": "file" if member.isfile() else "directory",
                    "uid": member.uid,
                    "gid": member.gid,
                    "mode": member.mode,
                }
                if member.isfile():
                    total += member.size
                    if member.size < 0 or total > MAX_BYTES or member.mode & 0o6000:
                        raise common.Refused(
                            "Volume archive exceeds its file/mode bound."
                        )
                    stream = archive.extractfile(member)
                    h = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(block)
                    entry.update(size=member.size, sha256=h.hexdigest())
                entries.append(entry)
    except (tarfile.TarError, OSError) as exc:
        raise common.Refused("Volume archive cannot be verified.") from exc
    result = {"schema_version": 1, "entries": sorted(entries, key=lambda e: e["path"])}
    validate_inventory(result)
    return result


def archive_sqlite(path):
    # All validation writes are private disposable regular files, on TMPDIR.
    with tarfile.open(str(path), "r:*") as archive:
        members = archive.getmembers()
        size = sum(member.size for member in members if member.isfile())
    common.check_workspace_space(Path(path).parent, 0,
                                 2 * size + len(members) * 4096 + 16 * 1024 * 1024)
    with tempfile.TemporaryDirectory(prefix="ava-volume-verify-") as directory:
        root = Path(directory)
        with tarfile.open(str(path), "r:*") as archive:
            for member in archive:
                name = normal_path(member.name)
                if member.isdir():
                    (root / name).mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target = root / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as destination:
                        os.chmod(str(target), 0o600)
                        stream = archive.extractfile(member)
                        for block in iter(lambda: stream.read(1024 * 1024), b""):
                            destination.write(block)
                else:
                    raise common.Refused(
                        "Linked/special volume data cannot be extracted."
                    )
        return common.check_sqlite(root)


def save(runtime, plan, backup):
    root = Path(backup)
    names = set()
    for volume in plan["volumes"]:
        name = volume.get("logical")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", name)
            or name in names
            or volume.get("archive") != "volumes/" + name + ".tar"
        ):
            raise common.Refused("Named-volume archive mapping is ambiguous or unsafe.")
        names.add(name)
        helper_args(volume, plan["helper_image_id"], "inventory")
    directory = root / "volumes"
    directory.mkdir(mode=0o700)
    for volume in plan["volumes"]:
        before = runtime.volume_inventory(volume, plan["helper_image_id"])
        validate_inventory(before)
        size = sum(entry.get("size", 0) for entry in before["entries"])
        overhead = len(before["entries"]) * 8192 + 16 * 1024 * 1024
        common.check_workspace_space(root, size + overhead, 2 * size + overhead)
        target = root / volume["archive"]
        runtime.volume_export(volume, plan["helper_image_id"], target)
        observed = archive_inventory(target)
        after = runtime.volume_inventory(volume, plan["helper_image_id"])
        if observed != before or after != before:
            raise common.Refused(
                "Named-volume contents or ownership changed; the recovery copy is not coherent."
            )
        sqlite = archive_sqlite(target)
        inventory = "volumes/" + volume["logical"] + ".inventory.json"
        common.write_json(root / inventory, observed)
        volume.update(
            sha256=common.digest(target),
            inventory=inventory,
            inventory_sha256=common.digest(root / inventory),
            sqlite=sqlite,
            driver="local",
        )


def verify(backup, volume):
    root = Path(backup)
    archive = root / volume["archive"]
    inventory_path = root / volume["inventory"]
    if (
        not common.inside(archive.resolve(), root.resolve())
        or not common.inside(inventory_path.resolve(), root.resolve())
        or archive.is_symlink()
        or inventory_path.is_symlink()
    ):
        raise common.Refused("Named-volume archive mapping leaves the recovery copy.")
    if (
        common.digest(archive) != volume["sha256"]
        or common.digest(inventory_path) != volume["inventory_sha256"]
    ):
        raise common.Refused("Named-volume archive/inventory hashes changed.")
    expected = common.read_json(inventory_path)
    validate_inventory(expected)
    if archive_inventory(archive) != expected:
        raise common.Refused(
            "Named-volume archive does not preserve its verified owners, modes and contents."
        )
