"""Admin-only Ed25519 pairing with the engine's dedicated public trust volume."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
from urllib.parse import urlsplit, urlunsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.admin_state import AdminStateError, configured_state_dir
from src.core.admin_request_auth import PUBLIC_KEY, has_trust_mount, signature_input_for_digest, signed_timestamp


_PRIVATE = "admin-engine.key"
_NEXT = "admin-engine.next"
_MOUNT_INFO = Path("/proc/self/mountinfo")
_POST_PATHS = {
    "/pbx/wait-details",
    "/calling/wake",
    "/phone-pairing/status",
    "/phone-pairing/repair",
    "/assistant/complete",
    "/agents/test/turn",
    "/test/audio/grant",
    "/pbx/ari-probe",
    "/pbx/selftest",
}


class PairingUnavailable(Exception):
    def __init__(self):
        super().__init__("not_paired")


def _packaged():
    return PUBLIC_KEY.parent == Path("/var/lib/ava-engine-trust") and (
        Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()
    )


def _writable_trust_mount():
    return has_trust_mount(PUBLIC_KEY.parent, "rw", _MOUNT_INFO)


@contextmanager
def _directories(*, write: bool):
    private = configured_state_dir()
    if private is None or (_packaged() and not _writable_trust_mount()):
        raise PairingUnavailable()
    # Open and inspect the same directory inodes subsequently used for each
    # read and atomic rename. A signed request never looks in the project tree.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    priv_fd = os.open(private, directory_flags)
    try:
        info = os.fstat(priv_fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PairingUnavailable()
        fcntl.flock(priv_fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        pub_fd = os.open(PUBLIC_KEY.parent, directory_flags)
        try:
            info = os.fstat(pub_fd)
            if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                raise PairingUnavailable()
            yield priv_fd, pub_fd
        finally:
            os.close(pub_fd)
    finally:
        os.close(priv_fd)


def _read(directory, name, mode):
    try:
        fd = os.open(
            name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory
        )
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != mode
            or info.st_size != 32
        ):
            raise PairingUnavailable()
        raw = os.read(fd, 33)
        if len(raw) != 32:
            raise PairingUnavailable()
        return raw
    finally:
        os.close(fd)


def _write(directory, name, contents, mode):
    # A process can die before rename. Reuse this fixed scratch name under the
    # private pairing lock; a previously interrupted write cannot be published.
    temporary = "." + name + ".tmp"
    try:
        os.unlink(temporary, dir_fd=directory)
    except FileNotFoundError:
        pass
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _public_bytes(private):
    return (
        Ed25519PrivateKey.from_private_bytes(private)
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )


def _active(priv_fd, pub_fd):
    secret = _read(priv_fd, _PRIVATE, 0o600)
    public = _read(pub_fd, PUBLIC_KEY.name, 0o644)
    if secret is None or public is None or _public_bytes(secret) != public:
        raise PairingUnavailable()
    return secret


def _provision(rotate):
    try:
        with _directories(write=True) as (priv_fd, pub_fd):
            try:
                pending = _read(priv_fd, _NEXT, 0o600)
            except PairingUnavailable:
                if not rotate:
                    raise
                # Only explicit repair may discard a damaged staged private key.
                pending = None
            if pending is None:
                if not rotate:
                    live = _read(priv_fd, _PRIVATE, 0o600)
                    public = _read(pub_fd, PUBLIC_KEY.name, 0o644)
                    if live is not None and public is None and not os.listdir(pub_fd):
                        # A replacement empty trust volume can recover the existing
                        # public identity without rotating the surviving private key.
                        _write(pub_fd, PUBLIC_KEY.name, _public_bytes(live), 0o644)
                        return "paired"
                    if live is not None or public is not None:
                        return (
                            "paired"
                            if live is not None and _public_bytes(live) == public
                            else "not_paired"
                        )
                pending = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
                _write(priv_fd, _NEXT, pending, 0o600)
            # Durable intent before switching authority. Recovery republishes the
            # same public key and then finishes its private partner under the lock.
            _write(pub_fd, PUBLIC_KEY.name, _public_bytes(pending), 0o644)
            os.replace(_NEXT, _PRIVATE, src_dir_fd=priv_fd, dst_dir_fd=priv_fd)
            os.fsync(priv_fd)
            return "paired"
    except (FileNotFoundError, PairingUnavailable, AdminStateError):
        return "not_paired"
    except OSError:
        return "unavailable"


def ensure_pairing() -> str:
    """First start or interrupted rotation. Unexpected existing pairs need an administrator."""
    return _provision(False)


def repair_pairing() -> str:
    """Replace the pair after an explicitly authorized administrator action."""
    return _provision(True)


def pairing_status() -> str:
    try:
        with _directories(write=False) as (priv_fd, pub_fd):
            _active(priv_fd, pub_fd)
        return "paired"
    except (FileNotFoundError, PairingUnavailable, AdminStateError):
        return "not_paired"
    except OSError:
        return "unavailable"


def loopback_url(url: str, path: str) -> str:
    """Convert localhost to a numeric address; never consult DNS or a proxy."""
    try:
        parts = urlsplit(url)
        if (
            not url.isascii()
            or any(ord(c) <= 32 or ord(c) >= 127 for c in url)
            or "\\" in url
            or parts.scheme not in {"http", "https"}
            or parts.username is not None
            or parts.password is not None
            or not parts.hostname
            or "%" in parts.hostname
            or parts.query
            or parts.fragment
            or parts.path != path
        ):
            raise ValueError
        address = ipaddress.ip_address(
            "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
        )
        if not address.is_loopback:
            raise ValueError
        host = f"[{address}]" if address.version == 6 else str(address)
        if parts.port is not None:
            host += f":{parts.port}"
        return urlunsplit((parts.scheme, host, path, "", ""))
    except (TypeError, ValueError):
        raise PairingUnavailable() from None


def signed_json_request(method, url, payload):
    """Sign the exact HTTP body for a fixed engine API at a numeric loopback destination."""
    path = urlsplit(url).path
    if loopback_url(url, path) != url or not (
        method == "POST"
        and path in _POST_PATHS
        or method == "GET"
        and (path == "/pbx/state" or re.fullmatch(r"/pbx/selftest/[a-zA-Z0-9_-]{1,128}", path))
    ):
        raise PairingUnavailable()
    raw = (
        b""
        if payload is None
        else json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    )
    timestamp, nonce = signed_timestamp(), secrets.token_hex(16)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        with _directories(write=False) as (priv_fd, pub_fd):
            key = Ed25519PrivateKey.from_private_bytes(_active(priv_fd, pub_fd))
            signature = key.sign(
                signature_input_for_digest(method, path, digest, timestamp, nonce)
            ).hex()
    except (OSError, AdminStateError):
        raise PairingUnavailable() from None
    return raw, {
        "Content-Type": "application/json",
        "X-AVA-Timestamp": timestamp,
        "X-AVA-Nonce": nonce,
        "X-AVA-Signature": signature,
        "X-AVA-Content-SHA256": digest,
    }
