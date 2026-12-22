"""Offline validation of authenticated service probes and HTTPS downloads."""
import io
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from api import mcp, ollama
from services import admin_destinations as dest


@pytest.mark.parametrize("bad", ["", "..", "one/two", "one?two", "one#two", "one%2ftwo", "one\\two"])
def test_service_id_is_one_component(bad):
    with pytest.raises(dest.ProviderValidationError):
        dest.service_id(bad)
    assert dest.service_id("agent_123.4-A") == "agent_123.4-A"


@pytest.mark.asyncio
async def test_invalid_engine_id_rejected_before_transport(monkeypatch):
    monkeypatch.setattr(mcp, "_ai_engine_base_urls", lambda: pytest.fail("no engine request"))
    with pytest.raises(mcp.HTTPException) as exc:
        await mcp.test_mcp_server("invalid?query")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("host", ["example.test/ari", "user@pbx", "pbx:8088", "pbx?q", "[::1]x"])
def test_ari_only_accepts_a_host(host):
    with pytest.raises(dest.ProviderValidationError):
        dest.ari_base(host, 8088, "http")
    assert dest.ari_base("::1", 8088, "http") == "http://[::1]:8088"


@pytest.mark.parametrize("endpoint", ["http://169.254.169.254", "http://192.0.2.1", "http://[::]", "http://8.8.8.8",
                                      "http://metadata.google.internal", "https://user@local", "file:///tmp/ignored"])
@pytest.mark.asyncio
async def test_rejected_destinations_never_connect(monkeypatch, endpoint):
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: pytest.fail("unexpected client"))
    assert not (await ollama.list_ollama_models(endpoint)).success


@pytest.mark.asyncio
async def test_address_pinned_and_ari_authority_preserved(monkeypatch):
    stub = AsyncMock()
    stub.__aenter__.return_value = stub
    stub.get.return_value = httpx.Response(200, json={"models": []})
    factory = MagicMock(return_value=stub)
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    result = [(0, 0, 0, "", ("192.168.2.2", 11434))]
    monkeypatch.setattr(dest.socket, "getaddrinfo", lambda *a, **kw: result)
    assert (await ollama.list_ollama_models("https://lab.test:11434/prefix")).success
    call = stub.get.await_args
    assert str(call.args[0]) == "https://192.168.2.2:11434/prefix/api/tags"
    assert call.kwargs["headers"]["Host"] == "lab.test:11434"
    assert call.kwargs["extensions"]["sni_hostname"] == "lab.test"
    assert not factory.call_args.kwargs["trust_env"] and not factory.call_args.kwargs["follow_redirects"]
    result.append((0, 0, 0, "", ("169.254.169.254", 11434)))
    assert not (await ollama.list_ollama_models("https://lab.test:11434")).success
    assert stub.get.await_count == 1


def test_model_download_checks_each_hop_and_never_requests_private_redirect(monkeypatch):
    response = MagicMock()
    response.get_redirect_location.return_value = "https://127.0.0.1/model"
    pool = MagicMock()
    pool.return_value.urlopen.return_value = response
    monkeypatch.setattr(dest.urllib3, "HTTPSConnectionPool", pool)
    monkeypatch.setattr(dest.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", ("8.8.8.8", 443))])
    for url in ("file:///model", "http://local/model", "https://metadata.google.internal"):
        with pytest.raises(dest.ProviderValidationError):
            dest.model_transfer(url)
    with pytest.raises(dest.ProviderValidationError, match="private"):
        dest.model_transfer("https://model.test/start")
    assert pool.call_count == 1 and pool.call_args.args[0] == "8.8.8.8"
    assert pool.call_args.kwargs["assert_hostname"] == pool.call_args.kwargs["server_hostname"] == "model.test"
    assert pool.return_value.urlopen.call_args.args[0] == "HEAD"
    assert pool.return_value.urlopen.call_args.kwargs["redirect"] is False
    response.close.assert_called_once()
    pool.return_value.close.assert_called_once()


def test_model_download_streams_and_rejects_incomplete_transfers(monkeypatch):
    response = MagicMock(status=200, headers={"Content-Length": "6"})
    response.get_redirect_location.return_value = False
    response.stream.return_value = [b"abc", b"def"]
    pool = MagicMock()
    pool.return_value.urlopen.return_value = response
    monkeypatch.setattr(dest.urllib3, "HTTPSConnectionPool", pool)
    output = io.BytesIO()
    url = "https://127.0.0.1/model?signature=private"
    assert dest.model_transfer(url, output) == 6
    assert output.getvalue() == b"abcdef"
    response.headers["Content-Length"] = "8"
    with pytest.raises(dest.ProviderValidationError, match="Incomplete"):
        dest.model_transfer(url, io.BytesIO())


def test_shared_media_keeps_existing_host_access_without_group(tmp_path):
    import stat
    from api.wizard import _prepare_shared_media

    directory = tmp_path / "media"
    directory.mkdir()
    directory.chmod(0o751)
    _prepare_shared_media(str(directory), None)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o751


def test_shared_media_assigns_and_verifies_group_before_chmod(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace
    from api.wizard import _prepare_shared_media

    events = []
    group = 1000
    from api import wizard
    fake_os = MagicMock(wraps=os)
    fake_os.O_DIRECTORY, fake_os.O_NOFOLLOW, fake_os.O_RDONLY = os.O_DIRECTORY, os.O_NOFOLLOW, os.O_RDONLY
    fake_os.fstat.side_effect = lambda fd: SimpleNamespace(st_gid=group)
    fake_os.fchmod.side_effect = lambda fd, mode: events.append(("mode", mode))
    monkeypatch.setattr(wizard, "os", fake_os)

    def assign(fd, owner, gid):
        nonlocal group
        events.append(("group", owner, gid))
        group = gid

    fake_os.fchown.side_effect = assign
    _prepare_shared_media(str(tmp_path), 996)
    assert events == [("group", -1, 996), ("mode", 0o2770)]
    fake_os.fchown.side_effect = lambda *args: None
    with pytest.raises(PermissionError):
        _prepare_shared_media(str(tmp_path), 997)
    assert events == [("group", -1, 996), ("mode", 0o2770)]


@pytest.mark.asyncio
async def test_service_connect_timeout_retries_next_validated_address(monkeypatch):
    monkeypatch.setattr(dest, "_addresses", lambda *args, **kw: ["::1", "127.0.0.1"])
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get.side_effect = [httpx.ConnectTimeout("timeout"), httpx.Response(200)]
    monkeypatch.setattr(httpx, "AsyncClient", MagicMock(return_value=client))
    assert (await dest.service_get("https://lab.test", "/health", timeout=8)).status_code == 200
    first, second = client.get.await_args_list
    assert 0 < first.kwargs["timeout"].connect <= 4
    assert first.args[0].host == "::1"
    assert second.args[0].host == "127.0.0.1"
    assert second.kwargs["headers"]["Host"] == second.kwargs["extensions"]["sni_hostname"] == "lab.test"


def test_model_connect_timeout_preserves_identity_on_fallback(monkeypatch):
    monkeypatch.setattr(dest, "_addresses", lambda *args, **kw: ["::1", "127.0.0.1"])
    first, second = MagicMock(), MagicMock()
    first.urlopen.side_effect = dest.urllib3.exceptions.ConnectTimeoutError("timeout")
    response = second.urlopen.return_value
    response.get_redirect_location.return_value = False
    response.status, response.headers = 200, {"Content-Length": "4"}
    pools = MagicMock(side_effect=[first, second])
    monkeypatch.setattr(dest.urllib3, "HTTPSConnectionPool", pools)
    assert dest.model_transfer("https://lab.test/model") == 4
    a, b = pools.call_args_list
    assert 0 < a.kwargs["timeout"].connect_timeout <= 5
    assert b.args[0] == "127.0.0.1"
    assert b.kwargs["server_hostname"] == b.kwargs["assert_hostname"] == "lab.test"
    assert second.urlopen.call_args.kwargs["headers"]["Host"] == "lab.test"
    first.close.assert_called_once()
    second.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_id, expected", [
    ("agent_A9-b.c", "/v1/convai/agents/agent_A9-b.c"),
    (None, "/v1/user"),
    ("", "/v1/user"),
    ("invalid/id", None),
    ("invalid?query", None),
    ("..", None),
])
async def test_elevenlabs_validates_only_the_selected_resource(monkeypatch, agent_id, expected):
    from api import wizard
    from services import checklist

    requests = []
    monkeypatch.setattr(checklist, "note_verification", AsyncMock())

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"name": "Fixture"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
    data = wizard.ApiKeyValidation(provider="elevenlabs", api_key="fixture", agent_id=agent_id)
    result = await wizard.validate_api_key(data)
    assert result["valid"] is (expected is not None)
    if expected is None:
        assert requests == []
    else:
        request, = requests
        assert request.url == httpx.URL("https://api.elevenlabs.io" + expected)
        assert request.headers["xi-api-key"] == "fixture"


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_id", [None, "agent_1"])
async def test_elevenlabs_declines_redirect_even_if_client_follows(monkeypatch, agent_id):
    from api import wizard
    from services import checklist

    monkeypatch.setattr(checklist, "note_verification", AsyncMock())
    respond = MagicMock(return_value=httpx.Response(302, headers={"Location": "https://other.test/"}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True)
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client)
    data = wizard.ApiKeyValidation(provider="elevenlabs", api_key="fixture", agent_id=agent_id)
    result = await wizard.validate_api_key(data)
    assert not result["valid"] and "302" in result["error"]
    respond.assert_called_once()
