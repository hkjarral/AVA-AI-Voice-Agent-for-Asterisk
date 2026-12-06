"""Source-backed core counters only. Build identities and raw lines never leave."""

import re
from . import ctl

LIMITS = {
    "version": (512, 1),
    "uptime_seconds": (160, 2),
    "calls": (160, 2),
    "calls_uptime": (512, 3),
    "calls_uptime_seconds": (192, 3),
}


def parse(key, text):
    from .catalog import _duration, _number

    bound, lines = LIMITS[key]
    if (
        type(text) is not str
        or len(text.encode()) > bound
        or any(ord(c) < 32 and c not in "\r\n\t" or ord(c) == 127 for c in text)
    ):
        raise ctl.UnrecognisedOutput()
    if len(text.splitlines()) != lines:
        raise ctl.UnrecognisedOutput()
    text = text.strip("\r\n")
    if key == "version":
        match = re.fullmatch(
            r"Asterisk ([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-cert[0-9]{1,4})?)(?: built [^\r\n]+)?",
            text,
        )
        if not match:
            raise ctl.UnrecognisedOutput()
        return {"version": match[1]}
    if key == "uptime_seconds":
        match = re.fullmatch(
            r"System uptime: ([0-9]{1,16})\r?\nLast reload: ([0-9]{1,16})", text
        )
        if not match:
            raise ctl.UnrecognisedOutput()
        uptime, reload = map(int, match.groups())
        if not 0 <= reload <= uptime <= 2**53 - 1:
            raise ctl.UnrecognisedOutput()
        return {"uptime_seconds": uptime, "reload_seconds": reload}
    rows = text.splitlines()
    active = re.fullmatch(r"([0-9]{1,10}) active calls?", rows[0])
    capacity = re.fullmatch(
        r"([0-9]{1,10}) of ([0-9]{1,10}) max active calls? \( *([0-9]{1,12}\.[0-9]{2})% of capacity\)",
        rows[0],
    )
    processed = re.fullmatch(r"([0-9]{1,10}) calls? processed", rows[1])
    if not processed or (not active and not capacity):
        raise ctl.UnrecognisedOutput()
    count = _number((active or capacity)[1])
    limit = None
    if capacity:
        limit = _number(capacity[2])
        if limit == 0 or abs(float(capacity[3]) - 100 * count / limit) > 0.011:
            raise ctl.UnrecognisedOutput()
    result = {
        "active_calls": count,
        "calls_processed": _number(processed[1]),
        "max_active_calls": limit,
    }
    if key != "calls":
        match = re.fullmatch(
            (
                r"System uptime: ([0-9]{1,16})"
                if key == "calls_uptime_seconds"
                else r"System uptime: ([^\r\n]+)"
            ),
            rows[2],
        )
        if not match:
            raise ctl.UnrecognisedOutput()
        value = int(match[1]) if key == "calls_uptime_seconds" else _duration(match[1])
        if not 0 <= value <= 2**53 - 1:
            raise ctl.UnrecognisedOutput()
        result["uptime_seconds"] = value
    return result
