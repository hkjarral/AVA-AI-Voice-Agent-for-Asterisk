"""Pinned target metadata is parsed without running target code."""
import pytest
from services.upgrade_prep_gate import extract_source_version

def test_literal_version_remains_supported():
    assert extract_source_version(b'app=FastAPI(version="7.7.7")') == '7.7.7'

def test_imported_literal_version_is_supported_without_importing_target():
    assert extract_source_version(b'from src import __version__\napp=FastAPI(version=__version__)', b'__version__="8.0.0"\nraise RuntimeError("never execute")') == '8.0.0'

@pytest.mark.parametrize('main,metadata', [
    ('app=FastAPI(version=__version__)', '__version__="8.0.0"'),
    ('from src import __version__\napp=FastAPI(version=__version__)', '__version__=read_secret()'),
    ('from src import __version__\napp=FastAPI(version=__version__)', '__version__="unknown"'),
    ('from src import __version__\napp=FastAPI(version=__version__)', 'bad ('),
    ('from src import __version__\napp=FastAPI(version=__version__)', '__version__="8.0.0"\n__version__=derive()'),
    ('from src import __version__\napp=FastAPI(version=__version__)\nother=FastAPI(version="8.0.0")', '__version__="8.0.0"'),
])
def test_unknown_or_malformed_metadata_fails_closed(main, metadata):
    assert extract_source_version(main, metadata) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('source,target,expected', [('7.7.7','8.0.0',True),('8.0.0','8.0.1',False),('8.0.0','8.1.0',False)])
async def test_exact_source_target_bridge_decision(monkeypatch, source, target, expected):
    from services import upgrade_prep_gate as gate
    from api import system
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'a'*40)
    monkeypatch.setattr(gate, 'source_version', lambda root, commit: source)
    assert await gate.bridge_required('/synthetic', {'state':'resolved','version':target}) is expected

@pytest.mark.asyncio
@pytest.mark.parametrize('source,target', [('7.7.6','8.0.0'),('unknown','8.0.0'),('8.0.0','9.0.0')])
async def test_unprepared_or_unknown_major_transition_refused(monkeypatch, source, target):
    from services import upgrade_prep_gate as gate
    from api import system
    from fastapi import HTTPException
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'a'*40)
    monkeypatch.setattr(gate, 'source_version', lambda root, commit: source)
    with pytest.raises(HTTPException):
        await gate.bridge_required('/synthetic', {'state':'resolved','version':target})
