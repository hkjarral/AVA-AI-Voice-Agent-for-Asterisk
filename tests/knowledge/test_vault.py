"""Knowledge notes are plain UTF-8 Markdown under one approved directory."""
import hashlib
import os
from datetime import date

import pytest

from src.knowledge import vault


@pytest.fixture
def notes(tmp_path):
    directory = tmp_path / "knowledge/vault"
    directory.mkdir(parents=True)
    return tmp_path, directory


def test_layout_is_read_only_until_the_writer_initialises_it(tmp_path):
    paths = vault.layout(data_dir=tmp_path)
    assert paths.vault == tmp_path / "knowledge/vault"
    assert paths.pending == tmp_path / "knowledge/pending"
    assert paths.history == tmp_path / "knowledge/history"
    assert paths.index == tmp_path / "knowledge/index.db"
    assert paths.folder_order == tmp_path / "knowledge/folders.json"
    assert vault.list_notes(data_dir=tmp_path) == []
    assert vault.safe_path("Menus/Lunch.md", data_dir=tmp_path) == paths.vault / "Menus/Lunch.md"
    assert not paths.vault.parent.exists()


def test_read_keeps_exact_front_matter_original_bytes_and_business_metadata(notes):
    data, root = notes
    (root / "Menus").mkdir()
    prefix = "---\r\nsource: Front desk\r\neffective: 2026-11-01\r\ntags: [seasonal, special] # preserve me\r\n---\r\n"
    text = prefix + "# Lunch\r\nThe menu changes each Monday.\r\n"
    (root / "Menus/Daily.md").write_bytes(text.encode("utf-8"))
    note = vault.read_note("Menus/Daily.md", data_dir=data)
    assert (note.path, note.folder, note.title, note.source_label, note.effective) == (
        "Menus/Daily.md", "Menus", "Daily", "Front desk", date(2026, 11, 1))
    assert note.front_matter == prefix and note.front_matter + note.body == text
    assert note.sha256 == hashlib.sha256(text.encode()).hexdigest()
    assert not note.warnings


@pytest.mark.parametrize("prefix", [
    "---\nsource: [\n---\n",
    "---\nsource: Open header\n",
    "---\n- a list\n---\n",
    "---\nsource: [multiple, labels]\n---\n",
    "---\neffective: 2026-02-31\n---\n",
    "---\neffective: 2026-02-01T00:00:00Z\n---\n",
])
def test_malformed_header_is_preserved_as_searchable_body(notes, prefix):
    data, root = notes
    text = prefix + "# Some information\n"
    (root / "Desk.md").write_text(text)
    note = vault.read_note("Desk.md", data_dir=data)
    assert (note.folder, note.title, note.source_label, note.effective) == ("General", "Desk", "Desk", None)
    assert note.front_matter == "" and note.body == text and note.warnings


@pytest.mark.parametrize("path", [
    "", ".", "..", "../Other.md", "/Other.md", "C:/Other.md", "A\\Other.md",
    "A/../Other.md", "A//Other.md", "A/./Other.md", "A/B/Other.md", "A/Other.md/",
    ".hidden.md", ".obsidian/Note.md", "A/.originals/Note.md", "A/.Note.md", "Other.txt",
    "Other?.md", "Line\nBreak.md", "A" * 81 + "/Note.md", "A" * 78 + ".md",
])
def test_only_safe_note_paths_are_accepted(notes, path):
    data, _ = notes
    with pytest.raises(vault.VaultPathError):
        vault.safe_path(path, data_dir=data)


def test_listing_is_sorted_shallow_and_excludes_non_notes_and_private_areas(notes):
    data, root = notes
    allowed = ["A - B/V1.0_2.md", "General info.md", "Z/Z.md"]
    for name in allowed + ["A - B/Deep/Secret.md", ".obsidian/index.md", "Z/.originals/file.md",
                           "Z/plain.txt", ".hidden.md", "Z/Invalid!.md"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Information")
    for area in ("history", "pending"):
        directory = root.parent / area
        directory.mkdir()
        (directory / "Private.md").write_text("Unaccepted")
    rows = vault.list_notes(data_dir=data)
    assert [r.path for r in rows] == allowed
    assert [r.folder for r in rows] == ["A - B", "General", "Z"]
    assert all(r.size == len("Information") and r.mtime_ns > 0 for r in rows)
    assert vault.read_note(allowed[0], data_dir=data).body == "Information"


def test_links_and_non_regular_files_are_refused_without_following(notes):
    data, root = notes
    outside = data / "outside"
    outside.mkdir()
    (outside / "Desk.md").write_text("Synthetic outside fixture")
    (root / "Desk.md").symlink_to(outside / "Desk.md")
    (root / "Folder").symlink_to(outside, target_is_directory=True)
    os.mkfifo(root / "Pipe.md")
    for path in ("Desk.md", "Folder/Desk.md", "Pipe.md"):
        with pytest.raises(vault.VaultPathError):
            vault.safe_path(path, data_dir=data)
        with pytest.raises(vault.VaultPathError):
            vault.read_note(path, data_dir=data)
    assert vault.list_notes(data_dir=data) == []


@pytest.mark.parametrize("part", ["knowledge", "vault"])
def test_symlinked_layout_component_is_refused(tmp_path, part):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "knowledge"
    if part == "vault":
        link.mkdir()
        link = link / "vault"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(vault.VaultPathError):
        vault.safe_path("Note.md", data_dir=tmp_path)


def test_exact_limits_and_invalid_utf8(notes):
    data, root = notes
    filename = "A" * 77 + ".md"
    (root / filename).write_bytes(b"a" * (512 * 1024))
    assert len(vault.read_note(filename, data_dir=data).body) == 512 * 1024
    (root / "Too large.md").write_bytes(b"x" * (512 * 1024 + 1))
    (root / "Binary.md").write_bytes(b"\xff")
    for name in ("Too large.md", "Binary.md"):
        with pytest.raises(vault.VaultNoteError):
            vault.read_note(name, data_dir=data)
    assert "Too large.md" not in [r.path for r in vault.list_notes(data_dir=data)]


def test_header_only_and_quoted_iso_date(notes):
    data, root = notes
    (root / "Hours.md").write_text('---\neffective: "2024-02-29"\n---\n')
    note = vault.read_note("Hours.md", data_dir=data)
    assert (note.source_label, note.effective, note.body, note.warnings) == ("Hours", date(2024, 2, 29), "", ())


def test_canonical_name_and_unknown_front_matter_survive_without_reformatting(notes):
    data, root = notes
    name = "Café.md"
    text = "---\nother: !custom [value, {key: value}]\nsource: Café\n---\nRésumé\n"
    (root / name).write_text(text)
    note = vault.read_note("Cafe\u0301.md", data_dir=data)
    assert note.path == name and note.source_label == "Café"
    assert note.front_matter + note.body == text and not note.warnings
    assert [entry.path for entry in vault.list_notes(data_dir=data)] == [name]


def test_unclosed_front_matter_without_linebreak_is_reported(notes):
    data, root = notes
    (root / "Empty.md").write_text("---")
    note = vault.read_note("Empty.md", data_dir=data)
    assert note.body == "---" and note.warnings


def test_default_layout_records_the_compose_path_without_reading_it():
    from pathlib import Path
    assert vault.layout().root == Path("/app/data/knowledge")


def test_aliases_are_bounded_lookup_metadata_and_not_spoken_body(tmp_path):
    from src.knowledge import vault

    data = tmp_path / "note.md"
    data.write_text(
        "---\nsource: Studio\naliases: [stitching jig, binding stand, stitching jig]\n---\nOnly the approved text."
    )
    with vault._directory(tmp_path) as root:
        n = vault.read_note("note.md", root_fd=root)
        assert (
            n.aliases == ("stitching jig", "binding stand") and n.body == "Only the approved text."
        )
        assert n.source_label == "Studio"
        data.write_text("---\naliases: [123]\n---\nKeep this body.")
        n = vault.read_note("note.md", root_fd=root)
        assert n.aliases == () and n.warnings and n.body == "Keep this body."


def test_duplicate_alias_metadata_warns_without_quoting_either_list(notes):
    data, root = notes
    (root / "Map.md").write_text("---\naliases: [first]\naliases: [second]\n---\nAnswer.")
    entry = vault.read_note("Map.md", data_dir=data)
    assert entry.aliases == () and entry.warnings and entry.body == "Answer."
