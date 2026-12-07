"""Engine-owned phone signing identity. Fixed mounts; never load Admin credentials."""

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
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .admin_request_auth import (
    PHONE_PUBLIC_KEY,
    MAX_BODY,
    has_trust_mount,
    signature_input_for_digest,
    signed_timestamp,
)

PRIVATE_DIR = Path("/var/lib/ava-engine-private")
PUBLIC_KEY = PHONE_PUBLIC_KEY
_PRIVATE = "engine-phone.key"
_PENDING = "engine-phone.next"
_MOUNTINFO = Path("/proc/self/mountinfo")
_PHONE_PATH = re.compile(r"/internal/call-ava/(?:verify|revoke|tools/[a-z][a-z0-9_]{0,63})", re.ASCII)


class PairingUnavailable(Exception):
    def __init__(self):
        super().__init__("not_paired")


def phone_destination(method, url):
    """Use the numeric authority literally. No DNS, credentials, fragments, queries or aliases."""
    try:
        if (
            not isinstance(url, str)
            or not url.isascii()
            or any(ord(c) <= 32 or ord(c) >= 127 for c in url)
            or any(c in url for c in "\\?#%")
        ):
            raise ValueError
        p = urlsplit(url)
        if (
            method != "POST"
            or not _PHONE_PATH.fullmatch(p.path)
            or p.scheme not in {"http", "https"}
            or not p.hostname
            or p.username is not None
            or p.password is not None
        ):
            raise ValueError
        authority = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
        if p.port is not None:
            authority += f":{p.port}"
        if p.netloc.lower() != authority:
            raise ValueError
        host = ipaddress.ip_address(p.hostname)
        if isinstance(host, ipaddress.IPv6Address) and host.ipv4_mapped:
            host = host.ipv4_mapped
        if not host.is_loopback or p.port == 0 or p.netloc.endswith(":"):
            raise ValueError
        return p.path
    except (TypeError, ValueError):
        raise PairingUnavailable() from None


@contextmanager
def directories(write):
    if PRIVATE_DIR == Path("/var/lib/ava-engine-private") or PUBLIC_KEY == PHONE_PUBLIC_KEY:
        if not has_trust_mount(PRIVATE_DIR, "rw", _MOUNTINFO) or not has_trust_mount(
            PUBLIC_KEY.parent, "rw", _MOUNTINFO
        ):
            raise PairingUnavailable()
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    private = os.open(PRIVATE_DIR, flags)
    try:
        info = os.fstat(private)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise PairingUnavailable()
        public = os.open(PUBLIC_KEY.parent, flags)
        try:
            pubinfo = os.fstat(public)
            if (
                (info.st_dev, info.st_ino) == (pubinfo.st_dev, pubinfo.st_ino)
                or pubinfo.st_uid != os.geteuid()
                or pubinfo.st_mode & 0o022
            ):
                raise PairingUnavailable()
            fcntl.flock(private, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            yield private, public
        finally:
            os.close(public)
    finally:
        os.close(private)


def read_key(directory, name, mode):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != mode
            or info.st_uid != os.geteuid()
            or info.st_size != 32
        ):
            raise PairingUnavailable()
        raw = os.read(fd, 33)
        if len(raw) != 32:
            raise PairingUnavailable()
        return raw
    finally:
        os.close(fd)


def publish(directory, name, raw, mode):
    scratch = "." + name + ".tmp"
    try:
        os.unlink(scratch, dir_fd=directory)
    except FileNotFoundError:
        pass
    fd = os.open(
        scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(scratch, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(scratch, dir_fd=directory)
        except FileNotFoundError:
            pass


def public_bytes(raw):
    return (
        Ed25519PrivateKey.from_private_bytes(raw)
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )


def current(private, public):
    live = read_key(private, _PRIVATE, 0o600)
    if not live or read_key(public, PUBLIC_KEY.name, 0o644) != public_bytes(live):
        raise PairingUnavailable()
    return live


def provision(*, rotate):
    try:
        with directories(True) as (private, public):
            try:
                pending = read_key(private, _PENDING, 0o600)
            except PairingUnavailable:
                if not rotate:
                    raise
                pending = None
            if pending is None:
                if not rotate:
                    live = read_key(private, _PRIVATE, 0o600)
                    existing = read_key(public, PUBLIC_KEY.name, 0o644)
                    if live is not None and existing is None and not os.listdir(public):
                        publish(public, PUBLIC_KEY.name, public_bytes(live), 0o644)
                        return "paired"
                    if live is not None or existing is not None:
                        current(private, public)
                        return "paired"
                    if os.listdir(public):
                        raise PairingUnavailable()
                pending = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
                publish(private, _PENDING, pending, 0o600)
            publish(public, PUBLIC_KEY.name, public_bytes(pending), 0o644)
            os.replace(_PENDING, _PRIVATE, src_dir_fd=private, dst_dir_fd=private)
            os.fsync(private)
            return "paired"
    except (FileNotFoundError, PairingUnavailable):
        return "not_paired"
    except OSError:
        return "unavailable"


def ensure_phone_pairing():
    return provision(rotate=False)


def repair_phone_pairing():
    return provision(rotate=True)


def phone_pairing_status():
    try:
        with directories(False) as pair:
            current(*pair)
        return "paired"
    except (FileNotFoundError, PairingUnavailable):
        return "not_paired"
    except OSError:
        return "unavailable"


def signed_phone_json(method, url, payload):
    path = phone_destination(method, url)
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )
    if len(raw) > MAX_BODY:
        raise ValueError("phone_request_too_large")
    timestamp, nonce = signed_timestamp(), secrets.token_hex(16)
    digest = hashlib.sha256(raw).hexdigest()
    try:
        with directories(False) as pair:
            signature = Ed25519PrivateKey.from_private_bytes(current(*pair)).sign(
                signature_input_for_digest(method, path, digest, timestamp, nonce)
            )
    except OSError:
        raise PairingUnavailable() from None
    return raw, {
        "Content-Type": "application/json",
        "X-AVA-Timestamp": timestamp,
        "X-AVA-Nonce": nonce,
        "X-AVA-Signature": signature.hex(),
        "X-AVA-Content-SHA256": digest,
    }
