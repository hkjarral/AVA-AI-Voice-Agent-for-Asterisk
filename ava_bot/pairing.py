# SPDX-License-Identifier: Elastic-2.0
"""Bot-owned Ed25519 identity for Core's chat API on the private Compose network.

The signature authenticates the bot across the network; it conveys no account grant.
This module implements the published wire format independently of Core.
"""

from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

STATE = Path("/var/lib/ava-bot")
PUBLIC = Path("/run/ava-chat-public")
PATHS = frozenset({"/internal/chat/redeem", "/internal/chat/message", "/internal/chat/control", "/internal/chat/deliveries", "/internal/chat/proposal-decision", "/internal/chat/live-calls"})
MAX_BODY = 128 * 1024


class PairingError(RuntimeError):
    def __init__(self):
        super().__init__("bot_not_paired")


def _target(method, path):
    if method != "POST" or path not in PATHS:
        raise ValueError("unsupported_chat_request")


def sign_bytes(seed, method, path, raw, timestamp, nonce):
    _target(method, path)
    if (
        not isinstance(raw, bytes)
        or len(raw) > MAX_BODY
        or not re.fullmatch(r"[0-9]{1,12}\.[0-9]{9}", timestamp)
        or not re.fullmatch(r"[a-f0-9]{32}", nonce)
    ):
        raise ValueError("invalid_chat_request")
    digest = hashlib.sha256(raw).hexdigest()
    wire = f"{method}\n{path}\n{digest}\n{timestamp}\n{nonce}".encode("ascii")
    key = Ed25519PrivateKey.from_private_bytes(seed)
    return {
        "Content-Type": "application/json",
        "X-AVA-Content-SHA256": digest,
        "X-AVA-Timestamp": timestamp,
        "X-AVA-Nonce": nonce,
        "X-AVA-Signature": key.sign(wire).hex(),
    }


def _mounted_rw(directory):
    with Path("/proc/self/mountinfo").open(encoding="ascii") as stream:
        matches = [
            fields[5].split(",")
            for line in stream
            if len(fields := line.split()) >= 7 and fields[4] == str(directory)
        ]
    return bool(matches and "rw" in matches[-1])


def _read(directory, name, mode):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != mode
            or st.st_size != 32
        ):
            raise PairingError
        raw = stream.read(33)
        if len(raw) != 32:
            raise PairingError
        return raw


def _write(directory, name, data, mode):
    # One fixed scratch per destination. Only the locked writer publishes or removes it.
    tmp = f".{name}.tmp"
    try:
        os.unlink(tmp, dir_fd=directory)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def _public(seed):
    return (
        Ed25519PrivateKey.from_private_bytes(seed)
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )


class BotPairing:
    def __init__(self, *, state=STATE, public=PUBLIC):
        self.state = Path(state)
        self.public = Path(public)

    @contextmanager
    def _open(self, exclusive):
        try:
            if (self.state == STATE and not _mounted_rw(self.state)) or (
                self.public == PUBLIC and not _mounted_rw(self.public)
            ):
                raise PairingError
            with ExitStack() as stack:

                def directory(path):
                    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
                    stack.callback(os.close, fd)
                    return fd, os.fstat(fd)

                state, private_info = directory(self.state)
                public, public_info = directory(self.public)
                if (
                    os.path.samestat(private_info, public_info)
                    or private_info.st_uid != os.geteuid()
                    or public_info.st_uid != os.geteuid()
                    or stat.S_IMODE(private_info.st_mode) != 0o700
                    or public_info.st_mode & 0o022
                ):
                    raise PairingError
                fcntl.flock(state, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                yield state, public
        except OSError:
            raise PairingError from None

    def observe_time(self, install, timestamp):
        """Record the greatest license time seen for this Core install under the mount lock."""
        if (not isinstance(install, str) or not re.fullmatch(r"[0-9a-f]{32}", install)
                or type(timestamp) is not int or not 0 < timestamp < 2**53):
            raise PairingError
        name = "license-time." + install
        with self._open(True) as (state, _):
            old = _read(state, name, 0o600)
            if old is not None:
                previous = int.from_bytes(old, "big")
                if not 0 < previous < 2**53:
                    raise PairingError
                if previous >= timestamp:
                    return previous
            _write(state, name, timestamp.to_bytes(32, "big"), 0o600)
            return timestamp

    def ensure(self):
        return self._publish(False)

    def rotate(self):
        """An explicit operator re-pair replaces a missing, damaged, or previous identity."""
        return self._publish(True)

    def _publish(self, rotate):
        with self._open(True) as (state, public):
            if not rotate:
                staged = _read(state, "bot.next", 0o600)
                if staged is None:
                    live = _read(state, "bot.key", 0o600)
                    exposed = _read(public, "bot.pub", 0o644)
                    if live is not None and exposed == _public(live):
                        return "paired"
                    if live is not None or exposed is not None or os.listdir(public):
                        raise PairingError
            else:
                staged = None
            if staged is None:
                staged = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
                _write(state, "bot.next", staged, 0o600)
            _write(public, "bot.pub", _public(staged), 0o644)
            os.replace("bot.next", "bot.key", src_dir_fd=state, dst_dir_fd=state)
            os.fsync(state)
        return "paired"

    def signed_json(self, method, path, payload):
        _target(method, path)
        raw = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(raw) > MAX_BODY:
            raise ValueError("invalid_chat_request")
        health = path == "/internal/chat/control" and isinstance(payload, dict) and payload.get("op") == "health"
        install = payload.get("install_id") if health else None
        if health and (not isinstance(install, str) or not re.fullmatch(r"[0-9a-f]{32}", install)):
            raise PairingError
        with self._open(health) as (state, public):
            seed = _read(state, "bot.key", 0o600)
            if seed is None or _public(seed) != _read(public, "bot.pub", 0o644):
                raise PairingError
            now_ns = time.time_ns()
            if health:
                # Reserve raw wall time durably before a signature can escape.
                # The installation scope survives key rotation and old-key grace.
                # Both files absent initializes an upgraded/first-time signer.
                # The marker detects a lost initialized floor, not deliberate
                # deletion of both private metadata files.
                name = "health-time." + install
                marker_name = "health-time-initialized." + install
                expected = hashlib.sha256(b"ava-chat-health-time-v1:" + install.encode("ascii")).digest()
                marker = _read(state, marker_name, 0o600)
                old = _read(state, name, 0o600)
                if ((marker is not None and marker != expected)
                        or (marker is not None and old is None)):
                    raise PairingError
                previous = int.from_bytes(old, "big") if old is not None else None
                if (type(now_ns) is not int or not 0 < now_ns < 10**21
                        or (previous is not None and
                            (not 0 < previous < 10**21 or now_ns <= previous))):
                    raise PairingError
                _write(state, name, now_ns.to_bytes(32, "big"), 0o600)
                if marker is None:
                    _write(state, marker_name, expected, 0o600)
            sec, ns = divmod(now_ns, 1_000_000_000)
            headers = sign_bytes(seed, method, path, raw, f"{sec}.{ns:09d}", secrets.token_hex(16))
        return raw, headers
