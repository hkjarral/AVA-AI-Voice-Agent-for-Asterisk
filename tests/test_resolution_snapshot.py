"""Guard the observable selector matrix against the pre-migration engine recording."""
import json
import sqlite3
from pathlib import Path
from dataclasses import replace

import pytest

from src.config import load_config
from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
from src.core.resolution_snapshot import AgentSource, snapshot
from src.core.transport_orchestrator import TransportOrchestrator

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/resolution"
RECORDINGS = sorted(FIXTURES.rglob("expected*.json"))


def load_install(recording, directory, monkeypatch):
    from admin_ui.backend.agents_store import AgentsStore

    for name in ("OPENAI", "ELEVENLABS", "DEEPGRAM", "GOOGLE", "XAI", "CAMB", "TELNYX"):
        monkeypatch.setenv(name + "_API_KEY", "synthetic-resolution-fixture")
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    directory.mkdir(exist_ok=True, parents=True)
    folder = recording.parent
    manifest = folder / "manifest.json"
    yaml_path = ROOT / "config" / json.loads(manifest.read_text())["golden"] if manifest.is_file() else folder / "ai-agent.yaml"
    config = load_config(str(yaml_path))
    path = directory / "agents.db"
    sql = folder / "agents.sql"
    if sql.is_file():
        AgentsStore(str(path))
        with sqlite3.connect(path) as db:
            db.executescript(sql.read_text())
    elif recording.name != "expected-absent.json":
        ensure_legacy_contexts_imported(config.contexts, db_path=str(path),
                                        contexts_for_hash=getattr(config, "_legacy_contexts_for_hash", None))
    selectors = folder / "selectors.json"
    extra = json.loads(selectors.read_text()) if selectors.is_file() else {}
    return config, AgentSource(path, tuple(name for group in extra.values() for name in group))


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda p: str(p.relative_to(FIXTURES)))
def test_pre_upgrade_resolution(recording, tmp_path, monkeypatch):
    config, source = load_install(recording, tmp_path, monkeypatch)
    assert snapshot(config, source) == json.loads(recording.read_text())


def test_snapshot_uses_real_resolution(tmp_path, monkeypatch):
    config, source = load_install(FIXTURES / "explicit_agents/expected.json", tmp_path, monkeypatch)
    previous = TransportOrchestrator.get_context_config

    def sentinel(self, *args):
        resolved = previous(self, *args)
        return replace(resolved, greeting="Sentinel from runtime selector") if resolved else None

    monkeypatch.setattr(TransportOrchestrator, "get_context_config", sentinel)
    rows = snapshot(config, source)
    assert rows[0]["greeting"] == "Sentinel from runtime selector"
