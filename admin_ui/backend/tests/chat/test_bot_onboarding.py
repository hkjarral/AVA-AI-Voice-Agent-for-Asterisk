"""Guided AVA Bot setup: install state, onboarding counters, Telegram check and name, Slack identity, feed, welcome."""
import asyncio
from contextlib import closing
import fcntl
import logging
import os
import sqlite3

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services import bot_control, chat_channels, chat_links, telegram_admin
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce

from .installations import activate, source

TOKEN = "123456789:offline_test_token_material"
OTHER = "987654321:another_offline_token_material"


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from api import chat
    from services import host_network_check,update_preflight
    monkeypatch.setattr(host_network_check,"check",lambda *a,**k:{"findings":[]})
    monkeypatch.setattr(update_preflight,"check",lambda *a,**k:{})
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    admin = store.create("jane.doe", "fixture-password", "admin", ())
    actor = Principal("user", admin.id, admin.username, frozenset(admin.capabilities), True)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    app.include_router(chat.summary_router, prefix="/api/ava-bot")
    app.dependency_overrides[get_principal] = lambda: actor
    return TestClient(app), store, admin, root


def telegram(monkeypatch, handler):
    calls = []

    def wrapped(request):
        calls.append(request)
        return handler(request)

    transport = httpx.MockTransport(wrapped)
    monkeypatch.setattr(telegram_admin, "_client",
                        lambda: httpx.AsyncClient(transport=transport, timeout=1, follow_redirects=False))
    return calls


def test_install_state_reports_installing_while_locked_then_the_last_error(site, monkeypatch):
    from api import system
    client, _, _, root = site
    summary = lambda: client.get("/api/ava-bot/summary").json()["connection"]
    assert summary()["status"] == "not_installed" and summary()["install_error"] is None
    fd = os.open(root / "optional-bot-retry.lock", os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert summary()["status"] == "installing"
        assert client.post("/api/chat/bot/retry", json={}).status_code == 409
    finally:
        os.close(fd)
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (1, "private output"))
    assert client.post("/api/chat/bot/retry", json={}).status_code == 503
    assert summary() == {"channel": None, "status": "not_installed", "last_report_at": None, "install_error": "failed",
                         "install_error_detail": "private output", "bot_reporting": False}
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (0, "AVA Bot disabled."))
    assert client.post("/api/chat/bot/retry", json={}).json() == {"status": "disabled"}
    assert summary()["install_error"] == "disabled" and summary()["install_error_detail"] is None
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (0, "ok"))
    client.post("/api/chat/bot/retry", json={})
    assert summary()["install_error"] is None


def test_onboarding_progress_is_counters_only(site):
    client, store, _, _ = site
    assert client.post("/api/ava-bot/onboarding", json={"step": 2, "outcome": "entered", "channel": "slack"}).status_code == 204
    client.post("/api/ava-bot/onboarding", json={"step": 2, "outcome": "entered", "channel": "slack"})
    assert client.get("/api/ava-bot/summary").json()["onboarding"] == {"last_step": 2, "completed_at": None}
    client.post("/api/ava-bot/onboarding", json={"step": 5, "outcome": "completed", "channel": None})
    onboarding = client.get("/api/ava-bot/summary").json()["onboarding"]
    assert onboarding["last_step"] == 5 and onboarding["completed_at"]
    for bad in ({"step": 6, "outcome": "entered"}, {"step": 1, "outcome": "done"}, {"step": 1, "outcome": "entered", "x": 1}):
        assert client.post("/api/ava-bot/onboarding", json=bad).status_code == 422
    with closing(store._connect()) as db:
        assert db.execute("SELECT count FROM bot_onboarding_counts WHERE step=2").fetchone()[0] == 2


def test_telegram_check_never_stores_or_logs_the_token(site, monkeypatch, caplog):
    client, store, _, _ = site
    caplog.set_level(logging.DEBUG)
    calls = telegram(monkeypatch, lambda r: httpx.Response(200, json={"ok": True, "result": {
        "is_bot": True, "first_name": "Front Desk Assistant", "username": "frontdesk_bot"}}))
    res = client.post("/api/chat/bot/telegram/check", json={"token": TOKEN})
    assert res.json() == {"ok": True, "name": "Front Desk Assistant", "username": "frontdesk_bot"}
    assert calls[0].url.path.endswith("/getMe") and not bot_control.public()["telegram_token_set"]
    telegram(monkeypatch, lambda r: httpx.Response(401, json={"ok": False}))
    assert client.post("/api/chat/bot/telegram/check", json={"token": TOKEN}).json() == {"ok": False, "error": "rejected"}

    def down(request):
        raise httpx.ConnectError(f"cannot reach {request.url}")

    telegram(monkeypatch, down)
    res = client.post("/api/chat/bot/telegram/check", json={"token": TOKEN})
    assert res.json() == {"ok": False, "error": "unreachable"} and TOKEN not in res.text
    assert TOKEN not in caplog.text and TOKEN.split(":")[1] not in caplog.text
    assert client.post("/api/chat/bot/telegram/check", json={"token": "not-a-token"}).status_code == 422


def test_name_sync_runs_outside_any_transaction_and_failure_does_not_block(site, monkeypatch, caplog):
    client, store, _, _ = site
    monkeypatch.setattr(telegram_admin, "_sleep", lambda s: asyncio.sleep(0))
    bot_control.configure({"expected": 0, "enabled": True, "telegram_token": TOKEN}, actor="fixture")
    sent = []

    def handler(request):
        # Another writer can lock the store at once: no transaction is open across the HTTP call.
        with closing(sqlite3.connect(store.path, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.rollback()
        sent.append((request.url.path.rsplit("/", 1)[1], request.content))
        return httpx.Response(200, json={"ok": True, "result": True})

    telegram(monkeypatch, handler)
    assert asyncio.run(telegram_admin.sync_names()) == "ok"
    assert [name for name, _ in sent] == ["setMyName", "setMyDescription"] and b'"AVA"' in sent[0][1]
    assert client.get("/api/chat/bot").json()["telegram_name_sync"] == "ok"
    from services import business_profile
    # An unchanged name is not sent again; a new one is.
    monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(bot_name="Front Desk"))
    calls = telegram(monkeypatch, lambda r: httpx.Response(500, json={"ok": False}))
    assert asyncio.run(telegram_admin.sync_names()) == "failed" and len(calls) == telegram_admin.RETRIES
    assert client.get("/api/chat/bot").json()["telegram_name_sync"] == "failed"
    assert TOKEN not in caplog.text

    async def broken():
        raise OSError("disk")

    monkeypatch.setattr(telegram_admin, "sync_names", broken)
    asyncio.run(telegram_admin.sync_quietly())


@pytest.mark.asyncio
async def test_telegram_connected_schedules_name_sync_after_the_control_write(site, monkeypatch):
    from api import chat_gateway
    started = []
    monkeypatch.setattr(chat_gateway, "verified_chat_body", lambda request: request)
    from services import telegram_admin as admin
    monkeypatch.setattr(admin, "schedule_sync", lambda: started.append(True))
    cfg = bot_control.configure({"expected": 0, "enabled": True, "telegram_token": TOKEN}, actor="fixture")
    await chat_gateway.control({"op": "connected", "api_version": 2, "channel": "telegram",
                                "install_id": cfg["install_id"], "generation": cfg["generation"], "bot_id": "123456789"})
    assert started == [True]


def test_business_profile_save_triggers_background_name_sync(site, monkeypatch):
    client, *_ = site
    from services import business_profile
    ran = []

    async def quietly():
        ran.append(True)

    monkeypatch.setattr(telegram_admin, "sync_quietly", quietly)
    monkeypatch.setattr(business_profile, "update", lambda edit, actor: {"profile": {}, "version": "0" * 64})
    profile = {"expected": "0" * 64, "profile": {"bot_name": "Max"}}
    assert client.put("/api/chat/business-profile", json=profile).status_code == 200 and ran == [True]


def test_slack_manifest_carries_the_contract_scopes_and_events(site, monkeypatch):
    client, *_ = site
    from services import business_profile
    monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(bot_name="Max"))
    body = client.get("/api/chat/bot/channels/slack/manifest").json()
    assert body["display_name"] == "Max"
    manifest = body["manifest"]
    assert manifest["settings"]["socket_mode_enabled"] and manifest["settings"]["interactivity"]["is_enabled"]
    assert set(manifest["oauth_config"]["scopes"]["bot"]) == set(
        "chat:write app_mentions:read im:history im:write users:read channels:read groups:read "
        "channels:history groups:history".split())
    assert set(manifest["settings"]["event_subscriptions"]["bot_events"]) == set(
        "message.im app_mention message.channels message.groups member_joined_channel member_left_channel "
        "channel_left".split())
    home = manifest["features"]["app_home"]
    assert home["messages_tab_enabled"] and not home["messages_tab_read_only_enabled"]


def slack_connect(generation, **ids):
    return bot_control.control({"op": "connected", "api_version": 2, "channel": "slack",
                                "install_id": bot_control.public()["install_id"], "generation": generation,
                                **{"team_id": "T111", "app_id": "A111", "bot_user_id": "U111", **ids}})


def test_slack_identity_is_derived_without_pins_enforced_after_and_pins_must_match(site):
    client, store, admin, _ = site
    activate(store)
    tokens = {"app_token": "xapp-synthetic-app-fixture", "bot_token": "xoxb-synthetic-bot-fixture"}
    view = lambda: client.get("/api/chat/bot").json()["channels"]["slack"]
    assert client.put("/api/chat/bot/channels/slack", json={"expected": 0, "enabled": True, **tokens}).status_code == 200
    assert view()["identity"] == "pending" and view()["derived"] is None
    slack_connect(1)
    assert view()["identity"] == "derived" and view()["derived"] == {"team_id": "T111", "app_id": "A111"}
    assert "U111" not in client.get("/api/chat/bot").text
    # One swapped token cannot move the installation to another workspace.
    chat_channels.configure("slack", {"expected": 1, "bot_token": "xoxb-rotated-fixture"}, actor=admin.id)
    with pytest.raises(bot_control.Stale):
        slack_connect(2, team_id="T999")
    assert view()["identity"] == "mismatch"
    assert view()["last_error"] == "slack_identity_mismatch"
    slack_connect(2)
    assert view()["identity"] == "derived"
    # Partial pins are pins: the typed one must match the connection.
    chat_channels.configure("slack", {"expected": 2, "team_id": "T222"}, actor=admin.id)
    assert view()["identity"] == "pinned"
    with pytest.raises(bot_control.Stale):
        slack_connect(3)
    assert view()["identity"] == "mismatch"
    slack_connect(3, team_id="T222")
    assert view()["identity"] == "pinned" and view()["derived"] == {"team_id": "T222", "app_id": "A111"}
    # A typed bot user pin is a pin too, and is never shown.
    chat_channels.configure("slack", {"expected": 3, "bot_user_id": "U333"}, actor=admin.id)
    assert view()["identity"] == "pinned" and "bot_user_id" not in view()
    assert "U333" not in client.get("/api/chat/bot").text and "U111" not in client.get("/api/chat/bot").text


def test_whatsapp_join_by_unlinked_adder_replies_once_and_the_picker_activates_it(site):
    _, store, admin, _ = site
    activate(store, extra_channels=("whatsapp",))
    whatsapp = source("whatsapp")
    joined = lambda: bot_control.control({"op": "group_joined", "channel": "whatsapp", "group_id": "team@g.us",
                                          "title": None, "added_by_external_id": "stranger", **whatsapp})
    assert joined() == {"state": "pending", "reply": chat_links.PENDING_REPLY}
    assert joined() == {"state": "pending", "reply": None}
    with store.transaction() as db:
        db.execute("UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'", ('{"mode":"WHATSAPP-BAILEYS"}',))
    handshake = lambda: bot_control.control({"op": "handshake", "api_version": 2, "supported_channels": ["whatsapp"]})
    assert handshake()["channels"]["whatsapp"]["groups"] == []
    chat_links.allow_group("whatsapp", "team@g.us", owner=admin.id)
    assert [g["state"] for g in chat_links.groups()] == ["active"]
    channel = handshake()["channels"]["whatsapp"]
    assert channel["groups"] == ["team@g.us"] and channel["bot_name"] == "AVA"


def test_slack_requires_only_the_two_tokens(site):
    _, store, admin, _ = site
    with pytest.raises(ValueError):
        chat_channels.configure("slack", {"expected": 0, "enabled": True, "app_token": "xapp-synthetic-fixture"},
                                actor=admin.id)
    assert chat_channels.REQUIRED["slack"] == ("app_token", "bot_token")


def test_my_feed_sets_the_level_for_my_own_link_only(site):
    client, store, admin, _ = site
    assert client.put("/api/chat/me/feed", json={"channel": "telegram", "level": "digest_only"}).status_code == 404
    activate(store)
    assert chat_links.redeem("telegram", "desk", chat_links.issue(admin.id, "telegram")["code"], **source())
    res = client.put("/api/chat/me/feed", json={"channel": "telegram", "level": "missed_failed"})
    assert res.json() == {"level": "missed_failed", "digest_at": "18:00", "announce_answered": True,
                          "card_fields": ["time", "caller_number", "caller_name", "agent", "duration",
                                          "transfer_destination", "outcome", "summary", "tool_warning",
                                          "recording_link"], "separate_live_messages": False}
    changed = client.put("/api/chat/me/feed", json={"channel": "telegram", "announce_answered": False,
                                                    "card_fields": ["outcome", "time"]}).json()
    assert changed["level"] == "missed_failed" and changed["announce_answered"] is False
    assert changed["card_fields"] == ["time", "outcome"]
    for bad in ({"channel": "telegram"}, {"channel": "telegram", "card_fields": ["ssn"]},
                {"channel": "telegram", "card_fields": ["time", "time"]},
                {"channel": "telegram", "announce_answered": "yes"}):
        assert client.put("/api/chat/me/feed", json=bad).status_code == 422
    assert client.put("/api/chat/me/feed", json={"channel": "telegram", "level": "sometimes"}).status_code == 422
    assert client.put("/api/chat/me/feed", json={"channel": "slack", "level": "every_call"}).status_code == 404


def test_welcome_preview_is_the_greeting_a_new_link_receives(site, monkeypatch):
    client, *_ = site
    from collections import Counter
    from unittest.mock import AsyncMock
    from services import business_profile, chat_intro
    monkeypatch.setattr(business_profile, "for_assistant",
                        lambda: business_profile.Profile(bot_name="Max", business_name="Tahoe Tram"))
    monkeypatch.setattr(chat_intro.dispatcher, "call_tool", AsyncMock(return_value={"total": 3}))
    monkeypatch.setattr(chat_intro, "_outcomes", lambda start: Counter(handled=2, missed=1))
    assert client.get("/api/chat/me/welcome-preview").json() == {"text": (
        "Hi Jane, I’m Max. I look after the phones for Tahoe Tram.\n"
        "Today so far: *3 calls*, 2 answered, 1 missed.\n"
        "I’ll send you a short note when a call ends. Say /feed to change that, or privacy to see what I keep.\n"
        "What would you like to know first? Calls, trunks, settings, anything in your own words.")}


def test_groups_routes_allow_patch_and_pause(site):
    client, store, admin, _ = site
    activate(store)
    row = bot_control.public()
    bot_control.control({"op": "group_joined", "channel": "telegram", "group_id": "-100123", "title": "Ops",
                         "added_by_external_id": None, "install_id": row["install_id"], "api_version": 2, **source()})
    [pending] = client.get("/api/chat/groups").json()
    assert pending["state"] == "pending" and pending["added_by_name"] is None and pending["reply_mode"] == "always"
    assert client.post("/api/chat/groups/telegram/missing/allow", json={"audience": "counts"}).status_code == 404
    active = client.post("/api/chat/groups/telegram/-100123/allow", json={"audience": "call_content"}).json()
    assert active["state"] == "active" and active["audience"] == "call_content" and active["added_by_name"] == "jane.doe"
    changed = client.patch("/api/chat/groups/telegram/-100123", json={"reply_mode": "addressed"}).json()
    assert changed["reply_mode"] == "addressed" and changed["audience"] == "call_content"
    assert client.patch("/api/chat/groups/telegram/-100123", json={"reply_mode": "never"}).status_code == 422
    assert client.put("/api/chat/groups/pause", json={"paused": True}).json() == {"paused": True}
    assert client.get("/api/chat/bot").json()["groups_paused"] is True
    assert client.put("/api/chat/groups/pause", json={"paused": False}).json() == {"paused": False}


IPTABLES = """Network ava_bot_default  Creating
failed to create network ava_bot_default: Error response from daemon: Failed to Setup IP tables: Unable to enable
SKIP DNAT rule:  (iptables failed: iptables --wait -t nat -I DOCKER-FORWARD: iptables: No chain/target/match by that name.
 (exit status 1))"""


def test_install_failure_detail_is_classified_sanitised_and_returned(site, monkeypatch, caplog):
    from api import system
    client, store, _, _ = site
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")
    secret = "xoxb-" + "synthetic-private-fixture-value"
    output = "\n".join([f"line {n}" for n in range(30)] + [f"BOT_TOKEN={TOKEN}", secret, IPTABLES])
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (17, output))
    res = client.post("/api/chat/bot/retry", json={})
    network = bot_control._READINGS[0][1]
    assert res.status_code == 503 and res.json() == {"detail": network}
    assert client.get("/api/ava-bot/summary").json()["connection"]["install_error_detail"] == network
    with closing(store._connect()) as db:
        record = __import__("json").loads(db.execute("SELECT install_failure FROM bot_setup_state").fetchone()[0])
    assert record["code"] == 17 and record["at"] and len(record["detail"]) <= 1500
    assert "line 17" not in record["detail"] and "DOCKER-FORWARD" in record["detail"]
    for private in (TOKEN, TOKEN.split(":")[1], secret):
        assert private not in record["detail"] and private not in caplog.text and private not in res.text
    assert network in caplog.text

    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (1, "#5 ERROR: failed to solve: exit 2"))
    assert client.post("/api/chat/bot/retry", json={}).json()["detail"] == "The bot image could not be built on this server."

    def missing(*a, **k):
        raise RuntimeError("runner /private/path unavailable")

    monkeypatch.setattr(system, "_run_updater_ephemeral", missing)
    assert client.post("/api/chat/bot/retry", json={}).json()["detail"] == "The update helper could not start."
    with closing(store._connect()) as db:
        assert "private/path" not in db.execute("SELECT install_failure FROM bot_setup_state").fetchone()[0]
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (0, "ok"))
    client.post("/api/chat/bot/retry", json={})
    assert client.get("/api/ava-bot/summary").json()["connection"]["install_error_detail"] is None


def test_a_reporting_service_without_chat_apps_is_installed_and_retry_does_not_rerun(site, monkeypatch):
    from api import system
    from services import bot_clock_status
    # This lifecycle assertion has a valid running local report without a clock pause.
    monkeypatch.setattr(bot_clock_status, "read", lambda *a, **kw: None)
    client,store,*_ = site
    # A reporting current package has a committed captured bot-only intent.
    from services import optional_migrations
    with store.transaction() as db:
        op=optional_migrations.begin(db,kind="initialize",direction="forward",source="none",
            destination="/var/lib/ava-bot/harness",install_id="synthetic",authoritative="none",manifest_sha256=None,
            intent={"bot":{"installed":True,"disabled":False},"agent":{"installed":False},"AVA_AGENT_ENABLED":None,"tools_enabled":False})
        optional_migrations.complete(db,op["id"],optional_migrations.marker(op))
    runs = []
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: runs.append(1) or (0, "ok"))
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")
    connection = lambda: client.get("/api/ava-bot/summary").json()["connection"]
    assert connection()["status"] == "not_installed" and connection()["bot_reporting"] is False
    bot_control.control({"op": "handshake", "api_version": 2})
    assert connection()["status"] == "installed" and connection()["bot_reporting"] is True
    res = client.post("/api/chat/bot/retry", json={})
    assert res.status_code == 200 and res.json() == {"status": "running"} and runs == []
    now = bot_control._now()
    monkeypatch.setattr(bot_control, "_now", lambda: now + 120)
    assert connection()["status"] == "not_installed" and connection()["bot_reporting"] is False


def test_name_sync_failure_reports_telegrams_reason_without_the_token(site, monkeypatch, caplog):
    client, *_ = site
    waits = []

    async def wait(seconds):
        waits.append(seconds)

    monkeypatch.setattr(telegram_admin, "_sleep", wait)
    bot_control.configure({"expected": 0, "enabled": True, "telegram_token": TOKEN}, actor="fixture")
    sent = []

    def bad_request(request):
        sent.append(request)
        return httpx.Response(400, json={"ok": False, "error_code": 400,
                                         "description": f"Bad Request: name is too long for bot{TOKEN}"})

    telegram(monkeypatch, bad_request)
    assert asyncio.run(telegram_admin.sync_names()) == "failed"
    view = client.get("/api/chat/bot").json()
    assert view["telegram_name_sync"] == "failed"
    assert view["telegram_name_sync_error"].startswith("setMyName: 400 Bad Request: name is too long")
    assert "Could not rename the Telegram bot: setMyName: 400 Bad Request" in caplog.text
    for text in (caplog.text, str(view)):
        assert TOKEN not in text and TOKEN.split(":")[1] not in text
    # The name and description go in the JSON body, never in the path or query.
    assert all(not r.url.query and r.url.path.endswith("/setMyName") for r in sent)
    assert __import__("json").loads(sent[0].content) == {"name": "AVA"}

    replies = iter([httpx.Response(429, json={"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 7",
                                              "parameters": {"retry_after": 7}})])
    telegram(monkeypatch, lambda r: next(replies, httpx.Response(200, json={"ok": True, "result": True})))
    assert asyncio.run(telegram_admin.sync_names()) == "ok" and 7 in waits
    view = client.get("/api/chat/bot").json()
    assert view["telegram_name_sync"] == "ok" and view["telegram_name_sync_error"] is None


def test_names_respect_telegram_limits(monkeypatch):
    from services import business_profile
    monkeypatch.setattr(business_profile, "for_assistant",
                        lambda: business_profile.Profile(bot_name="M" * 60, business_name="B" * 100))
    name, description = telegram_admin._names()
    assert len(name) <= 64 and len(description) <= 512


def test_stale_update_storage_marker_reads_run_the_storage_preparation_again(site, monkeypatch):
    from fastapi import HTTPException
    from api import system
    client, *_ = site
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")

    def refused(*a, **k):
        raise HTTPException(409, "The update was refused before it started. ... run the versioned preflight script "
                                 "with --prepare-external-storage (root required), then retry.")
    monkeypatch.setattr(system, "_run_updater_ephemeral", refused)
    detail = client.post("/api/chat/bot/retry", json={}).json()["detail"]
    assert detail.startswith("Run the storage preparation again")
    assert detail.endswith("cd /synthetic && sudo python3 cli/internal/updatepreflight/probe.py --prepare-external-storage")
    assert client.get("/api/ava-bot/summary").json()["connection"]["install_error_detail"] == detail
