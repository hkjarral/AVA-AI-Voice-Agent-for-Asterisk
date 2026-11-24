"""Choose the strongest passages, then apply the operator's source precedence."""
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import sqlite3
import stat
from typing import Literal

from src.knowledge import registry
from src.knowledge.base import Hit, KnowledgeBackend
from src.knowledge.links import links_in
from src.knowledge.vault import layout, validate_name


# Calibrated against the development vault and the E9 fixture, independently
# of the sealed release evaluation. The scorer lives in fts.py.
MATCH_THRESHOLD = 0.54
COMPANION_FLOOR = 0.38
MAX_PASSAGES = 5


@dataclass(frozen=True)
class Considered:
    hit: Hit
    passed: bool
    reason: Literal["selected", "linked", "result_limit", "below_threshold"]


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
    matched = bool(ranked and ranked[0].score >= MATCH_THRESHOLD)
    primary = [h for h in ranked if matched and h.score >= COMPANION_FLOOR][:count]
    references = [links_in(h, folders) if count > 1 else [] for h in primary]
    links = list(dict.fromkeys(link for group in references for link in group))
    try:
        linked = index.linked_passages(query, folders, links) if links else {}
    except (sqlite3.Error, OSError):
        return SearchResult("unavailable", reason="index_unavailable")

    selected = []
    by_key = {}

    def select(hit):
        key = hit.note_path, hit.ordinal
        if key not in by_key and len(selected) < count:
            selected.append(hit)
            by_key[key] = hit
            return True
        return False

    for pos, hit in enumerate(primary):
        if not select(hit) or len(selected) >= count:
            continue
        for link in references[pos]:
            companion = linked.get(link)
            if companion and companion.note_path != hit.note_path:
                select(replace(companion, linked_from=hit.source_label))
                break
    considered = []
    if include_considered:
        candidates = {(h.note_path, h.ordinal): h for h in ranked}
        candidates.update(by_key)
        for key, hit in sorted(candidates.items(), key=lambda item: (-item[1].score, item[0])):
            passed = matched and hit.score >= COMPANION_FLOOR
            if key in by_key:
                reason = "linked" if hit.linked_from is not None else "selected"
            else:
                reason = "result_limit" if passed else "below_threshold"
            considered.append(Considered(hit, passed, reason))

    selected.sort(key=lambda hit: (
        order.get(hit.folder, len(order)),
        -hit.effective.toordinal() if hit.effective else 0,
        -hit.score, hit.note_path, hit.ordinal,
    ))
    return SearchResult("ok" if selected else "no_match", tuple(selected), tuple(considered))
