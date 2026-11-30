"""Core's own licence evaluator for the optional AVA agent (MIT; D133).

AVA Bot keeps its own evaluator in its own package. This one gives the same outcomes for
the same inputs (a shared fixture test runs both): a 30-day trial from the first bot
connection, a signed key for this installation, then 7 days of grace. Core only reads the
trial start and the saved key; nothing here starts or changes a trial, and voice never
depends on it. The module-level code needs only the standard library and cryptography.
"""
import base64
import json
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DAY = 86_400
TRIAL_DAYS = 30
GRACE_DAYS = 7
WARN_DAYS = 8
# The licence signing key, pinned by key id.
PUBLIC_KEYS = {"86c21a71782bbf74e49cae29": bytes.fromhex("0510e9623c11eea32710a06b5ef089c15d27e89216c60e37efdad7e2a056d4a5")}

UNKNOWN = {"state": "unknown", "days_left": None, "expiring": False}
# Public names, the same as the AVA Bot summary uses.
STATES = {"idle": "awaiting", "trial": "trial", "licensed": "licensed", "grace": "grace", "lapsed": "expired"}


def _segment(text):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != text:
        raise ValueError  # only the canonical encoding is accepted
    return raw


def _no_duplicates(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError
    return dict(pairs)


def key_expiry(token, install_id, public_keys=PUBLIC_KEYS):
    """The expiry of a valid key for this installation, or None for anything else."""
    try:
        if not isinstance(token, str) or len(token) > 4096 or not install_id:
            return None
        version, claims_text, signature = token.split(".")
        if version != "ava-license-v1":
            return None
        claims = json.loads(_segment(claims_text).decode("utf-8"), object_pairs_hook=_no_duplicates)
        if not isinstance(claims, dict) or set(claims) != {"kid", "name", "exp", "install_id"}:
            return None
        kid, name, expiry = claims["kid"], claims["name"], claims["exp"]
        if not isinstance(kid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kid) or kid not in public_keys:
            return None
        Ed25519PublicKey.from_public_bytes(public_keys[kid]).verify(
            _segment(signature), f"{version}.{claims_text}".encode("ascii"))
        valid_name = isinstance(name, str) and 1 <= len(name.strip()) <= 200 and name.isprintable()
        if claims["install_id"] != install_id or not valid_name or type(expiry) is not int or not 0 < expiry < 2**53:
            return None
        return expiry
    except (ValueError, TypeError, KeyError, RecursionError, InvalidSignature):
        return None


def evaluate(first_connected_at, now, expires_at=None):
    """(state, days_left, warn) from the trial start, the time and a verified key's expiry."""
    if first_connected_at is None and expires_at is None:
        return "idle", 0, False
    trial_end = None if first_connected_at is None else first_connected_at + TRIAL_DAYS * DAY
    # A key counts once it runs at least as long as the trial.
    licensed = expires_at is not None and (trial_end is None or expires_at >= trial_end)
    end = expires_at if licensed else trial_end
    left = end - now
    if left > 0:
        return ("licensed" if licensed else "trial"), -(-left // DAY), left <= WARN_DAYS * DAY
    left += GRACE_DAYS * DAY
    if left > 0:
        return "grace", -(-left // DAY), True
    return "lapsed", 0, True


def entitlement(now=None):
    """{state, days_left, expiring} for the agent lane; unknown when it cannot be read."""
    from contextlib import closing
    from services import chat_links
    try:
        with closing(chat_links._store()._connect()) as db:
            row = db.execute("SELECT install_id,first_connected_at,license_key FROM bot_install WHERE id=1").fetchone()
        if row is None:
            return dict(UNKNOWN)
        expiry = key_expiry(row["license_key"], row["install_id"]) if row["license_key"] else None
        state, days, warn = evaluate(row["first_connected_at"], int(time.time() if now is None else now), expiry)
    except Exception:
        return dict(UNKNOWN)
    return {"state": STATES[state], "days_left": days,
            "expiring": bool(warn and state in ("trial", "licensed", "grace"))}
