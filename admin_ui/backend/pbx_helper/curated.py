"""Fixed operational effects; never accepts a CLI line or consumes output as authority."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import ctl
from .action_evidence import InspectionRefused, supported_version

CONFIG_DIR = Path("/etc/asterisk")
ENDPOINT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
KINDS = frozenset({"dialplan_reload", "pjsip_reload", "endpoint_qualify"})
LIMIT = 8 * 1024 * 1024


def validate(kind, endpoint):
    if type(kind) is not str or kind not in KINDS:
        raise ValueError("invalid_operation")
    if kind == "endpoint_qualify":
        if type(endpoint) is not str or not ENDPOINT.fullmatch(endpoint):
            raise ValueError("invalid_endpoint")
    elif endpoint is not None:
        raise ValueError("unexpected_endpoint")


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _identity():
    info = os.lstat(ctl.SOCKET_PATH)
    if not stat.S_ISSOCK(info.st_mode):
        raise ValueError("unverified_socket")
    return _hash(
        [
            info.st_dev,
            info.st_ino,
            info.st_ctime_ns,
            info.st_uid,
            info.st_gid,
            info.st_mode,
        ]
    )


def configuration():
    """Hash bounded confined regular files only. Opaque proof never returns bytes."""
    from .ops import _read

    root = CONFIG_DIR
    if root.is_symlink() or not root.is_dir():
        raise ValueError("unverified_configuration")
    root_info = root.lstat()
    stamps = [
        (
            root,
            (
                root_info.st_dev,
                root_info.st_ino,
                root_info.st_ctime_ns,
                root_info.st_mtime_ns,
            ),
        )
    ]
    pending = [root]
    rows = [(".", "directory", root_info.st_ino, root_info.st_ctime_ns)]
    total = 0
    seen = 0
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                seen += 1
                if seen > 512:
                    raise ValueError("configuration_limit")
                path = Path(entry.path)
                info = entry.stat(follow_symlinks=False)
                stamps.append(
                    (
                        path,
                        (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns),
                    )
                )
                name = str(path.relative_to(root))
                if len(path.relative_to(root).parts) > 16:
                    raise ValueError("configuration_limit")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                    rows.append((name, "directory", info.st_ino, info.st_ctime_ns))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("unverified_configuration")
                data, opened = _read(path, root=root, with_stat=True, direct=True)
                total += len(data)
                if total > LIMIT:
                    raise ValueError("configuration_limit")
                if re.search(rb"(?mi)^\s*#(?:try)?exec\b", data):
                    raise ValueError("executable_configuration")
                for match in re.finditer(
                    rb"(?mi)^\s*#(?:try)?include\s+([^;\r\n]+)", data
                ):
                    # An included mapping can point at a database outside the
                    # locally verified configuration tree.
                    if path.name in {"extconfig.conf", "sorcery.conf"}:
                        raise ValueError("external_configuration")
                    value = match[1].strip().strip(b'"<>')
                    try:
                        text = value.decode("ascii")
                    except UnicodeError:
                        raise ValueError("unverified_include") from None
                    if not re.fullmatch(r"[A-Za-z0-9_./*?\[\]-]+", text):
                        raise ValueError("unverified_include")
                    include = Path(text)
                    if ".." in include.parts or (
                        include.is_absolute()
                        and not include.is_relative_to(Path("/etc/asterisk"))
                    ):
                        raise ValueError("external_include")
                if path.name in {"extconfig.conf", "sorcery.conf"}:
                    active = (line.strip() for line in data.splitlines())
                    if any(
                        line
                        and not line.startswith((b";", b"#", b"["))
                        and b"=" in line
                        for line in active
                    ):
                        raise ValueError("external_configuration")
                rows.append(
                    (
                        name,
                        opened.st_ino,
                        opened.st_ctime_ns,
                        opened.st_mtime_ns,
                        len(data),
                        hashlib.sha256(data).hexdigest(),
                    )
                )
    for path, expected in stamps:
        info = path.lstat()
        if (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns) != expected:
            raise ValueError("configuration_changed_during_read")
    return _hash(sorted(rows))


def _counts(text):
    lines = ctl._lines(text)
    if len(lines) != 3 or not re.fullmatch(r"[0-9]{1,12} calls? processed", lines[2]):
        raise ValueError("unknown_calls")
    channels = re.fullmatch(r"([0-9]{1,6}) active channels?", lines[0])
    calls = re.fullmatch(r"([0-9]{1,6}) active calls?", lines[1])
    if not channels or not calls:
        raise ValueError("unknown_calls")
    ctl.parse_channel_count(text)
    return int(channels[1]) == 0 and int(calls[1]) == 0


def _module(text):
    lines = ctl._lines(text)
    if len(lines) != 3 or not re.fullmatch(
        r"Module\s+Description\s+Use Count\s+Status\s+Support Level", lines[0]
    ):
        raise ValueError("unknown_module")
    row = re.fullmatch(
        r"res_pjsip\.so\s+Basic SIP resource\s+[0-9]+\s+(Running|Not Running)\s+core",
        lines[1],
    )
    if not row or lines[2] != "1 modules loaded":
        raise ValueError("unknown_module")
    return row[1] == "Running"


def _endpoint(text, requested):
    """Select one positive evidenced Endpoint block, never issue commands from rows."""
    if len(text.encode()) > 65536:
        raise ValueError("endpoint_limit")
    blocks = []
    current = None
    for line in text.splitlines():
        match = re.fullmatch(
            r"\s*Endpoint:\s+(\S+)\s+(Unavailable|Not in use|In use|Busy|Unknown)\s+[0-9]+ of (?:inf|[0-9]+)\s*",
            line,
        )
        if match:
            current = [match[1].split("/", 1)[0], match[2], [match[1]]]
            blocks.append(current)
        elif current is not None:
            if line.strip().startswith("Endpoint:"):
                raise ValueError("unknown_endpoint")
            if line.strip().startswith("Contact:"):
                contact = re.fullmatch(
                    r"\s*Contact:\s+(\S+)\s+([0-9a-f]{10})\s+(Avail|Unavail|Unknown|NonQual)\s+(?:[0-9]+(?:\.[0-9]+)?|nan)\s*",
                    line,
                )
                if not contact:
                    raise ValueError("unknown_contact")
                current[2].append(("contact", contact[1], contact[2]))
                if contact[3] == "Avail":
                    current[1] = "available"
            elif line.strip().startswith(
                (
                    "Aor:",
                    "I/OAuth:",
                    "InAuth:",
                    "OutAuth:",
                    "Transport:",
                    "Identify:",
                    "Match:",
                )
            ):
                current[2].append(line.strip())
    selected = [row for row in blocks if row[0] == requested]
    if len(selected) != 1:
        raise ValueError("endpoint_not_identified")
    row = selected[0]
    if not any(isinstance(value, str) and value.startswith("Aor:") for value in row[2]):
        raise ValueError("unknown_endpoint_configuration")
    return _hash(row[2]), (
        True if row[1] == "available" else False if row[1] == "Unavailable" else None
    )


def inspect(kind, endpoint, rx):
    validate(kind, endpoint)
    instance = _identity()
    version = ctl.parse_version(rx(ctl.Command.VERSION))
    if not supported_version(version):
        raise InspectionRefused("unsupported_asterisk_version", version)
    try:
        result = {
            "schema_version": 1,
            "instance": _hash([instance, version]),
            "config_proof": None,
            "target_proof": None,
            "idle": _counts(rx(ctl.Command.CHANNELS)),
            "module_running": None,
            "endpoint_available": None,
        }
        if kind == "endpoint_qualify":
            result["target_proof"], result["endpoint_available"] = _endpoint(
                rx(ctl.Command.ENDPOINTS), endpoint
            )
        else:
            required = "extensions.conf" if kind == "dialplan_reload" else "pjsip.conf"
            if not (CONFIG_DIR / required).is_file():
                raise ValueError("missing_configuration")
            if ctl.parse_config_directory(rx(ctl.Command.SETTINGS)) != "/etc/asterisk":
                raise ValueError("unverified_directory")
            result["config_proof"] = configuration()
            if kind == "pjsip_reload":
                result["module_running"] = _module(rx(ctl.Command.PJSIP_MODULE))
        if _identity() != instance:
            raise ValueError("instance_changed")
        return result
    except (ValueError, OSError, TimeoutError):
        raise InspectionRefused("operation_shape_unverified", version) from None


def execute(kind, endpoint, expected, rx):
    validate(kind, endpoint)

    def refusal(reason):
        return {
            "dispatch": "refused",
            "acceptance": "not_sent",
            "postcondition": "unknown",
            "current": None,
            "reason": reason,
        }

    try:
        current = inspect(kind, endpoint, rx)
    except (ValueError, OSError, TimeoutError):
        return refusal("unavailable")
    if any(
        current[key] != expected.get(key)
        for key in ("instance", "config_proof", "target_proof")
    ):
        return refusal("changed")
    if kind != "endpoint_qualify":
        if not current["idle"]:
            return refusal("busy")
        try:
            if configuration() != expected["config_proof"] or not _counts(
                rx(ctl.Command.CHANNELS)
            ):
                return refusal("changed_or_busy")
        except (ValueError, OSError, TimeoutError):
            return refusal("unavailable")
    try:
        if (
            _hash([_identity(), ctl.parse_version(rx(ctl.Command.VERSION))])
            != expected["instance"]
        ):
            return refusal("changed")
    except (ValueError, OSError, TimeoutError):
        return refusal("unavailable")
    command = {
        "dialplan_reload": ctl.Command.DIALPLAN_RELOAD,
        "pjsip_reload": ctl.Command.PJSIP_RELOAD,
        "endpoint_qualify": ctl.Command.ENDPOINT_QUALIFY,
    }[kind]
    try:
        rx(command, endpoint if kind == "endpoint_qualify" else None)
    except Exception:
        return {
            "dispatch": "uncertain",
            "acceptance": "unknown",
            "postcondition": "unknown",
            "current": None,
            "reason": None,
        }
    # No captured write-ACK or request-correlated completion grammar exists.
    # An arbitrary reply, module Running or old Avail contact is never success.
    try:
        after = inspect(kind, endpoint, rx)
        if any(
            after[key] != expected.get(key)
            for key in ("instance", "config_proof", "target_proof")
        ):
            after = None
    except Exception:
        after = None
    return {
        "dispatch": "sent",
        "acceptance": "unknown",
        "postcondition": "unknown",
        "current": after,
        "reason": None,
    }
