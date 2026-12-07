import asyncio
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from src.core.admin_request_auth import AdminRequestVerifier, Refused, signature_input

PATH = "/assistant/complete"
BODY = b'{"sample":"data"}'
NOW = 1700000000


def publish(path, key):
    tmp = path.with_suffix(".new")
    tmp.write_bytes(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    os.replace(tmp, path)


def signed(key, *, path=PATH, method="POST", body=BODY, timestamp=NOW, nonce=None, peer="127.0.0.1"):
    nonce = nonce or os.urandom(16).hex()
    signature = key.sign(signature_input(method, path, body, str(timestamp), nonce))
    async def chunks(_):
        yield body
    return SimpleNamespace(method=method, raw_path=path, content_length=len(body),
        content=SimpleNamespace(iter_chunked=chunks),
        headers={"X-AVA-Content-SHA256":hashlib.sha256(body).hexdigest(), "X-AVA-Nonce": nonce, "X-AVA-Timestamp": str(timestamp), "X-AVA-Signature": signature.hex()},
        transport=Mock(get_extra_info=Mock(return_value=(peer, 12345))))


@pytest.fixture
def pair(tmp_path):
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "admin.pub"
    publish(path, key)
    return key, path, AdminRequestVerifier(path, clock=lambda: NOW)


def test_message_wire_format():
    assert signature_input("POST", PATH, BODY, "1700000000", "abcd") == (
        f"POST\n{PATH}\n{hashlib.sha256(BODY).hexdigest()}\n1700000000\nabcd".encode("ascii"))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["peer","proxy","token","wrong_key","timestamp","future","path","method","body","query"])
async def test_only_exact_signed_loopback_requests_admitted(pair, change):
    key, _, check = pair
    req = signed(Ed25519PrivateKey.generate() if change == "wrong_key" else key,
                 timestamp={"timestamp": NOW-31, "future": NOW+31}.get(change,NOW),
                 peer="192.0.2.1" if change in ("peer","proxy") else "::1")
    if change == "proxy":
        req.headers["X-Forwarded-For"] = "127.0.0.1"
    if change == "token":
        req.headers = {"Authorization":"Bearer fixture"}
    if change == "path":
        req.raw_path = "/agents/test/turn"
    if change == "query":
        req.raw_path += "?ignored=1"
    if change == "method":
        req.method = "GET"
    if change == "body":
        req.content = signed(key, body=b"other").content
    with pytest.raises(Refused) as caught:
        await check.read(req)
    assert (caught.value.status, caught.value.code) == (401,"unauthorized")


@pytest.mark.asyncio
async def test_concurrent_replay_and_saturated_cache_preserve_admitted_nonces(pair):
    key, path, _ = pair
    clock = [NOW]
    check = AdminRequestVerifier(path, clock=lambda: clock[0], capacity=1)
    def first():
        return signed(key, timestamp=NOW+30, nonce="b"*32)
    results = await asyncio.gather(*(check.read(first()) for _ in range(2)), return_exceptions=True)
    assert sum(result == BODY for result in results) == 1
    assert [r.status for r in results if isinstance(r, Refused)] == [401]
    with pytest.raises(Refused):
        await check.read(signed(key))
    clock[0] = NOW + 60
    with pytest.raises(Refused):
        await check.read(first())
    clock[0] += 1
    assert await check.read(signed(key, timestamp=clock[0])) == BODY


@pytest.mark.asyncio
async def test_missing_or_unreadable_authority_never_uses_cached_or_fallback_key(pair):
    key, path, check = pair
    assert await check.read(signed(key)) == BODY
    path.unlink()
    for state in ("absent","invalid","symlink"):
        if state == "invalid":
            path.write_bytes(b"invalid")
        if state == "symlink":
            path.rename(path.with_suffix(".other"))
            path.symlink_to(path.with_suffix(".other"))
        with pytest.raises(Refused) as caught:
            await check.read(signed(key))
        assert (caught.value.status, caught.value.code) == (503,"not_paired")


@pytest.mark.asyncio
async def test_rotation_before_body_completes_invalidates_old_signature(pair):
    old, path, check = pair
    assert await check.read(signed(old)) == BODY
    new = Ed25519PrivateKey.generate()
    req = signed(old)
    async def rotate(_):
        yield BODY[:1]
        publish(path, new)
        yield BODY[1:]
    req.content.iter_chunked = rotate
    with pytest.raises(Refused) as caught:
        await check.read(req)
    assert caught.value.status == 401
    assert await check.read(signed(new)) == BODY


@pytest.mark.asyncio
async def test_unpaired_engine_identifies_missing_trust_to_loopback_before_client_has_credentials(pair):
    key, path, check = pair
    path.unlink()
    request = signed(key)
    request.headers.clear()
    with pytest.raises(Refused) as caught:
        await check.read(request)
    assert (caught.value.status, caught.value.code) == (503, "not_paired")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/assistant/complete", "/agents/test/turn"])
async def test_mounted_routes_require_signature_before_calling_service(pair, path):
    from aiohttp import ClientSession, web
    from aiohttp.test_utils import TestServer
    from unittest.mock import AsyncMock
    from src.engine import Engine

    key, _, verifier = pair
    engine = Engine.__new__(Engine)
    engine._admin_request_verifier = verifier
    service = SimpleNamespace(handle=AsyncMock(return_value=web.json_response({"ok":True})))
    engine._agent_test_turns = engine._assistant_model = service
    app = web.Application()
    app.router.add_post("/assistant/complete", engine._assistant_complete_handler)
    app.router.add_post("/agents/test/turn", engine._agent_test_turn_handler)
    async with TestServer(app) as server, ClientSession() as client:
        async with client.post(server.make_url(path), data=BODY, headers={"Authorization":"Bearer fixture"}) as result:
            assert result.status == 401
            service.handle.assert_not_awaited()
        headers = signed(key, path=path).headers
        async with client.post(server.make_url(path), headers=headers, data=BODY) as result:
            assert result.status == 200
            assert service.handle.await_args.args[2] == BODY
        async with client.post(server.make_url(path), headers=headers, data=BODY) as result:
            assert result.status == 401
            service.handle.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["", "36 35 8:1 / /var/lib/ava-engine-trust rw - ext4 /dev/fixture rw"])
async def test_packaged_verifier_requires_its_own_read_only_mount(pair, monkeypatch, mount, tmp_path):
    import src.core.admin_request_auth as auth
    key, path, check = pair
    proc = tmp_path / "mountinfo"
    proc.write_text(mount)
    monkeypatch.setattr(auth, "_packaged", lambda path: True)
    monkeypatch.setattr(auth, "_MOUNTINFO", proc)
    with pytest.raises(Refused) as caught:
        await check.read(signed(key))
    assert (caught.value.status, caught.value.code) == (503, "not_paired")


@pytest.mark.asyncio
async def test_writable_by_other_identity_key_is_not_an_authority(pair):
    key, path, check = pair
    path.chmod(0o666)
    with pytest.raises(Refused) as caught:
        await check.read(signed(key))
    assert (caught.value.status, caught.value.code) == (503, "not_paired")


@pytest.mark.asyncio
async def test_restart_refuses_previously_signed_control_request(pair):
    key, path, old = pair
    req = signed(key)
    assert await old.read(req) == BODY
    new = AdminRequestVerifier(path, clock=lambda: NOW + .2)
    with pytest.raises(Refused) as caught:
        await new.read(req)
    assert caught.value.status == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(("peer","allowed"), [("::ffff:127.0.0.1",True),("::ffff:192.0.2.1",False)])
async def test_dual_stack_peer_uses_its_mapped_address(pair,peer,allowed):
    key, _, check = pair
    if allowed:
        assert await check.read(signed(key,peer=peer)) == BODY
    else:
        with pytest.raises(Refused):
            await check.read(signed(key,peer=peer))


@pytest.mark.asyncio
async def test_invalid_signature_is_checked_before_body_or_work_admission(pair):
    key, _, check = pair
    from unittest.mock import Mock
    req = signed(Ed25519PrivateKey.generate())
    req.content.iter_chunked = Mock(side_effect=AssertionError("Untrusted body was consumed"))
    with pytest.raises(Refused) as caught:
        await check.read(req)
    assert caught.value.status == 401
    req.content.iter_chunked.assert_not_called()
    assert await check.read(signed(key)) == BODY


@pytest.mark.asyncio
async def test_same_second_request_after_verifier_start_and_body_mismatch_retry(pair):
    key, path, _ = pair
    check=AdminRequestVerifier(path,clock=lambda: NOW+.25)
    request=signed(key,timestamp=f"{NOW}.250000001")
    original=request.content
    request.content=signed(key,body=b"incorrect").content
    with pytest.raises(Refused):
        await check.read(request)
    request.content=original
    assert await check.read(request)==BODY


@pytest.mark.asyncio
async def test_valid_header_requires_claimed_digest_and_does_not_read_on_mismatch(pair):
    key, _, check=pair
    for altered in (None, hashlib.sha256(b"other").hexdigest()):
        request=signed(key)
        if altered is None:
            request.headers.pop("X-AVA-Content-SHA256",None)
        else:
            request.headers["X-AVA-Content-SHA256"]=altered
        request.content.iter_chunked=Mock(side_effect=AssertionError("unverified content read"))
        with pytest.raises(Refused):
            await check.read(request)
        request.content.iter_chunked.assert_not_called()


@pytest.mark.asyncio
async def test_authenticated_body_slots_do_not_change_authentication_refusals(pair):
    key, _, check = pair
    finish = asyncio.Event()
    jobs = []
    try:
        for _ in range(8):
            started = asyncio.Event()
            req = signed(key)
            async def slow_body(_, entered=started):
                entered.set()
                await finish.wait()
                yield BODY
            req.content.iter_chunked = slow_body
            jobs.append(asyncio.create_task(check.read(req)))
            await asyncio.wait_for(started.wait(), 1)
        bad = signed(Ed25519PrivateKey.generate())
        bad.content_length = 1_000_000
        with pytest.raises(Refused) as refused:
            await check.read(bad)
        assert refused.value.status == 401
        with pytest.raises(Refused) as admitted:
            await check.read(signed(key))
        assert admitted.value.status == 429
    finally:
        finish.set()
        await asyncio.gather(*jobs)
    assert await check.read(signed(key)) == BODY
