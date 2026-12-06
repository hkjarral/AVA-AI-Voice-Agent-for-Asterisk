"""A source-only update can bring new Python code into an older engine image."""
import os
from pathlib import Path
import subprocess
import sys


def test_engine_starts_and_an_ordinary_pipeline_turn_completes_without_the_stemmer(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    # A fresh interpreter makes this check independent of collection/import order.
    probe = """
import asyncio, sys
sys.modules['snowballstemmer'] = None
import pytest
code = pytest.main(['-q','-s','-p','no:cacheprovider',
    'tests/test_engine_ari_startup_reconnect.py::test_engine_start_does_not_fail_when_ari_unavailable_at_startup[False]',
    'tests/test_pipeline_runner_lifecycle.py::test_pipeline_tool_only_turn_keeps_persisted_history_transcript_only[transcript_tool]'])
assert code == 0, code
from src.engine import Engine
from types import SimpleNamespace
from src.core.connection_sockets import engine_evidence
from src.tools.registry import tool_registry
from src.tools.business.search_knowledge import SearchKnowledgeTool, folders_for_call
from src.knowledge.mount import compare_mounts
assert not SearchKnowledgeTool(['Desk']).is_enabled
assert asyncio.run(folders_for_call(['Desk'])) == []
assert tool_registry.get('hangup_call') is not None
engine = Engine.__new__(Engine)
observation = asyncio.run(engine._knowledge_observation())
assert observation['state'] == 'engine_rebuild_required'
engine.config = SimpleNamespace()
assert engine_evidence(engine)["knowledge_rebuild_required"] is True
result = compare_mounts({'state':'ready', 'identity':'test'}, observation)
assert result['blocking'] is False and 'docker compose up -d --build ai_engine' in result['message']
"""
    env = {"PATH": os.defpath, "PYTHONPATH": str(repo), "PYTHONDONTWRITEBYTECODE": "1",
           "TMPDIR": str(tmp_path), "HOME": str(tmp_path), "AGENTS_DB_PATH": str(tmp_path / "agents.db"),
           "CALL_HISTORY_DB_PATH": str(tmp_path / "calls.db"), "CALL_HISTORY_ENABLED": "false"}
    result = subprocess.run([sys.executable, "-c", probe], cwd=repo, env=env,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, (result.stdout + result.stderr)[-6000:]
    assert result.stdout.count("Calls can continue, but this engine image cannot search Knowledge.") == 1
    assert "docker compose up -d --build ai_engine" in result.stdout
