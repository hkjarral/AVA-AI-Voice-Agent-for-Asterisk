# SPDX-License-Identifier: Elastic-2.0
"""Signed transport: the agent's own key, Core-signed verification, replay, skew and rotation."""

import base64
import hashlib
import json
import os
import stat

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import pytest

from ava_bot.harness.signing import (
    AGENT_PATHS, AgentKey, AgentKeyError, MAX_BODY, Rejected, RequestVerifier, SERVER_PATHS,
    TrustStore, encode, key_id, sign_bytes, wire,
)
from ava_bot.harness.signing import key_document, parse_keys
from ava_bot.tests.harness.conftest import CoreSigner, make_dirs, write_trust

SEED = bytes(range(32))
TS = "1700000000.000000000"
NONCE = "a" * 32


def test_wire_format_is_method_path_digest_timestamp_nonce():
    raw = b'{"a":1}'
    assert wire("POST", "/turn", raw, TS, NONCE) == (
        f"POST\n/turn\n{hashlib.sha256(raw).hexdigest()}\n{TS}\n{NONCE}".encode()
    )


def test_sign_bytes_headers_and_signature_verify():
    raw = b"{}"
    headers = sign_bytes(SEED, "POST", "/internal/agent/context", raw, TS, NONCE)
    assert set(headers) == {"Content-Type", "X-AVA-Signature", "X-AVA-Key-Id", "X-AVA-Timestamp", "X-AVA-Nonce"}
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    pub = Ed25519PrivateKey.from_private_bytes(SEED).public_key()
    raw_pub = pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert headers["X-AVA-Key-Id"] == key_id(raw_pub)
    pub.verify(bytes.fromhex(headers["X-AVA-Signature"]), wire("POST", "/internal/agent/context", raw, TS, NONCE))


def test_agent_path_set_is_exactly_the_contract():
    assert AGENT_PATHS == {f"/internal/agent/{n}" for n in ("bootstrap", "health", "context", "complete", "intent", "tool", "action", "cancel_pending", "reply", "ack", "investigation")}
    assert SERVER_PATHS == {"/turn", "/resume", "/cancel", "/revoke", "/health"}


@pytest.mark.parametrize("method,path", [("GET", "/internal/agent/context"), ("POST", "/internal/chat/message"), ("POST", "/internal/agent/context?x=1")])
def test_sign_refuses_other_methods_and_paths(method, path):
    with pytest.raises(ValueError):
        sign_bytes(SEED, method, path, b"{}", TS, NONCE)


def test_sign_refuses_oversize_and_bad_nonce():
    with pytest.raises(ValueError):
        sign_bytes(SEED, "POST", "/internal/agent/tool", b"x" * (MAX_BODY + 1), TS, NONCE)
    with pytest.raises(ValueError):
        sign_bytes(SEED, "POST", "/internal/agent/tool", b"{}", TS, "xyz")
    with pytest.raises(ValueError):
        encode({"text": "x" * (MAX_BODY + 1)})


def test_key_created_once_with_modes_and_reopened(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    first = key.ensure()
    assert key.ensure() == first == key.fingerprint()
    assert stat.S_IMODE((state / "agent.key").stat().st_mode) == 0o600
    assert stat.S_IMODE((public / "agent.json").stat().st_mode) == 0o644
    doc = json.loads((public / "agent.json").read_bytes())
    (entry,) = doc["keys"]
    raw = base64.b64decode(entry["public_key"])
    assert set(entry) == {"key_id", "public_key", "created_at"} and entry["key_id"] == key_id(raw)
    assert len(entry["key_id"]) == 16 and type(entry["created_at"]) is int
    assert first == hashlib.sha256(raw).hexdigest()
    assert {p.name for p in public.iterdir()} == {"agent.json"}


def test_public_key_restored_from_private_key(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    first = key.ensure()
    (public / "agent.json").unlink()
    assert key.ensure() == first


def test_public_key_without_private_key_is_refused(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    key.ensure()
    (state / "agent.key").unlink()
    with pytest.raises(AgentKeyError):
        key.ensure()


def test_mismatched_public_key_refuses_to_sign(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    key.ensure()
    path = public / "agent.json"
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    other = Ed25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    path.write_text(json.dumps(key_document(other, 1)))
    os.chmod(path, 0o644)
    with pytest.raises(AgentKeyError):
        key.signed_json("POST", "/internal/agent/health", {})


def test_private_dir_must_be_0700(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    os.chmod(state, 0o755)
    with pytest.raises(AgentKeyError):
        AgentKey(state=state, public=public).ensure()


def test_symlinked_key_is_refused(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    key.ensure()
    (state / "agent.key").rename(state / "real.key")
    os.symlink(state / "real.key", state / "agent.key")
    with pytest.raises(AgentKeyError):
        key.signed_json("POST", "/internal/agent/health", {})


def test_signed_json_verifies_with_published_key(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    key = AgentKey(state=state, public=public)
    key.ensure()
    raw, headers = key.signed_json("POST", "/internal/agent/reply", {"text": "héllo"})
    assert raw == '{"text":"héllo"}'.encode()
    (raw_pub,) = parse_keys((public / "agent.json").read_bytes()).values()
    pub = Ed25519PublicKey.from_public_bytes(raw_pub)
    pub.verify(bytes.fromhex(headers["X-AVA-Signature"]),
               wire("POST", "/internal/agent/reply", raw, headers["X-AVA-Timestamp"], headers["X-AVA-Nonce"]))


# -- Core -> agent verification -------------------------------------------------------


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def trust(tmp_path):
    _, _, trust = make_dirs(tmp_path)
    return trust


def _verifier(trust, clock=None):
    import time
    clock = clock or time.time
    return RequestVerifier(TrustStore(trust, clock=clock), clock=clock)


def _call(verifier, signer, path="/turn", raw=b"{}", query="", method="POST", headers=None, **kw):
    h = signer.headers(path, raw, **kw)
    h.update(headers or {})
    return verifier.verify(method, path, query, h, raw)


def test_core_signed_request_verifies(trust):
    signer = CoreSigner(trust)
    assert _call(_verifier(trust), signer) == key_id(signer.public)


def test_wrong_key_is_rejected(trust, tmp_path):
    CoreSigner(trust)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    stranger = CoreSigner(other_dir)
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust), stranger)
    assert exc.value.reason == "key"


def test_forged_key_id_with_wrong_signature_is_rejected(trust, tmp_path):
    signer = CoreSigner(trust)
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    stranger = CoreSigner(other_dir)
    raw = b"{}"
    h = stranger.headers("/turn", raw)
    h["X-AVA-Key-Id"] = key_id(signer.public)
    with pytest.raises(Rejected) as exc:
        _verifier(trust).verify("POST", "/turn", "", h, raw)
    assert exc.value.reason == "signature"


def test_tampered_body_is_rejected(trust):
    signer = CoreSigner(trust)
    h = signer.headers("/turn", b'{"a":1}')
    with pytest.raises(Rejected):
        _verifier(trust).verify("POST", "/turn", "", h, b'{"a":2}')


def test_signature_for_other_path_is_rejected(trust):
    signer = CoreSigner(trust)
    h = signer.headers("/cancel", b"{}")
    with pytest.raises(Rejected):
        _verifier(trust).verify("POST", "/revoke", "", h, b"{}")


def test_replay_is_rejected(trust):
    signer = CoreSigner(trust)
    verifier = _verifier(trust)
    h = signer.headers("/turn", b"{}")
    verifier.verify("POST", "/turn", "", h, b"{}")
    with pytest.raises(Rejected) as exc:
        verifier.verify("POST", "/turn", "", h, b"{}")
    assert exc.value.reason == "replay"


def test_nonce_expires_after_ten_minutes_but_skew_still_guards(trust):
    signer = CoreSigner(trust)
    clock = Clock(1_700_000_000.0)
    verifier = _verifier(trust, clock)
    h = signer.headers("/turn", b"{}", timestamp="1700000000.000000000")
    verifier.verify("POST", "/turn", "", h, b"{}")
    clock.now += 601
    with pytest.raises(Rejected) as exc:
        verifier.verify("POST", "/turn", "", h, b"{}")
    assert exc.value.reason == "skew"


@pytest.mark.parametrize("offset", [61, -61, 3600])
def test_skew_beyond_sixty_seconds_is_rejected(trust, offset):
    signer = CoreSigner(trust)
    clock = Clock(1_700_000_000.0)
    ts = f"{1_700_000_000 + offset}.000000000"
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust, clock), signer, timestamp=ts)
    assert exc.value.reason == "skew"


@pytest.mark.parametrize("offset", [59, -59, 0])
def test_skew_within_sixty_seconds_is_accepted(trust, offset):
    signer = CoreSigner(trust)
    clock = Clock(1_700_000_000.0)
    _call(_verifier(trust, clock), signer, timestamp=f"{1_700_000_000 + offset}.000000000")


def test_query_string_is_rejected(trust):
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust), CoreSigner(trust), query="conversation=x")
    assert exc.value.status == 400


@pytest.mark.parametrize("method,status", [("GET", 405), ("PUT", 405)])
def test_non_post_is_rejected(trust, method, status):
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust), CoreSigner(trust), method=method)
    assert exc.value.status == status


def test_unknown_path_is_rejected(trust):
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust), CoreSigner(trust), path="/internal/agent/tool")
    assert exc.value.status == 404


def test_wrong_content_type_and_oversize(trust):
    signer = CoreSigner(trust)
    with pytest.raises(Rejected) as exc:
        _call(_verifier(trust), signer, headers={"Content-Type": "text/plain"})
    assert exc.value.status == 415
    raw = b"x" * (MAX_BODY + 1)
    with pytest.raises(Rejected) as exc:
        _verifier(trust).verify("POST", "/turn", "", signer.headers("/turn", raw), raw)
    assert exc.value.status == 413


@pytest.mark.parametrize("header", ["X-AVA-Signature", "X-AVA-Key-Id", "X-AVA-Timestamp", "X-AVA-Nonce"])
def test_missing_or_malformed_headers_are_rejected(trust, header):
    signer = CoreSigner(trust)
    with pytest.raises(Rejected):
        _call(_verifier(trust), signer, headers={header: "zz"})


def test_empty_trust_rejects_everything(trust, tmp_path):
    other = tmp_path / "o"
    other.mkdir()
    with pytest.raises(Rejected):
        _call(_verifier(trust), CoreSigner(other))


def test_key_id_is_first_16_hex_of_sha256():
    raw = bytes(range(32))
    assert key_id(raw) == hashlib.sha256(raw).hexdigest()[:16]


def test_rotation_both_keys_accepted_until_not_after(trust, tmp_path):
    clock = Clock(10_000_000.0)
    old = CoreSigner(trust, publish=False)
    new = CoreSigner(trust, publish=False)
    write_trust(trust, [(old, 10_000_600), (new, None)])
    store = TrustStore(trust, clock=clock)
    assert set(store.keys()) == {key_id(old.public), key_id(new.public)}
    clock.now = 10_000_600
    assert set(store.keys()) == {key_id(new.public)}


def test_rotation_old_key_rejected_after_not_after_via_verifier(trust):
    clock = Clock(10_000_000.0)
    old = CoreSigner(trust, publish=False)
    new = CoreSigner(trust, publish=False)
    write_trust(trust, [(old, 10_000_600), (new, None)])
    verifier = RequestVerifier(TrustStore(trust, clock=clock), clock=clock)
    _call(verifier, old, timestamp="10000000.000000000")
    _call(verifier, new, timestamp="10000000.000000000")
    clock.now += 601
    ts = f"{int(clock.now)}.000000000"
    with pytest.raises(Rejected):
        _call(verifier, old, timestamp=ts)
    _call(verifier, new, timestamp=ts)


def test_expired_only_key_trusts_nothing(trust):
    clock = Clock(10_000_000.0)
    only = CoreSigner(trust, publish=False)
    write_trust(trust, [(only, 9_999_999)])
    assert TrustStore(trust, clock=clock).keys() == {}


def test_atomic_rewrite_is_picked_up(trust):
    first = CoreSigner(trust)
    store = TrustStore(trust)
    assert set(store.keys()) == {key_id(first.public)}
    second = CoreSigner(trust)
    assert set(store.keys()) == {key_id(second.public)}
    assert not (trust / ".keys.json.tmp").exists()


@pytest.mark.parametrize("mutate", [
    lambda e: e.update(key_id="0" * 16),
    lambda e: e.update(public_key="not base64!"),
    lambda e: e.update(public_key=base64.b64encode(b"x" * 10).decode()),
    lambda e: e.pop("created_at"),
    lambda e: e.update(not_after="later"),
])
def test_malformed_trust_entries_skipped(trust, mutate):
    signer = CoreSigner(trust)
    doc = json.loads((trust / "keys.json").read_text())
    mutate(doc["keys"][0])
    (trust / "keys.json").write_text(json.dumps(doc))
    assert TrustStore(trust).keys() == {}


def test_trust_file_symlink_or_writable_is_refused(trust, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    CoreSigner(outside)
    os.symlink(outside / "keys.json", trust / "keys.json")
    assert TrustStore(trust).keys() == {}
    (trust / "keys.json").unlink()
    CoreSigner(trust)
    os.chmod(trust / "keys.json", 0o666)
    assert TrustStore(trust).keys() == {}


def test_trust_garbage_and_oversize_refused(trust):
    (trust / "keys.json").write_text("{not json")
    assert TrustStore(trust).keys() == {}
    (trust / "keys.json").write_text(json.dumps({"keys": [], "pad": "x" * 5000}))
    assert TrustStore(trust).keys() == {}


def test_world_writable_trust_dir_is_untrusted(trust):
    CoreSigner(trust)
    os.chmod(trust, 0o777)
    try:
        assert TrustStore(trust).keys() == {}
    finally:
        os.chmod(trust, 0o755)


def test_nonce_cache_is_per_key(trust):
    a = CoreSigner(trust, publish=False)
    b = CoreSigner(trust, publish=False)
    write_trust(trust, [(a, None), (b, None)])
    verifier = _verifier(trust)
    _call(verifier, a, nonce="b" * 32)
    _call(verifier, b, nonce="b" * 32)


def test_intent_signatures_bind_the_specific_path():
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    path = "/internal/agent/intent"
    headers = sign_bytes(SEED, "POST", path, b"{}", TS, NONCE)
    pub = Ed25519PrivateKey.from_private_bytes(SEED).public_key()
    pub.verify(bytes.fromhex(headers["X-AVA-Signature"]), wire("POST", path, b"{}", TS, NONCE))
    with pytest.raises(InvalidSignature):
        pub.verify(bytes.fromhex(headers["X-AVA-Signature"]), wire("POST", "/internal/agent/tool", b"{}", TS, NONCE))
    with pytest.raises(ValueError):
        sign_bytes(SEED, "POST", "/internal/agent/intent/unknown", b"{}", TS, NONCE)
