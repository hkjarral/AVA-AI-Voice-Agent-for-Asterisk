"""Read-only access to the Markdown vault. Note identity and hashes refer to the on-disk file."""
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date
import errno
import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode


MAX_NOTE_BYTES = 512 * 1024
MAX_NAME = 80
GENERAL = "General"
_MALFORMED = ("Malformed front matter. The complete note is used as body text.",)


class VaultPathError(ValueError):
    """The supplied name is outside the supported vault layout."""


class VaultNoteError(ValueError):
    """The file cannot be read as a bounded UTF-8 Markdown note."""


@dataclass(frozen=True)
class Note:
    path: str
    folder: str
    title: str
    source_label: str
    effective: date | None
    body: str
    sha256: str
    front_matter: str = ""
    warnings: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class NoteRef:
    path: str
    folder: str
    title: str
    size: int
    mtime_ns: int


def validate_name(name: str) -> str:
    """Canonical visible filename component, shared by folder and note operations."""
    if not isinstance(name, str):
        raise VaultPathError("A name must be text.")
    name = unicodedata.normalize("NFC", name)
    if (not name.strip() or name.startswith(".") or len(name) > MAX_NAME
            or any(not (c.isalpha() or c.isdecimal() or c in " -_.") for c in name)):
        raise VaultPathError("Use a visible name of 1 to 80 letters, digits, spaces, dashes, underscores or dots.")
    return name


def _parts(rel: str) -> tuple[str, ...]:
    if not isinstance(rel, str):
        raise VaultPathError("Supply a vault-relative note path.")
    raw_parts = rel.split("/", 2)
    if len(raw_parts) > 2:
        raise VaultPathError("Use at most one note folder.")
    parts = tuple(validate_name(part) for part in raw_parts)
    if not parts[-1].endswith(".md") or not parts[-1][:-3].strip():
        raise VaultPathError("Use a Markdown file at the vault root or inside one folder.")
    return parts


def _parse(text: str, title: str):
    first, sep, remaining = text.partition("\n")
    if first.removeprefix("\ufeff").rstrip(" \t\r") != "---":
        return title, None, "", text, (), ()
    if not sep:
        return title, None, "", text, _MALFORMED, ()
    closing = re.search(r"^---[ \t]*\r?(?:\n|$)", remaining, re.MULTILINE)
    if closing:
        try:
            # Compose the YAML nodes without constructing arbitrary values, expanding
            # merge keys or serializing unknown metadata back through a YAML dumper.
            header = yaml.compose(remaining[:closing.start()], Loader=yaml.SafeLoader)
            if header is not None and not isinstance(header, MappingNode):
                raise ValueError
            source, effective = title, None
            aliases = ()
            warnings = ()
            seen = set()
            entries = header.value if header else ()
            for key, value in entries:
                if not isinstance(key, ScalarNode) or key.value not in (
                    "source",
                    "effective",
                    "aliases",
                ):
                    continue
                if key.value == "aliases" and key.value in seen:
                    aliases = ()
                    warnings = ("Use one aliases list per note.",)
                    continue
                if key.value in seen:
                    raise ValueError
                seen.add(key.value)
                if key.value == "aliases":
                    if (
                        isinstance(value, SequenceNode)
                        and value.tag == "tag:yaml.org,2002:seq"
                        and len(value.value) <= 32
                        and all(
                            isinstance(v, ScalarNode)
                            and v.tag == "tag:yaml.org,2002:str"
                            and 0 < len(v.value.strip()) <= 80
                            for v in value.value
                        )
                    ):
                        aliases = tuple(dict.fromkeys(v.value.strip() for v in value.value))
                    else:
                        warnings = (
                            "Aliases must be a list of up to 32 phrases of 1 to 80 characters.",
                        )
                    continue
                if not isinstance(value, ScalarNode):
                    raise ValueError
                if key.value == "source":
                    if value.tag != "tag:yaml.org,2002:str":
                        raise ValueError
                    source = value.value.strip() or title
                elif value.tag != "tag:yaml.org,2002:null":
                    if value.tag not in ("tag:yaml.org,2002:str", "tag:yaml.org,2002:timestamp"):
                        raise ValueError
                    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value.value):
                        raise ValueError
                    effective = date.fromisoformat(value.value)
            end = len(first) + 1 + closing.end()
            return source, effective, text[:end], text[end:], warnings, aliases
        except (ValueError, yaml.YAMLError, RecursionError):
            pass
    return title, None, "", text, _MALFORMED, ()


@dataclass(frozen=True)
class VaultLayout:
    root: Path

    @property
    def vault(self) -> Path:
        return self.root / "vault"

    @property
    def pending(self) -> Path:
        return self.root / "pending"

    @property
    def history(self) -> Path:
        return self.root / "history"

    @property
    def index(self) -> Path:
        return self.root / "index.db"

    @property
    def folder_order(self) -> Path:
        return self.root / "folders.json"


def layout(*, data_dir: Path | str | None = None) -> VaultLayout:
    """Return paths without creating files. Compose mounts the same /app/data in both containers."""
    directory = Path("/app/data") if data_dir is None else Path(data_dir).absolute()
    return VaultLayout(directory / "knowledge")


@contextmanager
def _directory(name, *, parent_fd=None):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise VaultPathError("A vault directory is a link or is not a directory.") from None
        raise
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _vault_fd(data_dir):
    root = layout(data_dir=data_dir).root
    with _directory(root.parent) as data, _directory(root.name, parent_fd=data) as knowledge:
        with _directory("vault", parent_fd=knowledge) as directory:
            yield directory


@contextmanager
def note_parent(rel: str, *, data_dir: Path | str | None = None, root_fd: int | None = None):
    """Hold verified directories for a race-safe leaf operation. Open the leaf with O_NOFOLLOW."""
    parts = _parts(rel)
    with (_vault_fd(data_dir) if root_fd is None else nullcontext(root_fd)) as root:
        if len(parts) == 2:
            with _directory(parts[0], parent_fd=root) as directory:
                yield directory, parts[1]
        else:
            yield root, parts[0]


def safe_path(rel: str, *, data_dir: Path | str | None = None) -> Path:
    """Validate an existing or proposed note path. Use note_parent for subsequent I/O."""
    parts = _parts(rel)
    try:
        with note_parent(rel, data_dir=data_dir) as (parent, filename):
            info = os.stat(filename, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise VaultPathError("A note must be a regular file.")
    except FileNotFoundError:
        pass
    return layout(data_dir=data_dir).vault.joinpath(*parts)


def current_note(rel: str, folder: str, *, data_dir=None) -> bool:
    """Confirm a selected indexed source still exists inside its granted folder."""
    try:
        with note_parent(rel, data_dir=data_dir) as (parent, name):
            expected_folder = rel.split("/", 1)[0] if "/" in rel else GENERAL
            return expected_folder == folder and stat.S_ISREG(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode)
    except (OSError, VaultPathError):
        return False


def read_note(rel: str, *, data_dir: Path | str | None = None, root_fd: int | None = None) -> Note:
    parts = _parts(rel)
    with note_parent(rel, data_dir=data_dir, root_fd=root_fd) as (parent, filename):
        if not stat.S_ISREG(os.stat(filename, dir_fd=parent, follow_symlinks=False).st_mode):
            raise VaultPathError("A note must be a regular file.")
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise VaultPathError("A note must not be a symbolic link.") from None
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise VaultPathError("A note must be a regular file.")
            if info.st_size > MAX_NOTE_BYTES:
                raise VaultNoteError("A knowledge note must be at most 512 KiB.")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(MAX_NOTE_BYTES + 1)
        finally:
            os.close(fd)
    if len(raw) > MAX_NOTE_BYTES:
        raise VaultNoteError("A knowledge note must be at most 512 KiB.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise VaultNoteError("A knowledge note must contain UTF-8 Markdown.") from None
    title = filename[:-3]
    source, effective, front_matter, body, warnings, aliases = _parse(text, title)
    return Note(
        "/".join(parts),
        parts[0] if len(parts) == 2 else GENERAL,
        title,
        source,
        effective,
        body,
        hashlib.sha256(raw).hexdigest(),
        front_matter,
        warnings,
        aliases,
    )


def _entries(directory, *, strict=False):
    """Return canonical names and metadata; never follow symlinks or open file bodies."""
    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                name = validate_name(entry.name)
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    if strict:
                        raise
                    continue
                if name != entry.name:
                    # Some filesystems return decomposed names for NFC paths. On a
                    # case-sensitive byte filesystem, do not alias a different file.
                    try:
                        canonical = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if not os.path.samestat(info, canonical):
                        continue
            except VaultPathError:
                continue
            yield name, info


def _note_ref(name, info, folder=None):
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_NOTE_BYTES:
        return None
    if not name.endswith(".md") or not name[:-3].strip():
        return None
    return NoteRef(f"{folder}/{name}" if folder else name, folder or GENERAL, name[:-3],
                   info.st_size, info.st_mtime_ns)


def _note_entries(root: int, *, strict=False):
    for name, info in _entries(root, strict=strict):
        if stat.S_ISDIR(info.st_mode):
            try:
                with _directory(name, parent_fd=root) as folder:
                    for child_name, child_info in _entries(folder, strict=strict):
                        note = _note_ref(child_name, child_info, name)
                        if note:
                            yield note, child_info
            except (FileNotFoundError, VaultPathError):
                if strict:
                    raise
                continue
        else:
            note = _note_ref(name, info)
            if note:
                yield note, info


def _list_notes_at(root: int, *, strict=False) -> list[NoteRef]:
    return sorted((ref for ref, _ in _note_entries(root, strict=strict)), key=lambda note: note.path)


def note_versions(root_fd: int) -> dict[str, tuple[int, int, int, int, int]]:
    """Private scan metadata, including replacements that preserve size and modification time."""
    return {ref.path: (ref.size, ref.mtime_ns, info.st_dev, info.st_ino, info.st_ctime_ns)
            for ref, info in _note_entries(root_fd, strict=True)}


def list_notes(*, data_dir: Path | str | None = None, root_fd: int | None = None) -> list[NoteRef]:
    if root_fd is not None:
        # A scanner owns this descriptor; errors must abort the index transaction.
        return _list_notes_at(root_fd, strict=True)
    try:
        with _vault_fd(data_dir) as root:
            return _list_notes_at(root)
    except FileNotFoundError:
        return []
