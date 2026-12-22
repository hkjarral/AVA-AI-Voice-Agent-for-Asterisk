from unittest.mock import AsyncMock
import pytest
from src.pipelines import base

@pytest.mark.asyncio
@pytest.mark.parametrize('url', [
    'https://openai.com.attacker.test/v1', 'https://attacker.test/openai.com/v1',
    'https://openai.com@attacker.test/v1', 'http://api.openai.com/v1',
    'https://api.openai.com:9443/v1', 'https://attacker.test/?host=openai.com',
])
async def test_environment_key_never_sent_to_custom_destination(monkeypatch, url):
    monkeypatch.setenv('OPENAI_API_KEY', 'private-probe-key')
    component = base.Component()
    component.component_key = 'openai_llm'
    component._test_http_connection = AsyncMock()
    result = await component.validate_connectivity({'base_url': url})
    assert not result['healthy']
    component._test_http_connection.assert_not_awaited()

@pytest.mark.asyncio
@pytest.mark.parametrize('url,explicit', [('https://api.openai.com/v1', False), ('http://127.0.0.1:8080/v1', True)])
async def test_named_provider_and_explicit_self_hosted_key(monkeypatch, url, explicit):
    monkeypatch.setenv('OPENAI_API_KEY', 'environment-key')
    component = base.Component()
    component.component_key = 'openai_llm'
    component._test_http_connection = AsyncMock(return_value={'healthy': True})
    options = {'base_url': url}
    if explicit:
        options['api_key'] = 'self-hosted-key'
    assert (await component.validate_connectivity(options))['healthy']
    component._test_http_connection.assert_awaited_once_with(url, 'self-hosted-key' if explicit else 'environment-key')

@pytest.mark.asyncio
async def test_http_redirect_not_followed_and_deceptive_path_not_rewritten(monkeypatch):
    captured = {}
    class Response:
        status = 302
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def get(self, url, **kwargs):
            captured.update(url=url, **kwargs)
            return Response()
    monkeypatch.setattr(base.aiohttp, 'ClientSession', Session)
    url = 'https://self-hosted.test/openai.com/v1'
    result = await base.Component()._test_http_connection(url, 'explicit-key')
    assert not result['healthy']
    assert captured['url'] == url
    assert captured['allow_redirects'] is False


def test_websocket_redirect_hook_rejects_redirect():
    error = RuntimeError('redirect')
    assert base._ProbeConnect.process_redirect(None, error) is error


@pytest.mark.asyncio
async def test_websocket_redirect_cannot_forward_explicit_key():
    import asyncio
    requests = []
    async def peer(reader, writer):
        data = await reader.readuntil(b'\r\n\r\n')
        requests.append(data)
        writer.write(b'HTTP/1.1 302 Found\r\nLocation: /redirected\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
        await writer.drain()
        writer.close()
        await writer.wait_closed()
    server = await asyncio.start_server(peer, '127.0.0.1', 0)
    try:
        port = server.sockets[0].getsockname()[1]
        result = await base.Component()._test_websocket_connection(f'ws://127.0.0.1:{port}/probe', 'self-hosted-key')
        assert not result['healthy']
        assert len(requests) == 1
        assert b'Authorization: Bearer self-hosted-key' in requests[0]
    finally:
        server.close()
        await server.wait_closed()
