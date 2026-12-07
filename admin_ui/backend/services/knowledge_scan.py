"""Observe Markdown file changes and maintain the local index outside the call path."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
import logging
import os
import sqlite3
import stat
from time import monotonic as _monotonic
from uuid import uuid4

from services import knowledge_identity, knowledge_writes as writes
from services.config_state import observe, snapshot
from services.config_writers import writer_lock
from services.revisions import RevisionStore
from src.knowledge import vault
from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split


_LOG = logging.getLogger(__name__)
FULL_HASH_SECONDS = 60 * 60


@dataclass(frozen=True)
class ScanResult:
    notes: int
    examined: int
    external_revisions: int
    rebuilt: bool


def _identity(path):
    try:
        info = path.lstat()
        return info.st_dev, info.st_ino
    except FileNotFoundError:
        return None


def _verify_vault(original, layout):
    generation = knowledge_identity.verify(layout)
    with writes._area("vault") as current:
        if not os.path.samestat(original, os.fstat(current)):
            raise OSError("The knowledge vault changed during the scan.")
    return generation


@contextmanager
def verified_directory():
    """Pin the admitted vault for a read and recheck its identity before disclosure."""
    layout = writes._layout()
    with writes._area("vault") as directory:
        original = os.fstat(directory)
        generation = _verify_vault(original, layout)
        yield directory
        if generation != _verify_vault(original, layout):
            raise OSError("Knowledge vault changed during the read.")


def available_folders(directory):
    return [vault.GENERAL, *(name for name, info in vault._entries(directory, strict=True)
                              if stat.S_ISDIR(info.st_mode) and name != vault.GENERAL)]


class VaultScanner:
    def __init__(self, store=None):
        self.store = store or RevisionStore()
        self.stamps = {}
        self.index_identity = None
        self.vault_generation = None
        self.last_full_at = None

    def _hash_snapshot(self, layout):
        # No note bodies leave the read phase. A concurrent save may make any
        # result stale; the writer phase only uses it to nominate a fresh read.
        hashes = {}
        empty = self.store.document_digest(writes.document_hash({}))
        with writes._area("vault") as directory:
            identity = os.fstat(directory)
            generation = _verify_vault(identity, layout)
            for path, version in vault.note_versions(directory).items():
                try:
                    note = vault.read_note(path, root_fd=directory)
                except (FileNotFoundError, vault.VaultNoteError, vault.VaultPathError):
                    hashes[path] = (version, None, empty)
                else:
                    doc = writes.note_document(self.store, note)
                    hashes[path] = (version, note.sha256, self.store.document_digest(writes.document_hash(doc)))
            if generation != _verify_vault(identity, layout):
                raise OSError("The knowledge vault changed during the hourly check.")
        return generation, hashes

    def run(self, *, full=False):
        store = self.store
        layout = writes._layout()
        now = _monotonic()
        hourly = (not full and self.last_full_at is not None and now - self.last_full_at >= FULL_HASH_SECONDS)
        snapshot = self._hash_snapshot(layout) if hourly else None
        with writer_lock(store), writes._area("vault") as directory:
            identity = os.fstat(directory)
            generation = _verify_vault(identity, layout)
            if snapshot is not None:
                if snapshot[0] != generation:
                    raise OSError("The knowledge vault changed before the hourly check could finish.")
                versions = vault.note_versions(directory)
                stamps = {p: v[:2] for p, v in versions.items()}
            else:
                stamps = {r.path: (r.size, r.mtime_ns) for r in vault.list_notes(root_fd=directory)}
            index_identity = _identity(layout.index)
            backend = FTSBackend(layout.index)
            rebuild = (full or self.last_full_at is None or index_identity is None
                       or index_identity != self.index_identity or generation != self.vault_generation)
            changed = {p for p in stamps if stamps[p] != self.stamps.get(p)}
            removed = self.stamps.keys() - stamps.keys()
            if snapshot is not None and not rebuild:
                try:
                    indexed = backend.indexed_notes()
                except sqlite3.DatabaseError:
                    # Reuse schema upgrade/rebuild behavior of a cold scan.
                    rebuild = True
                else:
                    _, tracked = store.knowledge_observation_targets()
                    hashes = snapshot[1]
                    for path, version in versions.items():
                        current = (version, indexed.get(path), tracked.get("knowledge:" + path))
                        if hashes.get(path) != current:
                            changed.add(path)
                    removed.update(indexed.keys() - stamps.keys())
                    empty = store.document_digest(writes.document_hash({}))
                    removed.update(target.removeprefix("knowledge:") for target, digest in tracked.items()
                                   if digest != empty and target.endswith(".md")
                                   and target.removeprefix("knowledge:") not in stamps and writes.valid_target(target))
            if rebuild:
                changed = set(stamps)
            examined = len(stamps) if hourly else len(changed)
            _verify_vault(identity, layout)
            if not (changed or removed or rebuild):
                if hourly:
                    self.last_full_at = now
                return ScanResult(len(stamps), examined, 0, False)

            docs = {p: {} for p in removed}

            def entries():
                for path in sorted(changed):
                    try:
                        note = vault.read_note(path, root_fd=directory)
                    except (vault.VaultNoteError, vault.VaultPathError):
                        # An invalid note supplies no searchable material. An I/O
                        # failure or a disappearing file aborts this pass for retry.
                        docs[path] = {}
                        continue
                    docs[path] = writes.note_document(store, note)
                    yield note, split(note)
                # A missing/replaced mount must roll back the whole index transaction.
                _verify_vault(identity, layout)

            if rebuild:
                backend.rebuild(entries())
            else:
                backend.update(entries(), remove=changed | removed)
            count = self._observe(docs, full=rebuild)
            self.stamps = stamps
            self.index_identity = _identity(layout.index)
            self.vault_generation = generation
            if rebuild or hourly:
                self.last_full_at = now
            return ScanResult(len(stamps), examined, count, rebuild)

    def _observe(self, docs, *, full):
        store = self.store
        scanned, tracked = store.knowledge_observation_targets()
        if full:
            for target in tracked:
                key = target.removeprefix("knowledge:")
                if key.endswith(".md") and writes.valid_target(target):
                    docs.setdefault(key, {})
        empty = store.document_digest(writes.document_hash({}))
        group = uuid4().hex
        seeds = []
        changes = []
        for path, doc in docs.items():
            target = "knowledge:" + path
            digest = writes.document_hash(doc)
            keyed = store.document_digest(digest)
            if target not in tracked:
                if not scanned:
                    seeds.append((target, keyed, snapshot(store, target, doc, ())))
                    continue
                seeds.append((target, empty, {}))
            if tracked.get(target, empty) != keyed:
                changes.append((target, doc, digest))
        if seeds:
            store.seed_knowledge_observations(seeds)
        revisions = []
        for target, doc, digest in sorted(changes):
            rev = observe(store, target, doc, digest, prepare=True, group_id=group,
                          summary="Knowledge changed outside AVA")
            if rev is not None:
                revisions.append(rev)
        if revisions:
            store.finish_many(revisions)
        if not scanned:
            store.seed_knowledge_observations((), complete=True)
        return len(revisions)


def reconcile(*, store=None):
    """Rebuild from canonical files, including notes changed while Admin was offline."""
    return VaultScanner(store).run(full=True)


@asynccontextmanager
async def scanner(*, interval=5, store=None):
    if interval <= 0:
        raise ValueError("The knowledge scan interval must be positive.")
    stop = asyncio.Event()
    worker = None

    async def run():
        nonlocal worker
        full = True
        while not stop.is_set():
            try:
                if worker is None:
                    worker = await asyncio.to_thread(VaultScanner, store)
                await asyncio.to_thread(worker.run, full=full)
                full = False
            except Exception:
                # Reopen state on retry if the mount or journal key was replaced.
                worker = None
                full = True
                _LOG.warning("Knowledge scan unavailable. The next pass will retry.")
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except asyncio.TimeoutError:
                pass

    task = asyncio.create_task(run())
    try:
        yield
    finally:
        stop.set()
        # A cancelled to_thread coroutine would leave its filesystem work running.
        await task
