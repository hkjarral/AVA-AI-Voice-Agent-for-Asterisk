"""Mask inline YAML credentials and resolve editor markers against their own path."""

from copy import copy
from io import StringIO
import re
from urllib.parse import quote

from ruamel.yaml import YAML

from services.secret_keys import is_secret_key


_PREFIX = "«secret:"
_MISSING = object()
_REFERENCE = re.compile(r"(?:Bearer |Basic )?\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[A-Za-z_][A-Za-z0-9_]*(?::[-=])?\})\Z")
# These schema fields identify credentials, destinations, or other resources.
_SELECTORS = {
    "api_key_file", "api_key_env", "api_key_ref", "password_env", "credentials_path",
    "key_file", "token_file", "bearer_token_env", "bearer_token_file",
    "destination_key", "live_agent_destination_key", "appointment_key",
}
_AUTH_HEADERS = {"authorization", "proxy_authorization", "cookie", "set_cookie"}


def _secret_field(path):
    if not path or not isinstance(path[-1], str):
        return False
    name = path[-1].lower().replace("-", "_")
    return name not in _SELECTORS and (is_secret_key(name) or name in _AUTH_HEADERS)


def _inline(value):
    return not (isinstance(value, str) and _REFERENCE.fullmatch(value))


def _name(path):
    # Encode separators in mapping keys so "a.b" cannot stand for two levels.
    parts = []
    for key in path:
        if isinstance(key, int):
            parts.append(f"[{key}]")
        else:
            parts.append(("." if parts else "") + quote(str(key), safe="").replace(".", "%2E"))
    return "".join(parts)


def _marker(path):
    return f"{_PREFIX}{_name(path)}»"


def _walk(value, visit, path=(), active=None):
    replacement = visit(path, value)
    if replacement is not _MISSING:
        return replacement
    if not isinstance(value, (dict, list)):
        return value
    if active is None:
        active = set()
    if id(value) in active:
        raise ValueError("Configuration contains a recursive YAML alias")
    active.add(id(value))
    try:
        result = value
        for key, child in (value.items() if isinstance(value, dict) else enumerate(value)):
            updated = _walk(child, visit, path + (key,), active)
            if updated is not child:
                if result is value:
                    result = copy(value)
                result[key] = updated
        return result
    finally:
        active.remove(id(value))


def _stored_paths(config):
    secrets = {}
    def collect(path, value):
        if path[:-1] in secrets or (_secret_field(path) and _inline(value)):
            secrets[path] = value
        return _MISSING
    _walk(config, collect)

    # A scalar or submapping introduced with a YAML anchor can have a second
    # name. Mask each occurrence at its own path, including a plain alias.
    aliased = {id(value) for value in secrets.values() if isinstance(value, (str, dict, list)) and value}
    def aliases(path, value):
        if id(value) in aliased:
            secrets[path] = value
        return _MISSING
    _walk(config, aliases)
    return secrets


def mask_config(config, *, raw=False):
    secrets = _stored_paths(config)
    def mask(path, value):
        if path not in secrets:
            return _MISSING
        return _marker(path) if raw else {"set": value is not None and value != ""}
    return _walk(config, mask)


def has_markers(value):
    if isinstance(value, str):
        return _PREFIX in value
    if isinstance(value, dict):
        return set(value) == {"set"} or any(has_markers(item) for item in value.values())
    if isinstance(value, list):
        return any(has_markers(item) for item in value)
    return False


def restore_config(edited, current):
    """A marker only identifies the existing credential at the same location."""
    secrets = _stored_paths(current)
    def restore(path, value):
        if isinstance(value, str) and _PREFIX in value:
            if value == _marker(path) and path in secrets:
                return secrets[path]
            raise ValueError(f"Invalid secret placeholder at {_name(path)}")
        if isinstance(value, dict) and set(value) == {"set"} and (_secret_field(path) or path in secrets):
            if type(value["set"]) is bool and path in secrets:
                return secrets[path]
            raise ValueError(f"No stored credential for the marker at {_name(path)}")
        return _MISSING
    return _walk(edited, restore)


def _yaml():
    editor = YAML(typ="rt")
    editor.preserve_quotes = True
    editor.width = 4096
    return editor


def _render(editor, value):
    stream = StringIO()
    editor.dump(value, stream)
    return stream.getvalue()


def mask_yaml_secrets(text: str) -> str:
    editor = _yaml()
    original = editor.load(text)
    masked = mask_config(original, raw=True)
    return text if masked == original else _render(editor, masked)


def restore_yaml_secrets(new_text: str, current_text: str) -> str:
    if new_text == mask_yaml_secrets(current_text):
        return current_text
    editor = _yaml()
    edited = editor.load(new_text)
    restored = restore_config(edited, editor.load(current_text))
    return new_text if edited == restored else _render(editor, restored)
