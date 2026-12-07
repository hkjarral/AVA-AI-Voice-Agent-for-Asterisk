"""Recorded Core `/tool` and `/action` answers, matched by (name, normalised arguments).

One JSON object per line:

    {"tool": "query_calls", "args": {"period": "today"}, "response": {"result": {...}, "sensitive": false}}
    {"tool": "system_health", "args": "*", "after": "service.restart", "response": {...}}
    {"action": "service.restart", "inputs": "*", "response": {"card": {"kind": "action", "ref_id": "a1", "state": "prepared"}}}

`args: "*"` matches any arguments. `match: subset` matches when the recorded arguments are a
subset of the call's. `after: <action>` applies only once that action has executed, and wins
over recordings without it. Normalisation drops null and empty values, sorts keys and collapses
whitespace, so argument order and spacing never decide a match.
"""

import json
from dataclasses import dataclass, field
from pathlib import Path


class RecordingError(ValueError):
    pass


def normalise(value):
    if isinstance(value, dict):
        out = {}
        for key in sorted(value):
            item = normalise(value[key])
            if item is None or item == "" or item == [] or item == {}:
                continue
            out[key] = item
        return out
    if isinstance(value, (list, tuple)):
        return [normalise(v) for v in value]
    if isinstance(value, str):
        return " ".join(value.split())
    return value


def _subset(small, big):
    if isinstance(small, dict) and isinstance(big, dict):
        return all(k in big and _subset(v, big[k]) for k, v in small.items())
    return small == big


@dataclass
class Recording:
    kind: str  # tool | action
    name: str
    args: object
    response: dict
    after: str | None = None
    match: str = "exact"
    source: str = ""

    def matches(self, name, args):
        if name != self.name:
            return False
        if self.args == "*":
            return True
        if self.match == "subset":
            return _subset(normalise(self.args), normalise(args))
        return normalise(self.args) == normalise(args)


@dataclass
class Recordings:
    items: list = field(default_factory=list)

    @classmethod
    def load(cls, paths):
        items = []
        for path in paths:
            for number, line in enumerate(Path(path).read_text().splitlines(), 1):
                if not line.strip():
                    continue
                where = f"{path}:{number}"
                try:
                    row = json.loads(line)
                except ValueError as exc:
                    raise RecordingError(f"{where}: {exc}") from None
                items.append(parse(row, where))
        return cls(items)

    def find(self, kind, name, args, executed=()):
        candidates = [r for r in self.items if r.kind == kind and r.matches(name, args)
                      and (r.after is None or r.after in executed)]
        candidates.sort(key=lambda r: r.after is None)  # `after` recordings first
        return candidates[0] if candidates else None


def parse(row, where="recording"):
    if not isinstance(row, dict):
        raise RecordingError(f"{where}: not an object")
    kind = "tool" if "tool" in row else "action" if "action" in row else None
    if kind is None or not isinstance(row[kind], str):
        raise RecordingError(f"{where}: needs a tool or action name")
    args = row.get("args" if kind == "tool" else "inputs", {})
    if args != "*" and not isinstance(args, dict):
        raise RecordingError(f"{where}: arguments must be an object or '*'")
    response = row.get("response")
    if not isinstance(response, dict) or not ({"result", "error", "card"} & set(response)):
        raise RecordingError(f"{where}: response needs result, card or error")
    if row.get("match", "exact") not in ("exact", "subset"):
        raise RecordingError(f"{where}: match must be exact or subset")
    return Recording(kind, row[kind], args, response, row.get("after"), row.get("match", "exact"), where)
