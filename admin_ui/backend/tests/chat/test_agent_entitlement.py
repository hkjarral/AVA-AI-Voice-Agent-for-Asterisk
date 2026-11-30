"""Core computes the agent's licence state with the bot's evaluator, from the one trial start."""
import ast
from contextlib import closing
from pathlib import Path

import pytest

from services import bot_control, chat_links, entitlement
from services.accounts import AccountStore

ROOT = Path(__file__).resolve().parents[4]
DAY = 86_400


@pytest.fixture
def store(tmp_path, monkeypatch):
    import auth
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    return AccountStore()


def first_connected(store, at):
    with store.transaction() as db:
        db.execute("UPDATE bot_install SET first_connected_at=? WHERE id=1", (at,))


def trial_start(store):
    with closing(store._connect()) as db:
        return db.execute("SELECT first_connected_at FROM bot_install WHERE id=1").fetchone()[0]


def test_before_the_first_bot_connection_the_agent_never_starts_a_trial(store):
    chat_links._store()
    assert entitlement.entitlement(now=1_000_000) == {"state": "awaiting", "days_left": 0, "expiring": False}
    assert trial_start(store) is None


@pytest.mark.parametrize("age_days,expected", [
    (1, {"state": "trial", "days_left": 29, "expiring": False}),
    (25, {"state": "trial", "days_left": 5, "expiring": True}),
    (32, {"state": "grace", "days_left": 5, "expiring": True}),
    (40, {"state": "expired", "days_left": 0, "expiring": False}),
])
def test_trial_grace_and_lapse_follow_the_bot_evaluator(store, age_days, expected):
    chat_links._store()
    start = 1_000_000
    first_connected(store, start)
    assert entitlement.entitlement(now=start + age_days * DAY) == expected
    assert trial_start(store) == start


def test_an_invalid_key_is_ignored_and_storage_errors_read_unknown(store, monkeypatch):
    chat_links._store()
    first_connected(store, 1_000_000)
    with store.transaction() as db:
        db.execute("UPDATE bot_install SET license_key='ava-license-v1.bad.sig' WHERE id=1")
    assert entitlement.entitlement(now=1_000_000 + DAY)["state"] == "trial"
    monkeypatch.setattr(chat_links, "_store", lambda: (_ for _ in ()).throw(OSError("unavailable")))
    assert entitlement.entitlement() == entitlement.UNKNOWN


def test_states_match_the_bot_summary_names():
    assert entitlement.STATES == bot_control._LICENSE


def test_shared_evaluator_is_self_contained_and_packaged_for_admin():
    tree = ast.parse((ROOT / "ava_bot/license.py").read_text())
    roots = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    roots |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level == 0}
    assert not any(node.level for node in ast.walk(tree) if isinstance(node, ast.ImportFrom))
    assert roots <= {"base64", "collections", "dataclasses", "json", "re", "typing", "cryptography"}
    assert "COPY ava_bot/license.py ./ava_license.py" in (ROOT / "admin_ui/Dockerfile").read_text()
    assert entitlement.evaluator().license_status.__module__.endswith("license")
