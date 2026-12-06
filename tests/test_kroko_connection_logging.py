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
