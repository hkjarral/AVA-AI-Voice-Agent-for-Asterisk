"""Choose the strongest passages, then apply the operator's source precedence."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import stat
from typing import Literal

from src.knowledge import registry
from src.knowledge.base import Hit, KnowledgeBackend
from src.knowledge.vault import layout, validate_name


# Calibrated against the development vault and the E9 fixture, independently
# of the sealed release evaluation. The scorer lives in fts.py.
MATCH_THRESHOLD = 0.55
MAX_PASSAGES = 5


@dataclass(frozen=True)
class Considered:
    hit: Hit
    passed: bool
    reason: Literal["selected", "result_limit", "below_threshold"]


@dataclass(frozen=True)
class SearchResult:
    status: Literal["ok", "no_match", "unavailable"]
    passages: tuple[Hit, ...] = ()
    considered: tuple[Considered, ...] = ()
    reason: str | None = None


def _precedence(path: Path) -> dict[str, int]:
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return {}
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
                raise ValueError("Invalid folder order")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(info.st_size + 1)
            if len(raw) != info.st_size:
                raise ValueError("Folder order changed during read")
            names = json.loads(raw)
        finally:
            os.close(fd)
    finally:
        os.close(directory)
    if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
        raise ValueError("Invalid folder order")
    order = {validate_name(name): i for i, name in enumerate(names)}
    if len(order) != len(names):
        raise ValueError("Duplicate folder in precedence")
    return order


def search(query: str, folders: list[str], *, limit: int = MAX_PASSAGES,
           backend: KnowledgeBackend | None = None, folder_order_path: Path | None = None,
           include_considered: bool = True) -> SearchResult:
    """Pass the caller's folder grant into the index. Precedence only orders selected hits."""
    if not folders or not query.strip() or limit <= 0:
        return SearchResult("no_match")
    try:
        order = _precedence(folder_order_path if folder_order_path is not None else layout().folder_order)
    except (OSError, ValueError, RecursionError):
        return SearchResult("unavailable", reason="folder_order_unavailable")
    count = min(limit, MAX_PASSAGES)
    try:
        index = backend if backend is not None else registry.get("fts")
        hits = index.search(query, folders, limit=None if include_considered else count)
    except (sqlite3.Error, OSError):
        return SearchResult("unavailable", reason="index_unavailable")

    ranked = sorted(hits, key=lambda hit: (-hit.score, hit.note_path, hit.ordinal))
    selected = []
    considered = []
    for hit in ranked:
        passed = hit.score >= MATCH_THRESHOLD
        if not passed:
            reason = "below_threshold"
        elif len(selected) == count:
            reason = "result_limit"
        else:
            reason = "selected"
            selected.append(hit)
        if include_considered:
            considered.append(Considered(hit, passed, reason))

    selected.sort(key=lambda hit: (
        order.get(hit.folder, len(order)),
        -hit.effective.toordinal() if hit.effective else 0,
        -hit.score, hit.note_path, hit.ordinal,
    ))
    return SearchResult("ok" if selected else "no_match", tuple(selected), tuple(considered))
