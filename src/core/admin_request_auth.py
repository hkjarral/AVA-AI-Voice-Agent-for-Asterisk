"""Authenticate Admin control requests against the engine's read-only pairing volume."""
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
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


PUBLIC_KEY = Path("/var/lib/ava-engine-trust/admin.pub")
_MOUNTINFO = Path("/proc/self/mountinfo")
WINDOW = 30
MAX_BODY = 128 * 1024


def _packaged(path):
    return path == PUBLIC_KEY and (Path("/.dockerenv").exists() or Path("/run/.containerenv").exists())


def has_trust_mount(directory, mode, mountinfo):
    with mountinfo.open(encoding="utf-8") as mounts:
        for line in reversed(mounts.readlines()):
            fields = line.split()
            if len(fields) >= 7 and fields[4] == str(directory):
                return mode in fields[5].split(",")
    return False


def signature_input(method, path, raw_body, timestamp, nonce):
    digest = hashlib.sha256(raw_body).hexdigest()
    return "\n".join((method.upper(), path, digest, timestamp, nonce)).encode("ascii")


class Refused(Exception):
    def __init__(self, status=401, code="unauthorized"):
        self.status = status
        self.code = code
        super().__init__(code)


class AdminRequestVerifier:
    def __init__(self, path=PUBLIC_KEY, *, clock=time.time, capacity=4096):
        self.path = path
        self.clock = clock
        self.capacity = capacity
        self._lock = threading.Lock()
        self._identity = None
        self._public = None
        self._seen = set()
        self._expiries = []
        self._reading = 0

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

    def _require_pair(self):
        with self._lock:
            self._key()

    def _verify(self, method, path, body, timestamp, nonce, signature):
        with self._lock:
            public = self._key()
            now = int(self.clock())
            if abs(now - int(timestamp)) > WINDOW:
                raise Refused()
            try:
                public.verify(bytes.fromhex(signature), signature_input(method, path, body, timestamp, nonce))
            except InvalidSignature:
                raise Refused() from None
            while self._expiries and self._expiries[0][0] < now:
                _, expired = heapq.heappop(self._expiries)
                self._seen.remove(expired)
            if nonce in self._seen or len(self._seen) >= self.capacity:
                raise Refused()
            self._seen.add(nonce)
            heapq.heappush(self._expiries, (int(timestamp) + WINDOW, nonce))

    async def read(self, request):
        peer = request.transport.get_extra_info("peername") if request.transport else None
        try:
            if not isinstance(peer, tuple) or not ipaddress.ip_address(peer[0]).is_loopback:
                raise Refused()
        except (ValueError, IndexError):
            raise Refused() from None
        # The router supplies the exact request target, including any escaped bytes.
        path = request.raw_path
        timestamp = request.headers.get("X-AVA-Timestamp", "")
        nonce = request.headers.get("X-AVA-Nonce", "")
        signature = request.headers.get("X-AVA-Signature", "")
        if self._reading >= 8:
            raise Refused(429, "busy")
        self._reading += 1
        try:
            async with asyncio.timeout(5):
                if (not re.fullmatch(r"/[a-zA-Z0-9_./-]+", path)
                        or not re.fullmatch(r"[0-9]{1,12}", timestamp)
                        or not re.fullmatch(r"[0-9a-f]{32}", nonce)
                        or not re.fullmatch(r"[0-9a-f]{128}", signature)):
                    await asyncio.to_thread(self._require_pair)
                    raise Refused()
                if request.content_length and request.content_length > MAX_BODY:
                    raise Refused(413, "request_too_large")
                body = bytearray()
                async for chunk in request.content.iter_chunked(16384):
                    if len(body) + len(chunk) > MAX_BODY:
                        raise Refused(413, "request_too_large")
                    body.extend(chunk)
                raw = bytes(body)
                await asyncio.to_thread(self._verify, request.method, path, raw, timestamp, nonce, signature)
                return raw
        except TimeoutError:
            raise Refused(408, "timeout") from None
        finally:
            self._reading -= 1
