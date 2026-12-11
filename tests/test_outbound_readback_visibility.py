"""Actual-client redirect and queued-variable visibility regressions for #614."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
import pytest

from src.ari_client import ARIClient, ARICommandResponse
from src.engine import Engine
from tests.test_outbound_readback_receipts import Response, http_client
from tests.test_outbound_safety_net import _make_engine


@pytest.mark.asyncio
async def test_real_redirect_cannot_prove_original_channel_loss_but_legacy_still_follows():
    requests = []

    async def variable(request):
        requests.append((request.method, request.path))
        if request.method == "POST":
            return web.json_response({"message": "proxy write route missing"}, status=404)
        raise web.HTTPFound("/stale")

    async def stale(request):
        requests.append((request.method, request.path))
        return web.json_response({"message": "Channel not found"}, status=404)

    app = web.Application()
    app.router.add_route("*", "/ari/channels/channel-1/variable", variable)
    app.router.add_get("/stale", stale)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        client = ARIClient.__new__(ARIClient)
        client.http_url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/ari"
        async with aiohttp.ClientSession() as session:
            client.http_session = session
            legacy = await client.send_command("GET", "channels/channel-1/variable")
            assert legacy["status"] == 404 and "Channel not found" in legacy["reason"]
            assert requests == [("GET", "/ari/channels/channel-1/variable"), ("GET", "/stale")]
            requests.clear()
            receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
            assert receipt.http_status == 302 and receipt.payload is None
            assert requests == [("GET", "/ari/channels/channel-1/variable")]
            requests.clear()
            engine = _make_engine()
            old_write = engine.ari_client.set_channel_var_result
            old_read = engine.ari_client.get_channel_var_response

            async def write(channel, variable, value):
                if variable == "AAVA_LEAD_NAME":
                    return await client.set_channel_var_result(channel, variable, value)
                return await old_write(channel, variable, value)

            async def read(channel, variable):
                if variable == "AAVA_LEAD_NAME":
                    return await client.get_channel_var_response(channel, variable)
                return await old_read(channel, variable)

            engine.ari_client.set_channel_var_result = write
            engine.ari_client.get_channel_var_response = read
            await engine._handle_outbound_answered("channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"])
            engine.ari_client.continue_in_dialplan.assert_awaited_once()
            engine.ari_client.hangup_channel.assert_not_awaited()
            assert requests == [("POST", "/ari/channels/channel-1/variable"), ("GET", "/ari/channels/channel-1/variable")]
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,expected", [
    ("Provided channel was not found", "channel_missing"),
    ("Channel not found", "channel_missing"),
    ("Provided variable was not found", "missing_var"),
    ("proxy route missing", "indeterminate"),
])
async def test_actual_asterisk_channel_and_variable_404_messages_remain_distinct(reason, expected):
    engine = Engine.__new__(Engine)
    engine.ari_client = http_client(Response(404, {"message": reason}))
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == (expected, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
async def test_actual_channel_gone_post404_stops_immediately(required):
    client = http_client(Response(404, {"message": "Provided channel was not found"}), Response(404, {"message": "Channel not found"}))
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_LEAD_NAME", "Synthetic", required=required) == "channel_missing"


def queued_client(first, *, retry=False, repeat=False):
    calls = []
    posts, reads = 0, 0
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"

    @asynccontextmanager
    async def request(method, resource, **options):
        nonlocal posts, reads
        calls.append(method)
        if method == "POST":
            posts += 1
            yield Response(500, {}) if retry and posts == 1 else Response(204, None)
        else:
            reads += 1
            if retry and reads == 1:
                yield Response(404, {"message": "Provided variable was not found"})
            elif repeat or reads == (2 if retry else 1):
                yield first
            else:
                yield Response(200, {"value": "1"})

    client.http_session = SimpleNamespace(request=request)
    return client, calls


@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("first", [Response(404, {"message": "Provided variable was not found"}), Response(200, {"value": "0"})], ids=["missing", "stale"])
async def test_accepted_write_polls_visibility_without_another_post(first, retry):
    engine = Engine.__new__(Engine)
    engine.ari_client, calls = queued_client(first, retry=retry)
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True) == "confirmed"
    assert calls == (["POST", "GET", "POST", "GET", "GET"] if retry else ["POST", "GET", "GET"])


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [Response(404, {"message": "Provided variable was not found"}), Response(200, {"value": "0"})], ids=["missing", "stale"])
async def test_persistent_visibility_failure_expires_original_deadline_without_post_retry(monkeypatch, first):
    import src.engine as em
    monkeypatch.setattr(em, "OUTBOUND_SAFETY_NET_RECONCILIATION_TIMEOUT_SECONDS", 0.07)
    engine = Engine.__new__(Engine)
    engine.ari_client, calls = queued_client(first, repeat=True)
    start = asyncio.get_running_loop().time()
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True) == "unconfirmed"
    assert 0.06 <= asyncio.get_running_loop().time() - start < 0.3
    assert calls.count("POST") == 1 and 1 < calls.count("GET") <= 3


@pytest.mark.asyncio
@pytest.mark.parametrize("reason,expected", [("Provided channel was not found", "channel_missing"), ("proxy route missing", "unconfirmed")])
async def test_accepted_write_does_not_poll_channel_loss_or_unknown_404(reason, expected):
    calls = []
    client = http_client(Response(404, {"message": reason}), Response(204, None))
    original = client.get_channel_var_response
    async def read(*args):
        calls.append("GET")
        return await original(*args)
    client.get_channel_var_response = read
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True) == expected
    assert calls == ["GET"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 404, 409])
async def test_explicit_rejection_cannot_become_success_even_when_matching(status):
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(set_channel_var_result=AsyncMock(return_value=(False, status)),
        get_channel_var_response=AsyncMock(return_value=ARICommandResponse(200, payload={"value": "1"})))
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True) == "rejected"
    assert engine.ari_client.set_channel_var_result.await_count == 1
    assert engine.ari_client.get_channel_var_response.await_count == int(status == 404)


@pytest.mark.asyncio
async def test_visibility_poll_propagates_cancellation_and_keeps_single_post(monkeypatch):
    import src.engine as em
    poll_sleep = asyncio.Event()
    async def wait_in_poll(_seconds):
        poll_sleep.set()
        await asyncio.Future()
    monkeypatch.setattr(em.asyncio, "sleep", wait_in_poll)
    first_read = asyncio.Event()
    async def read(*_):
        first_read.set()
        return ARICommandResponse(404, reason="Provided variable was not found")
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(set_channel_var_result=AsyncMock(return_value=(True, 204)), get_channel_var_response=AsyncMock(side_effect=read))
    task = asyncio.create_task(engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True))
    try:
        await asyncio.wait_for(poll_sleep.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        assert engine.ari_client.set_channel_var_result.await_count == 1
        assert engine.ari_client.get_channel_var_response.await_count == 1
    finally:
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)


@pytest.mark.asyncio
async def test_visibility_poll_stops_after_owner_retirement_before_new_get():
    retired = False
    async def read(*_):
        nonlocal retired
        retired = True
        return ARICommandResponse(404, reason="Provided variable was not found")
    async def owner_retired():
        return retired
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(set_channel_var_result=AsyncMock(return_value=(True, 204)), get_channel_var_response=AsyncMock(side_effect=read))
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True, owner_retired=owner_retired) == "retired"
    assert engine.ari_client.set_channel_var_result.await_count == engine.ari_client.get_channel_var_response.await_count == 1


@pytest.mark.asyncio
async def test_fallback_read_exception_omits_arbitrary_private_exception_text(monkeypatch):
    import src.engine as em
    logs = []
    class Logger:
        def warning(self, message, **kwargs):
            logs.append((message, kwargs))
    monkeypatch.setattr(em, "logger", Logger())
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(get_channel_var_response=AsyncMock(side_effect=RuntimeError("SyntheticPrivateName-978")))
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == ("indeterminate", "")
    assert len(logs) == 1 and logs[0][1]["exc_info"] is False
    assert "SyntheticPrivateName-978" not in repr(logs)


@pytest.mark.asyncio
async def test_accepted_retry_visibility_uses_only_original_remaining_budget(monkeypatch):
    import src.engine as em
    monkeypatch.setattr(em, "OUTBOUND_SAFETY_NET_RECONCILIATION_TIMEOUT_SECONDS", 0.08)
    posts, reads = [], []
    async def write(*_):
        posts.append(1)
        return (None, 500) if len(posts) == 1 else (True, 204)
    async def read(*_):
        reads.append(1)
        if len(reads) == 1:
            await asyncio.sleep(0.05)
        return ARICommandResponse(404, reason="Provided variable was not found")
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(set_channel_var_result=write, get_channel_var_response=read)
    started = asyncio.get_running_loop().time()
    assert await engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True) == "unconfirmed"
    assert 0.07 <= asyncio.get_running_loop().time() - started < 0.5
    assert len(posts) == 2 and len(reads) == 2


@pytest.mark.asyncio
async def test_owner_retirement_during_poll_sleep_prevents_another_read(monkeypatch):
    import src.engine as em
    entered, release = asyncio.Event(), asyncio.Event()
    retired = False
    async def poll_sleep(_seconds):
        entered.set()
        await release.wait()
    monkeypatch.setattr(em.asyncio, "sleep", poll_sleep)
    async def owner_retired():
        return retired
    engine = Engine.__new__(Engine)
    engine.ari_client = SimpleNamespace(set_channel_var_result=AsyncMock(return_value=(True, 204)), get_channel_var_response=AsyncMock(return_value=ARICommandResponse(200, payload={"value":"0"})))
    task = asyncio.create_task(engine._apply_outbound_safety_net_var("channel-1", "AAVA_CONSENT_ENABLED", "1", required=True, verify_readback=True, owner_retired=owner_retired))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        retired = True
        release.set()
        assert await asyncio.wait_for(asyncio.shield(task), timeout=5) == "retired"
        assert engine.ari_client.set_channel_var_result.await_count == engine.ari_client.get_channel_var_response.await_count == 1
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5)
