"""Current receipt facts use the admitted collector's existing source bracket."""
from datetime import datetime, timezone
from types import SimpleNamespace
import os

import pytest


def test_current_default_binding_is_collected_without_descriptor(tmp_path, monkeypatch):
    from services.upgrade_prep_collection import _Sources
    from services import upgrade_prep_receipt as service
    (tmp_path / 'config').mkdir()
    (tmp_path / 'data').mkdir()
    (tmp_path / 'config/ai-agent.yaml').write_text('default_provider: local\n')
    (tmp_path / 'docker-compose.yml').write_text('services: {}\n')
    (tmp_path / '.env').write_text('')
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(os, 'getegid', lambda: 1000)
    monkeypatch.setattr(service, '_proc_map', lambda name: '0 0 4294967295\n')
    image = 'sha256:' + 'c' * 64
    initial = {'daemon': 'example', 'project': 'example', 'host_root': '/installed/project',
               'admin': ['a' * 64, image], 'engine': ['b' * 64, image],
               'siblings': [['a' * 64, 'admin_ui', [['docker-compose.yml'], ['.env']]],
                            ['b' * 64, 'ai_engine', [['docker-compose.yml'], ['.env']]]],
               'receipt_runtime': [['a' * 64, image, 'running', 'admin_ui', 'False'],
                                   ['b' * 64, image, 'running', 'ai_engine', 'False']]}
    sources = _Sources(tmp_path)
    try:
        result = service.collect_current(sources, SimpleNamespace(initial=initial), 'd' * 40, None,
                                         now=datetime.now(timezone.utc))
        assert result['receipt_binding']['install_path'] == '/installed/project'
        assert result['receipt_binding']['configuration']['files_count'] == 3
        assert result['receipt_binding']['tool_sha256'] is None
        assert result['backup']['state'] == 'not_verified'
        assert service.validate_private(result) == result
        sources.check()
        (tmp_path / 'config/ai-agent.yaml').write_text('changed: true\n')
        with pytest.raises(Exception):
            sources.check()
    finally:
        sources.close()


@pytest.mark.asyncio
async def test_unqualified_installed_collection_returns_closed_unavailable_receipt(tmp_path):
    from services.upgrade_prep import read_installed_preparation_observations
    result = await read_installed_preparation_observations(tmp_path, tmp_path / 'db', tmp_path / 'config/users.json',
        engine_profile=None, source_commit='a' * 40)
    assert result['receipt_binding'] is None
    assert result['backup'] == {'state': 'not_verified', 'reason': 'unavailable', 'receipt': None}


def test_stock_yaml_credential_references_do_not_hide_default_health_port(tmp_path):
    from pathlib import Path
    from services.upgrade_prep_collection import _Sources
    from services.upgrade_prep_engine import listener
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'config').mkdir()
    (tmp_path / 'config/ai-agent.yaml').write_bytes((root / 'config/ai-agent.yaml').read_bytes())
    sources = _Sources(tmp_path)
    try:
        assert listener(sources, ['HEALTH_BIND_HOST=0.0.0.0', 'OPENAI_API_KEY=example']) == 15000
    finally:
        sources.close()


@pytest.mark.parametrize('text', [
    'health: {port: ${PORT:-15000}}\nkey: ${TOKEN}\n',
    'key: $TOKEN\nother: ${EMPTY:=fallback}\n',
    'value: ${FIRST:-${SECOND}}\n',
    'value: ${ODD:unsupported}\n',
])
def test_listener_expansion_matches_actual_engine_loader(text, monkeypatch):
    import ast
    from pathlib import Path
    import re
    from typing import Callable, Optional
    from services.upgrade_prep_engine import _expanded_listener_yaml
    root = Path(__file__).resolve().parents[1]
    nodes = ast.parse((root / 'src/config/loaders.py').read_text()).body
    functions = [node for node in nodes if isinstance(node, ast.FunctionDef) and node.name in
                 ('substitute_braced_env_vars', '_expand_env_vars_with_defaults')]
    namespace = {'os': os, 're': re, 'Callable': Callable, 'Optional': Optional,
                 '_ENV_BRACE_TOKENS': re.compile(r'\$\{|\}')}
    exec(compile(ast.Module(body=functions, type_ignores=[]), 'actual_loader', 'exec'), namespace)
    values = {'TOKEN': 'example', 'EMPTY': '', 'PORT': '18000', 'SECOND': 'second'}
    for key in ('TOKEN', 'EMPTY', 'PORT', 'SECOND', 'FIRST', 'ODD'):
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    assert _expanded_listener_yaml(text, [key + '=' + value for key, value in values.items()]) == namespace['_expand_env_vars_with_defaults'](text)
