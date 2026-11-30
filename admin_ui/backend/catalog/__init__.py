"""Reviewed read resources for the AVA agent: typed adapters with explicit field classes.

An adapter calls the same service functions as its Admin route, with the freshly
resolved actor. It never runs FastAPI dependencies, a test client or loopback HTTP.
Every emitted path carries one class from CLASSES; unlisted paths are dropped.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from pathlib import Path

from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
CLASSES = ("business", "caller_pii", "secret", "drop")
POLICIES = ("cap:calls.read", "cap:calls.content", "cap:config.read")
AUDIENCES = ("direct", "call_content", "counts", "phone")
TOPICS = ("calls", "agents", "providers", "system", "home", "changes", "knowledge", "pbx", "proposals", "notices")
REDACTED = "[REDACTED]"


class Refused(Exception):
    """The adapter repeated a route guard (for example a human-session requirement)."""


@dataclass(frozen=True)
class Adapter:
    run: Callable[[object, BaseModel], Awaitable[BaseModel]]
    params: type[BaseModel]
    result: type[BaseModel]
    POLICY: str
    AUDIENCES: tuple[str, ...]
    FIELDS: dict[str, str]


def adapter(*, policy: str, audiences, params: type[BaseModel], result: type[BaseModel], fields: dict[str, str]):
    if policy not in POLICIES or not set(audiences) <= set(AUDIENCES) or not audiences:
        raise ValueError("Unknown catalog policy or audience")
    if not set(fields.values()) <= set(CLASSES):
        raise ValueError("Unknown field class")

    def wrap(run):
        return Adapter(run, params, result, policy, tuple(audiences), dict(fields))
    return wrap


def capability(policy: str) -> str:
    return policy.removeprefix("cap:")


def audience_of(principal) -> str:
    if getattr(principal, "kind", None) == "phone":
        return "phone"
    return getattr(principal, "audience", None) or "direct"


# ---- Paths. "a.b" is a key, "a[]" a list item, "a{}" a map value. ----

def schema_paths(schema: dict, defs: dict | None = None) -> set[str]:
    """Leaf paths of a JSON schema (Pydantic or OpenAPI), including nested arrays and maps."""
    defs = schema.get("$defs", {}) if defs is None else defs

    def walk(node, path, seen):
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            if name == "JsonValue" or name in seen or name not in defs:
                return {path}
            return walk(defs[name], path, seen | {name})
        choices = [c for key in ("anyOf", "oneOf", "allOf") for c in node.get(key, ()) if c.get("type") != "null"]
        if choices:
            return set().union(*(walk(c, path, seen) for c in choices))
        if node.get("properties"):
            return set().union(*(walk(v, _join(path, k), seen) for k, v in node["properties"].items()))
        extra = node.get("additionalProperties")
        if isinstance(extra, dict) and extra:
            return walk(extra, path + "{}", seen)
        if node.get("type") == "array":
            return walk(node.get("items") or {}, path + "[]", seen)
        return {path}

    return walk(schema, "", frozenset())


def _join(path, key):
    return f"{path}.{key}" if path else key


def path_tuple(path: str) -> tuple:
    """A representative key path for the shared redaction classifiers."""
    result = []
    for segment in path.split(".") if path else ():
        name = segment.rstrip("[]{}")
        markers = segment[len(name):]
        if name:
            result.append(name)
        result.extend(0 if markers[i:i + 2] == "[]" else "value" for i in range(0, len(markers), 2))
    return tuple(result)


def project(value, fields: dict[str, str]):
    """Keep only classified paths; mask secrets; report the classes that carried a value."""
    seen: set[str] = set()
    containers = {key[:i] for key in fields for i in range(len(key)) if key[i] in ".[{"}

    def visit(item, path):
        container = path == "" or path in containers
        if container and isinstance(item, list):
            return [v for v in (visit(child, path + "[]") for child in item) if v is not _DROP]
        if container and isinstance(item, dict):
            if path + "{}" in fields or path + "{}" in containers:
                pairs = ((key, visit(child, path + "{}")) for key, child in item.items())
            else:
                pairs = ((key, visit(child, _join(path, key))) for key, child in item.items())
            return {key: safe for key, safe in pairs if safe is not _DROP}
        cls = fields.get(path)
        if cls is None or cls == "drop":
            return _DROP  # Unclassified or dropped: fail closed.
        if item not in (None, "", [], {}):
            seen.add(cls)
        return REDACTED if cls == "secret" and item is not None else item

    projected = visit(value, "")
    return ({} if projected is _DROP else projected), seen


_DROP = object()


# ---- Manifest ----

@dataclass(frozen=True)
class Resource:
    name: str
    adapter: Adapter
    adapter_ref: str
    route: str
    policy: str
    audiences: tuple[str, ...]
    summary: str
    topic: str

    @property
    def capability(self):
        return capability(self.policy)


@lru_cache(maxsize=1)
def resources() -> dict[str, Resource]:
    import yaml

    document = yaml.safe_load((ROOT / "manifest.yaml").read_text(encoding="utf-8"))
    result = {}
    for entry in document["resources"]:
        if set(entry) != {"name", "adapter", "route", "policy", "audiences", "summary", "topic"}:
            raise ValueError(f"Manifest entry {entry.get('name')!r} has unexpected keys")
        module, _, attribute = entry["adapter"].partition(":")
        found = getattr(import_module(f"catalog.adapters.{module}"), attribute)
        if not isinstance(found, Adapter):
            raise TypeError(f"{entry['adapter']} is not a catalog adapter")
        if entry["policy"] != found.POLICY or tuple(entry["audiences"]) != found.AUDIENCES:
            raise ValueError(f"Manifest and adapter disagree for {entry['name']}")
        if entry["topic"] not in TOPICS or entry["name"] in result:
            raise ValueError(f"Bad topic or duplicate name: {entry['name']}")
        result[entry["name"]] = Resource(entry["name"], found, entry["adapter"], entry["route"], entry["policy"],
                                         tuple(entry["audiences"]), entry["summary"], entry["topic"])
    return dict(sorted(result.items()))


@lru_cache(maxsize=1)
def index() -> dict[str, dict]:
    """The generated, reviewed index. Serving requires it to match the manifest and adapters."""
    import json

    document = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    rows = {row["name"]: row for row in document["resources"]}
    current = resources()
    if rows.keys() != current.keys() or any(
            rows[name]["fields"] != dict(sorted(res.adapter.FIELDS.items())) or rows[name]["policy"] != res.policy
            or rows[name]["audiences"] != list(res.audiences) for name, res in current.items()):
        raise RuntimeError("catalog.json is stale; run scripts/generate_catalog.py")
    return rows
