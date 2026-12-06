"""Fixed full native application listing, exact selection, no help/output disclosure."""

import re
from . import ctl

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def valid_application(value):
    return type(value) is str and NAME.fullmatch(value) is not None


def parse(text, application=None):
    def require(ok):
        if not ok:
            raise ctl.UnrecognisedOutput()

    require(type(text) is str and len(text.encode()) <= 65536)
    require(not any(ord(c) < 32 and c not in "\n\r" for c in text))
    lines = text.splitlines()
    while lines and lines[-1] == "":
        lines.pop()
    require(
        2 <= len(lines) <= 502
        and lines[0] == "    -= Registered Asterisk Applications =-"
    )
    total = re.fullmatch(r"    -= ([0-9]{1,3}) Applications Registered =-", lines[-1])
    require(total is not None)
    names = set()
    for row in lines[1:-1]:
        match = re.fullmatch(r"( +)([A-Za-z][A-Za-z0-9_]{0,63}): ([ -~]{0,1024})", row)
        require(match is not None)
        name = match[2]
        require(match[1] + name == "  " + f"{name:>20}" and name not in names)
        require(not any(old.casefold() == name.casefold() for old in names))
        names.add(name)
    require(len(names) == int(total[1]) and len(names) <= 500)
    if application is None:
        return {"registered_applications": len(names), "inventory_complete": True}
    require(valid_application(application))
    require(
        application in names
        or not any(n.casefold() == application.casefold() for n in names)
    )
    return {"state": "registered" if application in names else "not_registered"}


def validate(key, data):
    if type(data) is not dict:
        raise ValueError()
    if key == "applications":
        if (
            set(data) != {"registered_applications", "inventory_complete"}
            or data["inventory_complete"] is not True
            or type(data["registered_applications"]) is not int
            or not 0 <= data["registered_applications"] <= 500
        ):
            raise ValueError()
    elif set(data) != {"state"} or data["state"] not in {
        "registered",
        "not_registered",
    }:
        raise ValueError()
    return data
