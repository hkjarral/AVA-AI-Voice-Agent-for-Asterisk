"""Core's agent-command key: Core signs its POSTs to the assistant container.

The private seed stays in the Admin state directory (0600). Only public keys are written
to the trust mount, one file per key named ``<key id>.pub`` (32 raw bytes, 0644). The
agent verifies a request against the file its ``X-AVA-Key-Id`` names. On rotation both
keys stay trusted for ten minutes, then the old file is removed. The engine signer is
not reused: it refuses non-loopback targets by design.
"""
import hashlib
import json
import os
from pathlib import Path
import re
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
KEY_NAME = "agent-command.key"
RETIRE_NAME = "agent-command.retire.json"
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


def _publish(raw):
    TRUST_DIR.mkdir(mode=0o755, exist_ok=True)
    name = TRUST_DIR / f"{key_id(raw)}.pub"
    temporary = name.with_name(name.name + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    os.chmod(temporary, 0o644)
    os.replace(temporary, name)


def _retiring(directory):
    try:
        data = json.loads((directory / RETIRE_NAME).read_text())
    except (FileNotFoundError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if re.fullmatch(r"[0-9a-f]{16}", k)} if isinstance(data, dict) else {}


def _prune(directory, current):
    """Remove trust files past their overlap; never the current key."""
    retiring = _retiring(directory)
    keep = {}
    for kid, until in retiring.items():
        if kid != current and until <= _now():
            try:
                (TRUST_DIR / f"{kid}.pub").unlink()
            except FileNotFoundError:
                pass
        elif kid != current:
            keep[kid] = until
    if keep != retiring:
        (directory / RETIRE_NAME).write_text(json.dumps(keep))
    if TRUST_DIR.is_dir():
        for entry in TRUST_DIR.glob("*.pub"):
            kid = entry.name[:-4]
            if kid != current and kid not in keep:
                entry.unlink(missing_ok=True)


def current():
    """Return (seed, key id), creating the key and publishing its public half on first use."""
    with _lock:
        directory = _state_dir()
        path = directory / KEY_NAME
        seed = _read_seed(path)
        if seed is None:
            seed = secrets.token_bytes(32)
            _write_private(path, seed)
        raw = _public(seed)
        kid = key_id(raw)
        if not (TRUST_DIR / f"{kid}.pub").is_file():
            _publish(raw)
        _prune(directory, kid)
        return seed, kid


def rotate():
    """New signing key now; the previous public key stays trusted for the overlap."""
    with _lock:
        directory = _state_dir()
        path = directory / KEY_NAME
        old = _read_seed(path)
        seed = secrets.token_bytes(32)
        raw = _public(seed)
        _publish(raw)
        _write_private(path, seed)
        retiring = _retiring(directory)
        if old is not None:
            retiring[key_id(_public(old))] = _now() + OVERLAP_SECONDS
        (directory / RETIRE_NAME).write_text(json.dumps(retiring))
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
