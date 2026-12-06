"""Standalone maintenance tools import the same writers as the Admin API."""
import os
from pathlib import Path
import subprocess
import sys


def test_standalone_agent_writer_can_load_shared_source(tmp_path):
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(backend), "AGENTS_DB_PATH": str(tmp_path / "agents.db")}
    subprocess.run([sys.executable, "-c", "from services.agent_writes import agent_snapshot; assert agent_snapshot('missing') == {}"],
                   cwd=tmp_path, env=env, check=True)
