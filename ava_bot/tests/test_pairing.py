# SPDX-License-Identifier: Elastic-2.0
"""Standalone signer contract against shared data; no Core import is needed."""

import hashlib
import json
import os
from pathlib import Path
import stat
from concurrent.futures import ThreadPoolExecutor
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from ava_bot.pairing import BotPairing, PairingError, sign_bytes

VECTORS = Path(__file__).resolve().parents[2] / "tests/fixtures/chat_signing_vectors.json"


@pytest.fixture
def store(tmp_path):
    state = tmp_path / "state"
    public = tmp_path / "public"
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    return BotPairing(state=state, public=public)


def test_shared_vectors():
    doc = json.loads(VECTORS.read_bytes())
    for c in doc["vectors"]:
        raw = bytes.fromhex(c["body_hex"])
        headers = sign_bytes(
            bytes.fromhex(doc["test_seed_hex"]),
            c["method"],
            c["path"],
            raw,
            c["timestamp"],
            c["nonce"],
        )
        assert headers == {
            "Content-Type": "application/json",
            "X-AVA-Content-SHA256": c["sha256"],
            "X-AVA-Timestamp": c["timestamp"],
            "X-AVA-Nonce": c["nonce"],
            "X-AVA-Signature": c["signature_hex"],
        }


def test_first_start_parallel_reopen_and_explicit_rotation(store):
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(lambda _: store.ensure(), range(8))) == ["paired"] * 8
    private = store.state / "bot.key"
    pub = store.public / "bot.pub"
    before = pub.read_bytes()
    assert (
        stat.S_IMODE(private.stat().st_mode) == 0o600 and stat.S_IMODE(pub.stat().st_mode) == 0o644
    )
    assert set(p.name for p in store.public.iterdir()) == {"bot.pub"}
    raw, h = store.signed_json("POST", "/internal/chat/message", {"text": "example"})
    expected = "\n".join(
        (
            "POST",
            "/internal/chat/message",
            hashlib.sha256(raw).hexdigest(),
            h["X-AVA-Timestamp"],
            h["X-AVA-Nonce"],
        )
    ).encode()
    Ed25519PublicKey.from_public_bytes(before).verify(bytes.fromhex(h["X-AVA-Signature"]), expected)
    assert store.ensure() == "paired" and pub.read_bytes() == before
    assert store.rotate() == "paired" and pub.read_bytes() != before
    assert (
        h["X-AVA-Nonce"]
        != store.signed_json("POST", "/internal/chat/message", {})[1]["X-AVA-Nonce"]
    )


def test_interrupted_publish_recovers_and_unknown_identity_requires_explicit_repair(
    store, monkeypatch
):
    import ava_bot.pairing as pairing

    original = pairing.os.replace

    def fail(src, dst, **kwargs):
        if dst == "bot.key":
            raise OSError("synthetic interruption")
        return original(src, dst, **kwargs)

    monkeypatch.setattr(pairing.os, "replace", fail)
    with pytest.raises(PairingError):
        store.ensure()
    pub = store.public / "bot.pub"
    before = pub.read_bytes()
    assert (store.state / "bot.next").is_file()
    monkeypatch.setattr(pairing.os, "replace", original)
    assert store.ensure() == "paired" and pub.read_bytes() == before
    pub.write_bytes(b"X" * 32)
    with pytest.raises(PairingError):
        store.ensure()
    with pytest.raises(PairingError):
        store.signed_json("POST", "/internal/chat/message", {})
    assert pub.read_bytes() == b"X" * 32
    assert store.rotate() == "paired"


def test_storage_and_routes_fail_closed(store, tmp_path):
    assert store.ensure() == "paired"
    for method, path in [
        ("GET", "/internal/chat/message"),
        ("POST", "/api/assistant/tools"),
        ("POST", "/internal/chat/redeem?x=1"),
        ("POST", "/internal/chat/%6cink"),
        ("POST", "http://example.invalid/internal/chat/redeem"),
    ]:
        with pytest.raises(ValueError):
            store.signed_json(method, path, {})
    with pytest.raises(ValueError):
        store.signed_json("POST", "/internal/chat/message", {"text": "x" * 131072})
    private = store.state / "bot.key"
    private.chmod(0o644)
    with pytest.raises(PairingError):
        store.signed_json("POST", "/internal/chat/redeem", {})
    private.chmod(0o600)
    private.rename(tmp_path / "retained")
    private.symlink_to(tmp_path / "retained")
    with pytest.raises(PairingError):
        store.ensure()
    assert (tmp_path / "retained").is_file()
    with pytest.raises(PairingError):
        BotPairing(state=store.state, public=store.state).ensure()


def test_packaged_signer_stops_before_open_without_both_writable_mounts(monkeypatch):
    import ava_bot.pairing as pairing

    observed = []

    def mounted(path):
        observed.append(path)
        return path == pairing.STATE

    monkeypatch.setattr(pairing, "_mounted_rw", mounted)
    with pytest.raises(PairingError):
        BotPairing().ensure()
    assert observed == [pairing.STATE, pairing.PUBLIC]


def test_refreshing_a_different_pair_invalidates_previous_signatures(store):
    from cryptography.exceptions import InvalidSignature

    store.ensure()
    raw, first = store.signed_json("POST", "/internal/chat/redeem", {"code": "fixed"})
    old = (store.public / "bot.pub").read_bytes()
    store.rotate()
    new = (store.public / "bot.pub").read_bytes()
    message = "\n".join(
        (
            "POST",
            "/internal/chat/redeem",
            hashlib.sha256(raw).hexdigest(),
            first["X-AVA-Timestamp"],
            first["X-AVA-Nonce"],
        )
    ).encode("ascii")
    Ed25519PublicKey.from_public_bytes(old).verify(bytes.fromhex(first["X-AVA-Signature"]), message)
    with pytest.raises(InvalidSignature):
        Ed25519PublicKey.from_public_bytes(new).verify(
            bytes.fromhex(first["X-AVA-Signature"]), message
        )
