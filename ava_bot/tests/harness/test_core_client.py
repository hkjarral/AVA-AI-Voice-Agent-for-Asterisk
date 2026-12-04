# SPDX-License-Identifier: Elastic-2.0
"""Core client: signed bytes, envelope in every body, 409 stale_turn, bounded responses."""

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from ava_bot.harness import AGENT_API_VERSION
from ava_bot.harness.core_client import CoreClient, CoreRejected, CoreUnavailable, Envelope, StaleTurn
from ava_bot.harness.signing import AgentKey
from ava_bot.tests.harness.conftest import make_dirs


@pytest.mark.parametrize("host", ["example.invalid", "8.8.8.8", "127.0.0.1", "169.254.1.1"])
def test_core_host_must_be_private_bridge(host):
    with pytest.raises(ValueError):
        CoreClient(object(), host=host)


def test_default_core_host_is_bridge_gateway():
    client = CoreClient(object())
    assert client._origin == "http://172.31.248.1:3003"


async def test_bootstrap_body_and_signature(harness):
    await harness.core.bootstrap("f" * 64)
    body = harness.fake.bodies("bootstrap")[-1]
    assert body == {"agent_pubkey_fingerprint": "f" * 64, "agent_api_version": AGENT_API_VERSION, "build": "source"}
    assert harness.fake.signature_failures == 0


async def test_envelope_in_every_turn_body_and_seq_grows(harness):
    seen = []

    async def persist(seq):
        seen.append(seq)
    env = Envelope("t9", "inv9", 4, 10, persist)
    await harness.core.context(env)
    await harness.core.tool(env, "system_health", {})
    await harness.core.reply(env, 1, "final", "hi", [])
    await harness.core.ack(env, "r1")
    for name in ("context", "tool", "reply", "ack"):
        body = harness.fake.bodies(name)[-1]
        assert body["turn_id"] == "t9" and body["investigation"] == "inv9" and body["conversation_epoch"] == 4
    assert seen == [11, 12, 13, 14]
    assert harness.fake.bodies("reply")[-1]["reply_seq"] == 1


async def test_complete_body_carries_messages_and_tools(harness):
    env = Envelope("t1", "inv1", 1)
    await harness.core.complete(env, [{"role": "user", "content": "x"}], [{"type": "function"}])
    body = harness.fake.bodies("complete")[-1]
    assert body["messages"] == [{"role": "user", "content": "x"}] and body["tools"] == [{"type": "function"}]
    assert set(body) == {"turn_id", "investigation", "conversation_epoch", "seq", "messages", "tools"}


async def test_409_raises_stale_turn(harness):
    harness.fake.stale_paths.add("tool")
    with pytest.raises(StaleTurn):
        await harness.core.tool(Envelope("t1", "inv1", 1), "x", {})


async def _server(handler):
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    return server


@pytest.fixture
def key(tmp_path):
    state, public, _ = make_dirs(tmp_path)
    k = AgentKey(state=state, public=public)
    k.ensure()
    return k


@pytest.mark.parametrize("status,body,expect", [
    (400, {"error": "bad_args"}, {"error": "bad_args"}),
    (403, {"error": "forbidden"}, {"error": "forbidden"}),
    (400, None, CoreRejected),
    (500, {"error": "x"}, CoreUnavailable),
    (307, None, CoreUnavailable),
    (200, ["not", "a", "dict"], CoreUnavailable),
])
async def test_status_mapping(key, status, body, expect):
    async def handler(request):
        await request.read()
        if body is None:
            return web.Response(status=status)
        return web.json_response(body, status=status)
    server = await _server(handler)
    client = CoreClient(key, origin=f"http://127.0.0.1:{server.port}")
    try:
        if isinstance(expect, dict):
            assert await client.tool(Envelope("t", "i", 1), "x", {}) == expect
        else:
            with pytest.raises(expect):
                await client.tool(Envelope("t", "i", 1), "x", {})
    finally:
        await client.close()
        await server.close()


async def test_oversize_response_is_refused(key):
    async def handler(request):
        return web.Response(body=b'{"a":"' + b"x" * (600 * 1024) + b'"}', content_type="application/json")
    server = await _server(handler)
    client = CoreClient(key, origin=f"http://127.0.0.1:{server.port}")
    try:
        with pytest.raises(CoreUnavailable):
            await client.health([])
    finally:
        await client.close()
        await server.close()


async def test_compressed_response_is_refused(key):
    async def handler(request):
        return web.Response(body=b"{}", headers={"Content-Encoding": "gzip", "Content-Type": "application/json"})
    server = await _server(handler)
    client = CoreClient(key, origin=f"http://127.0.0.1:{server.port}")
    try:
        with pytest.raises(CoreUnavailable):
            await client.health([])
    finally:
        await client.close()
        await server.close()


async def test_connection_refused_is_core_unavailable(key):
    client = CoreClient(key, origin="http://127.0.0.1:9")
    try:
        with pytest.raises(CoreUnavailable):
            await client.health([])
    finally:
        await client.close()


async def test_stale_turn_is_not_a_core_outage():
    assert not issubclass(StaleTurn, CoreUnavailable)


async def test_classifier_body_accepts_only_signed_turn_envelope(monkeypatch):
    client=CoreClient(object())
    seen=[]
    async def post(name,body,**kwargs):
        seen.append((name,body,kwargs))
        return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(client,'_post',post)
    env=Envelope('t1','inv1',3,7)
    result=await client.classify_intent(env)
    assert result['declared_intent']=='read'
    assert seen==[('intent',{'turn_id':'t1','investigation':'inv1','conversation_epoch':3,'seq':8},{'timeout':45})]
