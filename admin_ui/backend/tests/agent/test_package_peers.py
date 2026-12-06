"""Package cutover keeps both signed peers while incoming requests own pinning."""
import json

import pytest

from services import agent_client
from .test_agent_transport import site, body


@pytest.mark.parametrize("package", ["172.31.248.2", "10.44.0.2"])
def test_both_private_peers_pass_both_boundary_checks(site, monkeypatch, package):
    client, key, _, _ = site
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", package)
    raw = body()
    for peer in (package, "172.31.248.3"):
        assert client(peer).post("/internal/agent/context", content=raw,
                                headers=key.headers("/internal/agent/context", raw)).status_code == 200


def test_package_peer_still_requires_signature_key_id_and_unique_nonce(site, monkeypatch):
    client, key, _, _ = site
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "172.31.248.2")
    raw = body()
    headers = key.headers("/internal/agent/context", raw)
    assert client("172.31.248.2").post("/internal/agent/context", content=raw, headers=headers).status_code == 200
    assert client("172.31.248.2").post("/internal/agent/context", content=raw, headers=headers).status_code == 401
    headers = key.headers("/internal/agent/context", raw, kid="0" * 16)
    assert client("172.31.248.2").post("/internal/agent/context", content=raw, headers=headers).status_code == 401


def test_pin_candidates_and_rollback(monkeypatch):
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "10.44.0.2")
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "172.31.248.3")
    monkeypatch.setattr(agent_client, "_pinned", None)
    assert agent_client.base_urls() == ["http://10.44.0.2:3010", "http://172.31.248.3:3010"]
    agent_client.pin_peer(("10.44.0.2", 1234))
    assert agent_client.base_urls() == ["http://10.44.0.2:3010"]
    agent_client.pin_peer(("172.31.248.3", 1234))
    assert agent_client.base_urls() == ["http://172.31.248.3:3010"]
    agent_client.pin_peer(("8.8.8.8", 1234))
    assert agent_client.base_urls() == ["http://172.31.248.3:3010"]


def test_unconfigured_and_public_destinations_fail_closed(monkeypatch):
    monkeypatch.delenv("AVA_CHAT_BOT_PEER_IP", raising=False)
    monkeypatch.delenv("AVA_AGENT_PEER_IP", raising=False)
    monkeypatch.setattr(agent_client, "_pinned", None)
    assert not agent_client.configured()
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "8.8.8.8")
    assert not agent_client.configured()


@pytest.mark.asyncio
@pytest.mark.parametrize("error,expected", [("connect", 2), ("read_timeout", 1), ("disconnect", 1)])
async def test_only_connection_establishment_failure_can_try_other_candidate(monkeypatch, error, expected):
    import httpx
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "10.44.0.2")
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "10.44.0.3")
    monkeypatch.setattr(agent_client, "_pinned", None)
    monkeypatch.setattr(agent_client.agent_command_key, "sign", lambda *args: {})
    seen = []

    class Response:
        status_code = 200
        async def aiter_bytes(self):
            yield b'{}'

    class Stream:
        async def __aenter__(self):
            if len(seen) == 1:
                raise {"connect": httpx.ConnectError, "read_timeout": httpx.ReadTimeout,
                       "disconnect": httpx.RemoteProtocolError}[error]("synthetic")
            return Response()
        async def __aexit__(self, *args):
            pass

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def stream(self, method, url, **kwargs):
            seen.append(url)
            return Stream()

    monkeypatch.setattr(agent_client.httpx, "AsyncClient", Client)
    if error == "connect":
        assert await agent_client.post("/turn", {}) == (200, {})
    else:
        with pytest.raises(agent_client.AgentUnavailable):
            await agent_client.post("/turn", {})
    assert len(seen) == expected
    assert agent_client._pinned is None, "outgoing probes and responses cannot pin"


@pytest.mark.asyncio
async def test_verified_pin_during_connection_timeout_prevents_stale_legacy_fallback(monkeypatch):
    import httpx
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "10.44.0.2")
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "10.44.0.3")
    monkeypatch.setattr(agent_client, "_pinned", None)
    monkeypatch.setattr(agent_client.agent_command_key, "sign", lambda *args: {})
    seen = []

    class Stream:
        async def __aenter__(self):
            # Model an accepted bootstrap arriving while connect() is suspended.
            agent_client.pin_peer(("10.44.0.2", 1234))
            raise httpx.ConnectTimeout("synthetic")
        async def __aexit__(self, *args):
            pass

    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        def stream(self, method, url, **kwargs):
            seen.append(url)
            return Stream()

    monkeypatch.setattr(agent_client.httpx, "AsyncClient", Client)
    with pytest.raises(agent_client.AgentUnavailable):
        await agent_client.post("/turn", {})
    assert seen == ["http://10.44.0.2:3010/turn"]
    assert agent_client.base_urls() == ["http://10.44.0.2:3010"]
