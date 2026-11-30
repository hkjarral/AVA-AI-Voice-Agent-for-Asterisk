"""Reply language: the chat app's language per link, a personal override and the business default."""
from contextlib import closing
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services import bot_control, business_profile, chat_links
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce

from .installations import activate, source


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from api import chat
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    admin = store.create("frontdesk", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram", "desk", chat_links.issue(admin.id, "telegram")["code"], **source())
    profile = [business_profile.Profile(language="Spanish")]
    monkeypatch.setattr(business_profile, "for_assistant", lambda: profile[0])
    actor = Principal("user", admin.id, admin.username, frozenset(admin.capabilities), True)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: actor
    return TestClient(app), store, admin, profile


def dm(text, **extra):
    return {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
            "text": text, **extra}


def test_profile_language_names_become_codes_and_mode_defaults_to_auto():
    assert business_profile.Profile(language="Spanish").language == "es"
    assert business_profile.Profile(language="Français").language == "fr"
    assert business_profile.Profile(language="PT-BR").language == "pt-br"
    assert business_profile.Profile(language="Klingon please").language == "Klingon please"
    assert business_profile.Profile().language_mode == "auto"
    assert business_profile.default_language(business_profile.Profile(language="Klingon please")) == "en"
    assert business_profile.default_language(business_profile.Profile()) == "en"
    assert "language_mode" in business_profile.view(business_profile.Profile(language_mode="fixed"))["profile"]
    with pytest.raises(ValueError):
        business_profile.Profile(language_mode="sometimes")


def test_handshake_offers_the_language_feature(site):
    assert "chat_language" in bot_control.control({"op": "handshake", "api_version": 2})["features"]


@pytest.mark.asyncio
async def test_detected_language_is_stored_updated_and_followed_until_overridden(site, monkeypatch):
    from api import chat_gateway as gateway
    client, store, admin, profile = site
    languages = []

    async def ask(principal, question, reply_language=None):
        languages.append(reply_language)
        return type("A", (), {"text": "ok", "model": None, "proposals": [], "review_available": False})()

    monkeypatch.setattr(gateway, "ask", ask)
    monkeypatch.setattr(gateway.chat_conversation, "first_use", lambda principal, **k: False)
    await gateway.handle_message(dm("tell me something", language="pt-br"))
    [row] = client.get("/api/chat/me/links").json()
    assert row["detected_language"] == "pt-br" and row["language_override"] is None
    assert row["effective_language"] == "pt-br" and languages[-1] == "pt-br"
    await gateway.handle_message(dm("tell me something", language="de"))
    assert client.get("/api/chat/me/links").json()[0]["detected_language"] == "de" and languages[-1] == "de"
    # A message without a language keeps the last one seen.
    await gateway.handle_message(dm("tell me something"))
    assert client.get("/api/chat/me/links").json()[0]["detected_language"] == "de"
    # Fixed mode: the business default, not the chat app.
    profile[0] = business_profile.Profile(language="es", language_mode="fixed")
    assert client.get("/api/chat/me/links").json()[0]["effective_language"] == "es"
    # The person's override wins over both.
    res = client.put("/api/chat/me/language", json={"channel": "telegram", "language": "fr"})
    assert res.status_code == 200 and res.json()["language_override"] == "fr" and res.json()["effective_language"] == "fr"
    await gateway.handle_message(dm("tell me something", language="de"))
    assert languages[-1] == "fr"
    back = client.put("/api/chat/me/language", json={"channel": "telegram", "language": None}).json()
    assert back["language_override"] is None and back["effective_language"] == "es"
    with closing(store._connect()) as db:
        changes = [r[0] for r in db.execute("SELECT changes FROM account_audit WHERE summary='Reply language changed'")]
    assert all("desk" not in c and admin.id not in c for c in changes)


@pytest.mark.asyncio
async def test_groups_follow_the_business_default(site, monkeypatch):
    from api import chat_gateway as gateway
    _, _, admin, _ = site
    chat_links.allow_group("telegram", "team", owner=admin.id)
    seen = []

    async def ask(principal, question, reply_language=None):
        seen.append(reply_language)
        return type("A", (), {"text": "ok", "model": None, "proposals": []})()

    monkeypatch.setattr(gateway, "ask", ask)
    await gateway.handle_message({**source(), "channel": "telegram", "external_id": "stranger", "conversation_id": "team",
                                  "group_id": "team", "is_group": True, "text": "anything new", "language": "de"})
    assert seen == ["es"]


@pytest.mark.asyncio
async def test_redeem_stores_the_language_and_invalid_codes_are_refused(site, monkeypatch):
    from api import chat_gateway as gateway
    client, store, admin, _ = site
    monkeypatch.setattr(gateway, "verified_chat_body", lambda request: request)
    viewer = store.create("observer", "fixture-password", "viewer", ())
    code = chat_links.issue(viewer.id, "telegram")["code"]
    linked = await gateway.redeem({**source(), "channel": "telegram", "external_id": "observer",
                                   "conversation_id": "observer", "is_group": False, "code": code, "language": "ja"})
    assert linked["linked"] is True
    with closing(store._connect()) as db:
        assert db.execute("SELECT detected_language FROM chat_links WHERE external_id='observer'").fetchone()[0] == "ja"
    with pytest.raises(Exception):
        await gateway.handle_message(dm("hello", language="not a code"))
    for bad in ({"channel": "telegram", "language": "Spanish"}, {"channel": "telegram"},
                {"channel": "fax", "language": "es"}):
        assert client.put("/api/chat/me/language", json=bad).status_code == 422
    assert client.put("/api/chat/me/language", json={"channel": "slack", "language": "es"}).status_code == 404


def test_my_links_show_the_feed_settings_or_null(site):
    client, store, admin, _ = site
    [row] = client.get("/api/chat/me/links").json()
    from services.chat_call_feed import DEFAULT_CARD_FIELDS

    assert row["feed"] == {"level": "every_call", "quiet_start": None, "quiet_end": None, "digest_at": "18:00",
                           "announce_answered": True, "card_fields": list(DEFAULT_CARD_FIELDS),
                           "separate_live_messages": False}
    viewer = store.create("observer", "fixture-password", "viewer", ())
    assert chat_links.redeem("telegram", "observer", chat_links.issue(viewer.id, "telegram")["code"], **source())
    [other] = chat_links.list_links(viewer.id)
    assert other["feed"] is None and "level" not in other
