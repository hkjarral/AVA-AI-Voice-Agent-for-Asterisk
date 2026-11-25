"""Reviewed listing shapes, projected to non-identifying displayed-row counts.

Endpoint/queue recordings have no declared total. Their counts explicitly do
not establish complete PBX inventory. Unreviewed row variants fail closed.
"""

import re
from . import ctl

ENDPOINT_HEADERS = (
    "Endpoint:  <Endpoint/CID.....................................>  <State.....>  <Channels.>",
    "I/OAuth:  <AuthId/UserName...........................................................>",
    "Aor:  <Aor............................................>  <MaxContact>",
    "Contact:  <Aor/ContactUri..........................> <Hash....> <Status> <RTT(ms)..>",
    "Transport:  <TransportId........>  <Type>  <cos>  <tos>  <BindAddress..................>",
    "Identify:  <Identify/Endpoint.........................................................>",
    "Match:  <criteria.........................>",
    "Channel:  <ChannelId......................................>  <State.....>  <Time.....>",
    "Exten: <DialedExten...........>  CLCID: <ConnectedLineCID.......>",
)
CONTACT_HEADER = "Contact:  <Aor/ContactUri..............................> <Hash....> <Status> <RTT(ms)..>"
NAME = r"[A-Za-z0-9_.+-]{1,64}"
SGR = ("\x1b[0m", "\x1b[1;31;40m", "\x1b[1;32;40m", "\x1b[1;33;40m")


def _require(condition):
    if not condition:
        raise ctl.UnrecognisedOutput()


def endpoints(lines):
    _require(
        lines[:9] == list(ENDPOINT_HEADERS) and len(lines) > 10 and lines[9] == "=" * 90
    )
    rows = lines[10:]
    _require(len(rows) % 3 == 0 and 0 < len(rows) // 3 <= 500)
    seen = set()
    for offset in range(0, len(rows), 3):
        match = re.fullmatch(
            r"Endpoint: +(" + NAME + r")/(" + NAME + r") +Unavailable +0 of inf",
            rows[offset],
        )
        _require(match is not None)
        identifier = match[1]
        _require(identifier not in seen)
        seen.add(identifier)
        auth = re.fullmatch(
            r"InAuth: +(" + NAME + r")/(" + NAME + r")", rows[offset + 1]
        )
        aor = re.fullmatch(r"Aor: +(" + NAME + r") +(\d{1,3})", rows[offset + 2])
        _require(
            auth is not None
            and aor is not None
            and auth[2] == identifier
            and aor[1] == identifier
            and int(aor[2]) <= 500
        )
    return {
        "observed_endpoints": len(seen),
        "unavailable_endpoints": len(seen),
        "active_channels": 0,
        "inventory_complete": False,
    }


def contacts(lines):
    _require(len(lines) >= 3 and lines[:2] == [CONTACT_HEADER, "=" * 90])
    footer = re.fullmatch(r"Objects found: (\d{1,3})", lines[-1])
    _require(footer is not None)
    rows = lines[2:-1]
    _require(len(rows) == int(footer[1]) and len(rows) <= 500)
    seen = set()
    for row in rows:
        match = re.fullmatch(
            r"Contact: +("
            + NAME
            + r"/sip:[A-Za-z0-9_.:@;=+\[\]-]{1,256}) +[0-9a-fA-F]{10} +Avail +(\d{1,6}(?:\.\d{1,3})?)",
            row,
        )
        _require(match is not None and match[1] not in seen)
        seen.add(match[1])
    return {
        "observed_contacts": len(rows),
        "available_contacts": len(rows),
        "inventory_complete": True,
    }


def queues(lines):
    _require(bool(lines))
    seen = set()
    members = 0
    index = 0
    header = re.compile(
        r"("
        + NAME
        + r") has 0 calls \(max unlimited\) in 'ringall' strategy \(\d{1,9}s holdtime, \d{1,9}s talktime\), W:\d{1,9}, C:\d{1,9}, A:\d{1,9}, SL:\d{1,3}\.\d%, SL2:\d{1,3}\.\d% within \d{1,9}s"
    )
    member = re.compile(
        r"(?:"
        + NAME
        + r" ){1,3}\((Local/\d{1,6}@"
        + NAME
        + r"(?:/n)?) from hint:\d{1,6}@"
        + NAME
        + r"\) \(ringinuse enabled\) \((?:Busy|Unavailable)\) has taken no calls yet \(login was \d{1,9} secs ago\)"
    )
    while index < len(lines):
        match = header.fullmatch(lines[index])
        _require(match is not None and match[1] not in seen)
        seen.add(match[1])
        _require(len(seen) <= 500)
        index += 1
        _require(index < len(lines))
        if lines[index] == "No Members":
            index += 1
        else:
            _require(lines[index] == "Members:")
            index += 1
            before = members
            member_ids = set()
            while index < len(lines) and lines[index] != "No Callers":
                entry = member.fullmatch(lines[index])
                _require(entry is not None and entry[1] not in member_ids)
                member_ids.add(entry[1])
                members += 1
                _require(members <= 500)
                index += 1
            _require(members > before)
        _require(index < len(lines) and lines[index] == "No Callers")
        index += 1
    return {
        "observed_queues": len(seen),
        "queued_callers": 0,
        "observed_members": members,
        "inventory_complete": False,
    }


def parse(key, text):
    if type(text) is not str or len(text.encode()) > 65536:
        raise ctl.UnrecognisedOutput()
    if key == "queues":
        for code in SGR:
            text = text.replace(code, "")
    _require(not any(ord(char) < 32 and char not in "\r\n\t" for char in text))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return {"endpoints": endpoints, "contacts": contacts, "queues": queues}[key](lines)
