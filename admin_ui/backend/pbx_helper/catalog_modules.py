"""Bounded native module listings; names/descriptions never leave this helper."""

import re
from . import ctl

MODULE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,59}\.so")
HEADER = "Module                         Description                              Use Count  Status      Support Level"
ROW = re.compile(
    r"([A-Za-z][A-Za-z0-9_.-]{0,127}) +([\x20-\x7e]{1,40}?) +(\d{1,10}) +(Not Running|Running) +(core|extended|deprecated) *"
)


def valid_module(value):
    return type(value) is str and MODULE.fullmatch(value) is not None


def parse(text, module=None):
    if type(text) is not str or len(text.encode()) > 65536 or "\x00" in text:
        raise ctl.UnrecognisedOutput()
    if module is not None and not valid_module(module):
        raise ctl.UnrecognisedOutput()
    lines = text.strip("\r\n").splitlines()
    if not 2 <= len(lines) <= 502 or lines[0] != HEADER:
        raise ctl.UnrecognisedOutput()
    footer = re.fullmatch(r"(0|[1-9][0-9]{0,2}) modules loaded", lines[-1])
    if not footer or int(footer[1]) > 500 or int(footer[1]) != len(lines) - 2:
        raise ctl.UnrecognisedOutput()
    rows = []
    names = set()
    for line in lines[1:-1]:
        match = ROW.fullmatch(line)
        if not match or int(match[3]) > 2**31 - 1 or match[1] in names:
            raise ctl.UnrecognisedOutput()
        names.add(match[1])
        rows.append((match[1], int(match[3]), match[4]))
    if module is not None:
        # `like` is substring matching. Neither a partial hit nor several hits
        # identifies the exact requested module, even if one hit is exact.
        if not rows:
            return {"state": "not_loaded", "use_count": 0}
        if len(rows) != 1 or rows[0][0] != module:
            raise ctl.UnrecognisedOutput()
        return {
            "state": "running" if rows[0][2] == "Running" else "not_running",
            "use_count": rows[0][1],
        }
    return {
        "observed_modules": len(rows),
        "running_modules": sum(r[2] == "Running" for r in rows),
        "not_running_modules": sum(r[2] == "Not Running" for r in rows),
    }
