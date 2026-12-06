"""AVA Bot summary: UTC-day figures, approvals and connection without chat content or identifiers."""
from contextlib import closing
from datetime import datetime, timezone

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from services import bot_control, chat_links
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce

from .installations import activate, source

NOON = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc).timestamp()
JUST_AFTER_MIDNIGHT = datetime(2026, 11, 28, 0, 5, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from services import bot_clock_status
    monkeypatch.setattr(bot_clock_status,"read",lambda *a,**kw: None)  # Valid local report without a clock diagnostic.
    from api import chat
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    admin = store.create("supervisor", "fixture-password", "admin", ())
    actor = Principal("user", admin.id, admin.username, frozenset(admin.capabilities), True)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.summary_router, prefix="/api/ava-bot")
    app.dependency_overrides[get_principal] = lambda: actor
    clock = [NOON]
    monkeypatch.setattr(bot_control, "_now", lambda: clock[0])
    return TestClient(app), store, admin, clock


def write(store, sql, args=()):
    with store.transaction() as db:
        db.execute(sql, args)


def report(state="ready", license_state="trial", days=10):
    bot_control.control({"op": "handshake", "api_version": 2})
    row = bot_control.public()
    bot_control.control({"op": "health", "api_version": 2, "channel": "telegram", "generation": row["generation"],
                         "install_id": row["install_id"], "state": state, "last_error": None, "count": 0,
                         "license_state": license_state, "days_remaining": days, "warn": False})


def test_not_installed_is_ok(site):
    client, *_ = site
    res = client.get("/api/ava-bot/summary")
    assert res.status_code == 200
    body = res.json()
    assert body["day"] == "2026-11-28" and body["day_basis"] == "UTC"
    assert body["connection"] == {"channel": None, "status": "not_installed", "last_report_at": None, "install_error": None,
                                  "install_error_detail": None, "bot_reporting": False}
    assert body["onboarding"] == {"last_step": None, "completed_at": None}
    assert body["license"] == {"state": "awaiting", "expires_at": None}
    assert body["approvals"]["used_today"] == 0 and body["approvals"]["limit"] == 5


def test_online_then_bot_outage_is_offline_not_5xx(site):
    client, store, *_ , clock = site
    activate(store)
    report()
    body = client.get("/api/ava-bot/summary").json()
    assert body["connection"]["channel"] == "telegram" and body["connection"]["status"] == "online"
    assert body["connection"]["last_report_at"] == "2026-11-28T12:00:00+00:00"
    assert body["license"] == {"state": "trial", "expires_at": "2026-12-08T12:00:00+00:00"}
    clock[0] = NOON + 120
    res = client.get("/api/ava-bot/summary")
    assert res.status_code == 200
    assert res.json()["connection"]["status"] == "offline"
    assert res.json()["connection"]["last_report_at"] == "2026-11-28T12:00:00+00:00"


def test_utc_midnight_boundary(site):
    client, store, admin, clock = site
    clock[0] = JUST_AFTER_MIDNIGHT
    for at in ("2026-11-27T23:59:59+00:00", "2026-11-28T00:00:01+00:00"):
        write(store, "INSERT INTO assistant_actions(at,account_id,channel,kind,result) VALUES(?,?,'telegram','message','completed')",
              (at, admin.id))
    write(store, "INSERT INTO chat_apply_usage VALUES(?,4)", (int(JUST_AFTER_MIDNIGHT) // 86400 - 1,))
    body = client.get("/api/ava-bot/summary").json()
    assert body["today"]["requests"] == 1
    assert body["approvals"]["used_today"] == 0


def test_approvals_three_of_five_with_undo_open(site):
    client, store, *_ = site
    write(store, "INSERT INTO chat_apply_usage VALUES(?,3)", (int(NOON) // 86400,))
    write(store, """INSERT INTO chat_decision_cards(receipt,scope,turn,action,item,version,digest,expires,native,used)
                 VALUES('r1','s1','t1','undo',?,7,?,?,'n1',0)""", ("a" * 32, "b" * 64, int(NOON) + 300))
    write(store, """INSERT INTO chat_decision_cards(receipt,scope,turn,action,item,version,digest,expires,native,used)
                 VALUES('r2','s1','t2','undo',?,8,?,?,'n2',1)""", ("c" * 32, "d" * 64, int(NOON) + 500))
    approvals = client.get("/api/ava-bot/summary").json()["approvals"]
    assert approvals == {"enabled": True, "used_today": 3, "limit": 5, "undo_available": True,
                         "undo_expires_at": "2026-11-28T12:05:00+00:00"}


def test_lifetime_present_while_today_is_zero(site):
    client, store, admin, _ = site
    activate(store)
    write(store, "INSERT INTO bot_exchange_counts VALUES(?,?,7,1)", (admin.id, source()["installation_binding"]))
    body = client.get("/api/ava-bot/summary").json()
    assert body["lifetime"] == {"requests": None, "replies_delivered": 7}
    assert body["today"] == {"requests": 0, "replies_delivered": None}


def test_replies_delivered_today_counts_the_utc_day_for_the_current_install(site):
    client, store, admin, clock = site
    activate(store)
    binding = source()["installation_binding"]
    write(store, "INSERT INTO bot_exchange_daily VALUES(?,?,4)", (binding, "2026-11-27"))
    write(store, "INSERT INTO bot_exchange_daily VALUES(?,?,3)", (binding, "2026-11-28"))
    write(store, "INSERT INTO bot_exchange_daily VALUES(?,?,9)", ("f" * 32, "2026-11-28"))
    body = client.get("/api/ava-bot/summary").json()
    assert body["replies_delivered_today"] == 3
    assert body["today"] == {"requests": 0, "replies_delivered": None}
    clock[0] = datetime(2026, 11, 29, 0, 1, tzinfo=timezone.utc).timestamp()
    assert client.get("/api/ava-bot/summary").json()["replies_delivered_today"] == 0


def test_replies_delivered_today_is_zero_when_not_installed(site):
    client, *_ = site
    assert client.get("/api/ava-bot/summary").json()["replies_delivered_today"] == 0


def test_no_chat_content_or_identifiers(site):
    client, store, admin, _ = site
    activate(store)
    report()
    write(store, "INSERT INTO assistant_actions(at,account_id,channel,kind,result,message_text) "
                 "VALUES('2026-11-28T11:00:00+00:00',?,'telegram','message','completed','synthetic fixture question')",
          (admin.id,))
    text = client.get("/api/ava-bot/summary").text
    with closing(chat_links._store()._connect()) as db:
        install_id, token = db.execute("SELECT install_id,telegram_token FROM bot_install WHERE id=1").fetchone()
    for secret in ("synthetic fixture question", admin.id, admin.username, install_id, token,
                   source()["installation_binding"], "123456789"):
        assert secret not in text


def test_grace_period_is_distinct_with_grace_end(site):
    client, store, *_ = site
    activate(store)
    report(license_state="grace", days=3)
    assert client.get("/api/ava-bot/summary").json()["license"] == {"state": "grace", "expires_at": "2026-12-01T12:00:00+00:00"}
    report(license_state="lapsed", days=0)
    assert client.get("/api/ava-bot/summary").json()["license"] == {"state": "expired", "expires_at": None}


def test_verified_local_clock_reason_overrides_stale_ready(site, monkeypatch):
    from services import bot_clock_status
    client, store, *_ = site
    activate(store)
    report()
    monkeypatch.setattr(bot_clock_status, 'read', lambda *a, **k: {'reason': 'clock_moved_back', 'resume_at': NOON+30})
    body = client.get('/api/ava-bot/summary').json()
    assert body['connection']['status'] == 'not_ready'
    assert body['connection']['clock'] == {'reason': 'clock_moved_back', 'resume_at': '2026-11-28T12:00:30+00:00'}


def test_clock_display_uses_actual_middleware_verifier_start(site, monkeypatch):
    from services import bot_clock_status
    from services.chat_boundary import ChatBoundary
    from types import SimpleNamespace
    client, store, *_ = site
    activate(store)
    report()
    client.app.add_middleware(ChatBoundary, verifier=SimpleNamespace(_started_ns=987654321))
    seen=[]
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw: seen.append(kw) or None)
    assert client.get('/api/ava-bot/summary').status_code==200
    assert seen[0]['verifier_started_ns']==987654321


def test_unavailable_diagnostic_preserves_signed_health_without_enrichment(site,monkeypatch):
    from services import bot_clock_status
    client,store,*_=site
    activate(store); report()
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw: bot_clock_status.UNAVAILABLE)
    body=client.get('/api/ava-bot/summary').json()
    assert body['connection']['status']=='online'
    assert 'clock' not in body['connection']
    assert 'signing' not in body['connection']
    assert bot_control.public()['channel_state']=='ready'
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw: None)
    assert client.get('/api/ava-bot/summary').json()['connection']['status']=='online'


@pytest.mark.parametrize('age,expected', [(59, 'online'), (61, 'offline')])
def test_old_package_without_public_status_keeps_existing_health_freshness(site,monkeypatch,age,expected):
    from services import bot_clock_status
    client,store,_,clock=site
    activate(store); report()
    clock[0]=NOON+age
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw: bot_clock_status.UNAVAILABLE)
    body=client.get('/api/ava-bot/summary').json()['connection']
    assert body['status']==expected
    assert 'clock' not in body and 'signing' not in body


def test_handshake_presence_cannot_refresh_successful_channel_health(site):
    client,store,_,clock=site
    activate(store); report()
    for offset in (20,40,80):
        clock[0]=NOON+offset
        bot_control.control({'op':'handshake','api_version':2})
    assert bot_control.public()['channel_state']=='offline'
    assert bot_control.public()['last_seen_at']==NOON
    with store.transaction() as db:
        assert db.execute('SELECT last_seen_at FROM bot_install').fetchone()[0]==NOON+80
    assert bot_control.home_progress()[1] is not True
    connection=client.get('/api/ava-bot/summary').json()['connection']
    assert connection['bot_reporting'] is True and connection['status']=='offline'


def test_first_handshake_freezes_legacy_health_observation_before_presence_refresh(site):
    import json
    _,store,_,clock=site
    activate(store); report()
    with store.transaction() as db:
        health=json.loads(db.execute('SELECT health FROM bot_install').fetchone()[0])
        health.pop('_reported_at',None)
        db.execute('UPDATE bot_install SET health=?',(json.dumps(health),))
    clock[0]=NOON+120
    bot_control.control({'op':'handshake','api_version':2})
    assert bot_control.public()['channel_state']=='offline'
    assert bot_control.public()['last_seen_at']==NOON


@pytest.mark.parametrize('reason,repair',[('health_time_missing','validated_marker'),
    ('health_time_missing','private_backup'),('health_time_corrupt','private_backup')])
def test_signing_diagnostic_overrides_fresh_handshake_and_clears_on_recovery(site,monkeypatch,reason,repair):
    from services import bot_clock_status
    client,store,_,clock=site
    activate(store); report()
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw:{'reason':reason,'repair':repair})
    clock[0]+=10
    bot_control.control({'op':'handshake','api_version':2})
    connection=client.get('/api/ava-bot/summary').json()['connection']
    assert connection['status']=='not_ready' and connection['signing']=={'reason':reason,'repair':repair}
    assert 'install_id' not in connection and 'clock' not in connection
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw:None)
    report()
    connection=client.get('/api/ava-bot/summary').json()['connection']
    assert connection['status']=='online' and 'signing' not in connection
