import pytest

import agents_store


@pytest.fixture(autouse=True)
def isolated_default_agent_directory(tmp_path, monkeypatch):
    """Keep operator databases local to the test, including revision history."""
    monkeypatch.setattr(agents_store, "DB_DEFAULT", str(tmp_path / "agents.db"))
