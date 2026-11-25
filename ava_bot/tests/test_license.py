# SPDX-License-Identifier: Elastic-2.0
import base64
import json
import socket

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ava_bot.license import InvalidLicense, license_status, verify_key

DAY = 86_400
START = 1_800_000_000
SITE = "synthetic-install"


def encode(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


@pytest.fixture
def issuer():
    private = Ed25519PrivateKey.generate()
    def issue(**changes):
        claims = {"install_id": SITE, "name": "Example operator", "exp": START + 60 * DAY, "kid": "fixture"}
        claims.update(changes)
        payload = encode(json.dumps(claims, separators=(",", ":")).encode())
        message = "ava-license-v1." + payload
        return message + "." + encode(private.sign(message.encode("ascii")))
    return issue, {"fixture": private.public_key().public_bytes_raw()}


@pytest.mark.parametrize("offset,state,remaining,warn", [
    (0, "trial", 30, False), (22 * DAY - 1, "trial", 9, False),
    (22 * DAY, "trial", 8, True), (30 * DAY - 1, "trial", 1, True),
    (30 * DAY, "grace", 7, True), (37 * DAY - 1, "grace", 1, True),
    (37 * DAY, "lapsed", 0, True),
])
def test_trial_boundaries(offset, state, remaining, warn):
    status = license_status(first_connected_at=START, now=START + offset)
    assert (status.state, status.days_remaining, status.warn) == (state, remaining, warn)
    assert status.allows_messages == (state != "lapsed")


def test_idle_install_never_starts_trial():
    assert license_status(first_connected_at=None, now=START).state == "idle"


def test_signed_key_renews_lapsed_bot_entirely_offline(issuer, monkeypatch):
    def unexpected(*_args, **_kwargs):
        raise AssertionError("network access during license check")
    monkeypatch.setattr(socket, "socket", unexpected)
    issue, keys = issuer
    verified = verify_key(issue(), install_id=SITE, public_keys=keys)
    assert verified.name == "Example operator"
    for day, state in [(40, "licensed"), (60, "grace"), (67, "lapsed")]:
        assert license_status(first_connected_at=START, now=START+day*DAY, key=verified).state == state


def test_short_key_does_not_cut_off_remaining_trial(issuer):
    issue, keys = issuer
    short = verify_key(issue(exp=START+DAY), install_id=SITE, public_keys=keys)
    assert license_status(first_connected_at=START, now=START+10*DAY, key=short).state == "trial"


@pytest.mark.parametrize("change", [
    {"install_id":"another-install"}, {"kid":"untrusted"}, {"exp":True}, {"exp":1.5},
    {"exp":0}, {"name":""}, {"name":"hidden\nvalue"}, {"extra":"unsupported"}
])
def test_rejects_invalid_claims_without_echoing_token(issuer, change):
    issue, keys = issuer
    token = issue(**change)
    with pytest.raises(InvalidLicense) as error:
        verify_key(token, install_id=SITE, public_keys=keys)
    assert token not in str(error.value)


def test_wrong_key_bad_signature_and_malformed_inputs(issuer):
    issue, keys = issuer
    token = issue()
    other = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    for candidate, public in [(token, {"fixture":other}), (token[:-8], keys), ("!" * 8000, keys),
                               ("ava-license-v1..", keys), (token+"=", keys)]:
        with pytest.raises(InvalidLicense):
            verify_key(candidate, install_id=SITE, public_keys=public)


def test_shipped_issuer_public_key_matches_its_fingerprint():
    from hashlib import sha256
    from ava_bot.license import PUBLIC_KEYS

    assert PUBLIC_KEYS
    for key_id, public_bytes in PUBLIC_KEYS.items():
        assert len(public_bytes) == 32
        assert key_id == sha256(public_bytes).hexdigest()[:24]
