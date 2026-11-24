import pytest

import agents_store


@pytest.fixture(autouse=True)
def isolated_default_agent_directory(tmp_path, monkeypatch):
    """Keep operator databases local to the test, including revision history."""
    import auth
    monkeypatch.setattr(agents_store, "DB_DEFAULT", str(tmp_path / "agents.db"))
    # Direct installs keep the account, alert and throttling databases beside the
    # recovery login. Fixture-backed provider checks can now create Home observations.
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
