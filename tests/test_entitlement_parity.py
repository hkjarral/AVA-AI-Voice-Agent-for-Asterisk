"""D133: Core's licence evaluator and AVA Bot's give identical outcomes for the same inputs.

Both files are loaded by path, so neither product imports the other.
"""
import base64
import importlib.util
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ROOT = Path(__file__).resolve().parents[1]
DAY = 86_400
START = 1_800_000_000
INSTALL = "a" * 32


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BOT = _load("parity_bot_license", "ava_bot/license.py")
CORE = _load("parity_core_entitlement", "admin_ui/backend/services/entitlement.py")
SIGNER = Ed25519PrivateKey.generate()
KEYS = {"fixture-kid": SIGNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)}


def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def token(exp, install=INSTALL, kid="fixture-kid", name="Fixture Co"):
    claims = _b64(json.dumps({"kid": kid, "name": name, "exp": exp, "install_id": install}).encode())
    return f"ava-license-v1.{claims}.{_b64(SIGNER.sign(f'ava-license-v1.{claims}'.encode()))}"


def bot_outcome(first, now, key):
    verified = None
    if key is not None:
        try:
            verified = BOT.verify_key(key, install_id=INSTALL, public_keys=KEYS)
        except BOT.InvalidLicense:
            verified = None
    status = BOT.license_status(first_connected_at=first, now=now, key=verified)
    return status.state, status.days_remaining, status.warn


def core_outcome(first, now, key):
    expiry = CORE.key_expiry(key, INSTALL, KEYS) if key is not None else None
    return CORE.evaluate(first, now, expiry)


CASES = {
    "idle": (None, START, None),
    "trial": (START, START + 3 * DAY, None),
    "trial_warning": (START, START + 25 * DAY, None),
    "licensed": (START, START + 3 * DAY, token(START + 365 * DAY)),
    "licensed_without_trial": (None, START, token(START + 365 * DAY)),
    "licensed_warning": (START, START + 360 * DAY, token(START + 365 * DAY)),
    "grace": (START, START + 32 * DAY, None),
    "lapsed": (START, START + 40 * DAY, None),
    "key_shorter_than_trial": (START, START + 3 * DAY, token(START + 10 * DAY)),
    "key_lapsed_to_grace": (None, START + 3 * DAY, token(START + DAY)),
    "key_for_another_install": (START, START + 3 * DAY, token(START + 365 * DAY, install="b" * 32)),
    "unknown_key_id": (START, START + 3 * DAY, token(START + 365 * DAY, kid="other")),
    "tampered_key": (START, START + 3 * DAY, token(START + 365 * DAY)[:-2] + "AA"),
    "malformed_key": (START, START + 3 * DAY, "ava-license-v1.only-two"),
    "exact_trial_end": (START, START + 30 * DAY, None),
    "exact_grace_end": (START, START + 37 * DAY, None),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_core_and_bot_evaluators_agree(case):
    first, now, key = CASES[case]
    assert core_outcome(first, now, key) == bot_outcome(first, now, key)


def test_cases_cover_every_state():
    states = {bot_outcome(*CASES[case])[0] for case in CASES}
    assert states == {"idle", "trial", "licensed", "grace", "lapsed"}


def test_both_pin_the_same_production_key():
    assert dict(CORE.PUBLIC_KEYS) == dict(BOT.PUBLIC_KEYS)
