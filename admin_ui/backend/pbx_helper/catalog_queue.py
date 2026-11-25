"""Exact named ringall queue counts; no identity or raw CLI output crosses helper.

Only observed native layouts: no members, or bare Local static members with
no calls yet; no callers, or sequential waiting Local caller rows. Other
strategies, states, member forms and missing queues remain unknown.
"""

import re
from . import catalog, ctl

MAX_BYTES = 65536
MAX_LINES = 1006
MAX_ROWS = 500
SGR = ("\x1b[0m", "\x1b[1;31;40m", "\x1b[1;32;40m", "\x1b[1;33;40m")
MEMBER = re.compile(
    r"      (Local/[0-9]{1,16}@[A-Za-z0-9_-]{1,64}/n)"
    r" \(ringinuse enabled\) \(Not in use\) has taken no calls yet"
    r" \(login was [0-9]{1,9} secs ago\)"
)
CALLER = re.compile(
    r"      ([0-9]{1,3})\. (Local/[A-Za-z0-9_-]{1,64}@[A-Za-z0-9_-]{1,64}-[0-9a-f]{8};[12])"
    r" \(wait: [0-9]{1,8}:[0-5][0-9], prio: -?[0-9]{1,9}\)"
)


def require(condition):
    if not condition:
        raise ctl.UnrecognisedOutput()


def parse(text, queue):
    require(catalog.valid_queue(queue))
    require(type(text) is str and len(text.encode()) <= MAX_BYTES)
    for code in SGR:
        text = text.replace(code, "")
    require(not any(ord(c) < 32 and c not in "\r\n" or ord(c) == 127 for c in text))
    lines = text.splitlines()
    require(len(lines) <= MAX_LINES)
    # Native listing ends in a blank line; do not normalize internal indentation.
    if lines and lines[-1] == "":
        lines.pop()
    require(len(lines) >= 3)
    match = re.fullmatch(
        re.escape(queue)
        + r" has ([0-9]{1,3}) calls \(max unlimited\) in 'ringall' strategy"
        r" \([0-9]{1,9}s holdtime, [0-9]{1,9}s talktime\), W:[0-9]{1,9}, C:[0-9]{1,9}, A:[0-9]{1,9},"
        r" SL:[0-9]{1,3}\.[0-9]%, SL2:[0-9]{1,3}\.[0-9]% within [0-9]{1,9}s",
        lines[0],
    )
    require(match is not None)
    expected = int(match[1])
    require(expected <= MAX_ROWS)
    index = 2
    members = set()
    if lines[1] == "   Members:":
        while index < len(lines) and lines[index] not in {
            "   No Callers",
            "   Callers: ",
        }:
            row = MEMBER.fullmatch(lines[index])
            require(row is not None and row[1] not in members)
            members.add(row[1])
            require(len(members) <= MAX_ROWS)
            index += 1
        require(bool(members))
    else:
        require(lines[1] == "   No Members")
    require(index < len(lines))
    if lines[index] == "   No Callers":
        require(expected == 0 and index == len(lines) - 1)
    else:
        require(lines[index] == "   Callers: " and expected > 0)
        callers = lines[index + 1 :]
        require(len(callers) == expected)
        identities = set()
        for position, line in enumerate(callers, 1):
            row = CALLER.fullmatch(line)
            require(
                row is not None and int(row[1]) == position and row[2] not in identities
            )
            identities.add(row[2])
    return {
        "observed_queues": 1,
        "queued_callers": expected,
        "observed_members": len(members),
        "inventory_complete": False,
    }
