"""Keep originals and previews outside search until an operator accepts an exact note."""
import asyncio
from contextlib import contextmanager, nullcontext
from dataclasses import asdict
import hashlib
import hmac
import json
import os
import re
import stat
import time
from uuid import uuid4

import yaml

from services import knowledge_writes as writes
from services.config_writers import writer_lock
from services.knowledge_convert import MAX_UPLOAD, convert_open
from services.revisions import RevisionStore
from src.knowledge import vault


class UploadConflict(ValueError):
    pass


def _id(value):
    if not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("Invalid upload ID.")
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()


def _receipt_signature(store, authorization, result):
    fingerprint = hashlib.sha256(_json(["knowledge-upload-receipt", authorization, result])).hexdigest()
    return store.document_digest(fingerprint)


def _read(directory, name, maximum):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("Invalid upload file.")
    with os.fdopen(fd, "rb") as file:
        raw = file.read(maximum+1)
    if len(raw) > maximum:
        raise ValueError("Upload is too large.")
    return raw


def _metadata(directory, name):
    # Non-ASCII preview text and JSON escaping can exceed the size of the source note.
    return json.loads(_read(directory, name, 4 * 1024**2))


def _remove(pending, ident):
    with vault._directory(_id(ident), parent_fd=pending) as directory:
        allowed = {"original", "preview.json", "intent.json"}
        names = os.listdir(directory)
        if any(n not in allowed and not re.fullmatch(r"\.ava-[a-f0-9]{32}", n) for n in names):
            raise ValueError("Unrecognized pending contents. Review the upload directory.")
        for name in names:
            os.unlink(name, dir_fd=directory)
    os.rmdir(ident, dir_fd=pending)
    os.fsync(pending)


def expire(*, now=None):
    now = time.time() if now is None else now
    with writer_lock(RevisionStore()), writes._area("pending", writable=True) as pending:
        for ident in os.listdir(pending):
            if not re.fullmatch("[a-f0-9]{32}", ident):
                continue
            info = os.stat(ident, dir_fd=pending, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode) and info.st_mtime < now - 7*86400:
                _remove(pending, ident)


def _stage(filename, raw):
    filename = vault.validate_name(filename)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("Upload a file of 20 MiB or less.")
    ident = uuid4().hex
    with writer_lock(RevisionStore()), writes._area("pending", writable=True) as pending:
        os.mkdir(ident, 0o700, dir_fd=pending)
        try:
            with vault._directory(ident, parent_fd=pending) as directory:
                writes._publish(directory, "original", raw, create=True)
                os.fsync(pending)
        except Exception:
            _remove(pending, ident)
            raise
    return ident, filename, hashlib.sha256(raw).hexdigest()


def _save_preview(ident, preview):
    with writer_lock(RevisionStore()), writes._area("pending", writable=True) as pending:
        with vault._directory(_id(ident), parent_fd=pending) as directory:
            writes._publish(directory, "preview.json", _json(preview), create=True)


async def stage(filename, raw):
    ident, name, digest = await asyncio.to_thread(_stage, filename, raw)
    try:
        with writes._area("pending") as pending, vault._directory(ident, parent_fd=pending) as directory:
            fd = os.open("original", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as source:
                result = await convert_open(source)
        preview = {"id":ident, "filename":name, **asdict(result)}
        await asyncio.to_thread(_save_preview, ident, {**preview, "original_sha256":digest})
        return preview
    except BaseException:
        await asyncio.to_thread(discard, ident)
        raise


def preview(ident):
    with writes._area("pending") as pending, vault._directory(_id(ident), parent_fd=pending) as directory:
        value = _metadata(directory, "preview.json")
        value.pop("original_sha256")
        return value


def discard(ident):
    with writer_lock(RevisionStore()), writes._area("pending", writable=True) as pending:
        _remove(pending, _id(ident))


@contextmanager
def _originals(root, folder, *, create):
    parent = nullcontext(root) if folder == vault.GENERAL else vault._directory(folder, parent_fd=root)
    with parent as directory:
        if create:
            writes._mkdir(directory, ".originals", 0o700)
        with vault._directory(".originals", parent_fd=directory) as originals:
            yield originals


def accept(ident, *, folder, title, source, effective, text, actor):
    ident = _id(ident)
    folder = vault.validate_name(folder)
    leaf = vault.validate_name(title + ".md")
    path = leaf if folder == vault.GENERAL else folder + "/" + leaf
    vault._parts(path)
    meta = {"source":source or title}
    if effective:
        meta["effective"] = effective.isoformat()
    document = "---\n" + yaml.safe_dump(meta, allow_unicode=True) + "---\n" + text
    raw = document.encode()
    if len(raw) > vault.MAX_NOTE_BYTES:
        raise ValueError("The note and its source label must fit in 512 KiB.")
    digest = hashlib.sha256(raw).hexdigest()
    authorization = hashlib.sha256(_json([ident, path, digest])).hexdigest()
    receipt_name = ident + ".json"
    store = RevisionStore()
    with writer_lock(store), writes._area("vault", writable=True) as root, writes._area("pending") as pending:
        try:
            with _originals(root, folder, create=False) as originals:
                receipt = _metadata(originals, receipt_name)
        except FileNotFoundError:
            receipt = None
        if receipt is not None:
            if (not isinstance(receipt, dict) or receipt.get("authorization") != authorization
                    or not isinstance(receipt.get("signature"), str) or not receipt["signature"].isascii()
                    or not hmac.compare_digest(_receipt_signature(store, authorization, receipt.get("result")),
                                               receipt["signature"])):
                raise UploadConflict("This upload was accepted with different edits.")
            try:
                _remove(pending, ident)
            except FileNotFoundError:
                pass
            return receipt["result"]

        with vault._directory(ident, parent_fd=pending) as directory:
            proposal = _metadata(directory, "preview.json")
            if proposal["status"] != "ok":
                raise ValueError("This document does not have an accepted conversion format.")
            try:
                intent = _metadata(directory, "intent.json")
            except FileNotFoundError:
                if writes._optional_note(path):
                    raise UploadConflict("This note already exists. Choose another name.")
                prior = store.last_committed("knowledge:"+path)
                intent = {"authorization":authorization, "after":prior.rev if prior else 0}
                writes._publish(directory, "intent.json", _json(intent), create=True)
            if intent["authorization"] != authorization:
                raise UploadConflict("This upload already has an acceptance in progress with different edits.")

            # Verify the original first, then publish a private copy beside the note.
            # Crashes after this point retain both the source and the acceptance intent.
            original = _read(directory, "original", MAX_UPLOAD)
            if hashlib.sha256(original).hexdigest() != proposal["original_sha256"]:
                raise UploadConflict("The original changed. Upload it again.")
            extension = {"text":"txt","markdown":"md","pdf":"pdf","docx":"docx","xlsx":"xlsx","csv":"csv"}[proposal["kind"]]
            original_name = f"{title}.{ident}.{extension}"
            with _originals(root, folder, create=True) as originals:
                try:
                    writes._publish(originals, original_name, original, create=True)
                except FileExistsError:
                    if _read(originals, original_name, MAX_UPLOAD) != original:
                        raise UploadConflict("The saved original changed. Review it before retrying.") from None
                previous = store.knowledge_upload_revision("knowledge:"+path, ident, intent["after"])
                if previous is not None:
                    if previous.state != "committed":
                        raise UploadConflict("The interrupted note write needs reconciliation before a retry.")
                    result = {"path":path, "sha256":digest, "revision":previous.rev, "indexed":False}
                else:
                    if writes._optional_note(path) is not None:
                        raise UploadConflict("The note changed during acceptance. The pending original is preserved.")
                    result = asdict(writes.create_note(path, document, actor=actor, upload_id=ident))
                receipt = {"result":result, "authorization":authorization,
                           "signature":_receipt_signature(store, authorization, result)}
                writes._publish(originals, receipt_name, _json(receipt), create=True)
        _remove(pending, ident)
        return result
