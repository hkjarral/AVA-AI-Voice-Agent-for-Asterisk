"""Locate inline credentials in otherwise displayable configuration text."""

import math
import re
from collections import Counter

# These prefixes identify issued credentials independently of the setting name.
_KEY = re.compile(r"(?<![A-Za-z0-9])(?:sk-(?:proj-|ant-)?|xai-|gsk_|AIza|AKIA|gh[pousr]_|github_pat_|xox[baprs]-)[A-Za-z0-9_.-]{12,}")
_AUTH = re.compile(r"\b(?:Bearer|Basic)\s+([A-Za-z0-9._~+/=%-]+)", re.I)
_URL = re.compile(r"""\b(?:https?|wss?)://[^\s"'<>]+""", re.I)
_AUTHORITY = re.compile(r"^[^:]+://(?:(?P<userinfo>[^/@?#]+)@)?[^/?#]+")
_PATH_PART = re.compile(r"[^/]+")
_QUERY = re.compile(r"(?:^|[&;])[^=&;]*=([^&;]+)")
_REFERENCE = re.compile(r"(?:Bearer |Basic )?\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*(?::[-=])?\})\Z")
_TEMPLATE = re.compile(r"\$?\{[A-Za-z_][A-Za-z0-9_.:-]*\}\Z")


def is_reference(value):
    return isinstance(value, str) and bool(_REFERENCE.fullmatch(value))


def _url_spans(match):
    url = match.group()
    authority = _AUTHORITY.match(url)
    if not authority:
        return
    start = match.start()
    if authority.group("userinfo"):
        yield start + authority.start("userinfo"), start + authority.end("userinfo")
    tail = url[authority.end():].split("#", 1)[0]
    path, _, query = tail.partition("?")
    prev = ""
    offset = start + authority.end()
    for item in _PATH_PART.finditer(path):
        segment = item.group()
        # Webhook path components can be short and human-readable. Other
        # high-entropy identifiers often appear in unlabelled URL paths.
        opaque = False
        if len(segment) >= 20:
            entropy = -sum((n / len(segment)) * math.log2(n / len(segment)) for n in Counter(segment).values())
            opaque = entropy >= 3.4
        if (opaque or prev in ("webhook", "webhooks")) and not _TEMPLATE.fullmatch(segment):
            yield offset + item.start(), offset + item.end()
        prev = segment.lower()
    for param in _QUERY.finditer(query):
        if not _TEMPLATE.fullmatch(param.group(1)):
            yield offset + len(path) + 1 + param.start(1), offset + len(path) + 1 + param.end(1)


def credential_spans(value):
    """Return ordered, non-overlapping character ranges without altering text."""
    if not isinstance(value, str) or is_reference(value):
        return []
    found = [match.span() for match in _KEY.finditer(value)]
    found.extend(match.span(1) for match in _AUTH.finditer(value))
    for match in _URL.finditer(value):
        found.extend(_url_spans(match))
    merged = []
    for start, end in sorted(found):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
