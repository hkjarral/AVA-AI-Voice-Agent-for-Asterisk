"""Bounded display identifiers for read-only operator screens."""
import re

from services.credential_spans import credential_spans

_IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")
_PHONE_LIKE = re.compile(r"(?:\d[.\-]*){7}")
_KEY_LIKE = re.compile(r"(?i)(?:^|[-_.])(?:sk|key|token|secret|password)[_.-]|^[a-f0-9]{32,}$")


def routing_id(value, fallback="unknown"):
    """A typed identifier may contain numeric groups. Reject prose and credential shapes."""
    if (not isinstance(value, str) or not _IDENTIFIER.fullmatch(value)
            or _KEY_LIKE.search(value) or credential_spans(value, template=True)):
        return fallback
    return value


def display_id(value, fallback="unknown"):
    if isinstance(value, str) and _PHONE_LIKE.search(value):
        return fallback
    return routing_id(value, fallback)


def call_reference(value):
    """Keep local UUIDs and Asterisk uniqueids routable, including the engine's own call ids,
    which are the caller channel's uniqueid followed by ':' and the 32-hex conversation id.
    Outbound channels can use a 32-hex uniqueid instead of Asterisk's numeric uniqueid."""
    if isinstance(value, str) and re.fullmatch(
            r"(?:[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}|[a-fA-F0-9]{32}:[a-fA-F0-9]{32}|\d{9,12}\.\d{1,12}(?::[a-fA-F0-9]{32})?)", value):
        return value
    return routing_id(value)


def viewer_target(value):
    """Project a revision target without exposing account IDs or operator prose."""
    kind, _, identifier = value.partition(":")
    target = kind if kind in {"yaml", "env", "agent", "user", "api_token"} else "configuration"
    if kind in {"agent", "yaml"} and identifier:
        target += ":" + display_id(identifier)
    return target
