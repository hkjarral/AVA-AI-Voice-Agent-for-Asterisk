"""Explicit administrator approval for the fixed, currently visible knowledge vault."""
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
import sqlite3

from services import knowledge_identity as identity, knowledge_scan, knowledge_writes as writes
from services.config_actor import actor_from_principal
from services.config_writers import writer_lock
from services.revisions import RevisionStore
from src.knowledge import vault


class StaleVaultPreview(ValueError):
    def __init__(self):
        super().__init__("The knowledge folder changed. Review its current note count again.")


def _authorize(principal):
    if principal.kind != "user" or not principal.is_admin or principal.on_behalf_of is not None:
        raise PermissionError("A signed-in administrator must approve a replacement knowledge vault.")


@contextmanager
def _candidate(layout):
    writes._require_data_mount(layout.root)
    with vault._directory(identity.anchor_path(layout).parent) as private:
        fcntl.flock(private, fcntl.LOCK_EX)
        try:
            identity._check(layout, allow_fresh=True)
        except identity.VaultIdentityError:
            with identity._knowledge(layout) as root, vault._directory("vault", parent_fd=root) as directory:
                yield private, directory
        else:
            yield None


def _assert_visible(layout, directory):
    with identity._knowledge(layout) as root, vault._directory("vault", parent_fd=root) as visible:
        if not os.path.samestat(os.fstat(visible), os.fstat(directory)):
            raise StaleVaultPreview()


def _snapshot(store, layout, principal, private, directory):
    info = os.fstat(directory)
    previous = identity._read(private, identity._ANCHOR)
    manifest = hashlib.sha256()
    # The identity being replaced and the requesting account bind this preview.
    # Note paths and raw hashes never leave this process.
    manifest.update(json.dumps([principal.id, info.st_dev, info.st_ino,
                                previous.hex() if previous is not None else None]).encode())
    refs = vault.list_notes(root_fd=directory)
    count = 0
    for ref in refs:
        with vault.note_parent(ref.path, root_fd=directory) as (parent, filename):
            raw = writes._bytes_at(parent, filename)
        manifest.update(json.dumps([ref.path, hashlib.sha256(raw).hexdigest()]).encode())
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        count += 1
    _assert_visible(layout, directory)
    marker = identity._read(directory, identity._MARKER)
    finish = os.fstat(directory)
    if info.st_ctime_ns != finish.st_ctime_ns:
        raise StaleVaultPreview()
    # Changing any directory entry invalidates the preview, including a copied
    # marker. Keep the operation identity stable across our own marker publication.
    operation = hmac.digest(store.privacy_key, b"vault-adoption-event:" + manifest.digest(), "sha256")
    witness = json.dumps([finish.st_ctime_ns, marker.hex() if marker is not None else None]).encode()
    proof = hmac.digest(store.privacy_key, b"vault-adoption-preview:" + operation + witness, "sha256")
    return {"note_count": count, "proof": proof.hex()}, operation


def preview_adoption(principal, *, store=None):
    """Return only a count and confirmation proof. A healthy or fresh vault has no action."""
    _authorize(principal)
    layout = writes._layout()
    store = store or RevisionStore()
    with writer_lock(store), _candidate(layout) as candidate:
        return _snapshot(store, layout, principal, *candidate)[0] if candidate else None


def adopt_vault(principal, *, proof, store=None):
    """Approve the reviewed directory, publish its identity and request a full reconciliation."""
    _authorize(principal)
    if not isinstance(proof, str) or len(proof) != 64 or not proof.isascii():
        raise StaleVaultPreview()
    layout = writes._layout()
    store = store or RevisionStore()
    with writer_lock(store):
        with _candidate(layout) as candidate:
            if not candidate:
                raise StaleVaultPreview()
            private, directory = candidate
            observed, operation = _snapshot(store, layout, principal, *candidate)
            if not hmac.compare_digest(proof, observed["proof"]):
                raise StaleVaultPreview()
            # The visible revision identifies approval; it never contains a reusable confirmation.
            revision = store.record_vault_adoption(actor_from_principal(principal), operation.hex(), observed["note_count"])
            if _snapshot(store, layout, principal, *candidate)[0] != observed:
                raise StaleVaultPreview()
            marker = hmac.digest(store.privacy_key, b"vault-adoption-marker:" + operation, "sha256").hex()[:32].encode()
            old = identity._read(directory, identity._MARKER)
            if old != marker:
                identity._publish(directory, identity._MARKER, marker, create=old is None)
            if (_snapshot(store, layout, principal, *candidate)[1] != operation
                    or identity._read(directory, identity._MARKER) != marker):
                raise StaleVaultPreview()
            info = os.fstat(directory)
            payload = b"ready %s %d %d\n" % (marker, info.st_dev, info.st_ino)
            missing = identity._read(private, identity._ANCHOR) is None
            identity._publish(private, identity._ANCHOR, payload, create=missing)
            if identity.verify(layout) != marker:
                raise StaleVaultPreview()
        try:
            result = knowledge_scan.reconcile(store=store)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            # The approved binding is durable. The normal scanner retries a full pass.
            return {"revision": revision, "note_count": observed["note_count"], "external_revisions": None}
        return {"revision": revision, "note_count": observed["note_count"],
                "external_revisions": result.external_revisions}
