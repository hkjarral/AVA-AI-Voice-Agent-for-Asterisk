"""Field-level revision diffs, structural redaction and conflict-checked application."""
import base64
from copy import deepcopy
from datetime import date, datetime
import math
import json
import re
from typing import Any, TypedDict
from urllib.parse import quote, unquote

from services.secret_keys import is_secret_env_value
from services.yaml_secrets import _AGENT_ROWS, _stored_paths, field_classification


class Change(TypedDict):
    path: str
    before: Any
    after: Any


MISSING = {"missing": True}
SECRET = {"secret": True}
_ABSENT = object()
_TOKEN = re.compile(r"(?:^|\.)([^.\[\]]+)|\[([0-9]+)\]")


class _Index(int):
    """Distinguish a list index from a numeric YAML mapping key."""


def _marker(value, name):
    return isinstance(value, dict) and len(value) == 1 and value.get(name) is True


def _map_key(key):
    if isinstance(key, str):
        return quote(key, safe="").replace(".", "%2E").replace("~", "%7E") or "%"
    return "~" + quote(json.dumps(_pack(key), allow_nan=False), safe="").replace(".", "%2E")


def _path(parts):
    out = []
    for key in parts:
        if isinstance(key, _Index):
            out.append(f"[{key}]")
        else:
            out.append(("." if out else "") + _map_key(key))
    return "".join(out)


def parse_path(path: str) -> tuple:
    """Read a canonical dotted revision path, rejecting ambiguous or malformed input."""
    if not isinstance(path, str) or not path:
        raise ValueError("Invalid revision path")
    parts = []
    end = 0
    for match in _TOKEN.finditer(path):
        if match.start() != end:
            raise ValueError("Invalid revision path")
        end = match.end()
        key, index = match.groups()
        if index is not None:
            parts.append(_Index(index))
        elif key.startswith("~"):
            value = _unpack(json.loads(unquote(key[1:])))
            if not isinstance(value, (int, float, bool, date, bytes, tuple, type(None))):
                raise ValueError("Invalid YAML mapping key")
            parts.append(value)
        else:
            parts.append("" if key == "%" else unquote(key, errors="strict"))
    if end != len(path) or not parts or isinstance(parts[0], _Index) or _path(parts) != path:
        raise ValueError("Invalid revision path")
    return tuple(parts)


def _pack(value):
    # JSON silently converts non-string mapping keys to strings. Use pairs for
    # those maps and for literal maps that already use this envelope name.
    if isinstance(value, dict):
        if set(value) in ({"$map"}, {"$yaml"}) or any(not isinstance(k, str) for k in value):
            return {"$map": sorted([[_pack(key), _pack(child)] for key, child in value.items()], key=lambda item: json.dumps(item[0], sort_keys=True))}
        return {key: _pack(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_pack(child) for child in value]
    if isinstance(value, (datetime, date)):
        return {"$yaml": [type(value).__name__, value.isoformat()]}
    if isinstance(value, float) and not math.isfinite(value):
        return {"$yaml": ["float", str(value)]}
    if isinstance(value, bytes):
        return {"$yaml": ["binary", base64.b64encode(value).decode("ascii")]}
    if isinstance(value, (set, tuple)):
        items = [_pack(item) for item in value]
        if isinstance(value, set):
            items.sort(key=lambda item: json.dumps(item, sort_keys=True))
        return {"$yaml": [type(value).__name__, items]}
    return value


def _unpack(value):
    if isinstance(value, dict):
        if set(value) == {"$map"}:
            return {_unpack(key): _unpack(child) for key, child in value['$map']}
        if set(value) == {"$yaml"}:
            kind, payload = value["$yaml"]
            if kind in {"tuple", "set"}:
                return (tuple if kind == "tuple" else set)(map(_unpack, payload))
            return {"date": date.fromisoformat, "datetime": datetime.fromisoformat,
                    "float": float, "binary": base64.b64decode}[kind](payload)
        return {key: _unpack(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_unpack(child) for child in value]
    return value


def _wire(value):
    if value is _ABSENT:
        return MISSING.copy()
    packed = _pack(value)
    if isinstance(packed, dict) and (_marker(packed, 'missing') or _marker(packed, 'secret') or set(packed) == {'literal'}):
        return {'literal': packed}
    return packed


def _read_wire(value):
    if _marker(value, 'missing'):
        return _ABSENT
    if _marker(value, 'secret'):
        raise ValueError('A secret-bearing revision cannot be applied')
    if isinstance(value, dict) and set(value) == {'literal'}:
        value = value['literal']
    return _unpack(value)


def _same(left, right):
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    if isinstance(left, float) and math.isnan(left):
        return math.isnan(right)
    return left == right


def flatten(obj: dict) -> dict[str, Any]:
    result = {}
    def visit(value, path):
        if isinstance(value, dict) and value:
            for key, child in value.items():
                visit(child, path + (key,))
        elif isinstance(value, list) and value:
            for i, child in enumerate(value):
                visit(child, path + (_Index(i),))
        elif path:
            result[_path(path)] = _wire(value)
    visit(obj, ())
    return result


def _difference(before, after, private, ancestors):
    changes = []
    def visit(left, right, path):
        if _same(left, right):
            return
        if path not in private:
            if isinstance(left, dict) and isinstance(right, dict):
                for key in left.keys() | right.keys():
                    visit(left.get(key, _ABSENT), right.get(key, _ABSENT), path + (key,))
                return
            # Arguments depend on neighboring flags. Keep their list together
            # so that independently validating the journal needs no secret input.
            if isinstance(left, list) and isinstance(right, list) and path[-1] not in ('args', 'command'):
                for i in range(max(len(left), len(right))):
                    visit(left[i] if i < len(left) else _ABSENT, right[i] if i < len(right) else _ABSENT,
                          path + (_Index(i),))
                return
        sensitive = path in private or path in ancestors
        def side(value):
            return SECRET.copy() if sensitive and value is not _ABSENT else _wire(value)
        changes.append(Change(path=_path(path), before=side(left), after=side(right)))
    visit(before, after, ())
    return sorted(changes, key=lambda c: c['path'])


def diff(before: dict, after: dict) -> list[Change]:
    """Return field changes. Use revision_changes when writing the journal."""
    return _difference(before, after, set(), set())


def _sensitive(document, target, secret_names):
    if target == 'env':
        return {(k,) for k, value in document.items() if is_secret_env_value(k, value, secret_names)}
    prefix = (_AGENT_ROWS, target) if target.startswith('agent:') else ()
    classified = {_AGENT_ROWS: {target: document}} if prefix else document
    whole, embedded = _stored_paths(classified)
    private = {path[len(prefix):] for path in (*whole, *embedded) if path[:len(prefix)] == prefix}
    # Editor placeholders may expose environment references, but the journal
    # still records a change to a named credential as secret-bearing.
    def referenced_fields(value, path):
        if path in private:
            return
        if field_classification(prefix + path) in ('credential', 'stored URL'):
            private.add(path)
        elif isinstance(value, dict):
            for key, child in value.items():
                referenced_fields(child, path + (key,))
        elif isinstance(value, list):
            for i, child in enumerate(value):
                referenced_fields(child, path + (_Index(i),))
    referenced_fields(document, ())
    return private


def revision_changes(before: dict, after: dict, *, target='yaml', secret_names=()) -> list[Change]:
    """Produce journal-ready changes using both complete documents for context."""
    private = _sensitive(before, target, secret_names) | _sensitive(after, target, secret_names)
    ancestors = {path[:i] for path in private for i in range(1, len(path))}
    return redact(_difference(before, after, private, ancestors), target=target, secret_names=secret_names)


def state_snapshot(document: dict, *, target: str, secret_names=(), secret_digest) -> dict:
    """Build the external-edit baseline without storing credentials or their child keys."""
    private = _sensitive(document, target, secret_names)
    ancestors = {path[:i] for path in private for i in range(1, len(path))}
    result = {}

    def visit(value, path):
        arguments = bool(path and path[-1] in ('args', 'command') and isinstance(value, list))
        if path in private or (arguments and path in ancestors):
            result[_path(path)] = {'secret_hmac': secret_digest(value)}
        elif isinstance(value, dict) and value:
            for key, child in value.items():
                visit(child, path + (key,))
        elif isinstance(value, list) and value and not arguments:
            for i, child in enumerate(value):
                visit(child, path + (_Index(i),))
        elif path:
            result[_path(path)] = _wire(value)

    visit(document, ())
    return result


def private_ancestor(parts, target):
    """A private mapping's descendant names are also part of its stored value."""
    if target == 'env':
        return None
    prefix = (_AGENT_ROWS, target) if target.startswith('agent:') else ()
    for i in range(1, len(parts)):
        if field_classification(prefix + parts[:i]) in ('credential', 'stored URL'):
            return _path(parts[:i])
    return None


def _private_value(parts, value, target, secret_names):
    if value is _ABSENT:
        return False
    if target == 'env':
        return is_secret_env_value(parts[0], value, secret_names)
    prefix = (_AGENT_ROWS, target) if target.startswith('agent:') else ()
    for i in range(1, len(parts)+1):
        if field_classification(prefix + parts[:i]) in ('credential', 'stored URL'):
            return True
        # An old, detached item-level argument cannot establish whether the
        # preceding flag held a credential. Canonical journals use the list.
        if isinstance(parts[i-1], _Index) and i >= 2 and parts[i-2] in ('args', 'command'):
            return True
    # Recreate only the structural context, independent of the size of an
    # index supplied by the caller. _stored_paths is also used by the editors.
    for key in reversed(parts):
        value = [value] if isinstance(key, _Index) else {key: value}
    return bool(_sensitive(value, target, secret_names))


def redact(changes: list[Change], *, target='yaml', secret_names=()) -> list[Change]:
    result = []
    for change in changes:
        parts = parse_path(change['path'])
        sides = (change['before'], change['after'])
        private = any(_marker(v, 'secret') or _private_value(parts, _read_wire(v), target, secret_names) for v in sides)
        values = [SECRET.copy() if private and not _marker(v, 'missing') else deepcopy(v) for v in sides]
        result.append(Change(path=change['path'], before=values[0], after=values[1]))
    return result


def invert(changes: list[Change]) -> list[Change]:
    return [Change(path=c['path'], before=deepcopy(c['after']), after=deepcopy(c['before'])) for c in changes]


def has_secret_change(changes: list[Change]) -> bool:
    return any(_marker(c[k], 'secret') for c in changes for k in ('before', 'after'))


def _at(document, parts):
    node = document
    for key in parts:
        if isinstance(key, _Index):
            if not isinstance(node, list) or key >= len(node):
                return _ABSENT
        elif not isinstance(node, dict) or key not in node:
            return _ABSENT
        node = node[key]
    return node


def get_path(document: dict, path: str):
    return _wire(_at(document, parse_path(path)))


def set_path(document: dict, path: str, value) -> None:
    parts = parse_path(path)
    parent, key = _at(document, parts[:-1]), parts[-1]
    decoded = _read_wire(value)
    if isinstance(key, _Index):
        if not isinstance(parent, list) or key > len(parent) or (key == len(parent) and decoded is _ABSENT):
            raise ValueError('List shape changed at revision path')
    elif not isinstance(parent, dict):
        raise ValueError('Parent changed at revision path')
    # YAML anchors can point multiple paths at the same mapping/list. Detach
    # the edited branch so a field update cannot mutate an unrelated alias.
    parent = document
    for part in parts[:-1]:
        detached = parent[part].copy()
        parent[part] = detached
        parent = detached
    if isinstance(key, _Index) and key == len(parent):
        parent.append(decoded)
    elif decoded is _ABSENT:
        if isinstance(parent, dict) and key not in parent:
            return
        del parent[key]
    else:
        parent[key] = decoded


def apply_changes(document: dict, changes: list[Change]) -> dict:
    if has_secret_change(changes):
        raise ValueError('A secret-bearing revision cannot be applied')
    edits = []
    paths = set()
    for change in changes:
        path = change['path']
        parts = parse_path(path)
        if parts in paths:
            raise ValueError('Duplicate revision path')
        paths.add(parts)
        if not _same(get_path(document, path), change['before']):
            raise ValueError(f'Conflicting revision at {path}')
        key = parts[-1]
        index = int(key) if isinstance(key, _Index) else 0
        deleting = _marker(change['after'], 'missing')
        edits.append((deleting, _path(parts[:-1]), -index if deleting else index, path, change['after']))
    if any(parts[:i] in paths for parts in paths for i in range(1, len(parts))):
        raise ValueError('Overlapping revision paths')
    result = deepcopy(document)
    for _, _, _, path, value in sorted(edits, key=lambda edit: edit[:4]):
        set_path(result, path, value)
    return result
