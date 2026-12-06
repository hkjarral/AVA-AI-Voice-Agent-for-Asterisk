import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from services.accounts import AccountStore
from services.principal import Principal


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    import auth

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    from services import account_audit

    monkeypatch.setattr(account_audit, "deliver_after_write", lambda store: None)
    store = AccountStore()
    owner = store.create("fixture-owner", "synthetic-pass", "admin")
    person = Principal("user", owner.id, owner.username, owner.capabilities, True)
    return store, person


def test_v24_migrates_once_with_installation_approval_enabled_and_session_audit(site):
    from services import chat_approval_settings as controls

    store, actor = site
    with store.transaction() as db:
        db.execute("DROP TABLE chat_approval_settings")
        db.execute("DELETE FROM schema_migrations WHERE version=25")
        db.execute("PRAGMA user_version=24")
    with ThreadPoolExecutor(2) as pool:
        assert [f.result().path for f in [pool.submit(AccountStore) for _ in range(2)]] == [store.path] * 2
    assert controls.read() == {"enabled": True, "version": 1}
    assert controls.configure(False, expected=1, actor=actor) == {"enabled": False, "version": 2}
    assert not controls.enabled()
    with pytest.raises(controls.Stale):
        controls.configure(True, expected=1, actor=actor)
    with closing(store._connect()) as db:
        assert db.execute("SELECT count(*) FROM schema_migrations WHERE version=25").fetchone()[0] == 1
        assert (
            db.execute("SELECT actor_principal_id FROM account_audit WHERE target='ava_bot'").fetchone()[0]
            == actor.id
        )


@pytest.mark.asyncio
async def test_durable_home_item_for_every_revision_first_use_once_and_replay_preserves_ack(
    site, monkeypatch
):
    from services import alerts, chat_approval_settings as controls

    store, actor = site
    with store.transaction() as db:
        assert controls.record_home(db, account=actor.id, channel="slack", revision=41, action="apply")
        assert not controls.record_home(db, account=actor.id, channel="slack", revision=42, action="undo")
    original = alerts._db
    monkeypatch.setattr(
        alerts, "_db", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("test outage"))
    )
    controls.flush_home()
    monkeypatch.setattr(alerts, "_db", original)
    controls.flush_home()
    items = await alerts.list_alerts(include_actor=True)
    assert len(items) == 2
    first = next(r for r in items if r["href"] == "/changes?rev=41")
    second = next(r for r in items if r["href"] == "/changes?rev=42")
    for item in items:
        assert item["state"] == "open" and "fixture-owner" in item["detail"] and "Slack" in item["detail"]
    assert "AVA Bot" in first["detail"] and "AVA Bot" not in second["detail"]
    assert "undid" in second["detail"].lower()
    await alerts.acknowledge(first["id"], actor.id)
    with store.transaction() as db:
        assert controls.record_home(db, account=actor.id, channel="slack", revision=41, action="apply")
    controls.flush_home()
    projected = await alerts.list_alerts()
    assert len(projected) == 2 and "fixture-owner" not in repr(projected)
    assert next(r for r in projected if r["id"] == first["id"])["state"] == "acknowledged"


@pytest.mark.asyncio
async def test_unsafe_or_deleted_display_name_keeps_an_admin_only_account_reference(site):
    from services import alerts, chat_approval_settings as controls

    store, owner = site
    with store.transaction() as db:
        db.execute("UPDATE accounts SET username='token-synthetic-private' WHERE id=?", (owner.id,))
        controls.record_home(db, account=owner.id, channel="telegram", revision=1, action="apply")
        db.execute("DELETE FROM accounts WHERE id=?", (owner.id,))
        controls.record_home(db, account=owner.id, channel="telegram", revision=2, action="undo")
    controls.flush_home()
    admin = await alerts.list_alerts(include_actor=True)
    assert all(
        owner.id in row["detail"] and "token-synthetic-private" not in row["detail"] for row in admin
    )
    assert owner.id not in repr(await alerts.list_alerts(include_actor=False))


@pytest.mark.asyncio
async def test_fifth_apply_home_preserves_its_day_limit_notice_on_delayed_delivery_and_replay(site):
    from services import chat_approval_settings as controls, alerts

    store, owner = site
    with store.transaction() as db:
        for revision in range(1, 7):
            controls.record_home(
                db,
                account=owner.id,
                channel="telegram",
                revision=revision,
                action="undo" if revision == 6 else "apply",
                limit_reached=revision == 5,
            )
        controls.record_home(db, account=owner.id, channel="telegram", revision=5, action="apply")
    controls.flush_home()
    items = await alerts.list_alerts(include_actor=False)
    marked = [r for r in items if "daily limit of five" in r["detail"]]
    assert [r["href"] for r in marked] == ["/changes?rev=5"]
    assert "00:00 UTC" in marked[0]["detail"]
