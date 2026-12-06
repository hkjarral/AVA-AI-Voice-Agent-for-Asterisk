"""Public contract for synchronous knowledge backends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TYPE_CHECKING, runtime_checkable

from .passages import Passage
from .links import NoteLink

if TYPE_CHECKING:
    from .vault import Note


@dataclass(frozen=True, kw_only=True)
class Hit(Passage):
    score: float
    linked_from: str | None = None


@runtime_checkable
class KnowledgeBackend(Protocol):
    name: str

    def index_note(self, note: Note, passages: list[Passage]) -> None: ...
    def remove_note(self, note_path: str) -> None: ...
    def search(
        self, query: str, folders: list[str], limit: int | None
    ) -> list[Hit]: ...
    def linked_passages(self, query: str, folders: list[str], links: list[NoteLink]) -> dict[NoteLink, Hit]: ...
    def stats(self) -> dict[str, int]: ...
