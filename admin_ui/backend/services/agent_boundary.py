"""AGENT_SIGNED: the optional assistant container's signed requests to Core.

The same boundary as the bot's, with the agent's key file, its fixed POST paths and its
own claim. Every selector (conversation, investigation, turn, epoch) travels in the
signed JSON body; a query string is refused. The signature authenticates the container
only; Core resolves the person from its own admitted-turn record.
"""
import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import stat
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import HTTPException

from services.chat_boundary import ChatBoundary, ChatVerifier, has_chat_identity
from services.agent_peers import accepted_peer, peers
from src.core import admin_request_auth
from src.core.admin_request_auth import AGENT_PUBLIC_KEY, MAX_BODY, Refused

PATHS = frozenset({
    "/internal/agent/bootstrap", "/internal/agent/health", "/internal/agent/context", "/internal/agent/complete", "/internal/agent/intent",
    "/internal/agent/tool", "/internal/agent/action", "/internal/agent/reply", "/internal/agent/ack",
    "/internal/agent/investigation", "/internal/agent/cancel_pending",
})
CLAIM = "ava.agent"
SKEW_SECONDS = 60
NONCE_SECONDS = 600


def key_id(raw_public):
    """The short identifier both directions put in X-AVA-Key-Id."""
    return hashlib.sha256(raw_public).hexdigest()[:16]


def has_agent_identity(scope):
    return has_chat_identity(scope, claim=CLAIM, paths=PATHS)


def verified_agent_body(request):
    if not has_agent_identity(request.scope):
        raise HTTPException(403, "Signed agent credential required")
    return request.scope[CLAIM][2]


def read_key_file(path):
    """Parse the agent's ``agent.json`` (addendum L1): exactly one key whose id matches it."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or not 0 < info.st_size <= 4096:
            raise ValueError
        document = json.loads(os.read(fd, 4097))
        identity = (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)
    finally:
        os.close(fd)
    keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys, list) or len(keys) != 1 or not isinstance(keys[0], dict):
        raise ValueError
    try:
        raw = base64.b64decode(keys[0].get("public_key", ""), validate=True)
    except (binascii.Error, TypeError):
        raise ValueError from None
    if len(raw) != 32 or keys[0].get("key_id") != key_id(raw):
        raise ValueError
    return identity, raw


class _Headers:
    def __init__(self, headers, digest):
        self.headers, self.digest = headers, digest

    def get(self, name, default=None):
        return self.digest if name.lower() == "x-ava-content-sha256" else self.headers.get(name, default)


class _Body:
    def __init__(self, raw):
        self.raw = raw

    async def iter_chunked(self, size):
        yield self.raw


class AgentVerifier(ChatVerifier):
    def __init__(self, path=AGENT_PUBLIC_KEY, **options):
        options.setdefault("window", SKEW_SECONDS)
        options.setdefault("nonce_ttl", NONCE_SECONDS)
        super().__init__(path, **options)

    def _key(self):
        try:
            if self.path == AGENT_PUBLIC_KEY and not admin_request_auth.has_trust_mount(
                    self.path.parent, "ro", admin_request_auth._MOUNTINFO):
                raise ValueError
            identity, raw = read_key_file(self.path)
            if identity != self._identity:
                self._public = Ed25519PublicKey.from_public_bytes(raw)
                self._identity = identity
            return self._public
        except (OSError, ValueError):
            raise Refused(503, "not_paired") from None

    async def read_chat(self, request, actual, configured):
        claimed = request.headers.get("X-AVA-Key-Id", "")
        if not re.fullmatch(r"[0-9a-f]{16}", claimed) or claimed != self.public_fingerprint()[:16]:
            raise Refused()
        matched = accepted_peer(actual, configured if isinstance(configured, (list, tuple)) else peers(configured))
        if matched is None:
            raise Refused(403, "forbidden")
        return await super().read_chat(request, actual, matched)

    async def _read_signed_body(self, request):
        """The agent signs SHA256(body) without a digest header: read the bounded body first."""
        if request.content_length and request.content_length > MAX_BODY:
            raise Refused(413, "request_too_large")
        body = bytearray()
        try:
            async with asyncio.timeout(5):
                async for chunk in request.content.iter_chunked(16384):
                    if len(body) + len(chunk) > MAX_BODY:
                        raise Refused(413, "request_too_large")
                    body.extend(chunk)
        except TimeoutError:
            raise Refused(408, "timeout") from None
        digest = hashlib.sha256(body).hexdigest()
        stated = request.headers.get("X-AVA-Content-SHA256")
        if stated is not None and stated != digest:
            raise Refused()
        shim = SimpleNamespace(method=request.method, raw_path=request.raw_path, headers=_Headers(request.headers, digest),
                               content=_Body(bytes(body)), content_length=len(body))
        return await super()._read_signed_body(shim)


class AgentBoundary(ChatBoundary):
    paths = PATHS
    claim = CLAIM
    verifier_attr = "agent_verifier"
    peer_env = "AVA_AGENT_PEER_IP"
    required_headers = ("x-ava-nonce", "x-ava-timestamp", "x-ava-signature", "content-type", "x-ava-key-id")

    def __init__(self, app, *, verifier=None, peer_ip=None):
        super().__init__(app, verifier=verifier, peer_ip=peer_ip)
        self.peer_ip = peers(self.peer_ip)

    @staticmethod
    def default_verifier():
        return AgentVerifier()

    async def __call__(self, scope, receive, send):
        # Anything not from the container's bridge address is refused before its headers are read.
        if scope["type"] == "http" and scope.get("path", "") in self.paths and not _from_peer(
                scope.get("ava.socket_peer"), self.peer_ip):
            from starlette.responses import JSONResponse
            return await JSONResponse({"error": "forbidden"}, 403)(scope, receive, send)
        return await super().__call__(scope, receive, send)


def _from_peer(actual, configured):
    return accepted_peer(actual, configured) is not None
