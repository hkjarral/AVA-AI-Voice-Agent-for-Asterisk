import pytest

import agents_store


@pytest.fixture(autouse=True)
def isolated_default_agent_directory(tmp_path, monkeypatch):
    """Keep operator databases and recovery credentials local to each test."""
    import auth
    import settings

    monkeypatch.setattr(agents_store, "DB_DEFAULT", str(tmp_path / "agents.db"))
    users_path = str(tmp_path / "users.json")
    monkeypatch.setattr(settings, "USERS_PATH", users_path)
    monkeypatch.setattr(auth, "USERS_PATH", users_path)
    monkeypatch.setattr(auth, "FIRST_RUN_PASSWORD_PATH", str(tmp_path / ".first-run-password"))


@pytest.fixture
def isolated_read_audit(tmp_path, monkeypatch):
    from services.accounts import AccountStore
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    AccountStore()
