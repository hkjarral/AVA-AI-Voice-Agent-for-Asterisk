"""Opt-in schema2/3 PJSIP display counts; identifiers never leave this parser.

NonQual is unqualified, not offline or proof of current reachability. A listed
contact (static or dynamic) cannot alone prove registration. Schema2 retains zero-channel layouts; schema3 additionally accepts the reviewed
one-channel Up endpoint body. Call-bearing rows are discarded, never projected.
"""

import ipaddress
import re
from . import ctl, catalog_inventory as legacy

NAME = legacy.NAME
URI = NAME + r"/sip:[A-Za-z0-9_.:@;=+\[\]-]{1,256}"


def require(value):
    if not value:
        raise ctl.UnrecognisedOutput()


def contact(line):
    row = re.fullmatch(
        r"Contact: +("
        + URI
        + r") +[a-fA-F0-9]{10} +(Avail|NonQual|Unavail) +(nan|\d{1,6}(?:\.\d{1,3})?)",
        line,
    )
    require(row is not None)
    require((row[2] in {"NonQual", "Unavail"}) == (row[3] == "nan"))
    return row[1], row[1].split("/", 1)[0], row[2]


def _contacts(lines):
    if lines == ["No objects found."]:
        rows = []
    else:
        require(len(lines) >= 3 and lines[:2] == [legacy.CONTACT_HEADER, "=" * 90])
        footer = re.fullmatch(r"Objects found: (\d{1,3})", lines[-1])
        require(footer is not None)
        rows = lines[2:-1]
        require(len(rows) == int(footer[1]) and len(rows) <= 500)
    seen = set()
    available = nonqualified = unavailable = 0
    for line in rows:
        uri, _, state = contact(line)
        require(uri not in seen)
        seen.add(uri)
        available += state == "Avail"
        nonqualified += state == "NonQual"
        unavailable += state == "Unavail"
    return {
        "schema_version": 2,
        "observed_contacts": len(rows),
        "available_contacts": available,
        "nonqualified_contacts": nonqualified,
        "unavailable_contacts": unavailable,
        "inventory_complete": True,
    }


def _transport(line):
    row = re.fullmatch(
        r"Transport: +" + NAME + r" +udp +0 +0 +([0-9.]{7,15}):(\d{1,5})", line
    )
    require(row is not None and 0 < int(row[2]) <= 65535)
    try:
        ipaddress.IPv4Address(row[1])
    except ipaddress.AddressValueError:
        raise ctl.UnrecognisedOutput() from None


def _endpoints(lines, *, active=False):
    empty = {
        "schema_version": 3 if active else 2,
        **({"in_use_endpoints": 0} if active else {}),
        "observed_endpoints": 0,
        "unavailable_endpoints": 0,
        "not_in_use_endpoints": 0,
        "active_channels": 0,
        "listed_contacts": 0,
        "available_contacts": 0,
        "nonqualified_contacts": 0,
        "unavailable_contacts": 0,
        "inventory_complete": True,
    }
    if lines == ["No objects found."]:
        return empty
    require(
        len(lines) > 10
        and lines[:9] == list(legacy.ENDPOINT_HEADERS)
        and lines[9] == "=" * 90
    )
    footer = re.fullmatch(r"Objects found: (\d{1,3})", lines[-1])
    if footer is None:
        # Preserve the exact physical-fixture layout, which declares no total.
        old = legacy.endpoints(lines)
        return {**empty, **old, "not_in_use_endpoints": 0}
    rows = lines[10:-1]
    index = 0
    seen = set()
    uris = set()
    unavailable = available = nonqualified = unavailable_contacts = in_use = 0
    while index < len(rows):
        endpoint = re.fullmatch(
            r"Endpoint: +("
            + NAME
            + r")(?:/"
            + NAME
            + (
                r")? +(Unavailable|Not in use|In use) +([01]) of inf"
                if active
                else r")? +(Unavailable|Not in use) +(0) of inf"
            ),
            rows[index],
        )
        require(endpoint is not None and endpoint[1] not in seen)
        identifier, state, channels = endpoint.groups()
        require(int(channels) == (1 if state == "In use" else 0))
        seen.add(identifier)
        require(len(seen) <= 500)
        index += 1
        if index < len(rows) and rows[index].startswith("InAuth:"):
            auth = re.fullmatch(r"InAuth: +" + NAME + r"/(" + NAME + r")", rows[index])
            require(auth is not None and auth[1] == identifier)
            index += 1
        require(index < len(rows))
        aor = re.fullmatch(r"Aor: +(" + NAME + r") +(\d{1,3})", rows[index])
        require(aor is not None and aor[1] == identifier and int(aor[2]) <= 500)
        index += 1
        count = 0
        statuses = set()
        while index < len(rows) and rows[index].startswith("Contact:"):
            uri, parent, status = contact(rows[index])
            require(parent == identifier and uri not in uris)
            uris.add(uri)
            require(len(uris) <= 500)
            count += 1
            available += status == "Avail"
            nonqualified += status == "NonQual"
            unavailable_contacts += status == "Unavail"
            statuses.add(status)
            index += 1
        # MaxContact limits dynamic registrations, not configured static contacts.
        # Static AORs legitimately report MaxContact0 with a listed contact.
        require(count <= 500)
        if state in {"Not in use", "In use"}:
            require(count > 0 and statuses <= {"Avail", "NonQual"})
        else:
            require(statuses <= {"Unavail"})
        require(index < len(rows))
        _transport(rows[index])
        index += 1
        if state == "In use":
            require(index + 1 < len(rows))
            # Validate and immediately discard call-bearing text. Only the
            # observed one-channel Up layout qualifies; no caller fields return.
            channel = re.fullmatch(
                r"Channel: PJSIP/"
                + re.escape(identifier)
                + r"-[0-9a-f]{8}/[A-Za-z][A-Za-z0-9_]{0,63}"
                + r" +Up +[0-9]{2}:[0-5][0-9]:[0-5][0-9]",
                rows[index],
            )
            require(channel is not None)
            require(
                re.fullmatch(
                    r'Exten: [A-Za-z0-9_*#.-]{1,80} +CLCID: "" <>',
                    rows[index + 1],
                ) is not None
            )
            index += 2
            in_use += 1
        unavailable += state == "Unavailable"
    require(len(seen) == int(footer[1]) and len(seen) > 0)
    return {
        **empty,
        "observed_endpoints": len(seen),
        "unavailable_endpoints": unavailable,
        "not_in_use_endpoints": len(seen) - unavailable - in_use,
        "active_channels": in_use,
        **({"in_use_endpoints": in_use} if active else {}),
        "listed_contacts": len(uris),
        "available_contacts": available,
        "nonqualified_contacts": nonqualified,
        "unavailable_contacts": unavailable_contacts,
    }


def parse(key, text, *, active=False):
    require(type(text) is str and len(text.encode()) <= 65536)
    require(not any(ord(c) < 32 and c not in "\r\n\t" for c in text))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if key == "contacts" and not active:
        return _contacts(lines)
    if key == "endpoints":
        return _endpoints(lines, active=active)
    raise ctl.UnrecognisedOutput()
