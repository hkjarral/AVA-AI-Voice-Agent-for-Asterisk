import sqlite3
import pytest
from services import pbx_catalog_settings as settings


def test_default_off_and_strict():
    db = sqlite3.connect(":memory:")
    assert settings.read_in(db) == {
        "version": 1,
        "enabled": {
            "uptime": False,
            "channels": False,
            "pjsip_module": False,
            "queues": False,
            "endpoints": False,
            "contacts": False,
            "version":False,
            "media_inventory":False,
            "modules":False,
            "workload":False,
            "applications":False,
            "bridge_inventory":False,
            "installed_display":False,
        },
    }
    for bad in (
        {"uptime": True},
        {
            "uptime": 1,
            "channels": False,
            "pjsip_module": False,
            "queues": False,
            "endpoints": False,
            "contacts": False,
            "version":False,
            "media_inventory":False,
            "modules":False,
            "workload":False,
            "applications":False,
            "bridge_inventory":False,
            "installed_display":False,
        },
    ):
        with pytest.raises(ValueError):
            settings.Policy(enabled=bad)


def test_persisted_corruption_fails_closed():
    db = sqlite3.connect(":memory:")
    settings.create_tables(db)
    db.execute("UPDATE pbx_catalog_settings SET document='{}'")
    with pytest.raises(settings.Unavailable):
        settings.read_in(db)


def test_atomic_version_and_audit(tmp_path, monkeypatch):
    from services.accounts import AccountStore
    from services import account_audit
    from services.principal import Principal

    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    import auth

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    account = store.create("operator", "fixture-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    value = {"enabled": {**settings.defaults()["enabled"], "uptime": True}}
    assert settings.configure(value, expected=1, actor=actor)["version"] == 2
    assert settings.read()["enabled"]["uptime"] is True
    with pytest.raises(settings.Stale):
        settings.configure(value, expected=1, actor=actor)
    assert settings.configure(value, expected=2, actor=actor)["version"] == 2
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM account_audit WHERE summary='Configured curated PBX display groups'"
            ).fetchone()[0]
            == 1
        )
    with pytest.raises(Exception) as error:
        settings.configure(
            value,
            expected=2,
            actor=Principal("user", "x", "x", frozenset({"config.approve"}), False),
        )
    assert getattr(error.value, "status_code", None) == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("persisted,legacy", [(True, "false"), (False, "true")])
async def test_actual_persisted_registration_control(
    monkeypatch, tmp_path, persisted, legacy
):
    from services.accounts import AccountStore
    from services import account_audit, chat_alert_settings, pbx_commands
    from services.principal import Principal
    from assistant.tools import pbx

    (tmp_path / "state").mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("AAVA_PBX_REGISTRATION_READ_ENABLED", legacy)
    import auth

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    account = store.create("operator", "fixture-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    document = chat_alert_settings.Policy().model_dump()
    document["registration_reads"] = persisted
    document["enabled"]["phone_line_down"] = False
    chat_alert_settings.configure(document, expected=1, actor=actor)
    assert pbx_commands.registration_reads_enabled() is persisted
    assert (await pbx._registration_reader(actor)) is (actor if persisted else None)
