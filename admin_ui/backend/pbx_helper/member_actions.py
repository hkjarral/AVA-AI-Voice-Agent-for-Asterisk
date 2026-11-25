"""Closed exact-target P4 actions, no generic command or raw caller-data projection.

Native field shapes were checked on Asterisk 20.20.1; matching Asterisk 20
responses remain required on other point releases. A socket
incarnation is not claimed as a daemon process identity. Hangup selects a strict
native uniqueid (never a reusable display name, pattern or 'all'). Queue state
is bound to queue+interface, not a durable person or member object identity.
"""

import hashlib
import json
import os
import re
import stat
import time
from . import ctl
from .action_evidence import (InspectionRefused, MASK_PATTERN, STATES, supported_version,
                              mask_caller, connected_requires_ack, same_hangup)

CHANNEL = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}/[A-Za-z0-9_.@;:+/-]{1,160}")
UID = re.compile(r"[0-9]{10,12}\.[0-9]{1,12}")
QUEUE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
MEMBER_TEXT = r"(?:(?:PJSIP|SIP)/[A-Za-z0-9_-]{1,64}|Local/[0-9]{1,16}@[A-Za-z0-9_-]{1,64}(?:/n)?)"
MEMBER = re.compile(MEMBER_TEXT)
_HASH = re.compile("[a-f0-9]{64}")
_wall = time.time


class Refused(InspectionRefused):
    def __init__(self, code="target_unverified", version=None):
        super().__init__(code, version)


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _text(text):
    if (
        not isinstance(text, str)
        or len(text.encode()) > 65536
        or len(text.splitlines()) > 1000
    ):
        raise Refused()
    text = re.sub(r"\x1b\[(?:[0-9]{1,3}(?:;[0-9]{1,3})*)?m", "", text)
    if any(ord(c) < 32 and c not in "\r\n\t" or ord(c) == 127 for c in text):
        raise Refused()
    return text


def socket_instance(rx):
    before = os.lstat(ctl.SOCKET_PATH)
    if (
        not stat.S_ISSOCK(before.st_mode)
        or (before.st_uid, before.st_gid) != (os.geteuid(), os.getegid())
        or not before.st_uid
        or not before.st_gid
    ):
        raise Refused("socket_unverified")
    version = ctl.parse_version(rx(ctl.Command.VERSION))
    after = os.lstat(ctl.SOCKET_PATH)

    def identity(info):
        return [
            info.st_dev,
            info.st_ino,
            info.st_ctime_ns,
            info.st_uid,
            info.st_gid,
            info.st_mode,
        ]

    if identity(before) != identity(after):
        raise Refused("socket_changed")
    if not supported_version(version):
        raise Refused("unsupported_version", version)
    return {"instance": _hash([identity(after), version]), "version": version}


def parse_channels(text, count):
    text = _text(text)
    rows, names, ids = [], set(), set()
    observed_at = int(_wall())
    for line in text.splitlines():
        if not line:
            continue
        fields = line.split("!")
        # Even unreadable evidence must retain a proven identity. Otherwise a
        # malformed row could conceal a duplicate/reused reviewed target.
        if (len(fields) < 2 or not CHANNEL.fullmatch(fields[0])
                or not UID.fullmatch(fields[-1])):
            raise Refused()
        name, uniqueid = fields[0], fields[-1]
        if name.casefold() in names or uniqueid.casefold() in ids:
            raise Refused()
        names.add(name.casefold())
        ids.add(uniqueid.casefold())
        row = {"channel": name, "uniqueid": uniqueid, "details_verified": False}
        # Concise fields are not escaped. An extra ! may be caller/application
        # data or an unfamiliar layout: do not guess offsets or project it.
        if (len(fields) == 14 and re.fullmatch(r'[0-9]{1,6}', fields[3])
                and fields[4] in STATES and re.fullmatch(r'[0-3]', fields[10])
                and re.fullmatch(r'[0-9]{1,8}', fields[11])
                and int(fields[11]) <= 31536000):
            row.update(details_verified=True, state=fields[4],
                       duration_seconds=int(fields[11]), observed_at=observed_at,
                       caller_masked=mask_caller(fields[7]),
                       caller_hash=_hash([name, uniqueid, fields[7]]), risk_ack=False)
        rows.append(row)
    if len(rows) > 500 or type(count) is not int or count != len(rows):
        raise Refused()
    return rows


def _channels(rx):
    # Corroborate empty/complete concise output, never infer absence from a
    # generic ACK or an unrecognised/failed CLI response.
    text = rx(ctl.Command.MEMBER_CHANNELS)
    count = ctl.parse_channel_count(rx(ctl.Command.CHANNELS))
    return parse_channels(text, count)


_MEMBER_ROW = re.compile(
    r"^      (?:(?P<bare>"
    + MEMBER_TEXT
    + r")|(?P<label>[^()\r\n]{1,80}) \((?P<named>"
    + MEMBER_TEXT
    + r")(?: from (?P<state_interface>[A-Za-z0-9_:/@.-]{1,128}))?\))"
    r"(?: with penalty (?P<penalty>[0-9]{1,6}))? \(ringinuse (?P<ring>enabled|disabled)\)"
    r"(?P<dynamic> \(dynamic\))?(?P<realtime> \(realtime\))?(?: \(in call\))?"
    r"(?: \(paused(?::(?P<reason>[^()\r\n]{0,160}))? was (?P<paused>[0-9]{1,12}) secs ago\))?"
    r" \((?:Not in use|In use|Busy|Invalid|Unavailable|Ringing|Ring\+Inuse|On Hold|Unknown)\)"
    r" has taken (?:no calls yet|[0-9]{1,12} calls \(last was [0-9]{1,12} secs ago\))"
    r" \(login was (?P<login>[0-9]{1,12}) secs ago\)$"
)


def parse_queue(text, queue, member):
    if (
        not isinstance(queue, str)
        or not QUEUE.fullmatch(queue)
        or not isinstance(member, str)
        or not MEMBER.fullmatch(member)
    ):
        raise Refused()
    lines = _text(text).splitlines()
    header = re.compile(
        re.escape(queue)
        + r" has (?P<callers>[0-9]{1,6}) calls \(max (?:unlimited|[0-9]{1,6})\) in '[a-z0-9]+' strategy \([0-9]+s holdtime, [0-9]+s talktime\), W:[0-9]+, C:[0-9]+, A:[0-9]+, SL:[0-9]+\.[0-9]%, SL2:[0-9]+\.[0-9]% within [0-9]+s"
    )
    if (
        not lines
        or not header.fullmatch(lines[0])
        or len(lines) < 3
        or lines[1].rstrip() != "   Members:"
    ):
        raise Refused()
    rows = []
    identities = set()
    end = None
    for index, line in enumerate(lines[2:], 2):
        if line.rstrip() in {"   No Callers", "   Callers:"}:
            end = index
            break
        match = _MEMBER_ROW.fullmatch(line)
        if not match:
            raise Refused()
        identity = match["bare"] or match["named"]
        if identity.casefold() in identities:
            raise Refused()
        identities.add(identity.casefold())
        if len(identities) > 500:
            raise Refused()
        if identity == member:
            rows.append(match)
    if end is None or len(rows) != 1:
        raise Refused()
    expected = int(header.fullmatch(lines[0])["callers"])
    tail = [line for line in lines[end + 1 :] if line]
    if lines[end].rstrip() == "   No Callers":
        if expected or tail:
            raise Refused()
    else:
        if expected != len(tail) or not 1 <= expected <= 500:
            raise Refused()
        for position, line in enumerate(tail, 1):
            match = re.fullmatch(
                r"      ([0-9]+)\. ("
                + CHANNEL.pattern
                + r") \(wait: [0-9]{1,8}:[0-5][0-9], prio: -?[0-9]{1,9}\)",
                line,
            )
            if not match or int(match[1]) != position:
                raise Refused()
    row = rows[0]
    # Seconds-granularity login evidence detects observable replacement, but
    # not same-second ABA. The authority remains explicit queue+interface.
    epoch = int(_wall()) - int(row["login"])
    if not 946684800 <= epoch <= 4102444800:
        raise Refused()
    stable = [
        member,
        row["label"],
        row["state_interface"],
        int(row["penalty"] or 0),
        row["ring"],
        bool(row["dynamic"]),
        bool(row["realtime"]),
    ]
    return {
        "before": row["paused"] is not None,
        "member_hash": _hash(stable),
        "member_epoch": epoch,
        "pause_epoch": (
            int(_wall()) - int(row["paused"]) if row["paused"] is not None else None
        ),
        "pause_reason_hash": (
            _hash(row["reason"] or "") if row["paused"] is not None else None
        ),
    }


def validate(proof):
    if type(proof) is not dict or proof.get("operation") not in {
        "hangup",
        "queue_pause",
    }:
        raise Refused("invalid_request")
    common = {"operation", "instance", "version"}
    keys = common | (
        {"channel", "uniqueid", "state", "duration_seconds", "observed_at", "caller_masked", "caller_hash", "risk_ack"}
        if proof["operation"] == "hangup"
        else {
            "queue",
            "member",
            "paused",
            "before",
            "member_hash",
            "member_epoch",
            "pause_epoch",
            "pause_reason_hash",
        }
    )
    if (
        set(proof) != keys
        or not isinstance(proof["instance"], str)
        or not _HASH.fullmatch(proof["instance"])
        or not supported_version(proof["version"])
    ):
        raise Refused("invalid_request")
    if proof["operation"] == "hangup":
        if (
            not isinstance(proof["channel"], str)
            or not CHANNEL.fullmatch(proof["channel"])
            or not isinstance(proof["uniqueid"], str)
            or not UID.fullmatch(proof["uniqueid"])
            or type(proof["state"]) is not str
            or proof["state"] not in STATES
            or type(proof["duration_seconds"]) is not int
            or not 0 <= proof["duration_seconds"] <= 31536000
            or type(proof["observed_at"]) is not int
            or not 946684800 <= proof["observed_at"] <= 4102444800
            or type(proof["risk_ack"]) is not bool
            or type(proof["caller_hash"]) is not str
            or not _HASH.fullmatch(proof["caller_hash"])
            or type(proof["caller_masked"]) is not str
            or not re.fullmatch(MASK_PATTERN, proof["caller_masked"])
        ):
            raise Refused("invalid_request")
    elif (
        not isinstance(proof["queue"], str)
        or not QUEUE.fullmatch(proof["queue"])
        or not isinstance(proof["member"], str)
        or not MEMBER.fullmatch(proof["member"])
        or type(proof["before"]) is not bool
        or type(proof["paused"]) is not bool
        or not isinstance(proof["member_hash"], str)
        or not _HASH.fullmatch(proof["member_hash"])
        or type(proof["member_epoch"]) is not int
        or not 946684800 <= proof["member_epoch"] <= 4102444800
    ):
        raise Refused("invalid_request")
    if proof["operation"] == "queue_pause":
        if proof["before"]:
            if (
                type(proof["pause_epoch"]) is not int
                or not 946684800 <= proof["pause_epoch"] <= 4102444800
                or type(proof["pause_reason_hash"]) is not str
                or not _HASH.fullmatch(proof["pause_reason_hash"])
            ):
                raise Refused("invalid_request")
        elif proof["pause_epoch"] is not None or proof["pause_reason_hash"] is not None:
            raise Refused("invalid_request")
    return proof


def validate_target(operation, target):
    if type(target) is not dict:
        raise Refused("invalid_request")
    if operation == "hangup":
        if (
            set(target) != {"channel"}
            or type(target["channel"]) is not str
            or not CHANNEL.fullmatch(target["channel"])
        ):
            raise Refused("invalid_request")
    elif operation == "queue_pause":
        if (
            set(target) != {"queue", "member", "paused"}
            or type(target["queue"]) is not str
            or not QUEUE.fullmatch(target["queue"])
            or type(target["member"]) is not str
            or not MEMBER.fullmatch(target["member"])
            or type(target["paused"]) is not bool
        ):
            raise Refused("invalid_request")
    else:
        raise Refused("invalid_request")


def inspect(operation, target, rx):
    validate_target(operation, target)
    identity = socket_instance(rx)
    if not supported_version(identity["version"]):
        raise Refused("unsupported_version", identity["version"])
    try:
        if operation == "hangup" and set(target) == {"channel"}:
            name = target["channel"]
            if not isinstance(name, str) or not CHANNEL.fullmatch(name):
                raise Refused("invalid_request")
            selected = [row for row in _channels(rx) if row["channel"] == name]
            if len(selected) != 1 or not UID.fullmatch(selected[0]["uniqueid"]):
                raise Refused()
            if not selected[0].pop("details_verified"):
                raise Refused("target_details_unverified", identity["version"])
            result = {**identity, "operation": operation, **selected[0]}
        elif (
            operation == "queue_pause"
            and set(target) == {"queue", "member", "paused"}
            and type(target["paused"]) is bool
        ):
            result = {
                **identity,
                "operation": operation,
                **target,
                **parse_queue(
                    rx(ctl.Command.MEMBER_QUEUE_SHOW, target["queue"]),
                    target["queue"],
                    target["member"],
                ),
            }
        else:
            raise Refused("invalid_request")
        if socket_instance(rx) != identity:
            raise Refused("socket_changed")
        return validate(result)
    except Refused as error:
        if error.observed_version is None:
            error.observed_version = identity["version"]
        raise


def _same(proof, current, *, state=True):
    if proof["operation"] == "hangup":
        return same_hangup(proof, current)
    excluded = {"member_epoch", "before", "pause_epoch"} | (
        set() if state else {"pause_reason_hash"}
    )
    static = {key: value for key, value in proof.items() if key not in excluded}
    other = {key: value for key, value in current.items() if key not in excluded}
    pause_same = (
        proof["pause_epoch"] is current["pause_epoch"] is None
        or type(proof["pause_epoch"]) is int
        and type(current["pause_epoch"]) is int
        and abs(proof["pause_epoch"] - current["pause_epoch"]) <= 1
    )
    return (
        static == other
        and abs(proof["member_epoch"] - current["member_epoch"]) <= 1
        and (not state or proof["before"] is current["before"] and pause_same)
    )


def execute(proof, rx):
    proof = validate(proof)
    target = {
        key: proof[key]
        for key in (
            ("channel",)
            if proof["operation"] == "hangup"
            else ("queue", "member", "paused")
        )
    }
    current = inspect(proof["operation"], target, rx)
    if (
        not _same(proof, current)
        or proof["operation"] == "queue_pause"
        and proof["before"] is proof["paused"]
    ):
        raise Refused("target_changed")
    if proof["operation"] == "hangup" and connected_requires_ack(proof) and not proof["risk_ack"]:
        raise Refused("connected_confirmation_required")
    command = (
        ctl.Command.MEMBER_HANGUP
        if proof["operation"] == "hangup"
        else ctl.Command.MEMBER_PAUSE if proof["paused"] else ctl.Command.MEMBER_UNPAUSE
    )
    arg = (
        proof["uniqueid"]
        if proof["operation"] == "hangup"
        else {key: proof[key] for key in ("queue", "member")}
    )
    # From this boundary, transport failures may follow a dispatch. Never turn
    # uncertain ACK/readback into "nothing happened" or permit a retry.
    try:
        rx(command, arg)
        state = observe(proof, rx)
    except Exception:
        state = None
    return {
        "dispatched": True,
        "verified": state is not None,
        "state": state or "unknown",
    }


def observe(proof, rx):
    proof = validate(proof)
    identity = socket_instance(rx)
    if identity != {key: proof[key] for key in ("instance", "version")}:
        return None
    if proof["operation"] == "hangup":
        rows = _channels(rx)
        state = (
            "ended"
            if all(row["uniqueid"] != proof["uniqueid"] for row in rows)
            else None
        )
    else:
        current = {
            **identity,
            "operation": "queue_pause",
            **{key: proof[key] for key in ("queue", "member", "paused")},
            **parse_queue(
                rx(ctl.Command.MEMBER_QUEUE_SHOW, proof["queue"]),
                proof["queue"],
                proof["member"],
            ),
        }
        state = (
            ("paused" if proof["paused"] else "unpaused")
            if _same(proof, current, state=False)
            and current["before"] is proof["paused"]
            else None
        )
    return state if socket_instance(rx) == identity else None
