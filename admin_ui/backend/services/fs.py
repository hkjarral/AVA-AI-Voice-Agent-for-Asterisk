from __future__ import annotations

from collections import defaultdict
import io
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional


def atomic_write_text(path: str, content: str, *, mode_from_existing: bool = True,
                      preserve_owner: bool = False) -> None:
    dir_path = os.path.dirname(path) or "."
    previous = os.stat(path) if mode_from_existing and os.path.exists(path) else None
    temporary = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=dir_path, delete=False, suffix=".tmp")
    temp_path = Path(temporary.name)
    try:
        with temporary as stream:
            stream.write(content)
            if previous is not None:
                if preserve_owner:
                    current = os.fstat(stream.fileno())
                    if (current.st_uid, current.st_gid) != (previous.st_uid, previous.st_gid):
                        os.fchown(stream.fileno(), previous.st_uid, previous.st_gid)
                os.fchmod(stream.fileno(), previous.st_mode)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def atomic_write_lines(path: str, lines: Iterable[str], *, mode_from_existing: bool = True) -> None:
    # Normalize to single string so we can force trailing newline.
    content = "".join(lines)
    if content and not content.endswith("\n"):
        content += "\n"
    atomic_write_text(path, content, mode_from_existing=mode_from_existing)


@dataclass(frozen=True)
class EnvUpdateResult:
    updated_keys: List[str]
    added_keys: List[str]
    removed_keys: List[str] = field(default_factory=list)

    @property
    def changed_keys(self):
        return sorted(self.updated_keys + self.added_keys + self.removed_keys)


# Internal distinction between a bare dotenv binding (KEY) and deleting it.
STANDALONE_ENV = object()


def _env_line(key, value, *, prequoted):
    if value is STANDALONE_ENV:
        return f"{key}\n"
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("Invalid environment setting value")
    already_quoted = len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]
    if prequoted and already_quoted and "\n" not in value and "\r" not in value:
        from dotenv.parser import parse_stream
        bindings = list(parse_stream(io.StringIO(f"{key}={value}\n")))
        if len(bindings) == 1 and bindings[0].key == key and not bindings[0].error:
            return f"{key}={value}\n"
    if not value and not prequoted:
        return f"{key}=\n"
    if not value or any(c.isspace() or c in "#\"'$`\\" for c in value):
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{key}={value}\n"


def edit_env_text(original, updates, *, header=None, prequoted=True):
    """Apply a patch to complete dotenv bindings and preserve unrelated text."""
    from dotenv.parser import parse_stream

    lines = []
    occurrences = defaultdict(list)
    values = {}
    for binding in parse_stream(io.StringIO(original)):
        if binding.key is not None:
            occurrences[binding.key].append(len(lines))
            values[binding.key] = binding.value
        lines.append(binding.original.string)
    replaced, added, removed = [], [], []
    additions = []
    for key, value in updates.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError("Invalid environment variable name")
        indices = occurrences.get(key, ())
        if value is None:
            if indices:
                for index in indices:
                    lines[index] = ""
                removed.append(key)
            continue
        line = _env_line(key, value, prequoted=prequoted)
        if not indices:
            additions.append(line)
            added.append(key)
            continue
        if len(indices) == 1 and values[key] == next(parse_stream(io.StringIO(line))).value:
            continue
        for index in indices[:-1]:
            lines[index] = ""
        lines[indices[-1]] = line
        replaced.append(key)

    text = "".join(lines)
    if additions:
        if text and not text.endswith("\n"):
            text += "\n"
        if header:
            if text and not text.endswith("\n\n"):
                text += "\n"
            text += f"# {header}\n"
        text += "".join(additions)
    return text, EnvUpdateResult(sorted(replaced), sorted(added), sorted(removed))


def upsert_env_vars(env_path: str, updates: Dict[str, str], *, header: Optional[str] = None) -> EnvUpdateResult:
    """Compatibility entry point for integrations using the filesystem service."""
    from services.env_writes import upsert_env_vars as tracked_upsert
    return tracked_upsert(env_path, updates, header=header)


def remove_env_vars(env_path: str, keys: Iterable[str]) -> None:
    from services.env_writes import upsert_env_vars as tracked_upsert
    tracked_upsert(env_path, {key: None for key in keys if key})
