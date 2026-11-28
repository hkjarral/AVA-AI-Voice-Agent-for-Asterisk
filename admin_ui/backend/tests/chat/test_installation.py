"""Telegram grants follow the authenticated bot, even when room and user IDs recur."""
from unittest.mock import AsyncMock

import pytest

from api import chat_gateway
from services import bot_control, chat_authority, chat_links, contact_candidates
from services.accounts import AccountStore


def configure(identity, suffix="a"):
    return bot_control.configure({
        "expected": bot_control.public()["generation"], "enabled": True,
        "telegram_token": identity + ":" + suffix * 32,
    }, actor="fixture")


def connect(cfg, identity):
    ack = bot_control.control({
        "op": "connected", "api_version": 2, "channel": "telegram",
        "generation": cfg["generation"], "install_id": cfg["install_id"],
        "bot_id": identity, "bot_username": "SameFixtureBot",
    })
    return {"installation_binding": ack["installation_binding"], "generation": cfg["generation"]}


@pytest.fixture
def account(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    return AccountStore().create("fixture-admin", "fixture-password", "admin", ()).id


@pytest.mark.asyncio
async def test_replacement_requires_new_grants_for_identical_user_and_room(account, monkeypatch):
    a = connect(configure("111111"), "111111")
    code = lambda: chat_links.issue(account, "telegram")["code"]
    assert chat_links.redeem("telegram", "410", code(), **a)
    chat_links.allow_group("telegram", "-920", owner=account)
    pending = code()
    old = chat_authority.resolve("telegram", "410", **a)
    with contact_candidates.conversation(old, "410", "Find Desk") as choices:
        choices.publish([("Desk", "+12025550100", None, "call_history")], "Desk", 5)
    dm = {"channel":"telegram","external_id":"410","conversation_id":"410","is_group":False}
    query = {**dm, "text":"how many calls today?", "want_receipt":True}
    counts = AsyncMock(return_value={"total":7})
    monkeypatch.setattr(chat_gateway.dispatcher, "call_tool", counts)
    monkeypatch.setattr(chat_gateway, "ask", AsyncMock(side_effect=AssertionError("Unexpected model")))
    first = await chat_gateway.handle_message({**query, **a})
    event = {**dm, "receipt":first["receipt"]}
    cfg = configure("222222")
    assert chat_links.list_links() == [] and chat_links.groups() == []
    with pytest.raises(chat_links.Refused):
        code()
    with pytest.raises(bot_control.Stale):
        connect(cfg, "111111")
    b = connect(cfg, "222222")
    assert b["installation_binding"] != a["installation_binding"]
    for source in (a, b, {**a, "generation":b["generation"]}):
        assert (await chat_gateway.handle_message({**query, **source}))["text"] == chat_gateway.UNLINKED
        assert not chat_links.redeem("telegram", "410", pending, **source)
        for kind in ("check_delivery", "delivered"):
            assert not (await chat_gateway.handle_message({**event, **source, "kind":kind}))["accepted"]
    counts.assert_awaited_once()
    assert chat_links.redeem("telegram", "410", code(), **b)
    assert chat_authority.resolve("telegram", "410", "-920", **b) is None
    with contact_candidates.conversation(chat_authority.resolve("telegram", "410", **b), "410", "1") as choices:
        assert choices.pick("1") is None
    chat_links.allow_group("telegram", "-920", owner=account)
    assert chat_authority.resolve("telegram", "410", "-920", **b).audience == "counts"
    assert connect(configure("111111"), "111111")["installation_binding"] != a["installation_binding"]
    assert not chat_links.groups() and not chat_links.list_links()


@pytest.mark.asyncio
async def test_rotation_preserves_verified_identity_and_refuses_stale_deliveries(account, monkeypatch):
    a = connect(configure("111111"), "111111")
    assert chat_links.redeem("telegram","410",chat_links.issue(account,"telegram")["code"],**a)
    pending = chat_links.issue(account,"telegram")["code"]
    dm = {"channel":"telegram","external_id":"410","conversation_id":"410","is_group":False}
    query = {**dm, "text":"how many calls today?", "want_receipt":True}
    monkeypatch.setattr(chat_gateway.dispatcher, "call_tool", AsyncMock(return_value={"total":1}))
    receipt = (await chat_gateway.handle_message({**query,**a}))["receipt"]
    new = connect(configure("111111","b"), "111111")
    assert new["installation_binding"] == a["installation_binding"] and new["generation"] > a["generation"]
    assert chat_links.redeem("telegram","411",pending,**new)
    assert chat_authority.resolve("telegram","410",**new) and not chat_authority.resolve("telegram","410",**a)
    for source in (a,new):
        assert not (await chat_gateway.handle_message({**dm,**source,"receipt":receipt,"kind":"check_delivery"}))["accepted"]
    current = (await chat_gateway.handle_message({**query,**new}))["receipt"]
    for kind, expected in [("delivered",False),("check_delivery",True),("check_delivery",False),("delivered",True),("delivered",False)]:
        assert (await chat_gateway.handle_message({**dm,**new,"receipt":current,"kind":kind}))["accepted"] is expected
    assert bot_control.public(account)["my_test_exchange_count"] == 1
    assert bot_control.summary()["replies_delivered_today"] == 1
    connect(configure("222222"),"222222")
    assert bot_control.public(account)["my_test_exchange_count"] == 0
    assert bot_control.summary()["replies_delivered_today"] == 0


@pytest.mark.parametrize("partial", [False, True])
def test_v16_state_requires_fresh_linking_but_preserves_accounts_and_trial(account, partial):
    store = AccountStore()
    a = connect(configure("111111"), "111111")
    code = chat_links.issue(account, "telegram")["code"]
    assert chat_links.redeem("telegram", "410", code, **a)
    unused = chat_links.issue(account, "telegram")["code"]
    chat_links.allow_group("telegram", "-920", owner=account)
    first = bot_control.public()["first_connected_at"]
    # Recreate the previous schema and its populated, unbound grants.
    with store.transaction() as db:
        # These later triggers depend on installation bindings that v16 did not have.
        for trigger in ("chat_review_relink", "chat_memory_group_remove", "chat_memory_group_change"):
            db.execute(f"DROP TRIGGER {trigger}")
        db.execute("DROP VIEW active_chat_installations")
        db.execute("DROP TABLE chat_installations")
        for table in ("chat_link_codes", "chat_links", "chat_groups", "bot_exchange_receipts"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN installation_binding")
        for field in ("generation", "admitted", "audience", "account_version"):
            db.execute(f"ALTER TABLE bot_exchange_receipts DROP COLUMN {field}")
        if partial:
            db.execute("ALTER TABLE chat_groups ADD COLUMN installation_binding TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE bot_exchange_receipts ADD COLUMN generation INTEGER NOT NULL DEFAULT 0")
        db.execute("DROP TABLE bot_exchange_counts")
        db.execute("CREATE TABLE bot_exchange_counts(account_id TEXT PRIMARY KEY,delivered INTEGER,tests_delivered INTEGER)")
        db.execute("INSERT INTO bot_exchange_counts VALUES(?,2,1)", (account,))
        db.execute("DELETE FROM schema_migrations WHERE version=17")
        db.execute("PRAGMA user_version=16")
    settings = bot_control.public(account)
    assert settings["installation_epoch"] is None and settings["telegram_token_set"]
    assert settings["first_connected_at"] == first and not chat_links.list_links() and not chat_links.groups()
    b = connect(settings, "111111")
    assert not chat_links.redeem("telegram", "410", unused, **b)
    assert chat_links.redeem("telegram", "410", chat_links.issue(account, "telegram")["code"], **b)


def test_reviewed_group_changes_cannot_cross_bot_replacement(account):
    connect(configure("111111"), "111111")
    epoch = bot_control.public()["installation_epoch"]
    chat_links.allow_group("telegram", "-920", owner=account, expected_epoch=epoch)
    connect(configure("222222"), "222222")
    with pytest.raises(chat_links.Refused):
        chat_links.allow_group("telegram", "-920", owner=account, expected_epoch=epoch)
    chat_links.allow_group("telegram", "-920", owner=account, expected_epoch=bot_control.public()["installation_epoch"])
    assert not chat_links.remove_group("telegram", "-920", expected_epoch=epoch)
    assert chat_links.groups()[0]["audience"] == "counts"


@pytest.mark.asyncio
async def test_changed_group_audience_withholds_prepared_reply(account, monkeypatch):
    origin = connect(configure("111111"), "111111")
    assert chat_links.redeem("telegram", "410", chat_links.issue(account, "telegram")["code"], **origin)
    chat_links.allow_group("telegram", "-920", owner=account, audience="call_content")
    body = {"channel":"telegram","external_id":"410","conversation_id":"-920","group_id":"-920","is_group":True, **origin}
    monkeypatch.setattr(chat_gateway.dispatcher, "call_tool", AsyncMock(return_value={"total":2}))
    result = await chat_gateway.handle_message({**body,"text":"how many calls today?", "want_receipt":True})
    chat_links.allow_group("telegram", "-920", owner=account, audience="counts")
    assert not (await chat_gateway.handle_message({**body,"kind":"check_delivery","receipt":result["receipt"]}))["accepted"]


def test_replayed_account_migrations_preserve_an_already_verified_installation(account):
    origin = connect(configure("111111"), "111111")
    assert chat_links.redeem("telegram", "410", chat_links.issue(account, "telegram")["code"], **origin)
    principal = chat_authority.resolve("telegram", "410", **origin)
    issued = bot_control.issue_receipt(principal, "410", setup_test=True)
    assert bot_control.accept_receipt(principal, "410", issued, check_delivery=True)
    with AccountStore().transaction() as db:
        db.execute("DELETE FROM schema_migrations WHERE version>=8")
        db.execute("PRAGMA user_version=7")
    assert chat_authority.resolve("telegram", "410", **origin).on_behalf_of.id == account
    assert bot_control.accept_receipt(principal, "410", issued, check_delivery=False)
    assert bot_control.public(account)["my_test_exchange_count"] == 1
    with AccountStore().transaction() as db:
        assert db.execute("SELECT count(*) FROM schema_migrations WHERE version=17").fetchone()[0] == 1
