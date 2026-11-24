"""Compare an external configuration edit against a privacy-preserving baseline."""

from collections.abc import Mapping
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import tempfile

from dotenv import dotenv_values

from services.config_diff import MISSING, SECRET, has_secret_change, invert, redact, state_snapshot
from services.revisions import Actor


def snapshot(store, target, document, names):
    key_path = store.path.with_name("revision-state.key")
    try:
        key = key_path.read_bytes()
    except FileNotFoundError:
        # Publish only a complete durable key; never replace another worker's key.
        with tempfile.NamedTemporaryFile(dir=key_path.parent, delete=False) as temp:
            try:
                temp.write(os.urandom(32))
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, key_path)
                except FileExistsError:
                    pass
            finally:
                os.unlink(temp.name)
        key = key_path.read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid revision state key")

    def keyed(value):
        # Preserve non-string YAML keys and type distinctions. Mapping order is immaterial.
        def canonical(obj):
            if isinstance(obj, Mapping):
                return ["map", sorted(([canonical(k), canonical(v)] for k,v in obj.items()), key=lambda pair: json.dumps(pair[0]))]
            if isinstance(obj, list):
                return ["list", [canonical(item) for item in obj]]
            return obj
        encoded = json.dumps(canonical(value), allow_nan=False, ensure_ascii=False).encode()
        return hmac.digest(key, encoded, "sha256").hex()

    return state_snapshot(document, target=target, secret_names=names, secret_digest=keyed)


def file_state(target, text):
    from api import config

    if target == "env":
        names = config._credential_env_references()
        return dict(dotenv_values(stream=io.StringIO(text), interpolate=False)), names
    try:
        parsed = config._safe_load_no_duplicates(text)
        if parsed is None:
            parsed = {}
        if isinstance(parsed, dict):
            return parsed, ()
    except Exception:
        pass
    # Permit recovery of an invalid override while preventing undo into malformed
    # data. Neither the journal nor the failed-write reason contains its text.
    return {"secret": hashlib.sha256(text.encode()).hexdigest()}, ()


def read_file(path):
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return b""


def file_hash(raw):
    return hashlib.sha256(raw).hexdigest()


def observe(store, target, document, digest, names=(), *, actor=None, summary=None):
    """Caller holds the writer lock while inspecting the resource and recording it."""
    store.reconcile_pending(lambda _: digest, target=target)
    previous = store.baseline(target)
    if previous and previous[0] == digest:
        return None
    flat = snapshot(store, target, document, names)
    if previous is None:
        store.initialize_baseline(target, digest, flat)
        return None
    old_hash, old = previous
    changes = []
    for path in sorted(old.keys() | flat.keys()):
        left, right = old.get(path, MISSING), flat.get(path, MISSING)
        if type(left) is type(right) and json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True):
            continue
        if any(isinstance(v, dict) and "secret_hmac" in v for v in (left,right)):
            left = SECRET if path in old else MISSING
            right = SECRET if path in flat else MISSING
        changes.append({"path":path, "before":left, "after":right})
    changes = redact(changes, target=target, secret_names=names)
    rev = store.begin(target=target, actor=actor or Actor("external","external"), summary=summary or "Changed outside AVA",
                      changes=changes, inverse=invert(changes), base_hash=old_hash, new_hash=digest,
                      has_secret_change=has_secret_change(changes), checkpoint=flat, secret_names=names)
    store.commit(rev)
    return rev
