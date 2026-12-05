"""Nonsecret host verification records; no archive reader or privilege helper.

The operator trusts the host tool. Filesystem ownership is a writer-UID boundary,
not a signature or protection from the host's Docker-equivalent administrators.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

MAX_BYTES = 16 * 1024
TOOL_FILES = (
    "scripts/ava-upgrade-backup.sh", "scripts/ava-restore-7x.sh",
    *tuple("scripts/upgrade_recovery/" + name + ".py" for name in
           ("backup", "restore", "common", "images", "volumes", "host_command", "backup_receipt")),
)


class Unavailable(ValueError):
    def __init__(self):
        super().__init__("Backup completion record is unavailable.")


def _require(value):
    if not value:
        raise Unavailable()


def _keys(value, names):
    _require(type(value) is dict and set(value) == set(names))


def _text(value, limit):
    _require(type(value) is str and 0 < len(value.encode("utf-8")) <= limit
             and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _hex(value, length):
    _require(type(value) is str and re.fullmatch("[0-9a-f]{" + str(length) + "}", value))


def _integer(value, maximum):
    _require(type(value) is int and 0 <= value <= maximum)


def _relative(value):
    _text(value, 512)
    _require(not value.startswith("/") and "\\" not in value and ".." not in value.split("/")
             and str(PurePosixPath(value)) == value and value != ".")


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest_json(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _unique(pairs):
    value = dict(pairs)
    _require(len(value) == len(pairs))
    return value


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read(path, limit):
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
             and before.st_size <= limit and not before.st_mode & 0o022
             and before.st_uid in (0, os.geteuid()))
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        _require(_identity(before) == _identity(os.fstat(fd)))
        chunks = bytearray()
        while len(chunks) <= limit:
            part = os.read(fd, min(65536, limit + 1 - len(chunks)))
            if not part:
                break
            chunks.extend(part)
        _require(len(chunks) <= limit and _identity(before) == _identity(os.fstat(fd))
                 and _identity(before) == _identity(path.lstat()))
        return bytes(chunks)
    finally:
        os.close(fd)


def load_tool_identity(root):
    """Release packaging supplies this descriptor; never guess from installed Git."""
    try:
        root = Path(root)
        _require(root.is_absolute() and root.resolve(strict=True) == root)
        value = json.loads(_read(root / "tool-identity.json", MAX_BYTES), object_pairs_hook=_unique)
        _keys(value, ("schema_version", "release", "commit", "modules_sha256"))
        _require(type(value["schema_version"]) is int and value["schema_version"] == 1)
        tool = {name: value[name] for name in ("release", "commit", "modules_sha256")}
        _tool(tool)
        device = root.stat().st_dev
        for name, expected in tool["modules_sha256"].items():
            path = root
            for part in PurePosixPath(name).parts:
                path = path / part
                info = path.lstat()
                _require(not stat.S_ISLNK(info.st_mode) and info.st_dev == device)
            _require(hashlib.sha256(_read(path, 2 * 1024 * 1024)).hexdigest() == expected)
        return tool
    except (OSError, TypeError, ValueError, UnicodeError, RecursionError):
        raise Unavailable() from None


def _tool(value):
    _keys(value, ("release", "commit", "modules_sha256"))
    _text(value["release"], 64)
    _require(re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", value["release"]))
    _hex(value["commit"], 40)
    _keys(value["modules_sha256"], TOOL_FILES)
    for digest in value["modules_sha256"].values():
        _hex(digest, 64)


def validate(value):
    """Closed receipt schema only. This does not validate unreadable archives."""
    try:
        _require(len(_canonical(value)) <= MAX_BYTES)
        _keys(value, ("schema_version", "kind", "backup_id", "install_path", "backup_path", "source_commit",
                      "tool", "completed_at", "verified_at", "resumed_at", "hashes", "selection",
                      "configuration", "issuer", "verification", "resumption"))
        _require(type(value["schema_version"]) is int and value["schema_version"] == 1
                 and value["kind"] == "ava_backup_completion")
        _hex(value["backup_id"], 32)
        _hex(value["source_commit"], 40)
        for key in ("install_path", "backup_path"):
            _text(value[key], 1024)
            _require(os.path.isabs(value[key]) and os.path.normpath(value[key]) == value[key])
        _require(os.path.commonpath([value["install_path"], value["backup_path"]])
                 not in (value["install_path"], value["backup_path"]))
        _tool(value["tool"])
        dates = []
        for key in ("resumed_at", "verified_at", "completed_at"):
            raw = value[key]
            _text(raw, 40)
            _require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)", raw))
            # Keep the standalone tool's existing Python 3.6+ stdlib baseline.
            stamp = raw[:-1] if raw.endswith("Z") else raw[:-6]
            dates.append(datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%f" if "." in stamp else "%Y-%m-%dT%H:%M:%S"))
        _require(dates == sorted(dates) and dates[-1] <= datetime.now(timezone.utc).replace(tzinfo=None))
        hashes = value["hashes"]
        _keys(hashes, ("manifest", "inventory", "image_archive", "operator_summary", "volumes"))
        for key in ("manifest", "inventory", "image_archive", "operator_summary"):
            _hex(hashes[key], 64)
        _require(type(hashes["volumes"]) is dict and len(hashes["volumes"]) <= 32)
        for name, digest in hashes["volumes"].items():
            _relative(name)
            _require(name.startswith("volumes/"))
            _hex(digest, 64)
        selection = value["selection"]
        _keys(selection, ("daemon_id", "project", "ordered_compose_files", "ordered_environment_files",
                          "selection_sha256", "prior_runtime_sha256"))
        _text(selection["daemon_id"], 256)
        _require(all(ord(character) < 128 for character in selection["daemon_id"]))
        _text(selection["project"], 201)
        _require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", selection["project"]))
        for key in ("ordered_compose_files", "ordered_environment_files"):
            names = selection[key]
            _require(type(names) is list and len(names) <= 16 and len(names) == len(set(names)))
            for name in names:
                _relative(name)
        _require(selection["ordered_compose_files"])
        _hex(selection["selection_sha256"], 64)
        _hex(selection["prior_runtime_sha256"], 64)
        _keys(value["configuration"], ("profile", "files_count", "sha256"))
        _require(value["configuration"]["profile"] == "prep_config_generation_v1")
        _integer(value["configuration"]["files_count"], 256)
        _hex(value["configuration"]["sha256"], 64)
        _keys(value["issuer"], ("host_uid", "host_gid", "reader_namespace_uid", "profile"))
        for key in ("host_uid", "host_gid", "reader_namespace_uid"):
            _integer(value["issuer"][key], 2**32 - 1)
        _require(value["issuer"]["profile"] in ("qualified_distinct_uid", "operator_trusted_same_uid"))
        _require(value["verification"] == value["resumption"] == "succeeded")
        return _canonical(value)
    except (OSError, KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise Unavailable() from None


def configuration_binding(inventory, selection):
    """Hash relevant saved file entries, not growing call/account databases."""
    names = set(selection["ordered_compose_files"] + selection["ordered_environment_files"])
    names.update((".env", "config/ai-agent.yaml", "config/ai-agent.local.yaml"))
    entries = {}
    for item in inventory:
        name = item["path"]
        selected = name in names or name.startswith("config/")
        if not selected or name.endswith((".db", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal")):
            continue
        if item["type"] == "directory":
            continue
        _require(item["type"] == "file" and name not in entries)
        _relative(name)
        _hex(item["sha256"], 64)
        entries[name] = item["sha256"]
    _require(len(entries) <= 256)
    observations = [[name, entries.get(name)] for name in sorted(names | entries.keys())]
    return {"profile": "prep_config_generation_v1", "files_count": len(entries), "sha256": digest_json(observations)}


def issuer_from_maps(host_uid, host_gid, admin_host_uid, admin_host_gid, uid_map, gid_map):
    """Linux proc maps are actual numeric evidence, not a rootless-name heuristic."""
    def inside(value, raw):
        _integer(value, 2**32 - 1)
        _require(type(raw) is str and 0 < len(raw) <= 16384)
        mappings = []
        for line in raw.splitlines():
            _require(len(mappings) < 16)
            parts = line.split()
            _require(len(parts) == 3 and all(re.fullmatch(r"[0-9]+", part) for part in parts))
            namespace, host, count = map(int, parts)
            _require(0 < count <= 2**32 and 0 <= namespace < 2**32 and 0 <= host < 2**32
                     and namespace + count <= 2**32 and host + count <= 2**32)
            for old_namespace, old_host, old_count in mappings:
                _require(namespace + count <= old_namespace or old_namespace + old_count <= namespace)
                _require(host + count <= old_host or old_host + old_count <= host)
            mappings.append((namespace, host, count))
        _require(0 < len(mappings) <= 16)
        matches = [namespace + value - host for namespace, host, count in mappings if host <= value < host + count]
        _require(len(matches) == 1)
        return matches[0]
    _require(inside(admin_host_uid, uid_map) == 1000 and inside(admin_host_gid, gid_map) == 1000)
    writer = inside(host_uid, uid_map)
    inside(host_gid, gid_map)
    return {"host_uid": host_uid, "host_gid": host_gid, "reader_namespace_uid": 1000,
            "profile": "operator_trusted_same_uid" if writer == 1000 else "qualified_distinct_uid"}


def _directory(parent, name, uid, gid, device, *, create=False, exact=False):
    created = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            pass
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        _require(stat.S_ISDIR(info.st_mode) and info.st_dev == device)
        if created:
            _require(info.st_uid == os.geteuid())
            if (uid, gid) != (info.st_uid, info.st_gid):
                os.fchown(fd, uid, gid)
            os.fchmod(fd, 0o755)
            os.fsync(fd)
            os.fsync(parent)
            info = os.fstat(fd)
        # Shared install ancestors are deliberately group-writable (2775).
        # Never change them; only the dedicated tool-owned record root is 0755.
        _require(info.st_uid == uid and info.st_gid == gid and not info.st_mode & (0o022 if exact else 0o002))
        if exact:
            _require(stat.S_IMODE(info.st_mode) == 0o755)
        _require(os.stat(name, dir_fd=parent, follow_symlinks=False).st_ino == info.st_ino)
        return fd
    except BaseException:
        os.close(fd)
        raise


def publish(install, value, *, data_witness):
    """Publish only caller-proved success; new exact FDs only, never chmod repair."""
    fds, output, created = [], None, None
    try:
        raw = validate(value)
        _keys(data_witness, ("uid", "gid", "mode"))
        _integer(data_witness["uid"], 2**32 - 1)
        _integer(data_witness["gid"], 2**32 - 1)
        _integer(data_witness["mode"], 0o7777)
        install = Path(install)
        _require(install.is_absolute() and install.resolve(strict=True) == install
                 and value["install_path"] == str(install)
                 and value["issuer"]["host_uid"] == os.geteuid()
                 and value["issuer"]["host_gid"] == os.getegid())
        root = os.open(str(install), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        fds.append(root)
        device = os.fstat(root).st_dev
        data = os.open("data", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        fds.append(data)
        info = os.fstat(data)
        _require(info.st_dev == device and not info.st_mode & 0o002
                 and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) ==
                     (data_witness["uid"], data_witness["gid"], data_witness["mode"]))
        # Preparation owns this shared parent; the backup tool must not create it.
        prep = _directory(data, "upgrade-prep", info.st_uid, info.st_gid, device)
        fds.append(prep)
        records = _directory(prep, "backup-receipts", os.geteuid(), os.getegid(), device, create=True, exact=True)
        fds.append(records)
        # Directory sizes/timestamps change during our own creation. Pin stable
        # type/device/inode/owner/mode, and each name-to-FD edge instead.
        stable = lambda entry: _identity(entry)[:5]
        root_witness = stable(os.fstat(root))
        edges = [(root, "data", data), (data, "upgrade-prep", prep), (prep, "backup-receipts", records)]
        edge_witnesses = [(parent, name, fd, stable(os.fstat(fd))) for parent, name, fd in edges]
        def current():
            _require(stable(install.lstat()) == root_witness)
            for parent, component, fd, witness in edge_witnesses:
                _require(stable(os.fstat(fd)) == witness
                         and stable(os.stat(component, dir_fd=parent, follow_symlinks=False)) == witness)
        current()
        name = value["backup_id"] + ".json"
        output = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=records)
        created = os.fstat(output)
        _require(stat.S_ISREG(created.st_mode) and created.st_nlink == 1
                 and created.st_uid == os.geteuid() and created.st_dev == device)
        offset = 0
        while offset < len(raw):
            count = os.write(output, raw[offset:])
            _require(count > 0)
            offset += count
        os.fsync(output)
        current()
        os.fchmod(output, 0o644)
        os.fsync(output)
        final = os.stat(name, dir_fd=records, follow_symlinks=False)
        _require(_identity(final) == _identity(os.fstat(output)) and final.st_nlink == 1)
        os.fsync(records)
        current()
        # No global umask changes. Existing private archive files were not opened.
        return install / "data/upgrade-prep/backup-receipts" / name
    except BaseException as exc:
        if output is not None and created is not None:
            try:
                current = os.stat(name, dir_fd=records, follow_symlinks=False)
                if (current.st_dev, current.st_ino, current.st_nlink) == (created.st_dev, created.st_ino, 1):
                    os.unlink(name, dir_fd=records)
            except OSError:
                pass
        if isinstance(exc, (OSError, TypeError, ValueError, UnicodeError, RecursionError)):
            raise Unavailable() from None
        raise
    finally:
        if output is not None:
            os.close(output)
        for fd in reversed(fds):
            os.close(fd)
