"""Compare full rendered caller text and the actual selected destination to the old engine."""
import json
import sqlite3
from pathlib import Path

from admin_ui.backend.agents_store import AgentsStore
from src.config import load_config
from src.core.resolution_snapshot import AgentSource, snapshot_calls

CORPUS = Path(__file__).parent / "fixtures/routed_call_matrix"


def test_recorded_caller_matrix(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    config = load_config(str(CORPUS / "ai-agent.yaml"))
    db = tmp_path / "agents.db"
    with AgentsStore(str(db)):
        pass
    with sqlite3.connect(db) as conn:
        conn.executescript((CORPUS / "agents.sql").read_text())
    calls = json.loads((CORPUS / "calls.json").read_text())
    assert snapshot_calls(config, AgentSource(db), calls) == json.loads((CORPUS / "expected.json").read_text())
