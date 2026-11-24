"""Verify numeric routes against Asterisk's loaded internal dialplan."""
import re

from . import blocks, ctl

CONTEXT = 'from-internal-custom'
NUMBER = re.compile(r'[0-9]{1,16}')
PHONE_CONTEXT = 'ava-system-phone'
PHONE_SLOT = 'system:call_ava'
DESTINATION = r'(?:from-ai-agent-[A-Za-z0-9_-]{1,50}|' + PHONE_CONTEXT + r')'
ROUTE = re.compile(r'exten => ([0-9]{1,16}),1,Goto\((' + DESTINATION + r'),s,1\)')
_HEADER = re.compile(r"\[ (?:Included context|Context) '([A-Za-z0-9_-]{1,64})' created by '[^']+' \]")
_SUMMARY = re.compile(r'-= (\d+) extensions? \((\d+) priorit(?:y|ies)\) in (\d+) contexts?\. =-')


def routes(body):
    """Only the generated shared section can grant a managed numeric route."""
    found = {}
    in_section = False
    for index, line in enumerate(body.splitlines(), 1):
        if line.startswith('['):
            in_section = line == '[' + CONTEXT + ']'
        elif in_section and line:
            match = ROUTE.fullmatch(line)
            if not match or match[1] in found:
                raise ValueError('unverified_extension_section')
            found[match[1]] = (match[2], index)
    slots = [dest == PHONE_CONTEXT for dest, _ in found.values()]
    if len(set(slots)) != len(slots):
        raise ValueError('unverified_extension_section')
    return found


def phone_context(app):
    if not isinstance(app, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', app):
        raise ValueError('invalid_application')
    return f"[{PHONE_CONTEXT}]\nexten => s,1,Stasis({app},{PHONE_CONTEXT})\n same => n,Hangup()\n"


def without_phone_context(body, numeric_routes):
    """Validate the complete fixed phone handler before parsing the ordinary dialplan."""
    parts = re.split(r"(?m)(?=^\[)", body)
    header = "[" + PHONE_CONTEXT + "]"
    sections = [part for part in parts if part and part.splitlines()[0].strip() == header]
    routed = any(dest == PHONE_CONTEXT for dest, _ in numeric_routes.values())
    if not sections and not routed:
        return body
    app = re.search(r"Stasis\(([A-Za-z0-9_.-]{1,64}),", sections[0]) if len(sections) == 1 else None
    if not routed or not app or sections[0].rstrip("\n") != phone_context(app[1]).rstrip("\n"):
        raise ValueError("unverified_phone_context")
    return "".join(part for part in parts if part != sections[0])


def _reachable(rx):
    # Dynamic switches, timed includes and unrecognised output cannot prove a
    # free number. Traverse static includes only and bound the aggregate work.
    pending = [('from-internal', ())]
    visited = set()
    while pending:
        name, parents = pending.pop()
        if name in parents or len(parents) >= 32:
            return False
        if name in visited:
            continue
        if len(visited) >= 128:
            return False
        visited.add(name)
        raw = rx(ctl.Command.DIALPLAN_SHOW, name)
        lines = ctl._lines(raw)
        entries = ctl.parse_dialplan_context(raw)
        if entries is None:
            if name == 'from-internal' or lines[0] != f"There is no existence of '{name}' context":
                return False
            continue
        if not _SUMMARY.fullmatch(lines[-1]) or lines[0] != f"[ Context '{name}' created by 'pbx_config' ]":
            return False
        for line in entries:
            if line.startswith('Alt. Switch'):
                return False
            if line.startswith('Include'):
                match = re.fullmatch(r"Include\s*=>\s*'([A-Za-z0-9_-]{1,64})'\s*\[pbx_config\]", line)
                if not match:
                    return False
                pending.append((match[1], (*parents, name)))
    return CONTEXT in visited


def check(rx, number, current, filename):
    lines = ctl._lines(rx(ctl.Command.EXTENSION_SHOW, number))
    missing = f'There is no existence of {number}@from-internal extension'
    if lines in ([missing], [missing, f"Command 'dialplan show {number}@from-internal' failed."]):
        return {'result': 'free' if _reachable(rx) else 'unknown'}
    if len(lines) < 3 or not _HEADER.fullmatch(lines[0]) or not _SUMMARY.fullmatch(lines[-1]):
        return {'result': 'unknown'}
    span = blocks._span(current)
    header = _HEADER.fullmatch(lines[0])
    counts = _SUMMARY.fullmatch(lines[-1])
    if span and len(lines) == 3 and header[1] == CONTEXT and counts.groups() == ('1', '1', '1'):
        owned = routes(current[span.body_start:span.body_end].decode(errors='replace'))
        if number in owned:
            dest, index = owned[number]
            lineno = current[:span.body_start].count(b'\n') + index
            rule = re.escape(f'Goto({dest},s,1)')
            source = re.escape(f'{filename}:{lineno}')
            if re.fullmatch(r"'" + number + r"'\s*=>\s*1\.\s+" + rule + r'\s+\[' + source + r'\]', lines[1]):
                if _reachable(rx):
                    return {'result': 'managed', 'context': dest}
                return {'result': 'unknown'}
    return {'result': 'occupied'}
