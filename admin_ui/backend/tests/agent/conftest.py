import pytest

from services import chat_authority, chat_links, chat_memory
from services.accounts import AccountStore

from chat.installations import activate, source


@pytest.fixture
def chat_site(tmp_path, monkeypatch):
    """One installation with a linked administrator in a Telegram direct chat."""
    import auth
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    operator = store.create("frontdesk", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram", "desk", chat_links.issue(operator.id, "telegram")["code"], **source())
    person = chat_authority.resolve("telegram", "desk", **source())
    room = chat_memory.snapshot(person, "desk").epoch
    return store, operator, person, room
