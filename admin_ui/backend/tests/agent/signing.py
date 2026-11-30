"""An offline stand-in for the assistant container's signer (contract §B)."""
import hashlib
import secrets

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services.agent_boundary import key_id
from src.core.admin_request_auth import signature_input, signed_timestamp


class AgentKey:
    def __init__(self):
        self.private = Ed25519PrivateKey.generate()
        self.raw = self.private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.kid = key_id(self.raw)

    def write(self, path):
        path.write_bytes(self.raw)
        path.chmod(0o644)
        return path

    def headers(self, path, raw, *, timestamp=None, nonce=None, kid=None):
        timestamp = timestamp or signed_timestamp()
        nonce = nonce or secrets.token_hex(16)
        return {"Content-Type": "application/json", "X-AVA-Content-SHA256": hashlib.sha256(raw).hexdigest(),
                "X-AVA-Timestamp": timestamp, "X-AVA-Nonce": nonce, "X-AVA-Key-Id": kid or self.kid,
                "X-AVA-Signature": self.private.sign(signature_input("POST", path, raw, timestamp, nonce)).hex()}
