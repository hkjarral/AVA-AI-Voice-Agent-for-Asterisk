# SPDX-License-Identifier: Elastic-2.0
"""The bot's HTTP client uses only the configured numeric gateway and signed bytes."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest

from ava_bot import core_client
from ava_bot.pairing import BotPairing


@pytest.mark.parametrize(
    "host", ["example.invalid", "8.8.8.8", "0.0.0.0", "127.0.0.1", "::1", "169.254.1.1"]
)
def test_core_host_must_be_numeric_private_bridge(host):
    with pytest.raises(ValueError):
        core_client.CoreClient(Mock(), host=host)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,data,error",
    [
        (200, b'{"ok":true}', None),
        (307, b"", core_client.CoreUnavailable),
        (409, b"", core_client.StaleConfiguration),
        (200, b"x" * 131073, core_client.CoreUnavailable),
    ],
)
async def test_core_transport_forwards_exact_signed_bytes_and_bounds_responses(
    tmp_path, monkeypatch, status, data, error
):
    state, public = tmp_path / "state", tmp_path / "public"
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    pairing = BotPairing(state=state, public=public)
    pairing.ensure()
    signer = Mock(wraps=pairing)
    request = []

    async def chunks(size):
        for i in range(0, len(data), size):
            yield data[i : i + size]

    @asynccontextmanager
    async def post(url, **options):
        request.append((url, options))
        yield SimpleNamespace(status=status, content=SimpleNamespace(iter_chunked=chunks))

    session = SimpleNamespace(post=post, close=AsyncMock())
    constructor = Mock(return_value=session)
    monkeypatch.setattr(core_client.aiohttp, "ClientSession", constructor)
    client = core_client.CoreClient(signer, host="172.31.248.1", port=3003)
    path, command = "/internal/chat/control", {"op": "handshake", "api_version": 1}
    try:
        if error:
            with pytest.raises(error):
                await client.post(path, command)
        else:
            assert await client.post(path, command) == {"ok": True}
    finally:
        await client.close()
    signer.signed_json.assert_called_once_with("POST", path, command)
    session.close.assert_awaited_once()
    assert constructor.call_args.kwargs["trust_env"] is False
    assert request[0][0] == "http://172.31.248.1:3003" + path
    opts = request[0][1]
    assert opts["allow_redirects"] is False
    assert opts["data"] == b'{"op":"handshake","api_version":1}'
    import hashlib

    assert opts["headers"]["X-AVA-Content-SHA256"] == hashlib.sha256(opts["data"]).hexdigest()


async def test_slow_business_requests_reserve_one_signed_slot_for_control():
    import asyncio

    client = core_client.CoreClient(Mock(), host="172.31.248.1")
    entered = []
    release = asyncio.Event()

    async def exchange(path, body):
        entered.append(path)
        await release.wait()
        return {"ok": True}

    client._post = exchange
    business = [asyncio.create_task(client.post("/internal/chat/message", {})) for _ in range(8)]
    control = None
    try:
        async with asyncio.timeout(0.3):
            while len(entered) < 3:
                await asyncio.sleep(0)
        control = asyncio.create_task(client.post("/internal/chat/control", {}))
        async with asyncio.timeout(0.3):
            while "/internal/chat/control" not in entered:
                await asyncio.sleep(0)
        assert len(entered) == 4
    finally:
        release.set()
        await asyncio.gather(*business, *((control,) if control else ()), return_exceptions=True)


async def test_large_core_reply_is_requested_uncompressed():
    import gzip
    import json

    from aiohttp import web

    body = {"kind": "card", "card": {"fields": [["Call feed", "x" * 2048]]}}

    async def message(request):
        # Core compresses any response over 1 KiB when the client offers gzip.
        raw = json.dumps(body).encode()
        if "gzip" in request.headers.get("Accept-Encoding", ""):
            return web.Response(body=gzip.compress(raw), headers={"Content-Encoding": "gzip"},
                                content_type="application/json")
        return web.Response(body=raw, content_type="application/json")

    app = web.Application()
    app.router.add_post("/internal/chat/message", message)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    signer = Mock(signed_json=Mock(return_value=(b"{}", {"X-AVA-Content-SHA256": "fixture"})))
    client = core_client.CoreClient(signer, host="172.31.248.1")
    client._origin = f"http://127.0.0.1:{port}"
    try:
        assert await client.post("/internal/chat/message", {}) == body
    finally:
        await client.close()
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('connector', 'CoreNotSent'), ('connect_timeout', 'CoreNotSent'),
    ('read_timeout', 'CoreUnavailable'), ('generic_timeout', 'CoreUnavailable'),
    ('reset', 'CoreUnavailable'), ('payload', 'CoreUnavailable'),
])
async def test_transport_only_marks_provable_before_write_failures_unsent(tmp_path, failure, expected):
    import asyncio
    import aiohttp
    state, public = tmp_path/'state', tmp_path/'public'
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    pairing = BotPairing(state=state, public=public)
    pairing.ensure()
    errors = {
        'connector': aiohttp.ClientConnectorError(SimpleNamespace(), OSError('synthetic refused')),
        'connect_timeout': aiohttp.ConnectionTimeoutError(),
        'read_timeout': aiohttp.SocketTimeoutError(),
        'generic_timeout': asyncio.TimeoutError(),
        'reset': aiohttp.ClientConnectionError(),
        'payload': aiohttp.ClientPayloadError(),
    }
    @asynccontextmanager
    async def post(url, **kwargs):
        raise errors[failure]
        yield
    client = core_client.CoreClient(pairing)
    client._session = SimpleNamespace(post=post, close=AsyncMock())
    with pytest.raises(core_client.CoreUnavailable) as caught:
        await client.post('/internal/chat/message', {'text': 'synthetic'})
    assert type(caught.value).__name__ == expected
    await client.close()
