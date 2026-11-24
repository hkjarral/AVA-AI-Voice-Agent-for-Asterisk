"""Public contract for synchronous knowledge backends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TYPE_CHECKING, runtime_checkable

from .passages import Passage

if TYPE_CHECKING:
    from .vault import Note


@dataclass(frozen=True, kw_only=True)
class Hit(Passage):
    score: float


@runtime_checkable
class KnowledgeBackend(Protocol):
    name: str

    def index_note(self, note: Note, passages: list[Passage]) -> None: ...
    def remove_note(self, note_path: str) -> None: ...
    def search(
        self, query: str, folders: list[str], limit: int | None
    ) -> list[Hit]: ...
    def stats(self) -> dict[str, int]: ...
