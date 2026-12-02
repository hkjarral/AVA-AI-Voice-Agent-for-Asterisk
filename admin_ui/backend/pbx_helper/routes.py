"""Match one number against FreePBX outbound routes from loaded dialplan output.

Only the route context, route name and the selected trunks' OUT_/OUTDISABLE_
values leave this module; other dialplan text and globals are never returned.
"""
import re

from . import ctl
from .extensions import _HEADER, _SUMMARY

_ROUTE_CONTEXT = re.compile(r"outrt-[0-9]{1,6}")
_CATCH_ALL = "bad-number"
_ROUTE_NAME = re.compile(r"(?:\d+\.\s+)?Set\(_ROUTENAME=([A-Za-z0-9_.-]{1,64})\)(?:\s+\[[^\]]+\])?")
_DIALOUT = re.compile(r"(?:\d+\.\s+)?Gosub\(macro-dialout-trunk,s,1\(([0-9]{1,6}),[^\r\n]*\)\)(?:\s+\[[^\]]+\])?")
_TRUNK = re.compile(r"[A-Za-z0-9]{1,16}(?:/[A-Za-z0-9_.-]{1,64})?")


def _routes(text, number):
    """Return (context, name, trunk ids), "custom", or None when no route matches."""
    lines = ctl._lines(text)
    missing = f"There is no existence of {number}@from-internal extension"
    if lines in ([missing], [missing, f"Command 'dialplan show {number}@from-internal' failed."]):
        return None
    if len(lines) < 2 or not _HEADER.fullmatch(lines[0]) or not _SUMMARY.fullmatch(lines[-1]):
        raise ctl.UnrecognisedOutput()
    context, name, trunks = None, None, []
    for line in lines[:-1]:
        header = _HEADER.fullmatch(line)
        if header:
            if context is not None:
                break
            if header[1] == _CATCH_ALL:
                continue
            if not _ROUTE_CONTEXT.fullmatch(header[1]):
                # Asterisk lists matches in include order: an earlier rule runs first.
                return "custom"
            context = header[1]
            continue
        if context is None:
            continue
        found = _ROUTE_NAME.fullmatch(line)
        if found:
            name = found[1]
            continue
        found = _DIALOUT.fullmatch(line)
        if found:
            trunks.append(found[1])
    if context is None:
        return None
    if not trunks:
        raise ctl.UnrecognisedOutput()
    return context, name, trunks


def _globals(text, ids):
    wanted = set(ids)
    names, disabled = {}, {}
    for line in ctl._lines(text):
        found = re.fullmatch(r"OUT_([0-9]{1,6})=(.*)", line)
        if found and found[1] in wanted:
            names[found[1]] = found[2]
            continue
        found = re.fullmatch(r"OUTDISABLE_([0-9]{1,6})=(.*)", line)
        if found and found[1] in wanted:
            disabled[found[1]] = found[2]
    result = []
    for trunk in ids:
        raw = names.get(trunk, "")
        if raw == "PJSIP":
            label = f"trunk {trunk} (PJSIP)"
        elif "/" in raw and _TRUNK.fullmatch(raw):
            label = raw
        else:
            label = f"trunk {trunk}"
        result.append({"id": trunk, "name": label, "disabled": disabled.get(trunk) == "on"})
    return result


def match(rx, number):
    found = _routes(rx(ctl.Command.EXTENSION_SHOW, number), number)
    if found is None or found == "custom":
        return {"matched": False, "custom": found == "custom", "context": None, "name": None, "trunks": []}
    context, name, ids = found
    return {"matched": True, "custom": False, "context": context, "name": name,
            "trunks": _globals(rx(ctl.Command.DIALPLAN_SHOW, "globals"), ids)}
