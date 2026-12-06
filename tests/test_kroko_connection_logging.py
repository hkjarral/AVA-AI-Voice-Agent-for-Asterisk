"""Exercise actual Kroko connection methods without a provider connection."""
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

@pytest.mark.parametrize('url', ['wss://user:password-canary@host/path-canary?token=query-canary', 'wss://app.kroko.ai/path-canary'])
def test_kroko_connection_log_never_contains_url_credentials(caplog, url):
    source = Path('local_ai_server/stt_backends.py').read_text()
    tree = ast.parse(source)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'KrokoSTTBackend')
    cls.body = [n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in {'__init__', 'build_connection_url', 'connect'}]
    async def stop_before_network(url):
        raise RuntimeError('transport stopped')
    namespace = {'Optional': __import__('typing').Optional, 'Any': object, 'asyncio':asyncio, 'logging':logging, 'ws_client':SimpleNamespace(connect=stop_before_network)}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), '<actual-kroko-methods>', 'exec'), namespace)
    with caplog.at_level(logging.INFO), pytest.raises(RuntimeError, match='transport stopped'):
        asyncio.run(namespace['KrokoSTTBackend'](url, api_key='query-canary').connect())
    assert 'Connecting' in caplog.text
    for canary in ['user:', 'password-canary', 'path-canary', 'query-canary']:
        assert canary not in caplog.text


@pytest.mark.parametrize('base_url,expected_origin',[
    ('wss://user:password-canary@app.kroko.ai/path-canary?token=base-query-canary','wss://app.kroko.ai'),
    ('wss://[invalid/path-canary?token=base-query-canary','configured endpoint'),
])
def test_origin_parsing_uses_only_configured_url_not_appended_api_key(monkeypatch,caplog,base_url,expected_origin):
    import urllib.parse
    source=Path('local_ai_server/stt_backends.py').read_text();tree=ast.parse(source)
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='KrokoSTTBackend')
    cls.body=[n for n in cls.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in {'__init__','build_connection_url','connect'}]
    parsed=[];connected=[];real_split=urllib.parse.urlsplit
    def split(value):parsed.append(value);return real_split(value)
    monkeypatch.setattr(urllib.parse,'urlsplit',split)
    async def stop(url):connected.append(url);raise RuntimeError('transport stopped')
    namespace={'Optional':__import__('typing').Optional,'Any':object,'asyncio':asyncio,'logging':logging,'ws_client':SimpleNamespace(connect=stop)}
    exec(compile(ast.Module(body=[cls],type_ignores=[]),'<actual-kroko-methods>','exec'),namespace)
    backend=namespace['KrokoSTTBackend'](base_url,api_key='appended-key-canary')
    with caplog.at_level(logging.INFO),pytest.raises(RuntimeError,match='transport stopped'):
        asyncio.run(backend.connect())
    assert parsed==[base_url]
    assert connected==[backend.build_connection_url()]
    record=next(row for row in caplog.records if 'Connecting' in row.msg)
    assert record.args==(expected_origin,)
    for canary in ('password-canary','path-canary','base-query-canary','appended-key-canary'):
        assert canary not in record.getMessage()
