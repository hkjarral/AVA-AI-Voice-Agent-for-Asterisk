"""Authenticate a bot protocol request without granting any account permissions.

The bot runs on a dedicated Compose bridge. Check Uvicorn's original socket
peer before accepting a signed body. Core reads only the bot's public key.
"""
import ipaddress
import os
import re
from types import SimpleNamespace

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from services.signed_input import Input, json_object
from src.core.admin_request_auth import AdminRequestVerifier, CHAT_PUBLIC_KEY, Refused

PATHS = frozenset({"/internal/chat/redeem", "/internal/chat/message", "/internal/chat/control", "/internal/chat/deliveries", "/internal/chat/proposal-decision", "/internal/chat/live-calls"})
_SIGNED_HEADERS = ("x-ava-nonce", "x-ava-timestamp", "x-ava-content-sha256", "x-ava-signature", "content-type")
_CLAIM = object()


def has_chat_identity(scope, *, claim="ava.chat", paths=PATHS):
    admitted = scope.get(claim)
    return (
        isinstance(admitted, tuple)
        and len(admitted) == 3
        and admitted[0] is _CLAIM
        and scope.get("method") == "POST"
        and scope.get("path") in paths
        and admitted[1] == scope["path"]
    )


def verified_chat_body(request):
    if not has_chat_identity(request.scope):
        raise HTTPException(403, "Signed chat credential required")
    return request.scope["ava.chat"][2]


def verified_chat_timestamp(request):
    """The existing signed header, available only after boundary verification."""
    verified_chat_body(request)
    from src.core.admin_request_auth import _timestamp_ns
    return _timestamp_ns(request.headers['x-ava-timestamp'])


class ChatVerifier(AdminRequestVerifier):
    def __init__(self, path=CHAT_PUBLIC_KEY, **options):
        super().__init__(path, **options)

    async def read_chat(self, request, actual, configured):
        try:
            expected = ipaddress.ip_address(configured)
            peer = ipaddress.ip_address(actual[0])
            if isinstance(peer, ipaddress.IPv6Address) and peer.ipv4_mapped:
                peer = peer.ipv4_mapped
            if (peer != expected or not expected.is_private or expected.is_loopback
                    or expected.is_unspecified or expected.is_link_local or expected.is_multicast):
                raise ValueError
        except (ValueError, TypeError, IndexError):
            raise Refused(403, "forbidden") from None
        return await self._read_signed_body(request)


class ChatBoundary:
    """One signed service on a private bridge; the agent boundary reuses it with its own key, paths and claim."""
    paths = PATHS
    claim = "ava.chat"
    verifier_attr = "chat_verifier"
    peer_env = "AVA_CHAT_BOT_PEER_IP"
    required_headers = _SIGNED_HEADERS

    def __init__(self, app, *, verifier=None, peer_ip=None):
        self.app = app
        self.verifier = verifier or self.default_verifier()
        self.peer_ip = peer_ip if peer_ip is not None else os.getenv(self.peer_env)

    @staticmethod
    def default_verifier():
        return ChatVerifier()

    async def __call__(self, scope, receive, send):
        # Publish the exact verifier used by this middleware for bounded local
        # readiness diagnostics. Test/host-provided verifiers remain authoritative.
        state = getattr(scope.get("app"), "state", None)
        if state is not None and not hasattr(state, self.verifier_attr):
            setattr(state, self.verifier_attr, self.verifier)
        path = scope.get("path", "")
        if scope["type"] not in {"http", "websocket"} or path not in self.paths:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        headers = Headers(scope=scope)
        try:
            if any(name in headers for name in ("authorization", "cookie", "x-ava-on-behalf-of")):
                raise Refused(403, "forbidden")
            if scope["method"] != "POST" or scope.get("query_string") or scope.get("raw_path") != path.encode("ascii"):
                raise Refused()
            if any(len(headers.getlist(name)) != 1 for name in self.required_headers):
                raise Refused()
            if headers["content-type"].split(";", 1)[0].strip().lower() != "application/json":
                raise Refused(415, "invalid_request")
            lengths = headers.getlist("content-length")
            if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
                raise Refused(400, "invalid_request")
            request = SimpleNamespace(
                method="POST", raw_path=path, headers=headers, content=Input(receive),
                content_length=int(lengths[0]) if lengths else None,
            )
            verifier = getattr(getattr(scope.get("app"), "state", None), self.verifier_attr, self.verifier)
            raw = await verifier.read_chat(request, scope.get("ava.socket_peer"), self.peer_ip)
            body = json_object(raw)
        except Refused as exc:
            return await JSONResponse({"error": exc.code}, exc.status)(scope, receive, send)
        except (ValueError, TypeError, RecursionError):
            return await JSONResponse({"error": "invalid_request"}, 422)(scope, receive, send)
        return await self.app({**scope, self.claim: (_CLAIM, path, body)}, receive, send)
