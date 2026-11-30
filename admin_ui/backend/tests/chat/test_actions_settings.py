import json
import sqlite3
from dataclasses import replace
from types import MappingProxyType

import pytest
from fastapi.testclient import TestClient

from services.accounts import AccountStore
from services.principal import Principal


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    import auth
    from services import account_audit, chat_action_settings, chat_actions

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda store: None)
    store = AccountStore()
    owner = store.create("fixture-operator", "synthetic-pass", "admin")
    actor = Principal("user", owner.id, owner.username, owner.capabilities, True)
    sample = replace(
        chat_actions.ACTIONS["proposal.apply"],
        name="fixture.action",
        title="Fixture action",
        default_enabled=False,
        daily_ceiling=3,
    )
    monkeypatch.setattr(
        chat_actions, "ACTIONS", MappingProxyType({**chat_actions.ACTIONS, sample.name: sample})
    )
    return store, actor, chat_action_settings


def test_registry_defaults_master_override_and_shared_legacy_switch(site):
    from services import chat_approval_settings as legacy

    store, actor, settings = site

    def policies():
        with store.transaction() as db:
            return [
                settings.policy_in(db, name) for name in ("proposal.apply", "proposal.undo", "fixture.action")
            ]

    assert policies() == [(True, 5), (True, None), (False, 3)]
    legacy.configure(False, expected=1, actor=actor)
    assert policies()[0:2] == [(False, 5), (True, None)]
    with pytest.raises(settings.Stale):
        settings.configure_action("proposal.apply", True, expected=1, actor=actor)
    settings.configure_action("proposal.apply", True, expected=2, actor=actor)
    assert legacy.read() == {"enabled": True, "version": 3}
    with pytest.raises(settings.Unavailable):
        settings.configure_action("proposal.undo", False, expected=1, actor=actor)
    with pytest.raises(settings.Unavailable):
        settings.configure_action("invented", True, expected=1, actor=actor)
    settings.configure_action("fixture.action", True, expected=1, actor=actor)
    assert policies()[2] == (True, 3)
    with pytest.raises(settings.Stale):
        settings.configure_action("fixture.action", False, expected=1, actor=actor)
    settings.configure_master(False, expected=1, actor=actor)
    assert policies() == [(False, 5), (False, None), (False, 3)]
    settings.configure_master(True, expected=2, actor=actor)
    assert policies() == [(True, 5), (True, None), (True, 3)]


def test_settings_usage_and_corrupt_master_fail_closed(site):
    store, _, settings = site
    import time

    with store.transaction() as db:
        db.execute("INSERT INTO chat_apply_usage VALUES(?,?)", (int(time.time()) // 86400, 5))
    view = settings.read()
    rows = {row["name"]: row for row in view["actions"]}
    assert view["master"] == {"enabled": True, "version": 1}
    assert rows["proposal.apply"]["used_today"] == 5
    assert rows["proposal.apply"]["daily_ceiling"] == 5
    assert rows["proposal.undo"]["editable"] is False
    assert rows["fixture.action"]["approve_capability"] == "config.approve"
    assert rows["proposal.apply"]["family"] == rows["proposal.undo"]["family"] == "proposal"
    with store.transaction() as db:
        db.execute("DELETE FROM chat_action_master")
        assert not settings.master_enabled(db)
        assert settings.policy_in(db, "proposal.undo")[0] is False
    assert not settings.master_enabled()


@pytest.mark.asyncio
async def test_master_and_action_change_audit_and_durable_home_replay(site, monkeypatch):
    from services import alerts

    store, actor, settings = site
    original = alerts._db
    monkeypatch.setattr(alerts, "_db", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("fixture")))
    settings.configure_master(False, expected=1, actor=actor)
    settings.configure_master(False, expected=2, actor=actor)
    settings.configure_action("fixture.action", True, expected=1, actor=actor)
    with store.transaction() as db:
        events = db.execute("SELECT * FROM account_audit WHERE target='ava_bot' ORDER BY seq").fetchall()
    assert len(events) == 2
    assert [e["actor_principal_id"] for e in events] == [actor.id, actor.id]
    assert json.loads(events[0]["changes"]) == [
        {"path": "chat_actions.master", "before": True, "after": False}
    ]
    assert "fixture.action" in events[1]["changes"]
    from services import account_audit
    from services.revisions import RevisionStore

    history = RevisionStore()
    account_audit.flush_pending(store, history=history)
    revisions = history.list(target="ava_bot")
    assert [row.actor_principal_id for row in revisions] == [actor.id, actor.id]
    assert revisions[-1].changes == [{"path": "chat_actions.master", "before": True, "after": False}]
    monkeypatch.setattr(alerts, "_db", original)
    settings.flush_home()
    (item,) = await alerts.list_alerts()
    assert "suspended" in item["summary"].lower()
    assert "Undo" in item["detail"] and actor.id not in repr(item)
    assert item["href"] == "/changes"
    admin_item, = await alerts.list_alerts(include_actor=True)
    assert admin_item["href"] == "/ava-bot#operations"
    await alerts.acknowledge(item["id"], actor.id)
    settings.flush_home()
    settings.configure_master(True, expected=2, actor=actor)
    items = await alerts.list_alerts()
    assert len(items) == 2
    assert {row["state"] for row in items} == {"acknowledged", "open"}


def test_settings_http_contract_and_authorization(site):
    from fastapi import FastAPI
    from api.chat_actions import router
    from services.principal import get_principal

    _, actor, _ = site
    app = FastAPI()
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: actor
    client = TestClient(app)
    path = "/api/chat/actions"
    assert client.get(path).json()["master"]["enabled"]
    assert client.put(path + "/master", json={"enabled": False, "expected": 1}).status_code == 200
    assert client.put(path + "/master", json={"enabled": True, "expected": 1}).status_code == 409
    assert (
        client.put(path + "/settings/proposal.undo", json={"enabled": False, "expected": 1}).status_code
        == 404
    )
    assert (
        client.put(
            path + "/settings/fixture.action", json={"enabled": True, "expected": 1, "daily_ceiling": 45}
        ).status_code
        == 422
    )
    assert (
        client.put(path + "/settings/fixture.action", json={"enabled": True, "expected": 1}).status_code
        == 200
    )
    for denied in (
        Principal("token", "fixture", "fixture", actor.capabilities, True),
        Principal("user", "fixture", "fixture", frozenset({"config.read"}), False),
    ):
        app.dependency_overrides[get_principal] = lambda: denied
        assert client.get(path).status_code == 403
        assert client.put(path + "/master", json={"enabled": True, "expected": 2}).status_code == 403


def test_master_competing_writers_only_one_commits_and_home_once(site):
    from concurrent.futures import ThreadPoolExecutor

    store, actor, settings = site

    def suspend():
        try:
            settings.configure_master(False, expected=1, actor=actor)
            return True
        except settings.Stale:
            return False

    with ThreadPoolExecutor(2) as workers:
        assert sorted(workers.map(lambda _: suspend(), range(2))) == [False, True]
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM account_audit WHERE target='ava_bot'").fetchone()[0] == 1


def test_upgrade_preserves_preexisting_disabled_proposal_switch_and_usage(site):
    store, _, settings = site
    from services import chat_action_dispatch

    day = int(chat_action_dispatch._now()) // 86400
    with store.transaction() as db:
        db.execute("UPDATE chat_approval_settings SET enabled=0,version=7 WHERE id=1")
        db.execute("INSERT INTO chat_apply_usage VALUES(?,4)", (day,))
        db.execute("DROP TABLE chat_action_master")
        db.execute("DROP TABLE chat_action_switches")
        db.execute("DROP TABLE chat_action_master_notifications")
        db.execute("DELETE FROM schema_migrations WHERE version=36")
        db.execute("PRAGMA user_version=35")
    AccountStore()
    view = settings.read()
    assert view["master"]["enabled"] is True
    apply = next(row for row in view["actions"] if row["name"] == "proposal.apply")
    assert (apply["enabled"], apply["version"], apply["used_today"]) == (False, 7, 4)


def test_every_registered_action_belongs_to_one_page_family():
    from services.chat_action_settings import _family
    from services.chat_actions import ACTIONS
    families = {name: _family(action) for name, action in ACTIONS.items()}
    assert families["service.restart"] == "service" and families["engine.switch"] == "engine"
    assert families["agent.set_enabled"] == "agent" and families["call.place"] == "call"
    assert families["pbx.reload_dialplan"] == "pbx" and families["pbx.channel_hangup"] == "pbx_member"
    assert set(families.values()) <= {"proposal", "service", "engine", "agent", "call", "pbx", "pbx_member"}
