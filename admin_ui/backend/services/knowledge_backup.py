"""Read a bounded selection of operator-owned documents into a confidential backup."""
import json
import os

from services import knowledge_identity as identity, knowledge_writes as writes
from src.knowledge import vault

MAX_NOTES = 5000
MAX_BYTES = 64 * 1024 * 1024
PREFIX = "knowledge/vault/"
ORDER = "knowledge/folders.json"


class KnowledgeBackupLimit(ValueError):
    pass


def _order(root):
    try:
        return writes._bytes_at(root, "folders.json")
    except FileNotFoundError:
        return b"[]"


def add_snapshot(archive):
    """Return the note count, or None for an installation without a knowledge vault."""
    location = writes._layout()
    # No knowledge configured on a direct/older installation. Once an anchor
    # exists, a missing mount is a failed backup, never a successful empty one.
    if not location.vault.exists() and not identity.anchor_path(location).exists():
        return None
    generation = identity.verify(location)
    with identity._knowledge(location) as root, vault._directory("vault", parent_fd=root) as directory:
        info = os.fstat(directory)
        with vault._directory(identity.anchor_path(location).parent) as private:
            anchor = identity._anchor(private)
            if (anchor != (b"ready", generation, info.st_dev, info.st_ino)
                    or identity._read(directory, identity._MARKER) != generation):
                raise identity.VaultIdentityError()
        refs = vault.list_notes(root_fd=directory)
        if len(refs) > MAX_NOTES:
            raise KnowledgeBackupLimit()
        order = _order(root)
        names = json.loads(order)
        if (not isinstance(names, list) or any(not isinstance(n,str) or vault.validate_name(n) != n for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("Invalid knowledge folder order.")
        size = len(order)
        if size + sum(ref.size for ref in refs) > MAX_BYTES:
            raise KnowledgeBackupLimit()
        count = 0
        for ref in refs:
            with vault.note_parent(ref.path, root_fd=directory) as (parent, name):
                raw = writes._bytes_at(parent, name)
            size += len(raw)
            if size > MAX_BYTES:
                raise KnowledgeBackupLimit()
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                continue
            archive.writestr(PREFIX + ref.path, raw)
            count += 1
        archive.writestr(ORDER, order)
        if (generation != identity.verify(location) or order != _order(root)
                or refs != vault.list_notes(root_fd=directory)):
            raise identity.VaultIdentityError()
        with identity._knowledge(location) as visible, vault._directory("vault", parent_fd=visible) as current:
            if not os.path.samestat(info, os.fstat(current)):
                raise identity.VaultIdentityError()
    return count
