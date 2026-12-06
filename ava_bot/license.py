# SPDX-License-Identifier: Elastic-2.0
"""Offline AVA Bot entitlement. All times are UTC epoch seconds."""
import base64
from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DAY = 86_400
TRIAL = 30 * DAY
GRACE = 7 * DAY
PUBLIC_KEYS: Mapping[str, bytes] = {
    "86c21a71782bbf74e49cae29": bytes.fromhex("0510e9623c11eea32710a06b5ef089c15d27e89216c60e37efdad7e2a056d4a5"),
}


class InvalidLicense(ValueError):
    def __init__(self):
        super().__init__("The license key is invalid for this installation.")


@dataclass(frozen=True)
class VerifiedKey:
    name: str
    expires_at: int


@dataclass(frozen=True)
class LicenseStatus:
    state: Literal["idle", "trial", "licensed", "grace", "lapsed"]
    days_remaining: int
    warn: bool

    @property
    def allows_messages(self) -> bool:
        return self.state in {"trial", "licensed", "grace"}


def _decode(segment: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise InvalidLicense()
    raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != segment:
        raise InvalidLicense()
    return raw


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidLicense()
    return result


def verify_key(token: str, *, install_id: str, public_keys: Mapping[str, bytes] = PUBLIC_KEYS) -> VerifiedKey:
    """Verify the signed wire bytes before accepting any entitlement claims."""
    if not isinstance(token, str) or len(token) > 4096 or not install_id:
        raise InvalidLicense()
    try:
        version, encoded, signature = token.split(".")
        if version != "ava-license-v1":
            raise InvalidLicense()
        claims = json.loads(_decode(encoded).decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(claims, dict) or set(claims) != {"kid", "name", "exp", "install_id"}:
            raise InvalidLicense()
        kid = claims["kid"]
        if not isinstance(kid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kid):
            raise InvalidLicense()
        public = Ed25519PublicKey.from_public_bytes(public_keys[kid])
        public.verify(_decode(signature), f"{version}.{encoded}".encode("ascii"))
        name, expiry = claims["name"], claims["exp"]
        if (claims["install_id"] != install_id or not isinstance(name, str)
                or not 1 <= len(name.strip()) <= 200 or not name.isprintable()
                or type(expiry) is not int or not 0 < expiry < 2**53):
            raise InvalidLicense()
        return VerifiedKey(name.strip(), expiry)
    except (ValueError, TypeError, KeyError, RecursionError, InvalidSignature):
        raise InvalidLicense() from None


def license_status(*, first_connected_at: int | None, now: int, key: VerifiedKey | None = None) -> LicenseStatus:
    if first_connected_at is None and key is None:
        return LicenseStatus("idle", 0, False)
    trial_end = first_connected_at + TRIAL if first_connected_at is not None else None
    if key is not None and (trial_end is None or key.expires_at >= trial_end):
        state, expiry = "licensed", key.expires_at
    else:
        state, expiry = "trial", trial_end
    remaining = expiry - now
    if remaining > 0:
        return LicenseStatus(state, (remaining + DAY - 1) // DAY, remaining <= 8 * DAY)
    grace_left = remaining + GRACE
    if grace_left > 0:
        return LicenseStatus("grace", (grace_left + DAY - 1) // DAY, True)
    return LicenseStatus("lapsed", 0, True)
