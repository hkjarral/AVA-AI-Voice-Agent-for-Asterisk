"""Authenticate Admin control requests against the engine's read-only pairing volume.

A malformed/untrusted header is refused before reading the body. The small
pre-authentication worker budget can return busy/timeout, and a missing trust
authority returns not_paired. Body size, body timeout, and working-slot limits
are checked only after authentication of the claimed digest.
"""
import asyncio
import hashlib
import heapq
import ipaddress
import os
from pathlib import Path
import re
import stat
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


PUBLIC_KEY = Path("/var/lib/ava-engine-trust/admin.pub")
CHAT_PUBLIC_KEY = Path("/run/ava-chat-public/bot.pub")
AGENT_PUBLIC_KEY = Path("/run/ava-agent-public/agent.pub")
PHONE_PUBLIC_KEY = Path("/var/lib/ava-phone-trust/engine-phone.pub")
_MOUNTINFO = Path("/proc/self/mountinfo")
NANOSECOND = 1_000_000_000
WINDOW = 30
MAX_BODY = 128 * 1024


def _packaged(path):
    return path in (PHONE_PUBLIC_KEY, CHAT_PUBLIC_KEY, AGENT_PUBLIC_KEY) or (path == PUBLIC_KEY and (Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()))


def has_trust_mount(directory, mode, mountinfo):
    with mountinfo.open(encoding="utf-8") as mounts:
        for line in reversed(mounts.readlines()):
            fields = line.split()
            if len(fields) >= 7 and fields[4] == str(directory):
                return mode in fields[5].split(",")
    return False


def signed_timestamp():
    seconds, fraction = divmod(time.time_ns(), NANOSECOND)
    return f"{seconds}.{fraction:09d}"


def _timestamp_ns(value):
    seconds, _, fraction = value.partition(".")
    return int(seconds) * NANOSECOND + int(fraction.ljust(9, "0"))


def signature_input(method, path, raw_body, timestamp, nonce):
    return signature_input_for_digest(method, path, hashlib.sha256(raw_body).hexdigest(), timestamp, nonce)


def signature_input_for_digest(method, path, digest, timestamp, nonce):
    return "\n".join((method.upper(), path, digest, timestamp, nonce)).encode("ascii")


class Refused(Exception):
    def __init__(self, status=401, code="unauthorized"):
        self.status = status
        self.code = code
        super().__init__(code)


class AdminRequestVerifier:
    def __init__(self, path=PUBLIC_KEY, *, clock=None, capacity=4096, window=WINDOW, nonce_ttl=WINDOW):
        self.path = path
        self.window = window
        self.nonce_ttl = nonce_ttl
        self._now_ns = time.time_ns if clock is None else lambda: round(clock() * NANOSECOND)
        self._started_ns = self._now_ns()
        self.capacity = capacity
        self._lock = threading.Lock()
        self._identity = None
        self._public = None
        self._seen = set()
        self._expiries = []
        self._pending = set()
        self._checking = set()

    def _key(self):
        # Reopen even on cache hits: removal, replacement and permission changes take effect.
        try:
            if _packaged(self.path) and not has_trust_mount(self.path.parent, "ro", _MOUNTINFO):
                raise ValueError
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(fd)
                identity = (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)
                if not stat.S_ISREG(info.st_mode) or info.st_size != 32 or info.st_mode & 0o022:
                    raise ValueError
                if identity != self._identity:
                    self._public = Ed25519PublicKey.from_public_bytes(os.read(fd, 33))
                    self._identity = identity
                return self._public
            finally:
                os.close(fd)
        except (OSError, ValueError):
            raise Refused(503, "not_paired") from None

    def public_fingerprint(self):
        with self._lock:
            raw = self._key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return hashlib.sha256(raw).hexdigest()

    def _check_fresh(self, timestamp_ns, nonce):
        now = self._now_ns()
        if timestamp_ns < self._started_ns or abs(now - timestamp_ns) > self.window * NANOSECOND:
            raise Refused()
        while self._expiries and self._expiries[0][0] < now:
            _, expired = heapq.heappop(self._expiries)
            self._seen.remove(expired)
        if nonce in self._seen or len(self._seen) >= self.capacity:
            raise Refused()

    def _authenticate(self, method, path, digest, timestamp, nonce, signature):
        with self._lock:
            public = self._key()
            if (not re.fullmatch(r"/[a-zA-Z0-9_./-]{1,256}", path)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,9})?", timestamp)
                    or not re.fullmatch(r"[0-9a-f]{32}", nonce)
                    or not re.fullmatch(r"[0-9a-f]{128}", signature)):
                raise Refused()
            stamp = _timestamp_ns(timestamp)
            self._check_fresh(stamp, nonce)
            try:
                public.verify(bytes.fromhex(signature), signature_input_for_digest(method, path, digest, timestamp, nonce))
            except InvalidSignature:
                raise Refused() from None
            return public, stamp

    def _consume(self, authority, stamp, nonce):
        with self._lock:
            if self._key() is not authority:
                raise Refused()
            self._check_fresh(stamp, nonce)
            self._seen.add(nonce)
            heapq.heappush(self._expiries, (stamp + max(self.window, self.nonce_ttl) * NANOSECOND, nonce))

    async def read(self, request):
        peer = request.transport.get_extra_info("peername") if request.transport else None
        try:
            addr = ipaddress.ip_address(peer[0]) if isinstance(peer, tuple) else None
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
                addr = addr.ipv4_mapped
            if addr is None or not addr.is_loopback:
                raise Refused()
        except (ValueError, IndexError):
            raise Refused() from None

        return await self._read_signed_body(request)

    async def _read_signed_body(self, request):
        """The transport-specific boundary has already checked its actual socket peer."""
        nonce = request.headers.get("X-AVA-Nonce", "")
        digest = request.headers.get("X-AVA-Content-SHA256", "")
        if len(self._checking) >= 4:
            raise Refused(429, "busy")
        worker = asyncio.create_task(asyncio.to_thread(self._authenticate, request.method, request.raw_path, digest,
                                     request.headers.get("X-AVA-Timestamp", ""), nonce,
                                     request.headers.get("X-AVA-Signature", "")))
        self._checking.add(worker)
        def completed(task):
            self._checking.discard(task)
            if not task.cancelled():
                task.exception()
        worker.add_done_callback(completed)
        try:
            async with asyncio.timeout(1):
                authority, stamp = await asyncio.shield(worker)
        except TimeoutError:
            # A worker stuck on the trust mount retains its slot until it exits.
            raise Refused(408, "timeout") from None

        if nonce in self._pending:
            raise Refused()
        if len(self._pending) >= 8:
            raise Refused(429, "busy")
        self._pending.add(nonce)
        final = None
        try:
            async with asyncio.timeout(5):
                if request.content_length and request.content_length > MAX_BODY:
                    raise Refused(413, "request_too_large")
                body = bytearray()
                async for chunk in request.content.iter_chunked(16384):
                    if len(body) + len(chunk) > MAX_BODY:
                        raise Refused(413, "request_too_large")
                    body.extend(chunk)
                if hashlib.sha256(body).hexdigest() != digest:
                    raise Refused()
                final = asyncio.create_task(asyncio.to_thread(self._consume, authority, stamp, nonce))
                def consumed(task):
                    self._pending.discard(nonce)
                    if not task.cancelled():
                        task.exception()
                final.add_done_callback(consumed)
                await asyncio.shield(final)
                return bytes(body)
        except TimeoutError:
            raise Refused(408, "timeout") from None
        finally:
            if final is None:
                self._pending.discard(nonce)
