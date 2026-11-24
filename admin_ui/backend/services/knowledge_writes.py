"""Admin-only filesystem writer for knowledge notes. Revisions contain metadata, never prose."""
from contextlib import contextmanager, nullcontext
import errno
from functools import lru_cache
import tempfile
import ctypes
from dataclasses import dataclass
import hashlib
import json
import logging
import os
import stat
import sys
import time
from uuid import uuid4

from services.config_diff import apply_changes
from services.config_state import observe
from services.config_writers import ResourceWritePending, record_writes, writer_lock
from services.revisions import RevisionStore
from src.knowledge import vault
from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split


_layout = vault.layout
_ORDER = "@order"
_LIMIT = vault.MAX_NOTE_BYTES
_LOG = logging.getLogger(__name__)


class ChangedOnDisk(ValueError):
    code = "changed_on_disk"

    def __init__(self, current=None):
        super().__init__("The knowledge note changed on disk.")
        self.current_text = current.front_matter + current.body if current else None
        self.current_sha256 = current.sha256 if current else None


@dataclass(frozen=True)
class WriteResult:
    revision: int
    path: str
    sha256: str | None = None
    indexed: bool = True


def note_document(store, note):
    if note is None:
        return {}
    return {"path": note.path, "sha256": store.document_digest(note.sha256)}


def document_hash(document):
    raw = json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def valid_target(target):
    if not isinstance(target, str) or not target.startswith("knowledge:"):
        return False
    key = target.removeprefix("knowledge:")
    try:
        if key == _ORDER:
            return True
        if key.endswith("/"):
            return vault.validate_name(key[:-1]) + "/" == key
        return "/".join(vault._parts(key)) == key
    except vault.VaultPathError:
        return False


def _mkdir(parent, name, mode):
    try:
        os.mkdir(name, mode, dir_fd=parent)
    except FileExistsError:
        pass


class KnowledgeWriteUnavailable(ValueError):
    """A safe explanation for a writer refusal before any requested mutation."""


class ConditionalRenameUnavailable(KnowledgeWriteUnavailable):
    def __init__(self):
        super().__init__("The knowledge filesystem does not support conditional rename.")


def _require_data_mount(root):
    from src.knowledge import mount
    try:
        options = mount._mount_options(root.parent, mount.MOUNTINFO.read_text())
    except OSError:
        options = ()
    if "rw" not in options:
        raise KnowledgeWriteUnavailable("The writable knowledge data mount is unavailable.")


@lru_cache(maxsize=8)
def _supports_rename(path, device, inode):
    # Cache by directory identity so replacing a mount also invalidates its capability result.
    with tempfile.TemporaryDirectory(prefix=".probe-", dir=path) as scratch:
        with vault._directory(scratch) as fd:
            for name in ("first", "second"):
                os.close(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd))
            try:
                _rename_at(fd, "first", fd, "second", exchange=True)
                try:
                    _rename_at(fd, "first", fd, "second")
                except FileExistsError:
                    pass
                else:
                    return False
                _rename_at(fd, "first", fd, "moved")
            except OSError as exc:
                if exc.errno in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
                    return False
                raise
    return True


def _require_rename(path):
    with vault._directory(path) as fd:
        info = os.fstat(fd)
    if not _supports_rename(path, info.st_dev, info.st_ino):
        raise ConditionalRenameUnavailable()


@contextmanager
def _area(name=None, *, writable=False):
    location = _layout()
    root = location.root
    if writable:
        from services.knowledge_identity import verify
        _require_data_mount(root)
        verify(location)
        _require_rename(location.vault)
    with vault._directory(root.parent) as data, vault._directory(root.name, parent_fd=data) as knowledge:
        if name is None:
            yield knowledge
        else:
            with vault._directory(name, parent_fd=knowledge) as directory:
                yield directory


def ensure_layout():
    """Create fixed areas on a verified data mount, preserving any existing vault identity."""
    from services.knowledge_identity import initialize
    location = _layout()
    _require_data_mount(location.root)
    with vault._directory(location.root.parent) as data:
        _mkdir(data, location.root.name, 0o750)
        with vault._directory(location.root.name, parent_fd=data) as knowledge:
            initialize(location)
            _require_rename(location.vault)
            for name in ("history", "pending"):
                _mkdir(knowledge, name, 0o700)
                with vault._directory(name, parent_fd=knowledge):
                    pass


def _read_note(path):
    return vault.read_note(path, data_dir=_layout().root.parent)


def _optional_note(path):
    try:
        return _read_note(path)
    except FileNotFoundError:
        return None


def _bytes_at(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
            raise ValueError("Invalid knowledge file.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError("Knowledge file exceeds 512 KiB.")
        return raw
    finally:
        os.close(fd)


def _sync_published(directory):
    try:
        os.fsync(directory)
    except OSError as error:
        raise ResourceWritePending("Knowledge publication requires reconciliation.") from error


def _rename_at(srcfd, old, dstfd, new, *, exchange=False):
    """Atomically exchange entries or move without replacing a concurrent creation."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        move, flags = getattr(libc, "renameatx_np", None), 2 if exchange else 4
    elif sys.platform.startswith("linux"):
        move, flags = getattr(libc, "renameat2", None), 2 if exchange else 1
    else:
        move, flags = None, 0
    if move is None:
        raise OSError(errno.ENOSYS, "Atomic conditional rename is unavailable on this filesystem.")
    if move(srcfd, os.fsencode(old), dstfd, os.fsencode(new), flags) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _matches(directory, name, expected):
    try:
        return hashlib.sha256(_bytes_at(directory, name)).hexdigest() == expected
    except (OSError, ValueError):
        return False


def _publish(directory, name, raw, *, create, verify=None, expected=None, mode=0o600, note_path=None):
    from services import knowledge_recovery
    if note_path and not create:
        # The writer lock hides in-flight staging from recovery readers. If
        # interrupted after exchange, the exact note still owns the displaced entry.
        stage, copy_id = knowledge_recovery.staging_name(note_path)
    else:
        stage, copy_id = ".ava-" + uuid4().hex, None
    fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory)
    clean = True
    try:
        with os.fdopen(fd, "wb") as stream:
            staged_info = os.fstat(stream.fileno())
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if verify:
            verify()
        if create:
            os.link(stage, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        else:
            _rename_at(directory, stage, directory, name, exchange=True)
            if not _matches(directory, stage, expected):
                # The displaced entry belongs to the outside editor. Keep it
                # if a second edit prevents restoration of the original name.
                clean = False
                draft_digest = hashlib.sha256(raw).hexdigest()
                def still_our_draft(leaf):
                    try:
                        current = os.stat(leaf, dir_fd=directory, follow_symlinks=False)
                    except FileNotFoundError:
                        return False
                    return os.path.samestat(staged_info, current) and _matches(directory, leaf, draft_digest)
                if still_our_draft(name):
                    _rename_at(directory, stage, directory, name, exchange=True)
                    clean = still_our_draft(stage)
                if not clean and copy_id is not None:
                    _sync_published(directory)
                    try:
                        current = _optional_note(note_path)
                    except (OSError, ValueError):
                        current = None
                    conflict = ChangedOnDisk(current)
                    try:
                        copy, _ = knowledge_recovery._snapshot(directory, note_path, copy_id)
                        conflict.recovered_copies = [copy]
                    except FileNotFoundError:
                        conflict.recovered_copies = []
                    raise conflict
                if verify:
                    verify()
                raise ValueError("The knowledge item changed on disk.")
        _sync_published(directory)
    finally:
        if clean:
            os.unlink(stage, dir_fd=directory)


def _move_checked(srcfd, old, dstfd, new, expected, verify):
    verify()
    _rename_at(srcfd, old, dstfd, new)
    if not _matches(dstfd, new, expected):
        # No-replace also protects a new file independently created at old.
        try:
            _rename_at(dstfd, new, srcfd, old)
        finally:
            verify()
        raise ValueError("The knowledge item changed on disk.")
    _sync_published(srcfd)
    if dstfd != srcfd:
        _sync_published(dstfd)


def _delete_checked(directory, name, expected, verify):
    held = ".ava-" + uuid4().hex
    _move_checked(directory, name, directory, held, expected, verify)
    os.unlink(held, dir_fd=directory)
    _sync_published(directory)


def _bucket(path):
    return hashlib.sha256(path.encode()).hexdigest()


def _versions(directory):
    return sorted(name for name in os.listdir(directory) if len(name) == 56 and name.endswith(".md")
                  and name[:20].isdigit() and name[20] == "-" and
                  all(c in "0123456789abcdef" for c in name[21:-3]))


@contextmanager
def _remember(note):
    with _area("history", writable=True) as history:
        name = _bucket(note.path)
        _mkdir(history, name, 0o700)
        with vault._directory(name, parent_fd=history) as bucket:
            entry = f"{time.time_ns():020d}-{uuid4().hex}.md"
            _publish(bucket, entry, (note.front_matter + note.body).encode(), create=True)
            try:
                yield
            except ResourceWritePending:
                raise
            except Exception:
                os.unlink(entry, dir_fd=bucket)
                raise
            try:
                for expired in _versions(bucket)[:-20]:
                    os.unlink(expired, dir_fd=bucket)
            except OSError as error:
                raise ResourceWritePending("Knowledge history requires reconciliation.") from error


def _restore_bytes(store, path, fingerprint):
    with _area("history") as history, vault._directory(_bucket(path), parent_fd=history) as bucket:
        for version in reversed(_versions(bucket)):
            raw = _bytes_at(bucket, version)
            if store.document_digest(hashlib.sha256(raw).hexdigest()) == fingerprint:
                return raw
    raise ValueError("The earlier note version is unavailable.")


def _record(store, key, before, after, action, actor, summary, undo_of, *, before_at_target=None, upload_id=None):
    target = "knowledge:" + key
    old = before if before_at_target is None else before_at_target
    observe(store, target, old, document_hash(old))
    entries = [dict(target=target, before=before, after=after, base_hash=document_hash(old),
                    new_hash=document_hash(after), apply_plan={"steps":[]})]
    # Separate revision groups per attempt keep ordinary single-note undo semantics.
    group = f"knowledge-upload:{upload_id}:{uuid4().hex}" if upload_id else None
    return record_writes(store=store, entries=entries, persist=action, actor=actor, summary=summary,
                         undo_of=undo_of, group_id=group, require_history=True)[target]


def _assert_current(path, expected):
    current = _optional_note(path)
    if (current.sha256 if current else None) != expected:
        raise ChangedOnDisk(current)


def _note_write(src, dst, text, *, actor, expected, summary, undo_of=None, upload_id=None):
    if text is not None:
        if not isinstance(text, str):
            raise ValueError("A Markdown note requires text.")
        raw = text.encode("utf-8")
        if len(raw) > _LIMIT:
            raise vault.VaultNoteError("A knowledge note must be at most 512 KiB.")
    else:
        raw = None
    src = "/".join(vault._parts(src)) if src is not None else None
    dst = "/".join(vault._parts(dst)) if dst is not None else None
    store = RevisionStore()
    with writer_lock(store):
        with _area("vault", writable=True):
            pass
        data = _layout().root.parent
        old = _optional_note(src) if src else None
        if src and (not old or old.sha256 != expected):
            raise ChangedOnDisk(old)
        if dst and dst != src and _optional_note(dst):
            raise FileExistsError("A knowledge note already exists at that path.")
        if raw is None and dst:
            raw = (old.front_matter + old.body).encode()
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        before = note_document(store, old)
        after = {"path":dst, "sha256":store.document_digest(digest)} if dst else {}
        key = dst or src
        moving = bool(src and dst and src != dst)
        if moving:
            observe(store, "knowledge:" + src, before, document_hash(before))

        def persist():
            with _remember(old) if old and not moving else nullcontext():
                check = lambda: _assert_current(src, expected)
                if moving:
                    with vault.note_parent(src, data_dir=data) as (sdir, sname), vault.note_parent(dst, data_dir=data) as (ddir, dname):
                        _move_checked(sdir, sname, ddir, dname, expected, check)
                elif dst:
                    with vault.note_parent(dst, data_dir=data) as (parent, name):
                        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode & 0o777 if src else 0o640
                        _publish(parent, name, raw, create=not src, verify=check if src else None,
                                 expected=expected, mode=mode, note_path=dst)
                else:
                    with vault.note_parent(src, data_dir=data) as (parent, name):
                        _delete_checked(parent, name, expected, check)

        rev = _record(store, key, before, after, persist, actor, summary, undo_of,
                      before_at_target={} if moving else None, upload_id=upload_id)
        if moving:
            store.advance_schema_baseline("knowledge:" + src, store.document_digest(document_hash(before)),
                                          store.document_digest(document_hash({})), {})
        try:
            entry = _read_note(dst) if dst else None
            FTSBackend(_layout().index).update([(entry, split(entry))] if entry else [],
                                               remove=[src] if src and src != dst else [])
            indexed = True
        except Exception:
            _LOG.warning("Knowledge note committed; the search index requires reconciliation.")
            indexed = False
        return WriteResult(rev, key, digest, indexed)


def create_note(path, text, *, actor, upload_id=None):
    if not isinstance(text, str):
        raise ValueError("A Markdown note requires text.")
    return _note_write(None, path, text, actor=actor, expected=None, summary="Knowledge note created", upload_id=upload_id)


def save_note(path, text, *, expected_sha256, actor):
    if not isinstance(text, str):
        raise ValueError("A Markdown note requires text.")
    return _note_write(path, path, text, actor=actor, expected=expected_sha256, summary="Knowledge note saved")


def delete_note(path, *, expected_sha256, actor):
    return _note_write(path, None, None, actor=actor, expected=expected_sha256, summary="Knowledge note deleted")


def rename_note(path, new_path, *, expected_sha256, actor):
    return _note_write(path, new_path, None, actor=actor, expected=expected_sha256, summary="Knowledge note renamed")


def _folder_doc(name):
    try:
        with _area("vault") as root, vault._directory(name, parent_fd=root):
            return {"folder": name}
    except FileNotFoundError:
        return {}


def _folder(name, create, *, actor, summary, undo_of=None):
    name = vault.validate_name(name)
    store = RevisionStore()
    with writer_lock(store), _area("vault", writable=True) as root:
        before = _folder_doc(name)
        if create == bool(before):
            raise ValueError("The folder already exists." if create else "The folder is missing.")
        after = {"folder":name} if create else {}
        def persist():
            if create:
                os.mkdir(name, 0o750, dir_fd=root)
            else:
                with vault._directory(name, parent_fd=root) as directory:
                    if os.listdir(directory):
                        raise ValueError("Only an empty knowledge folder can be removed.")
                os.rmdir(name, dir_fd=root)
            _sync_published(root)
        rev = _record(store, name + "/", before, after, persist, actor, summary, undo_of)
        return WriteResult(rev, name + "/")


def create_folder(name, *, actor):
    return _folder(name, True, actor=actor, summary="Knowledge folder created")


def delete_folder(name, *, actor):
    return _folder(name, False, actor=actor, summary="Knowledge folder deleted")


def _order_doc():
    try:
        with _area() as knowledge:
            value = json.loads(_bytes_at(knowledge, "folders.json"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, list) or any(vault.validate_name(x) != x for x in value) or len(set(value)) != len(value):
        raise ValueError("Invalid knowledge folder order.")
    return {"order":value}


def folder_order():
    return _order_doc().get("order", [])


def _order(desired, *, actor, summary, undo_of=None):
    store = RevisionStore()
    with writer_lock(store), _area(writable=True) as knowledge:
        before = _order_doc()
        expected = hashlib.sha256(_bytes_at(knowledge, "folders.json")).hexdigest() if before else None
        def check():
            if _order_doc() != before:
                raise ValueError("The knowledge folder order changed on disk.")
        def persist():
            if desired:
                raw = json.dumps(desired["order"], ensure_ascii=False).encode() + b"\n"
                if len(raw) > _LIMIT:
                    raise ValueError("The folder order is too large.")
                _publish(knowledge, "folders.json", raw, create=not before, verify=check, expected=expected, mode=0o640)
            else:
                _delete_checked(knowledge, "folders.json", expected, check)
        rev = _record(store, _ORDER, before, desired, persist, actor, summary, undo_of)
        return WriteResult(rev, _ORDER)


def set_folder_order(folders, *, actor):
    if not isinstance(folders, list):
        raise ValueError("Folder order must be a list of names.")
    names = [vault.validate_name(name) for name in folders]
    if len(set(names)) != len(names):
        raise ValueError("Each folder can appear only once.")
    with writer_lock(RevisionStore()):
        if any(n != vault.GENERAL and not _folder_doc(n) for n in names):
            raise ValueError("The folder order includes an unknown folder.")
        return _order({"order":names}, actor=actor, summary="Knowledge folder order saved")


def undo_knowledge(store, row, actor):
    """Called under the M1 lock, after group, external, migration and privacy guards."""
    from services.config_undo import UndoResult
    key = row.target.removeprefix("knowledge:")
    if not valid_target(row.target):
        return UndoResult(False, reason="Invalid knowledge target.")
    try:
        note = None
        if key == _ORDER:
            current = _order_doc()
        elif key.endswith("/"):
            current = _folder_doc(key[:-1])
        else:
            note = _optional_note(key)
            current = note_document(store, note)
        observe(store, row.target, current, document_hash(current))
        if store.document_digest(document_hash(current)) != row.new_hash:
            return UndoResult(False, reason="The knowledge item changed on disk.")
        desired = apply_changes(current, row.inverse)
        options = dict(actor=actor, summary=f"Undo of revision {row.rev}", undo_of=row.rev)
        if key == _ORDER:
            result = _order(desired, **options)
        elif key.endswith("/"):
            result = _folder(key[:-1], bool(desired), **options)
        elif not desired:
            result = _note_write(key, None, None, expected=note.sha256, **options)
        elif note and desired["path"] != key:
            result = _note_write(key, desired["path"], None, expected=note.sha256, **options)
        else:
            text = _restore_bytes(store, desired["path"], desired["sha256"]).decode("utf-8")
            result = _note_write(key if note else None, key, text, expected=note.sha256 if note else None, **options)
    except (OSError, ValueError, KeyError):
        return UndoResult(False, reason="The knowledge item or its earlier version is unavailable.")
    return UndoResult(True, new_rev=result.revision)
