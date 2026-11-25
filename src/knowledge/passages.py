"""Split accepted note bodies, keeping table cells with their column labels."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .vault import Note

MAX_SECTION_CHARS = 1200
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DELIMITER = re.compile(r":?-{3,}:?")
_PLACEHOLDER = re.compile(r"Unnamed: \d+(?:_level_\d+)?", re.I)


@dataclass(frozen=True, kw_only=True)
class Passage:
    note_path: str
    folder: str
    section: str
    text: str
    source_label: str
    effective: date | None
    ordinal: int
    warnings: tuple[str, ...] = ()


def _chunks(text: str):
    """Prefer paragraph, then word boundaries. Even a single long word makes progress."""
    paragraphs = re.split(r"\n[ \t]*\n", text.strip())
    current = ""
    for paragraph in paragraphs:
        if not paragraph:
            continue
        if current and len(current) + 2 + len(paragraph) <= MAX_SECTION_CHARS:
            current += "\n\n" + paragraph
            continue
        if current:
            yield current
        start = 0
        while len(paragraph) - start > MAX_SECTION_CHARS:
            end = start + MAX_SECTION_CHARS
            window = paragraph[start:end]
            cut = max(window.rfind(" "), window.rfind("\n"), window.rfind("\t"))
            if cut > 0:
                end = start + cut
            yield paragraph[start:end]
            start = end
            while start < len(paragraph) and paragraph[start].isspace():
                start += 1
        current = paragraph[start:]
    if current:
        yield current


def _cells(line: str) -> list[str]:
    cells = []
    part = []
    escaped = False
    for char in line.strip():
        if escaped:
            if char not in ("|", "\\"):
                part.append("\\")
            part.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(part).strip())
            part.clear()
        else:
            part.append(char)
    if escaped:
        part.append("\\")
    cells.append("".join(part).strip())
    if len(cells) > 1 and not cells[0]:
        cells = cells[1:]
    if len(cells) > 1 and not cells[-1]:
        cells.pop()
    return cells


def _table(lines: list[str]):
    rows = [_cells(line) for line in lines]
    headers = rows[0]
    if len(rows) < 2 or not all(_DELIMITER.fullmatch(x) for x in rows[1]):
        return None
    if not all(len(r) == len(headers) for r in rows):
        return None
    data = rows[2:]
    # Some converted documents contain a merged caption or blank row above
    # the labelled header. Keep the caption out of the data-column labels.
    warnings = ()
    if all(not h for h in headers) or (len(headers) > 1 and all(_PLACEHOLDER.fullmatch(h) for h in headers[1:])):
        if len(data) < 2 or not all(h and h[0].isalpha() and len(h) <= 80 for h in data[0]):
            return None
        headers, data = data[0], data[1:]
        warnings = ("table_header_inferred",)
    if not all(headers) or len(set(h.casefold() for h in headers)) != len(headers):
        return None
    return [("; ".join(f"{h}: {v}" for h, v in zip(headers, row)), warnings) for row in data]


def split(note: Note) -> list[Passage]:
    passages = []
    trail = []
    prose = []
    lines = note.body.splitlines()

    def emit(text, warnings=()):
        passages.append(Passage(note_path=note.path, folder=note.folder, section=" > ".join(h for _, h in trail),
                                text=text, source_label=note.source_label, effective=note.effective,
                                ordinal=len(passages), warnings=warnings))

    def flush():
        for text in _chunks("\n".join(prose)):
            emit(text)
        prose.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE.fullmatch(line)
        if fence:
            prose.append(line)
            i += 1
            marker = fence[1]
            while i < len(lines):
                line = lines[i]
                prose.append(line)
                i += 1
                close = _FENCE.fullmatch(line)
                if close and close[1][0] == marker[0] and len(close[1]) >= len(marker) and not close[2].strip():
                    break
            continue
        heading = _HEADING.fullmatch(line)
        if heading:
            depth = len(heading[1])
            title = re.sub(r"\s+#+\s*$", "", heading[2] or "").strip()
        elif line.strip() and i + 1 < len(lines) and re.fullmatch(r" {0,3}(?:=+|-+)[ \t]*", lines[i + 1]):
            depth = 1 if lines[i + 1].strip()[0] == "=" else 2
            title = line.strip()
            i += 1
        else:
            depth, title = 0, ""
        if depth:
            flush()
            while trail and trail[-1][0] >= depth:
                trail.pop()
            if title:
                trail.append((depth, title))
        elif "|" in line and (line.lstrip().startswith("|") or (i + 1 < len(lines) and "|" in lines[i + 1])):
            flush()
            start = i
            i += 1
            while i < len(lines) and "|" in lines[i] and not _HEADING.match(lines[i]) and not _FENCE.match(lines[i]):
                i += 1
            table = _table(lines[start:i])
            if table is None:
                for text in _chunks("\n".join(lines[start:i])):
                    emit(text, ("table_without_header",))
            else:
                for text, warnings in table:
                    emit(text, warnings)
            continue
        else:
            prose.append(line)
        i += 1
    flush()
    return passages
