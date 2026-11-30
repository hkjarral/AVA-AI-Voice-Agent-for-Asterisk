import pytest

from services import chat_authority, chat_links
from services.accounts import AccountStore

from .installations import activate, source


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth

    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store, extra_channels=("slack", "whatsapp"))
    admin = store.create("feed-admin", "synthetic-password", "admin", ())
    viewer = store.create("feed-viewer", "synthetic-password", "viewer", ())
    return store, admin, viewer


def link(account, channel, peer):
    binding = source(channel)
    code = chat_links.issue(account.id, channel)["code"]
    assert chat_links.redeem(channel, peer, code, **binding)
    return chat_authority.resolve(channel, peer, **binding)


def test_each_admin_direct_link_gets_a_feed_and_viewer_does_not(site):
    from services import chat_call_feed

    _, admin, viewer = site
    for channel in ("telegram", "slack", "whatsapp"):
        actor = link(admin, channel, "admin-peer")
        assert chat_call_feed.settings(actor).level == "every_call"
    assert chat_call_feed.settings(link(viewer, "telegram", "viewer-peer")) is None


def test_settings_are_independent_for_each_link_and_recheck_authority(site):
    from services import chat_call_feed

    store, admin, _ = site
    telegram = link(admin, "telegram", "admin-peer")
    slack = link(admin, "slack", "admin-peer")
    assert chat_call_feed.handle(telegram, "only tell me about missed calls") is not None
    assert chat_call_feed.settings(telegram).level == "missed_failed"
    assert chat_call_feed.settings(slack).level == "every_call"
    assert chat_links.remove_link(telegram.link_id, owner=admin.id)
    assert chat_call_feed.settings(telegram) is None
    with store.transaction() as db:
        assert db.execute("SELECT 1 FROM chat_call_feed WHERE link_id=?", (telegram.link_id,)).fetchone() is None
    assert "access" in chat_call_feed.handle(telegram, "/feed digest only").lower()


def test_v26_links_get_defaults_at_upgrade_and_reopening_keeps_preferences(site, monkeypatch):
    from services import chat_call_feed

    store, admin, viewer = site
    administrator = link(admin, "telegram", "admin-peer")
    other = link(viewer, "telegram", "viewer-peer")
    with store.transaction() as db:
        db.execute("DROP TRIGGER chat_call_feed_remove_slot")
        db.execute("DROP TRIGGER chat_call_feed_remove_digest")
        db.execute("DELETE FROM chat_subscriptions")
        db.execute("DROP TRIGGER chat_call_feed_remove_link")
        db.execute("DROP TABLE chat_call_feed")
        db.execute("DELETE FROM schema_migrations WHERE version>=27")
        db.execute("PRAGMA user_version=26")
    monkeypatch.setattr(AccountStore, "_now", staticmethod(lambda: "2026-11-24T18:00:00+00:00"))
    migrated = chat_call_feed.settings(administrator)
    assert migrated.level == "every_call"
    assert migrated.started_at > 0
    assert chat_call_feed.settings(other) is None
    chat_call_feed.handle(administrator, "/feed digest only")
    assert AccountStore().path == store.path
    assert chat_call_feed.settings(administrator).level == "digest_only"


def test_group_cannot_change_direct_feed_and_quiet_hours_require_distinct_times(site):
    from services import chat_call_feed

    _, admin, _ = site
    actor = link(admin, "telegram", "admin-peer")
    chat_links.allow_group("telegram", "desk-group", owner=admin.id)
    group = chat_authority.resolve("telegram", "admin-peer", "desk-group", **source())
    assert chat_call_feed.settings(group) is None
    assert "direct chat" in chat_call_feed.handle(group, "/feed digest only")
    assert "different" in chat_call_feed.handle(actor, "/feed quiet hours 22:00-22:00")
    chat_call_feed.handle(actor, "/feed quiet hours 22:00-06:00")
    chat_call_feed.handle(actor, "/feed digest at 18:30")
    state = chat_call_feed.settings(actor)
    assert (state.level, state.quiet_start, state.quiet_end, state.digest_at) == (
        "every_call", "22:00", "06:00", "18:30"
    )


@pytest.mark.asyncio
async def test_linked_message_updates_feed_with_delivery_receipt_without_a_model(site, monkeypatch):
    from unittest.mock import AsyncMock

    from api import chat_gateway
    from services import chat_call_feed

    _, admin, _ = site
    actor = link(admin, "telegram", "admin-peer")
    ask = AsyncMock(side_effect=AssertionError("settings should not reach a model"))
    monkeypatch.setattr(chat_gateway, "ask", ask)
    payload = {
        **source(),
        "channel": "telegram",
        "external_id": "admin-peer",
        "conversation_id": "admin-peer",
        "is_group": False,
        "text": "Only tell me about missed calls",
        "want_receipt": True,
    }
    result = await chat_gateway.handle_message(payload)
    assert result["text"].startswith("Your feed is set to only missed and failed calls")
    assert len(result["receipt"]) == 32
    assert chat_call_feed.settings(actor).level == "missed_failed"
    ask.assert_not_awaited()


def test_viewer_needs_explicit_content_grant_and_chooses_to_enable_the_feed(site):
    from services import chat_call_feed

    store, _, viewer = site
    masked = link(viewer, "telegram", "viewer-peer")
    assert chat_call_feed.settings(masked) is None
    assert "administrator" in chat_call_feed.handle(masked, "/feed every call").lower()
    store.update(viewer.id, extra_capabilities={"calls.content"})
    granted = chat_authority.resolve("telegram", "viewer-peer", **source())
    assert chat_call_feed.settings(granted) is None
    assert "choose" in chat_call_feed.handle(granted, "/feed").lower()
    chat_call_feed.handle(granted, "/feed only missed and failed")
    assert chat_call_feed.settings(granted).level == "missed_failed"
    store.update(viewer.id, extra_capabilities=())
    masked = chat_authority.resolve("telegram", "viewer-peer", **source())
    assert chat_call_feed.settings(masked) is None
    store.update(viewer.id, extra_capabilities={"calls.content"})
    granted_again = chat_authority.resolve("telegram", "viewer-peer", **source())
    assert chat_call_feed.settings(granted_again) is None


def test_v32_upgrade_preserves_preferences_and_starts_each_existing_link_with_welcome_owed(site):
    from services import chat_call_feed

    store, admin, _ = site
    actor = link(admin, "telegram", "admin-peer")
    chat_call_feed.handle(actor, "/feed only missed and failed")
    with store.transaction() as db:
        db.execute("DROP INDEX chat_feed_notice_receipt")
        db.execute("ALTER TABLE chat_feed_batches DROP COLUMN notice_receipt")
        db.execute("ALTER TABLE bot_exchange_receipts DROP COLUMN feed_welcome")
        db.execute("ALTER TABLE chat_call_feed DROP COLUMN welcomed")
        db.execute("ALTER TABLE chat_call_feed DROP COLUMN last_turn_at")
        db.execute("DELETE FROM schema_migrations WHERE version=33")
        db.execute("PRAGMA user_version=32")
    upgraded = AccountStore()
    with upgraded.transaction() as db:
        assert tuple(db.execute("SELECT level,welcomed,last_turn_at FROM chat_call_feed WHERE link_id=?",
                                (actor.link_id,)).fetchone()) == ("missed_failed", 0, None)
        assert db.execute("PRAGMA user_version").fetchone()[0] >= 33


@pytest.mark.asyncio
@pytest.mark.parametrize("channel,peer,room", [
    ("telegram", "desk", "desk"), ("slack", "UDESK", "DDESK"), ("whatsapp", "desk", "desk")])
async def test_greeting_and_link_welcome_use_channel_safe_profile_names(site, channel, peer, room, tmp_path, monkeypatch):
    import settings
    from api import chat_gateway
    from services import business_profile

    base = tmp_path / "business.yaml"
    base.write_text("operator_assistant:\n  business_profile:\n    bot_name: 'Desk <!here> @channel'\n")
    monkeypatch.setattr(settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    _, admin, _ = site
    link(admin, channel, peer)
    payload = {"channel": channel, "external_id": peer, "conversation_id": room, "is_group": False,
               "want_receipt": True, **source(channel)}
    assert "<!here> @channel" in business_profile.current_greeting()
    for command in ("Hello", "/feed welcome", "/help"):
        response = await chat_gateway.handle_message({**payload, "text": command})
        assert "receipt" in response and "card" not in response
        text = response["text"]
        assert "Desk ‹!here› ＠channel" in text
        assert "<!here>" not in text and "@channel" not in text
        assert ("receives the Asterisk measurements" in text) is (command == "/help")
