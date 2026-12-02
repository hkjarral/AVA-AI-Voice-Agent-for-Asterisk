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


HEALTH = {'op': 'health', 'install_id': 'a' * 32, 'boot_id': 'b' * 32}
CONTROL = '/internal/chat/control'


def test_health_last_signed_floor_blocks_delayed_unknown_boot_clock_rollback(store, monkeypatch):
    store.ensure()
    clock = [100_000_000_001]
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: clock[0])
    # A accepted; B signed but its server handling is delayed beyond client timeout.
    store.signed_json('POST', CONTROL, HEALTH)
    clock[0] = 110_000_000_001
    _, delayed = store.signed_json('POST', CONTROL, {**HEALTH, 'boot_id': 'c' * 32})
    clock[0] = 105_000_000_001
    # C must not be signed below B, even though it is above accepted A.
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, {**HEALTH, 'boot_id': 'd' * 32})
    clock[0] = 110_000_000_001
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)
    clock[0] += 1
    _, recovered = store.signed_json('POST', CONTROL, HEALTH)
    assert recovered['X-AVA-Timestamp'] > delayed['X-AVA-Timestamp']


def test_health_floor_survives_reopen_rotation_and_scopes_to_install(store, monkeypatch):
    store.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 100_000_000_001)
    store.signed_json('POST', CONTROL, HEALTH)
    reopened = BotPairing(state=store.state, public=store.public)
    assert reopened.ensure() == 'paired'  # Retained installation / package restart.
    reopened.rotate()  # Old signing key may still be in Core's grace window.
    with pytest.raises(PairingError):
        reopened.signed_json('POST', CONTROL, HEALTH)
    reopened.signed_json('POST', CONTROL, {**HEALTH, 'install_id': 'e' * 32})
    # Unrelated signed traffic does not reserve Health's timestamp.
    reopened.signed_json('POST', '/internal/chat/message', {})


def test_concurrent_health_signers_share_install_floor(store, monkeypatch):
    store.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 100_000_000_001)
    def attempt(_):
        pairing = BotPairing(state=store.state, public=store.public)
        try:
            pairing.signed_json('POST', CONTROL, HEALTH)
            return True
        except PairingError:
            return False
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(attempt, range(8))) == 1


@pytest.mark.parametrize('corrupt', [b'broken', b'\x00' * 32, b'\xff' * 32])
def test_corrupt_health_floor_fails_closed(store, monkeypatch, corrupt):
    store.ensure()
    path = store.state / ('health-time.' + HEALTH['install_id'])
    path.write_bytes(corrupt)
    path.chmod(0o600)
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 100_000_000_001)
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)


def test_health_floor_is_durable_before_signature_emission(store, monkeypatch):
    import ava_bot.pairing as pairing
    store.ensure()
    now = 100_000_000_001
    monkeypatch.setattr(pairing.time, 'time_ns', lambda: now)
    real_sync, real_sign = pairing.os.fsync, pairing.sign_bytes
    synced = []
    def sync(fd):
        real_sync(fd)
        synced.append(fd)
    def sign(*args):
        assert len(synced) == 4  # Floor and marker: file then directory for each.
        floor = store.state / ('health-time.' + HEALTH['install_id'])
        assert int.from_bytes(floor.read_bytes(), 'big') == now
        assert stat.S_IMODE(floor.stat().st_mode) == 0o600
        return real_sign(*args)
    monkeypatch.setattr(pairing.os, 'fsync', sync)
    monkeypatch.setattr(pairing, 'sign_bytes', sign)
    store.signed_json('POST', CONTROL, HEALTH)


@pytest.mark.parametrize('failed_sync', [1, 2, 3, 4])
def test_health_floor_sync_failure_emits_no_signature(store, monkeypatch, failed_sync):
    import ava_bot.pairing as pairing
    store.ensure()
    real_sync = pairing.os.fsync
    calls = []
    def sync(fd):
        calls.append(fd)
        if len(calls) == failed_sync:
            raise OSError('synthetic durable storage failure')
        real_sync(fd)
    def forbidden(*args):
        pytest.fail('signature must not be emitted after a persistence failure')
    monkeypatch.setattr(pairing.os, 'fsync', sync)
    monkeypatch.setattr(pairing, 'sign_bytes', forbidden)
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)


def test_verified_whole_state_erase_removes_floor_before_new_link(store, monkeypatch):
    from ava_bot.erase import erase
    store.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 100_000_000_001)
    store.signed_json('POST', CONTROL, HEALTH)
    floor = store.state / ('health-time.' + HEALTH['install_id'])
    receipt = erase([store.state, store.public], 'f' * 32)
    assert not floor.exists()
    assert any(row['path'] == '0/' + floor.name for row in receipt['deleted'])
    # Erase is the explicit trust boundary; re-pair initializes new local state.
    store.ensure()
    store.signed_json('POST', CONTROL, HEALTH)


@pytest.mark.parametrize('install', [None, '', 'invalid', 123])
def test_health_floor_requires_installation_scope(store, install):
    store.ensure()
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, {**HEALTH, 'install_id': install})


def test_initialized_health_floor_cannot_reset_by_missing_file(store, monkeypatch):
    store.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 110_000_000_001)
    store.signed_json('POST', CONTROL, HEALTH)
    (store.state / ('health-time.' + HEALTH['install_id'])).unlink()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 105_000_000_001)
    with pytest.raises(PairingError):
        BotPairing(state=store.state, public=store.public).signed_json('POST', CONTROL, HEALTH)


def test_health_floor_crash_before_marker_preserves_reservation_on_retry(store, monkeypatch):
    import ava_bot.pairing as pairing
    store.ensure()
    clock = [110_000_000_001]
    monkeypatch.setattr(pairing.time, 'time_ns', lambda: clock[0])
    original = pairing._write
    def crash(directory, name, data, mode):
        if name.startswith('health-time-initialized.'):
            raise OSError('synthetic interruption between durable floor and marker')
        return original(directory, name, data, mode)
    monkeypatch.setattr(pairing, '_write', crash)
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)
    floor = store.state / ('health-time.' + HEALTH['install_id'])
    assert int.from_bytes(floor.read_bytes(), 'big') == clock[0]
    monkeypatch.setattr(pairing, '_write', original)
    store.rotate()
    clock[0] -= 1
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)
    clock[0] += 2
    store.signed_json('POST', CONTROL, HEALTH)
    assert (store.state / ('health-time-initialized.' + HEALTH['install_id'])).exists()


def test_corrupt_health_initialization_marker_is_not_legacy_reset(store):
    store.ensure()
    marker = store.state / ('health-time-initialized.' + HEALTH['install_id'])
    marker.write_bytes(b'x' * 32)
    marker.chmod(0o600)
    with pytest.raises(PairingError):
        store.signed_json('POST', CONTROL, HEALTH)


def test_copied_retained_state_keeps_health_floor(store, tmp_path, monkeypatch):
    import shutil
    store.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 110_000_000_001)
    store.signed_json('POST', CONTROL, HEALTH)
    state, public = tmp_path / 'retained-state', tmp_path / 'retained-public'
    shutil.copytree(store.state, state)
    shutil.copytree(store.public, public)
    retained = BotPairing(state=state, public=public)
    retained.ensure()
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', lambda: 105_000_000_001)
    with pytest.raises(PairingError):
        retained.signed_json('POST', CONTROL, HEALTH)


@pytest.mark.asyncio
async def test_runtime_clock_recovery_admits_only_after_signing_floor_passed(store, monkeypatch):
    from ava_bot.runtime import Runtime
    from ava_bot.tests.test_multi_runtime import Builder, Core
    store.ensure()
    clock = [110_000_000_001]
    def now():
        result = clock[0]
        clock[0] += 1
        return result
    monkeypatch.setattr('ava_bot.pairing.time.time_ns', now)
    core = Core()
    core.channels = {'telegram': core.channels['telegram']}
    baseline = core.post
    async def post(path, payload):
        if payload.get('op') == 'health':
            store.signed_json('POST', path, payload)
        result = await baseline(path, payload)
        if payload.get('op') == 'handshake':
            result['features'] = ['call_boot_id']
        return result
    core.post = post
    builder = Builder()
    runtime = Runtime(core, make_channel=builder.telegram, clock=lambda: 100)
    try:
        await runtime.refresh()
        await builder.adapters['telegram'].connect()
        previous = runtime.sessions['telegram']
        clock[0] = 105_000_000_001
        await runtime.refresh()
        assert 'telegram' not in runtime.sessions
        assert previous.authority is None
        clock[0] = 111_000_000_001
        await runtime.refresh()
        await builder.adapters['telegram'].connect()
        assert runtime.sessions['telegram'].authority is not None
        assert runtime.sessions['telegram'].boot_id != previous.boot_id
    finally:
        await runtime.close()
