"""Factories of installed knowledge backends. The in-memory fake is test-only."""

from .base import KnowledgeBackend
from .fts import FTSBackend

BACKENDS = {"fts": FTSBackend}


def get(name: str, **options) -> KnowledgeBackend:
    try:
        factory = BACKENDS[name]
    except KeyError:
        raise ValueError("Unknown knowledge backend") from None
    return factory(**options)
