"""Counts from one native taskprocessor snapshot; never names or CPU health.

The only verified alerted-subsystem row shape is native zero. Positive alert
listings remain unknown, distinct from the task queues' current/historic data.
"""

import re
from . import ctl

KEYS = {"taskprocessors", "taskprocessor_alerts"}
MAX_NUMBER = 2**53 - 1
HEADER = "Processor                                                               Processed   In Queue  Max Depth  Low water High water Low time(us) High time(us)"
ALERT_LINES = ["", "Subsystem                         Alert Count", "", "0 subsystems"]
FIELDS = {
    "reported_taskprocessors",
    "queued_tasks",
    "nonempty_queues",
    "largest_current_queue",
    "historical_max_depth",
    "processed_tasks",
}


def require(value):
    if not value:
        raise ctl.UnrecognisedOutput()


def validate(key, data):
    require(type(data) is dict)
    if key == "taskprocessor_alerts":
        require(
            set(data) == {"reported_alerted_subsystems"}
            and type(data["reported_alerted_subsystems"]) is int
            and data["reported_alerted_subsystems"] == 0
        )
        return data
    require(key == "taskprocessors" and set(data) == FIELDS)
    require(all(type(v) is int and 0 <= v <= MAX_NUMBER for v in data.values()))
    require(
        1 <= data["reported_taskprocessors"] <= 500
        and data["nonempty_queues"] <= data["reported_taskprocessors"]
    )
    require(
        data["nonempty_queues"] <= data["queued_tasks"]
        and data["largest_current_queue"] <= data["queued_tasks"]
        and data["largest_current_queue"] <= data["historical_max_depth"]
    )
    require(
        (data["nonempty_queues"] == 0)
        == (data["queued_tasks"] == 0)
        == (data["largest_current_queue"] == 0)
    )
    require(
        data["queued_tasks"] <= data["nonempty_queues"] * data["largest_current_queue"]
    )
    return data


def parse(key, text):
    require(key in KEYS and type(text) is str)
    cap = 256 if key == "taskprocessor_alerts" else 131072
    require(
        len(text.encode()) <= cap
        and not any(ord(c) < 32 and c not in "\r\n" or ord(c) > 126 for c in text)
    )
    # Native control-socket output has a terminal blank line; -rx removes
    # one LF. Accept exactly that framing, without stripping arbitrary padding.
    if text.endswith("\n\n"):
        text = text[:-1]
    lines = text.splitlines()
    require(len(lines) <= 504 and all(len(line) <= 256 for line in lines))
    if key == "taskprocessor_alerts":
        require(lines == ALERT_LINES)
        return {"reported_alerted_subsystems": 0}
    require(5 <= len(lines) <= 504 and lines[:2] == ["", HEADER] and lines[-2] == "")
    total = re.fullmatch(r"([0-9]{1,3}) taskprocessors", lines[-1])
    rows = lines[2:-2]
    require(total is not None and 1 <= len(rows) <= 500 and len(rows) == int(total[1]))
    names = set()
    values = []
    for row in rows:
        fields = row.split()
        require(
            len(fields) == 8
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+-]{0,69}", fields[0])
            and fields[0] not in names
        )
        require(all(re.fullmatch(r"[0-9]{1,16}", n) for n in fields[1:]))
        nums = tuple(map(int, fields[1:]))
        require(all(n <= MAX_NUMBER for n in nums))
        require(row == f"{fields[0]:<70} " + " ".join(f"{n:10d}" for n in nums))
        processed, queued, maximum, low, high, _, _ = nums
        require(queued <= maximum and low <= high)
        names.add(fields[0])
        values.append(nums)
    return validate(
        key,
        {
            "reported_taskprocessors": len(rows),
            "queued_tasks": sum(v[1] for v in values),
            "nonempty_queues": sum(v[1] > 0 for v in values),
            "largest_current_queue": max(v[1] for v in values),
            "historical_max_depth": max(v[2] for v in values),
            "processed_tasks": sum(v[0] for v in values),
        },
    )
