"""Deterministic in-memory backend for contract tests and integrations."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from .base import Hit
from .fts import passage_words
from .terms import matched_terms, query_compounds, query_terms
from .passages import Passage

if TYPE_CHECKING:
    from .vault import Note


class FakeBackend:
    name = "fake"

    def __init__(self):
        self.aliases: dict[str, tuple[str, ...]] = {}
        self.notes: dict[str, list[Passage]] = {}

    def index_note(self, note: Note, passages: list[Passage]) -> None:
        self.notes[note.path] = list(passages)
        self.aliases[note.path] = getattr(note, "aliases", ())

    def remove_note(self, note_path: str) -> None:
        self.notes.pop(note_path, None)
        self.aliases.pop(note_path, None)

    def search(self, query: str, folders: list[str], limit: int | None) -> list[Hit]:
        terms = set(query_terms(query))
        compounds = query_compounds(query, terms)
        hits = []
        if not terms or not folders or (limit is not None and limit <= 0):
            return hits
        for passages in self.notes.values():
            for p in passages:
                if p.folder in folders:
                    matched = matched_terms(
                        set(passage_words(p, self.aliases[p.note_path])), terms, compounds
                    )
                    if matched:
                        hits.append(Hit(**asdict(p), score=len(matched) / len(terms)))
        return sorted(hits, key=lambda p: (-p.score, p.note_path, p.ordinal))[:limit]

    def linked_passages(self, query, folders, links):
        terms = set(query_terms(query))
        compounds = query_compounds(query, terms)
        result = {}
        for link in links:
            allowed = {
                p
                for p in link.candidates(folders)
                if self.notes.get(p) and self.notes[p][0].folder in folders
            }
            target = link.resolve(allowed)
            if target and terms:
                scored = [
                    Hit(
                        **asdict(p),
                        score=len(
                            matched_terms(
                                set(passage_words(p, self.aliases[p.note_path])), terms, compounds
                            )
                        )
                        / len(terms),
                    )
                    for p in self.notes[target]
                ]
                result[link] = max(scored, key=lambda h: (h.score, -h.ordinal))
        return result

    def stats(self) -> dict[str, int]:
        return {
            "notes": len(self.notes),
            "passages": sum(map(len, self.notes.values())),
        }
