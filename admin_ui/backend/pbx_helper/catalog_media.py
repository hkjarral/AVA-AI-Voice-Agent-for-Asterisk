"""Native display counts, never codec/driver names, descriptions or raw rows.

Codecs have no native total/footer: their observed rows are not complete
inventory and never establish configured/usable media. Registered format and
channel-driver counts reconcile the native footer. Only zero-image layout is
recorded; positive image listings remain unknown.
"""

import re
from . import ctl

KEYS = {
    "codecs",
    "codecs_audio",
    "codecs_video",
    "codecs_image",
    "codecs_text",
    "channeltypes",
    "file_formats",
    "image_formats",
    "pjsip_version",
}
TYPES = ("audio", "video", "image", "text")
CODEC_HEADER = (
    "Disclaimer: this command is for informational purposes only.",
    "\tIt does not indicate anything about your configuration.",
    "      ID TYPE  NAME         FORMAT           DESCRIPTION",
    "-" * 96,
)
DRIVER_HEADER = (
    f'{"Type":<16} {"Description":<40} {"Devicestate":<13} {"Presencestate":<13} {"Indications":<13} {"Transfer":<13}',
    f'{"-------------":<16} {"-------------":<40} {"-------------":<13} {"-------------":<13} {"-------------":<13} {"-------------":<13}',
)
FILE_HEADER = (
    f'{"Format":<10} {"Name":<10} {"Extensions":<20}',
    f'{"------":<10} {"----":<10} {"----------":<20}',
)
IMAGE_LINES = [
    "      Name Extensions                                        Description     Format",
    "      ---- ----------                                        -----------     ------",
    "",
    "0 image formats registered.",
]


def require(ok):
    if not ok:
        raise ctl.UnrecognisedOutput()


def validate(key, data):
    require(type(data) is dict)
    if key == "pjsip_version":
        require(
            set(data) == {"pjproject_version"}
            and type(data["pjproject_version"]) is str
            and re.fullmatch(
                r"[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?", data["pjproject_version"]
            )
        )
    elif key.startswith("codecs"):
        require(
            set(data)
            == {
                "observed_codecs",
                "audio_codecs",
                "video_codecs",
                "image_codecs",
                "text_codecs",
                "inventory_complete",
            }
        )
        require(data["inventory_complete"] is False)
        for name in ("observed_codecs", *(kind + "_codecs" for kind in TYPES)):
            require(type(data[name]) is int and 0 <= data[name] <= 500)
        require(
            data["observed_codecs"] > 0
            and sum(data[k + "_codecs"] for k in TYPES) == data["observed_codecs"]
        )
        if key != "codecs":
            require(data[key[7:] + "_codecs"] == data["observed_codecs"])
    else:
        field = {
            "channeltypes": "registered_channeltypes",
            "file_formats": "registered_file_formats",
            "image_formats": "registered_image_formats",
        }[key]
        require(
            set(data) == {field, "inventory_complete"}
            and data["inventory_complete"] is True
        )
        require(
            type(data[field]) is int
            and (
                data[field] == 0 if key == "image_formats" else 1 <= data[field] <= 500
            )
        )
    return data


def parse(key, text):
    require(key in KEYS and type(text) is str and len(text.encode()) <= 65536)
    # Only the literal codec disclaimer contains a tab. Other control bytes,
    # ANSI, unusually long lines and unsolicited output fail closed.
    require(not any(ord(c) < 32 and c not in "\r\n\t" or ord(c) > 126 for c in text))
    lines = text.splitlines()
    require(len(lines) <= 505 and all(len(line) <= 512 for line in lines))
    if key == "pjsip_version":
        require(len(lines) == 1)
        match = re.fullmatch(
            r"PJPROJECT version currently running against: ([0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?)",
            lines[0],
        )
        require(match is not None)
        return validate(key, {"pjproject_version": match[1]})
    if key.startswith("codecs"):
        require(lines[:4] == list(CODEC_HEADER) and 5 <= len(lines) <= 504)
        counts = {kind + "_codecs": 0 for kind in TYPES}
        ids = set()
        formats = set()
        for line in lines[4:]:
            row = re.fullmatch(
                r" *([0-9]{1,7}) (audio|video|image|text) +([A-Za-z0-9_+-]{1,12}) +([A-Za-z0-9_+-]{1,16}) +\(([\x20-\x7e]{1,240})\)",
                line,
            )
            require(row is not None)
            number, kind, name, format, description = row.groups()
            number = int(number)
            require(number > 0 and number not in ids and format not in formats)
            require(
                line == f"{number:8d} {kind:<5} {name:<12} {format:<16} ({description})"
            )
            ids.add(number)
            formats.add(format)
            counts[kind + "_codecs"] += 1
        return validate(
            key, {"observed_codecs": len(ids), **counts, "inventory_complete": False}
        )
    if key == "image_formats":
        require(lines == IMAGE_LINES)
        return {"registered_image_formats": 0, "inventory_complete": True}
    header, footer, field = (
        (DRIVER_HEADER, "channel drivers", "registered_channeltypes")
        if key == "channeltypes"
        else (FILE_HEADER, "file formats", "registered_file_formats")
    )
    require(lines[:2] == list(header))
    if key == "channeltypes":
        require(len(lines) >= 5 and lines[-2] == "----------")
        rows = lines[2:-2]
    else:
        require(len(lines) >= 4)
        rows = lines[2:-1]
    total = re.fullmatch(r"([0-9]{1,3}) " + footer + r" registered\.", lines[-1])
    require(total is not None and int(total[1]) == len(rows) and 1 <= len(rows) <= 500)
    seen = set()
    for line in rows:
        if key == "channeltypes":
            require(len(line) == 113)
            name = line[:16].rstrip()
            description = line[17:57].rstrip()
            flags = [line[start : start + 13].rstrip() for start in (58, 72, 86, 100)]
            require(re.fullmatch(r"[A-Za-z0-9_-]{1,16}", name) and description)
            require(all(flag in {"yes", "no"} for flag in flags))
            require(
                line
                == f"{name:<16} {description:<40} "
                + " ".join(f"{flag:<13}" for flag in flags)
            )
        else:
            require(len(line) == 42)
            format = line[:10].rstrip()
            name = line[11:21].rstrip()
            extensions = line[22:].rstrip()
            require(
                re.fullmatch(r"[A-Za-z0-9_-]{1,10}", format)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,10}", name)
                and re.fullmatch(
                    r"[A-Za-z0-9_-]{1,20}(?:\|[A-Za-z0-9_-]{1,20})*", extensions
                )
            )
            require(line == f"{format:<10} {name:<10} {extensions:<20}")
        require(name not in seen)
        seen.add(name)
    return validate(key, {field: len(rows), "inventory_complete": True})
