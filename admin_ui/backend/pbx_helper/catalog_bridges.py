"""Footerless native bridge rows only; identities never leave this parser."""

import re
from . import ctl

KEYS = {"bridges", "bridge_technologies"}
HEADER = "Bridge-ID                            Name                                 Chans Type            Technology      Duration"
TECH_HEADER = "Name                 Type                 Priority Suspended"
TECH = {
    "native_rtp": ("Native", 90),
    "simple_bridge": ("1to1Mix", 50),
    "holding_bridge": ("Holding", 50),
    "softmix": ("MultiMix", 10),
}


def require(value):
    if not value:
        raise ctl.UnrecognisedOutput()


def validate(key, data):
    require(type(data) is dict and data.get("inventory_complete") is False)
    fields = (
        {"observed_bridges", "observed_bridge_member_channels"}
        if key == "bridges"
        else {"observed_bridge_technologies", "observed_suspended_technologies"}
    )
    require(key in KEYS and set(data) == fields | {"inventory_complete"})
    require(all(type(data[k]) is int and 0 <= data[k] <= 500 for k in fields))
    if key == "bridges":
        require(data["observed_bridges"] == data["observed_bridge_member_channels"])
    else:
        require(
            1 <= data["observed_bridge_technologies"] <= 4
            and data["observed_suspended_technologies"] == 0
        )
    return data


def parse(key, text):
    require(key in KEYS and type(text) is str and len(text.encode()) <= 131072)
    require(all(32 <= ord(c) <= 126 or c == "\n" for c in text))
    # Socket adds two terminal LFs; -rx omits them in the native evidence.
    if text.endswith("\n\n"):
        text = text[:-2]
    elif text.endswith("\n"):
        text = text[:-1]
    lines = text.split("\n")
    require(len(lines) <= 501 and all(len(l) <= 256 for l in lines))
    require(lines[0] == (HEADER if key == "bridges" else TECH_HEADER))
    seen = set()
    for line in lines[1:]:
        f = line.split()
        if key == "bridges":
            require(
                len(f) == 6
                and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", f[0])
            )
            require(
                re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,35}", f[1])
                and f[2:5] == ["1", "base", "holding_bridge"]
            )
            require(re.fullmatch(r"[0-9]{2}:[0-5][0-9]:[0-5][0-9]", f[5]))
            require(
                line
                == f'{f[0]:<36} {f[1]:<36} {1:5d} {"base":<15} {"holding_bridge":<15} {f[5]}'
            )
        else:
            require(
                len(f) == 4
                and f[0] in TECH
                and (f[1], f[2]) == (TECH[f[0]][0], str(TECH[f[0]][1]))
                and f[3] == "No"
            )
            require(line == f"{f[0]:<20} {f[1]:<20} {int(f[2]):8d} No")
        require(f[0] not in seen)
        seen.add(f[0])
    n = len(seen)
    return validate(
        key,
        (
            {
                "observed_bridges": n,
                "observed_bridge_member_channels": n,
                "inventory_complete": False,
            }
            if key == "bridges"
            else {
                "observed_bridge_technologies": n,
                "observed_suspended_technologies": 0,
                "inventory_complete": False,
            }
        ),
    )
