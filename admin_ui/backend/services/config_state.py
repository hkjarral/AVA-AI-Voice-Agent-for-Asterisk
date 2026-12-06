"""Compare an external configuration edit against a privacy-preserving baseline."""

from collections.abc import Mapping
import hashlib
import hmac
import io
import json
from pathlib import Path

from dotenv import dotenv_values

from services.config_diff import MISSING, SECRET, has_secret_change, invert, redact, state_snapshot
from services.revisions import Actor


def _secret_fingerprint(key, value):
    from services.config_diff import _pack

    def canonical(obj):
        # Preserve the original scalar encoding so v4 can rebind existing
        # secret digests without ever knowing the stored credential.
        if isinstance(obj, Mapping):
            pairs = ([canonical(k), canonical(v)] for k, v in obj.items())
            return ["map", sorted(pairs, key=lambda pair: json.dumps(pair[0]))]
        if isinstance(obj, list):
            return [canonical(item) for item in obj]
        return obj

    encoded = json.dumps(canonical(_pack(value)), allow_nan=False, ensure_ascii=False).encode(errors="surrogatepass")
    return hmac.digest(key, encoded, "sha256").hex()


def secret_at_path(store, target, path, value):
    from src.core.revision_privacy import private_digest
    key = store.privacy_key
    return private_digest(key, "field", target, path, _secret_fingerprint(key, value))


def snapshot(store, target, document, names):
    from src.core.revision_privacy import private_digest
    key = store.privacy_key
    flat = state_snapshot(document, target=target, secret_names=names,
                          secret_digest=lambda value: _secret_fingerprint(key, value))
    for path, entry in flat.items():
        if isinstance(entry, dict) and set(entry) == {"secret_hmac"}:
            entry["secret_hmac"] = private_digest(key, "field", target, path, entry["secret_hmac"])
    return flat


def file_state(target, text, *, require_known_aliases=False):
    from api import config

    if target == "env":
        names = config._credential_env_references()
        if names is None and require_known_aliases:
            raise ValueError("Environment credential references are unavailable")
        document = dict(dotenv_values(stream=io.StringIO(text), interpolate=False))
        return document, document.keys() if names is None else names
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


def observe(store, target, document, digest, names=(), *, actor=None, summary=None,
            prepare=False, observed_digest=None, group_id=None):
    """Caller holds the writer lock while inspecting the resource and recording it."""
    digest = store.document_digest(digest)
    store.reconcile_pending(lambda _: observed_digest if observed_digest is not None else digest, target=target)
    previous = store.baseline(target)
    if previous and previous[0] == digest:
        return None
    flat = snapshot(store, target, document, names)
    if previous is None:
        store.initialize_baseline(target, digest, flat)
        return None
    old_hash, old = previous
    upgraded = False
    if target.startswith("agent:") and old and flat:
        from agents_store import NULLABLE_MIGRATION_COLUMNS
        for column in NULLABLE_MIGRATION_COLUMNS:
            if column not in old and column in flat and flat[column] is None:
                old[column] = None
                upgraded = True
    changes = []
    for path in sorted(old.keys() | flat.keys()):
        left, right = old.get(path, MISSING), flat.get(path, MISSING)
        if type(left) is type(right) and json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True):
            continue
        if any(isinstance(v, dict) and "secret_hmac" in v for v in (left,right)):
            left = SECRET if path in old else MISSING
            right = SECRET if path in flat else MISSING
        changes.append({"path":path, "before":left, "after":right})
    timestamp_only = target.startswith("agent:") and all(change["path"] == "updated_at" for change in changes)
    if (not changes and (upgraded or target == "yaml:base")) or timestamp_only:
        store.advance_schema_baseline(target, old_hash, digest, flat)
        return None
    changes = redact(changes, target=target, secret_names=names)
    rev = store.begin(target=target, actor=actor or Actor("external","external"), summary=summary or "Changed outside AVA",
                      changes=changes, inverse=invert(changes), base_hash=old_hash, new_hash=digest,
                      has_secret_change=has_secret_change(changes), checkpoint=flat, secret_names=names, group_id=group_id)
    if not prepare:
        store.commit(rev)
    return rev
