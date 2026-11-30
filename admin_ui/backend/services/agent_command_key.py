"""Core's agent-command key: Core signs its POSTs to the assistant container.

The private seed stays in the Admin state directory (0600). Only public keys are written
to the trust mount, as ``keys.json`` (contract addendum L1):
``{"keys": [{"key_id", "public_key": <base64 raw 32 bytes>, "created_at", "not_after"?}]}``.
On rotation the new key is added and the previous one gets ``not_after`` ten minutes
ahead; it is dropped from the file after that. The file is rewritten atomically. The
engine signer is not reused: it refuses non-loopback targets by design.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import threading
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.admin_state import configured_state_dir
from services.agent_boundary import key_id
from src.core.admin_request_auth import signature_input, signed_timestamp

TRUST_DIR = Path("/run/ava-agent-trust")
TRUST_NAME = "keys.json"
KEY_NAME = "agent-command.key"
PATHS = frozenset({"/turn", "/resume", "/cancel", "/revoke", "/health"})
OVERLAP_SECONDS = 600
MAX_BODY = 128 * 1024
_lock = threading.Lock()
_now = time.time


class KeyUnavailable(RuntimeError):
    pass


def _state_dir():
    directory = configured_state_dir()
    if directory is None:
        raise KeyUnavailable("agent_command_key_unavailable")
    return directory


def _read_seed(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 32:
            raise KeyUnavailable("agent_command_key_invalid")
        return stream.read(32)


def _write_private(path, seed):
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(seed)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _public(seed):
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _entry(raw, *, not_after=None):
    entry = {"key_id": key_id(raw), "public_key": base64.b64encode(raw).decode("ascii"), "created_at": int(_now())}
    if not_after is not None:
        entry["not_after"] = int(not_after)
    return entry


def _trusted():
    try:
        document = json.loads((TRUST_DIR / TRUST_NAME).read_text(encoding="utf-8"))
        keys = document.get("keys") if isinstance(document, dict) else None
        return [k for k in keys if isinstance(k, dict) and isinstance(k.get("key_id"), str)] if isinstance(keys, list) else []
    except (FileNotFoundError, ValueError):
        return []


def _publish(keys):
    TRUST_DIR.mkdir(mode=0o755, exist_ok=True)
    name = TRUST_DIR / TRUST_NAME
    temporary = name.with_name(name.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump({"keys": keys}, stream, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o644)
    os.replace(temporary, name)


def _reconcile(raw):
    """Keep the current key (no expiry) and any previous key still inside its overlap."""
    kid = key_id(raw)
    keys = [k for k in _trusted() if k["key_id"] != kid and isinstance(k.get("not_after"), (int, float))
            and k["not_after"] > _now()][:1]
    current = next((k for k in _trusted() if k["key_id"] == kid and k.get("not_after") is None), None)
    wanted = [current or _entry(raw), *keys]
    if wanted != _trusted():
        _publish(wanted)


def current():
    """Return (seed, key id), creating the key and publishing its public half on first use."""
    with _lock:
        path = _state_dir() / KEY_NAME
        seed = _read_seed(path)
        if seed is None:
            seed = secrets.token_bytes(32)
            _write_private(path, seed)
        raw = _public(seed)
        _reconcile(raw)
        return seed, key_id(raw)


def rotate():
    """New signing key now; the previous public key stays trusted for the overlap."""
    with _lock:
        path = _state_dir() / KEY_NAME
        old = _read_seed(path)
        seed = secrets.token_bytes(32)
        raw = _public(seed)
        keys = [_entry(raw)]
        if old is not None:
            keys.append(_entry(_public(old), not_after=_now() + OVERLAP_SECONDS))
        # Publish before switching, so nothing is ever signed by an untrusted key.
        _publish(keys)
        _write_private(path, seed)
        return key_id(raw)


def sign(method, path, raw):
    if method != "POST" or path not in PATHS or not isinstance(raw, bytes) or len(raw) > MAX_BODY:
        raise ValueError("unsupported_agent_command")
    seed, kid = current()
    timestamp, nonce = signed_timestamp(), secrets.token_hex(16)
    signature = Ed25519PrivateKey.from_private_bytes(seed).sign(signature_input(method, path, raw, timestamp, nonce))
    return {
        "Content-Type": "application/json",
        "X-AVA-Content-SHA256": hashlib.sha256(raw).hexdigest(),
        "X-AVA-Timestamp": timestamp,
        "X-AVA-Nonce": nonce,
        "X-AVA-Key-Id": kid,
        "X-AVA-Signature": signature.hex(),
    }
