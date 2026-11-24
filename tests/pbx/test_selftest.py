import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from src.audio.transports.codec import decode_wire_audio, encode_wire_audio
from src.core.pbx_selftest import SelfTests, marker_pcm, marker_detected, context_name


@pytest.mark.parametrize("codec,rate", [("ulaw", 8000), ("alaw", 8000), ("slin16", 16000)])
def test_marker_survives_g711_attenuation_and_leading_silence(codec, rate):
    original = marker_pcm(rate)
    attenuated = (np.frombuffer(original, dtype="<i2") * 0.09).astype("<i2").tobytes()
    received = decode_wire_audio(encode_wire_audio(attenuated, codec), codec)
    assert len(original) == 2 * rate
    assert marker_detected(bytes(2 * (rate // 7)) + received, rate)
    assert not marker_detected(bytes(2 * rate), rate)
    assert not marker_detected(
        np.random.default_rng(54).integers(-5000, 5000, rate, dtype="<i2").tobytes(), rate
    )
    assert not marker_detected(received[rate:] + received[:rate], rate)
    assert not marker_detected(received[:rate] * 2, rate)


@pytest.mark.asyncio
async def test_never_arrives_and_disallowed_route_fail_closed():
    tests = SelfTests(route_timeout=0.02)
    engine = SimpleNamespace(
        ari_client=SimpleNamespace(send_command=AsyncMock(return_value={"id": "accepted"}))
    )
    run = tests.start(engine, "desk")
    assert not tests.get(run)["finished"]
    with pytest.raises(ValueError, match="busy"):
        tests.start(engine, "desk")
    await tests.wait()
    result = tests.get(run)
    assert result["finished"] and result["route_reached"]["status"] == "fail"
    assert result["test_audio_exchanged"]["status"] == "unknown"
    args = engine.ari_client.send_command.call_args_list[0]
    assert args.kwargs["params"]["endpoint"] == "Local/s@from-ai-agent-desk/n"
    assert args.kwargs["params"]["context"] == "ava-selftest"
    assert args.kwargs["params"]["otherChannelId"] != args.kwargs["params"]["channelId"]
    assert context_name("x" * 64).startswith("from-ai-agent-") and len(context_name("x" * 64)) == 64
    with pytest.raises(ValueError, match="invalid_agent"):
        tests.start(engine, "outside@other")


@pytest.mark.asyncio
async def test_reserved_stasis_and_hangup_never_run_business_handlers():
    from src.core import SessionStore
    from src.engine import Engine

    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine._pre_stasis_channels = set()
    for name in (
        "_handle_caller_stasis_start_hybrid",
        "_handle_local_stasis_start_hybrid",
        "_cleanup_call",
        "_handle_outbound_channel_destroyed",
        "_handle_agent_action_stasis",
    ):
        setattr(engine, name, AsyncMock())
    for role in ("route", "echo", "media"):
        event = {
            "args": ["outbound"],
            "channel": {"id": f"ava-selftest-{'e'*32}-{role}", "name": "Local/s@fixture-2;2"},
        }
        await engine._handle_stasis_start(event)
        await engine._handle_stasis_end(event)
        await engine._handle_channel_destroyed(event)
    assert await engine.session_store.get_all_sessions() == []
    for name in (
        "_handle_caller_stasis_start_hybrid",
        "_handle_local_stasis_start_hybrid",
        "_cleanup_call",
        "_handle_outbound_channel_destroyed",
        "_handle_agent_action_stasis",
    ):
        getattr(engine, name).assert_not_awaited()


@pytest.mark.asyncio
async def test_signed_routes_validate_active_agent_and_retrieve_bounded_failure(tmp_path, monkeypatch):
    import hashlib
    import json
    import secrets
    from aiohttp import ClientSession
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from src.core import SessionStore
    from src.core.admin_request_auth import AdminRequestVerifier, signed_timestamp, signature_input
    from src.engine import Engine

    private = Ed25519PrivateKey.generate()
    path = tmp_path / "admin.pub"
    path.write_bytes(
        private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    path.chmod(0o644)
    engine = Engine.__new__(Engine)
    engine._admin_request_verifier = AdminRequestVerifier(path)
    engine.session_store = SessionStore()
    engine.transport_orchestrator = SimpleNamespace(
        agent_store=SimpleNamespace(has_active_slug=lambda slug: slug == "desk")
    )
    engine.ari_client = SimpleNamespace(
        send_command=AsyncMock(return_value={"status": 403, "reason": "private-fixture-detail"})
    )
    monkeypatch.setenv("HEALTH_BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("HEALTH_BIND_PORT", "0")
    await engine._start_health_server()
    origin = f"http://127.0.0.1:{engine._health_runner.addresses[0][1]}"

    async def request(client, method, route, body=None, signed=True):
        raw = b"" if body is None else json.dumps(body).encode()
        stamp, nonce = signed_timestamp(), secrets.token_hex(16)
        headers = (
            {
                "X-AVA-Timestamp": stamp,
                "X-AVA-Nonce": nonce,
                "X-AVA-Content-SHA256": hashlib.sha256(raw).hexdigest(),
                "X-AVA-Signature": private.sign(signature_input(method, route, raw, stamp, nonce)).hex(),
            }
            if signed
            else {}
        )
        async with client.request(method, origin + route, data=raw, headers=headers) as response:
            return response.status, await response.json()

    try:
        async with ClientSession() as client:
            base = "/pbx/selftest"
            assert (await request(client, "POST", base, {"agent": "desk"}, False))[0] == 401
            assert (await request(client, "POST", base, {"agent": "desk", "endpoint": "any"}))[0] == 400
            assert (await request(client, "POST", base, {"agent": "disabled"}))[0] == 404
            engine.ari_client.send_command.assert_not_called()
            status, data = await request(client, "POST", base, {"agent": "desk"})
            assert status == 202
            await engine.session_store.pbx_selftests.wait()
            route = f"{base}/{data['test_run_id']}"
            assert (await request(client, "GET", route, signed=False))[0] == 401
            status, result = await request(client, "GET", route)
            assert status == 200 and result["finished"] and result["route_reached"]["status"] == "fail"
            assert "private-fixture-detail" not in str(result)
            assert (await request(client, "GET", base + "/missing"))[0] == 404
    finally:
        await engine._health_runner.cleanup()


@pytest.mark.asyncio
async def test_cleanup_failure_is_visible_and_new_diagnostic_can_start():
    tests = SelfTests(route_timeout=0.01)

    async def send(method, resource, **kwargs):
        if method == "DELETE":
            return {"status": 503, "reason": "private-cleanup-error"}
        return {"status": 500}

    engine = SimpleNamespace(ari_client=SimpleNamespace(send_command=send))
    first = tests.start(engine, "desk")
    await tests.wait()
    result = tests.get(first)
    assert result["cleanup"]["status"] == "unknown" and "private-cleanup-error" not in str(result)
    second = tests.start(engine, "desk")
    assert second != first
    await tests.wait()


@pytest.mark.asyncio
async def test_immediate_shutdown_records_unstarted_diagnostic_without_origination():
    tests = SelfTests()
    engine = SimpleNamespace(ari_client=SimpleNamespace(send_command=AsyncMock()))
    key = tests.start(engine, "desk")
    await tests.close()
    assert tests.get(key)["finished"] and tests.current is None
    assert tests.get(key)["cleanup"]["status"] == "pass"
    engine.ari_client.send_command.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("binding, route_status", [("desk", "pass"), ("wrong", "fail")])
async def test_matching_local_leg_requires_the_selected_agent_and_run_variable(binding, route_status):
    diagnostics = SelfTests()

    async def send(method, resource, **kwargs):
        if method == "POST":
            run = diagnostics.current
            assert diagnostics.stasis(
                {"id": run.channel("echo"), "name": "Local/s@from-ai-agent-desk-1;1"}
            )
            assert not run.arrived.is_set()
            assert diagnostics.stasis(
                {
                    "id": run.channel("route"),
                    "name": "Local/s@from-ai-agent-desk-1;2",
                    "dialplan": {"context": "from-ai-agent-desk", "exten": "s"},
                }
            )
            return {"id": run.channel("echo")}
        if method == "GET":
            return {
                "value": (
                    diagnostics.current.id
                    if kwargs["params"]["variable"] == "AVA_SELFTEST_ID"
                    else binding
                )
            }
        return {"status": 204}

    engine = SimpleNamespace(
        ari_client=SimpleNamespace(send_command=send),
        call_media_lifecycle=SimpleNamespace(runtime=SimpleNamespace(kind="websocket")),
    )
    key = diagnostics.start(engine, "desk")
    await diagnostics.wait()
    result = diagnostics.get(key)
    assert (
        result["route_reached"]["status"] == route_status
        and result["test_audio_exchanged"]["status"] == "unknown"
    )
    assert result["cleanup"]["status"] == "pass"


@pytest.mark.asyncio
async def test_legacy_uppercase_agent_identity_is_preserved_in_local_route():
    tests = SelfTests()
    engine = SimpleNamespace(ari_client=SimpleNamespace(send_command=AsyncMock(return_value={"status": 404})))
    key = tests.start(engine, "LegacyDesk")
    await tests.wait()
    assert tests.get(key)["finished"]
    assert engine.ari_client.send_command.await_args_list[0].kwargs["params"]["endpoint"] == "Local/s@from-ai-agent-LegacyDesk/n"
