"""AGENT_SIGNED: the optional assistant container's signed requests to Core.

The same boundary as the bot's, with the agent's key file, its fixed POST paths and its
own claim. Every selector (conversation, investigation, turn, epoch) travels in the
signed JSON body; a query string is refused. The signature authenticates the container
only; Core resolves the person from its own admitted-turn record.
"""
import hashlib
import re

from fastapi import HTTPException

from services.chat_boundary import ChatBoundary, ChatVerifier, _SIGNED_HEADERS, has_chat_identity
from src.core.admin_request_auth import AGENT_PUBLIC_KEY, Refused

PATHS = frozenset({
    "/internal/agent/bootstrap", "/internal/agent/health", "/internal/agent/context", "/internal/agent/complete",
    "/internal/agent/tool", "/internal/agent/action", "/internal/agent/reply", "/internal/agent/ack",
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


class AgentVerifier(ChatVerifier):
    def __init__(self, path=AGENT_PUBLIC_KEY, **options):
        options.setdefault("window", SKEW_SECONDS)
        options.setdefault("nonce_ttl", NONCE_SECONDS)
        super().__init__(path, **options)

    async def read_chat(self, request, actual, configured):
        claimed = request.headers.get("X-AVA-Key-Id", "")
        if not re.fullmatch(r"[0-9a-f]{16}", claimed) or claimed != self.public_fingerprint()[:16]:
            raise Refused()
        return await super().read_chat(request, actual, configured)


class AgentBoundary(ChatBoundary):
    paths = PATHS
    claim = CLAIM
    verifier_attr = "agent_verifier"
    peer_env = "AVA_AGENT_PEER_IP"
    required_headers = (*_SIGNED_HEADERS, "x-ava-key-id")

    @staticmethod
    def default_verifier():
        return AgentVerifier()
