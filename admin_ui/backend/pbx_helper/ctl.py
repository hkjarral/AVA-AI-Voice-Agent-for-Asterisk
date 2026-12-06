"""Bounded control-socket client for the closed helper command set."""
from dataclasses import dataclass
from enum import Enum
import math
from os import getegid, geteuid, lstat
import stat
import hashlib
import re
import socket
import time

SOCKET_PATH = "/run/asterisk/asterisk.ctl"
_MAX_OUTPUT = 1 << 20
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


class Command(Enum):
    HELP = "core show help"
    INSTALLED_DISPLAY = "<installed display>"
    APPLICATIONS = "core show applications"
    BRIDGES = "bridge show all"
    BRIDGE_TECHNOLOGIES = "bridge technology show"
    TASKPROCESSORS = "core show taskprocessors"
    TASKPROCESSOR_ALERTS = "core show taskprocessor alerted subsystems"
    CODECS = "core show codecs"
    CODECS_AUDIO = "core show codecs audio"
    CODECS_VIDEO = "core show codecs video"
    CODECS_IMAGE = "core show codecs image"
    CODECS_TEXT = "core show codecs text"
    CHANNELTYPES = "core show channeltypes"
    FILE_FORMATS = "core show file formats"
    IMAGE_FORMATS = "core show image formats"
    PJSIP_VERSION = "pjsip show version"
    UPTIME_SECONDS = "core show uptime seconds"
    CALLS = "core show calls"
    CALLS_UPTIME = "core show calls uptime"
    CALLS_UPTIME_SECONDS = "core show calls uptime seconds"
    QUEUES = "queue show"
    ENDPOINTS = "pjsip show endpoints"
    CONTACTS = "pjsip show contacts"
    UPTIME = "core show uptime"
    MODULES = "module show"
    MODULE_EXACT = "module show like {module}"
    PJSIP_MODULE = "module show like res_pjsip.so"
    PJSIP_RELOAD = "module reload res_pjsip.so"
    ENDPOINT_QUALIFY = "pjsip qualify"
    MEMBER_CHANNELS = "core show channels concise"
    MEMBER_HANGUP = "channel request hangup"
    MEMBER_QUEUE_SHOW = "queue show {queue}"
    MEMBER_PAUSE = "queue pause member"
    MEMBER_UNPAUSE = "queue unpause member"
    REGISTRATIONS = "pjsip show registrations"
    VERSION = "core show version"
    SETTINGS = "core show settings"
    CHANNELS = "core show channels count"
    HTTP_STATUS = "http show status"
    DIALPLAN_RELOAD = "dialplan reload"
    ARI_RELOAD = "module reload res_ari.so"
    EXTENSION_SHOW = "dialplan show {number}@from-internal"
    DIALPLAN_SHOW = "dialplan show"
    ARI_USERS = "ari show users"
    ARI_APPS = "ari show apps"


class UnrecognisedOutput(ValueError):
    def __init__(self):
        super().__init__("unrecognised_asterisk_output")


@dataclass(frozen=True)
class AriUser:
    name: str
    read_only: bool


def run(command: Command, arg: str | dict[str, str] | None = None, *, timeout_s: float = 10, require_socket_identity: bool = False) -> str:
    if not isinstance(command, Command):
        raise ValueError("invalid_command")
    member_line = None
    if command is Command.INSTALLED_DISPLAY:
        from .installed_displays import AdvertisedForm
        if not require_socket_identity or type(arg) is not AdvertisedForm:
            raise ValueError("invalid_argument")
        member_line = str(arg)
    elif command is Command.MODULE_EXACT:
        from .catalog_modules import valid_module
        if not valid_module(arg):raise ValueError("invalid_argument")
        member_line=command.value.format(module=arg)
    elif command is Command.MEMBER_CHANNELS:
        if arg is not None:raise ValueError("unexpected_argument")
        member_line = command.value
    elif command is Command.MEMBER_HANGUP:
        if type(arg) is not str or not re.fullmatch(r"[0-9]{10,12}\.[0-9]{1,12}",arg):raise ValueError("invalid_argument")
        member_line = command.value + " " + arg
    elif command is Command.MEMBER_QUEUE_SHOW:
        if type(arg) is not str or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}",arg):raise ValueError("invalid_argument")
        member_line = command.value.format(queue=arg)
    elif command in {Command.MEMBER_PAUSE,Command.MEMBER_UNPAUSE}:
        if (type(arg) is not dict or set(arg)!={"queue","member"}
                or type(arg["queue"]) is not str or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}",arg["queue"])
                or type(arg["member"]) is not str or not re.fullmatch(r"(?:(?:PJSIP|SIP)/[A-Za-z0-9_-]{1,64}|Local/[0-9]{1,16}@[A-Za-z0-9_-]{1,64}(?:/n)?)",arg["member"])):
            raise ValueError("invalid_argument")
        member_line = command.value + " " + arg["member"] + " queue " + arg["queue"]
    elif command is Command.ENDPOINT_QUALIFY:
        if type(arg) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}",arg):raise ValueError("invalid_argument")
    elif command is Command.DIALPLAN_SHOW:
        if type(arg) is not str or not _NAME.fullmatch(arg):
            raise ValueError("invalid_argument")
    elif command is Command.EXTENSION_SHOW:
        if type(arg) is not str or not re.fullmatch(r"[0-9]{1,16}", arg):
            raise ValueError("invalid_argument")
    elif arg is not None:
        raise ValueError("unexpected_argument")
    if type(timeout_s) not in (int, float) or not math.isfinite(timeout_s) or not 0 < timeout_s <= 60:
        raise ValueError("invalid_timeout")
    if type(require_socket_identity) is not bool:
        raise ValueError("invalid_identity_requirement")
    if command in {Command.REGISTRATIONS, Command.UPTIME, Command.PJSIP_MODULE, Command.PJSIP_RELOAD, Command.ENDPOINT_QUALIFY} or command.name.startswith("MEMBER_") or require_socket_identity:
        info = lstat(SOCKET_PATH)
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid == 0 or info.st_gid == 0
                or (info.st_uid, info.st_gid) != (geteuid(), getegid())):
            raise PermissionError("socket_identity_unverified")
    line = member_line if member_line is not None else command.value if arg is None else f"{command.value} {arg}"
    if command is Command.EXTENSION_SHOW:
        line = command.value.format(number=arg)
    frame = ("cli quit after " + line).encode("ascii") + b"\0"
    deadline = time.monotonic() + timeout_s
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        def budget():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("asterisk_timeout")
            conn.settimeout(remaining)

        budget()
        conn.connect(SOCKET_PATH)
        greeting = bytearray()
        while b"\n" not in greeting:
            budget()
            chunk = conn.recv(512 - len(greeting))
            if not chunk:
                raise UnrecognisedOutput()
            greeting.extend(chunk)
            if len(greeting) >= 512:
                raise UnrecognisedOutput()
        if not greeting.endswith(b"\n"):
            raise UnrecognisedOutput()
        budget()
        conn.sendall(frame)
        limit = {Command.HELP: 256_000, Command.INSTALLED_DISPLAY: 65_536}.get(command, _MAX_OUTPUT)
        result = bytearray()
        while True:
            budget()
            chunk = conn.recv(min(65536, 1 + limit - len(result)))
            if not chunk:
                break
            result.extend(chunk)
            if len(result) > limit:
                raise UnrecognisedOutput()
    try:
        return result.decode("utf-8")
    except UnicodeError:
        raise UnrecognisedOutput() from None


def _lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def parse_channel_count(text: str) -> int:
    lines = _lines(text)
    count = re.fullmatch(r"(\d+) active channels?", lines[0]) if lines else None
    if not count or any(not re.fullmatch(r"(?:\d+ (?:active calls?|calls? processed)|\d+ of \d+ max active calls? \( *\d+\.\d+% of capacity\))", line) for line in lines[1:]):
        raise UnrecognisedOutput()
    return int(count[1])


def parse_version(text: str) -> str:
    match = re.fullmatch(r"Asterisk ([A-Za-z0-9][\w.+~-]{0,63})(?: built [^\r\n]+)?", text.strip())
    if not match:
        raise UnrecognisedOutput()
    return match[1]


def parse_dialplan_context(text: str) -> list[str] | None:
    lines = _lines(text)
    missing = re.fullmatch(r"There is no existence of '([A-Za-z0-9_-]{1,64})' context", lines[0]) if lines else None
    if missing and lines[1:] in ([], [f"Command 'dialplan show {missing[1]}' failed."]):
        return None
    if len(lines) < 2 or not re.fullmatch(r"\[ Context '[^'\r\n]+' created by '[^'\r\n]+' \]", lines[0]):
        raise UnrecognisedOutput()
    entries = []
    for line in lines[1:]:
        if re.fullmatch(r"-= \d+ extensions? \(\d+ priorit(?:y|ies)\) in \d+ contexts?\. =-", line):
            continue
        if line == "Autohints support enabled":
            entries.append(line)
            continue
        if not re.match(r"(?:'[^']+'(?: \(CID match '[^']+'\))?\s*=>\s*|(?:Include|Ignore pattern|Alt\. Switch)\s*=>\s*|(?:\[[^\]]+\]\s*)?\d+\.\s+)", line):
            raise UnrecognisedOutput()
        entries.append(re.sub(r":\d+\]$", "]", line))
    return entries


def parse_ari_users(text: str) -> list[AriUser]:
    lines = _lines(text)
    if not lines or not re.fullmatch(r"r/o\?\s+ACL\?\s+Username", lines[0], re.I):
        raise UnrecognisedOutput()
    if len(lines) < 2 or not re.fullmatch(r"----\s+----\s+--------", lines[1]):
        raise UnrecognisedOutput()
    users = []
    for line in lines[2:]:
        record = re.fullmatch(r"(yes|no)\s+(?:yes|no)\s+([^\s\x00-\x1f]+)", line, re.I)
        if not record:
            raise UnrecognisedOutput()
        users.append(AriUser(record[2], record[1].lower() == "yes"))
    return users


def parse_ari_apps(text: str) -> list[str]:
    # Only an identifiable ARI application table can establish an empty list.
    lines = _lines(text)
    if len(lines) < 2 or lines[:2] != ["Application Name", "=" * 25]:
        raise UnrecognisedOutput()
    apps = lines[2:]
    if any(not re.fullmatch(r"[^\s\x00-\x1f]+", line) for line in apps):
        raise UnrecognisedOutput()
    return apps

def parse_config_directory(text: str) -> str:
    lines = text.splitlines()
    try:
        start = lines.index("* Directories")
    except ValueError:
        raise UnrecognisedOutput() from None
    matches = []
    for line in lines[start+1:]:
        if line.startswith("* "):
            break
        match = re.fullmatch(r" +Configuration directory:[ ]+(/[^\x00-\x1f\x7f]+)", line)
        if match:
            matches.append(match[1])
    if len(matches) != 1 or len(matches[0]) > 4096 or any(
            part in ("", ".", "..") for part in matches[0].split("/")[1:]):
        raise UnrecognisedOutput()
    return matches[0]


def parse_registrations(text: str, *, include_names: bool = False) -> list[dict]:
    """Only the evidenced table shape; URI/Auth/raw text never leave this parser."""
    if (
        not isinstance(text, str)
        or len(text.encode("utf-8")) > 65536
        or any(ord(c) < 32 and c not in "\r\n\t" or ord(c) == 127 for c in text)
    ):
        raise UnrecognisedOutput()
    lines = _lines(text)
    if lines == ["No objects found."]:
        return []
    if (
        len(lines) < 3
        or not re.fullmatch(
            r"<Registration/ServerURI\.+>\s+<Auth\.+>\s+<Status\.+>", lines[0]
        )
        or not re.fullmatch(r"={20,200}", lines[1])
    ):
        raise UnrecognisedOutput()
    count = re.fullmatch(r"Objects found: ([0-9]{1,3})", lines[-1])
    if not count or int(count[1]) != len(lines) - 3 or int(count[1]) > 500:
        raise UnrecognisedOutput()
    records, seen = [], set()
    for line in lines[2:-1]:
        match = re.fullmatch(
            r"([A-Za-z0-9_.-]{1,128})/sips?:[^\s<>]{1,1024}\s+"
            r"[^\s]{1,256}\s+(Registered|Unregistered|Rejected|Stopped)"
            r"(?:\s+\(exp\. [0-9]{1,10}s\))?",
            line,
        )
        if not match or match[1] in seen:
            raise UnrecognisedOutput()
        seen.add(match[1])
        records.append(
            {
                "registration_id": hashlib.sha256(match[1].encode()).hexdigest()[:24],
                "status": match[2].lower(),
                **({"default_name": match[1].replace("_", " ").replace("-", " ")[:1].upper() + match[1].replace("_", " ").replace("-", " ")[1:]} if include_names else {}),
            }
        )
    return records
