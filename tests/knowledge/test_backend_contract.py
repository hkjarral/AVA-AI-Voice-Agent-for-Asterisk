from datetime import date
from types import SimpleNamespace

import pytest

from src.knowledge.base import KnowledgeBackend
from src.knowledge.fake import FakeBackend
from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split
from src.knowledge import registry


def note(folder, title, body, digest="first"):
    return SimpleNamespace(
        path=f"{folder}/{title}.md",
        folder=folder,
        title=title,
        source_label=title,
        effective=date(2025, 3, 1),
        body=body,
        sha256=digest,
    )


@pytest.fixture(params=["fts", "fake"])
def backend(request, tmp_path):
    if request.param == "fts":
        return FTSBackend(tmp_path / "index.db")
    return FakeBackend()


def test_insert_search_replace_remove_and_metadata(backend):
    assert isinstance(backend, KnowledgeBackend)
    a = note("North", "Cafe", "# Delivery\nSaffron tea.\n\n## Fees\nShipping terms.")
    b = note("South", "Rates", "Saffron delivery.")
    for item in [a, b]:
        backend.index_note(item, split(item))
    hits = backend.search("saffron", ["North"], 5)
    assert [
        (
            h.note_path,
            h.folder,
            h.section,
            h.text,
            h.source_label,
            h.effective,
            h.ordinal,
        )
        for h in hits
    ] == [(a.path, "North", "Delivery", "Saffron tea.", "Cafe", a.effective, 0)]
    assert 0 < hits[0].score <= 1
    assert backend.search("saffron", [], 3) == []
    assert backend.search("no-such-word", ["North"], 5) == []
    replacement = note("North", "Cafe", "Clove tea.", digest="second")
    backend.index_note(replacement, split(replacement))
    backend.index_note(replacement, split(replacement))
    assert not backend.search("saffron", ["North"], 5)
    assert len(backend.search("clove", ["North"], None)) == 1
    backend.remove_note(replacement.path)
    backend.remove_note(replacement.path)
    assert backend.stats() == {"notes": 1, "passages": 1}


def test_scope_precedes_limit_and_ties_are_stable(backend):
    items = [
        note("Other", "Secret", "cabin cabin cabin"),
        note("Desk", "Z", "cabin"),
        note("Desk", "A", "cabin"),
    ]
    for n in items:
        backend.index_note(n, split(n))
    hits = backend.search("cabin", ["Desk"], 1)
    assert [h.note_path for h in hits] == ["Desk/A.md"]
    all_hits = backend.search("cabin", ["Desk"], None)
    assert len(all_hits) == 2 and all(h.folder == "Desk" for h in all_hits)


def test_registry_addition_is_explicit(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        registry.get("fake")
    monkeypatch.setitem(registry.BACKENDS, "fake", FakeBackend)
    assert isinstance(registry.get("fake"), FakeBackend)
    assert isinstance(registry.get("fts", path=tmp_path / "index.db"), FTSBackend)


def test_explicit_links_use_only_indexed_notes_inside_the_grant(backend):
    from src.knowledge.links import NoteLink

    desk = note("Desk", "Terms", "# Terms\nReturn within seven days.")
    private = note("Staff", "Terms", "# Internal\nReplacement rules.")
    empty = note("Desk", "Draft", "")
    for item in (desk, private, empty):
        backend.index_note(item, split(item))
    assert backend.stats() == {"notes": 3, "passages": 2}

    local = NoteLink("Desk/Terms.md", "Terms.md", True)
    restricted = NoteLink("Staff/Terms.md", "Terms.md", False)
    # An author-linked note can supply its first passage even without lexical overlap.
    partners = backend.linked_passages("opening hours", ["Desk"], [local, restricted])
    assert set(partners) == {local}
    assert (partners[local].note_path, partners[local].ordinal, partners[local].score) == (desk.path, 0, 0)
    assert backend.linked_passages("return", [], [local]) == {}
