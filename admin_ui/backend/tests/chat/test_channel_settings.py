"""Per-channel private settings are independent of each other and of verified Telegram links."""
import pytest

from services import bot_control, chat_links
from services.accounts import AccountStore
from .installations import activate, source


@pytest.fixture
def site(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    store = AccountStore()
    owner = store.create("channel-operator", "fixture-password", "admin", ()).id
    activate(store)
    return store, owner


def slack():
    return {"expected":0, "enabled":True, "team_id":"T12345678", "app_id":"A23456789",
            "bot_user_id":"U34567890", "app_token":"xapp-"+ "synthetic-app-fixture",
            "bot_token":"xoxb-"+ "synthetic-bot-fixture"}


def whatsapp():
    return {"expected":0, "enabled":True, "url":"https://gateway.invalid",
            "instance":"example", "mode":"WHATSAPP-BAILEYS", "sending_number":"10000000000",
            "api_key":"synthetic-fixture-private-key", "risk_acknowledged":True}


def test_verified_telegram_retains_its_generation_when_other_channels_change(site):
    from services import chat_channels
    _, owner = site
    origin = source()
    assert chat_links.redeem("telegram","410",chat_links.issue(owner,"telegram")["code"],**origin)
    s = slack()
    saved = chat_channels.configure("slack", s, actor=owner)
    assert saved["generation"] == 1 and saved["bot_token_set"] and saved["app_token_set"]
    assert s["app_token"] not in repr(saved) and s["bot_token"] not in repr(saved)
    assert saved["installation_epoch"] is None and saved["proactive"] is False
    w = chat_channels.configure("whatsapp", whatsapp(), actor=owner)
    assert w["generation"] == 1 and w["api_key_set"] and whatsapp()["api_key"] not in repr(w)
    assert source() == origin and chat_links.resolve_account("telegram","410") == owner
    with pytest.raises(bot_control.Stale):
        chat_channels.configure("slack", s, actor=owner)
    with pytest.raises(chat_links.Refused):
        chat_links.issue(owner, "slack")
    old = bot_control.control({"op":"handshake","api_version":2})
    assert set(old["channels"]) == {"telegram"} and s["app_token"] not in repr(old)
    private = bot_control.control({"op":"handshake","api_version":2,"supported_channels":["slack"]})
    assert set(private["channels"]) == {"slack"}
    assert private["channels"]["slack"]["bot_token"] == s["bot_token"]
    assert private["channels"]["slack"]["generation"] == 1 and whatsapp()["api_key"] not in repr(private)


def test_whatsapp_requires_explicit_pairing_consent_and_preserves_secrets_on_other_edits(site):
    from services import chat_channels
    _, owner = site
    w = whatsapp()
    with pytest.raises(ValueError):
        chat_channels.configure("whatsapp", {**w, "risk_acknowledged":False}, actor=owner)
    chat_channels.configure("whatsapp", w, actor=owner)
    updated = chat_channels.configure("whatsapp", {"expected":1,"enabled":False}, actor=owner)
    assert updated["generation"] == 2 and updated["api_key_set"]
    config = bot_control.control({"op":"handshake","api_version":2,"supported_channels":["whatsapp"]})
    assert config["channels"] == {} and w["api_key"] not in repr(config)
    with pytest.raises(ValueError):
        chat_channels.configure("whatsapp", {**w,"expected":2,"url":"https://username:fixture@gateway.invalid"}, actor=owner)
