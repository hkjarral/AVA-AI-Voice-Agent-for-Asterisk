"""Per-channel private settings are independent of each other and of verified Telegram links."""
import pytest

from services import bot_control, chat_links
from services.accounts import AccountStore
from .installations import activate, source, counted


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


def bind(channel, generation, **identity):
    result = bot_control.control({"op":"connected","api_version":2,"channel":channel,
        "install_id":bot_control.public()["install_id"],"generation":generation, **identity})
    return {"generation":generation,"installation_binding":result["installation_binding"]}


def test_workspace_and_app_bind_links_rooms_and_old_codes_independently_of_telegram(site):
    from services import chat_channels
    _, owner = site
    settings = slack()
    chat_channels.configure("slack",settings,actor=owner)
    ident = {k:settings[k] for k in ("team_id","app_id","bot_user_id")}
    with pytest.raises(bot_control.Stale):
        bind("slack",1,**{**ident,"team_id":"T999"})
    origin = bind("slack",1,**ident,proactive=True)
    code = lambda: chat_links.issue(owner,"slack")["code"]
    assert chat_links.redeem("slack","U321",code(),**origin)
    chat_links.allow_group("slack","C321",owner=owner)
    old = code()
    chat_channels.configure("slack",{"expected":1,"bot_token":"xoxb-rotated-test-fixture"},actor=owner)
    assert bind("slack",2,**ident,proactive=False)["installation_binding"] == origin["installation_binding"]
    assert chat_links.resolve_account("slack","U321") == owner
    assert not bot_control.public()["channels"]["slack"]["proactive"]
    chat_channels.configure("slack",{"expected":2,"app_id":"A987"},actor=owner)
    fresh = bind("slack",3,**{**ident,"app_id":"A987"},proactive=True)
    assert fresh["installation_binding"] != origin["installation_binding"]
    assert chat_links.resolve_account("slack","U321") is None and not chat_links.groups()
    assert not chat_links.redeem("slack","U321",old,**fresh)
    assert source()["installation_binding"] != fresh["installation_binding"]


def test_whatsapp_identity_mode_and_number_require_native_evidence_and_groups_stay_off(site):
    from services import chat_channels
    _, owner = site
    cfg = whatsapp()
    chat_channels.configure("whatsapp",cfg,actor=owner)
    identity = {"instance_id":"12345678-1234-4123-8123-123456789abc","origin":cfg["url"],
                "mode":cfg["mode"],"instance":cfg["instance"],"sending_number":cfg["sending_number"]}
    with pytest.raises(bot_control.Stale):
        bind("whatsapp",1,**{**identity,"sending_number":"999999"},evidence="linked_device_open")
    linked = bind("whatsapp",1,**identity,evidence="linked_device_open")
    assert chat_links.redeem("whatsapp","account",chat_links.issue(owner,"whatsapp")["code"],**linked)
    # The picker allows WhatsApp groups through the same route as Telegram and Slack.
    chat_links.allow_group("whatsapp","group@g.us",owner=owner)
    assert [g["state"] for g in chat_links.groups()] == ["active"]
    chat_channels.configure("whatsapp",{"expected":1,"mode":"WHATSAPP-BUSINESS"},actor=owner)
    assert bot_control.public()["channels"]["whatsapp"]["installation_epoch"] is None
    cloud = {**identity,"mode":"WHATSAPP-BUSINESS"}
    with pytest.raises(bot_control.Stale):
        bind("whatsapp",2,**cloud,evidence="linked_device_open")
    assert bind("whatsapp",2,**cloud,evidence="inbound_customer")["installation_binding"] != linked["installation_binding"]
    assert chat_links.resolve_account("whatsapp","account") is None


def test_pairing_image_is_ephemeral_admin_data_bound_to_current_consented_configuration(site,monkeypatch):
    import base64
    from services import chat_channels
    store, owner = site
    cfg = whatsapp()
    now = [1000]
    monkeypatch.setattr(bot_control,"_now",lambda:now[0])
    chat_channels.configure("whatsapp",cfg,actor=owner)
    # A small PNG from a synthetic, nonfunctional QR fixture.
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X0QAAAABJRU5ErkJggg=="
    event = {"op":"health","channel":"whatsapp","api_version":2,"install_id":bot_control.public()["install_id"],
             "generation":1,"state":"connecting","last_error":None,"count":0,"license_state":"idle","days_remaining":0,"warn":False}
    assert bot_control.control({**event,"qr_png":png}) == {"ok":True}
    assert chat_channels.pairing_image()["png"] == png
    assert png not in repr(bot_control.public()) and base64.b64decode(png) not in store.path.read_bytes()
    now[0] += 46
    assert chat_channels.pairing_image() is None
    bot_control.control({**event,"qr_png":png})
    chat_channels.configure("whatsapp",{"expected":1,"enabled":False},actor=owner)
    assert chat_channels.pairing_image() is None
    with pytest.raises(bot_control.Stale):
        bot_control.control({**event,"qr_png":png})


def test_whatsapp_or_slack_verified_fresh_health_counts_for_home_even_without_telegram(site):
    from services import chat_channels
    _, owner = site
    bot_control.configure({"expected":1,"enabled":False},actor=owner)
    cfg=slack()
    chat_channels.configure("slack",cfg,actor=owner)
    bind("slack",1,**{k:cfg[k] for k in ("team_id","app_id","bot_user_id")},proactive=True)
    bot_control.control({"op":"health","api_version":2,"install_id":bot_control.public()["install_id"],"channel":"slack",
        "generation":1,"state":"ready","last_error":None,"count":0,"license_state":"trial","days_remaining":30,"warn":False})
    assert bot_control.public()["channels"]["slack"]["channel_state"] == "ready"
    assert bot_control.home_progress() == (True,True)


@pytest.mark.asyncio
async def test_slack_delivery_and_human_contact_choices_stay_in_the_originating_thread(site, monkeypatch):
    from unittest.mock import AsyncMock
    from api import chat_gateway
    from services import chat_channels, chat_authority, contact_candidates
    _, owner = site
    cfg = slack()
    chat_channels.configure("slack",cfg,actor=owner)
    origin = bind("slack",1,**{k:cfg[k] for k in ("team_id","app_id","bot_user_id")})
    assert chat_links.redeem("slack","U321",chat_links.issue(owner,"slack")["code"],**origin)
    chat_links.allow_group("slack","C321",owner=owner,audience="call_content")
    dm = {"channel":"slack","external_id":"U321","conversation_id":"C321","group_id":"C321","is_group":True,**origin}
    one,two = "100.000001","100.000002"
    monkeypatch.setattr(chat_gateway, "ask", counted(2))
    reply = await chat_gateway.handle_message({**dm,"thread_ts":one,"text":"How many calls today?","want_receipt":True})
    event = {**dm,"kind":"check_delivery","receipt":reply["receipt"]}
    assert not (await chat_gateway.handle_message({**event,"thread_ts":two}))["accepted"]
    assert (await chat_gateway.handle_message({**event,"thread_ts":one}))["accepted"]
    principal = chat_authority.resolve("slack","U321","C321",**origin)
    with contact_candidates.conversation(principal,"C321","Find Desk",thread_ts=one) as choices:
        choices.publish([("Desk","+12025550100",None,"call_history")],"Desk",5)
    with contact_candidates.conversation(principal,"C321","1",thread_ts=two) as choices:
        assert choices.pick("1") is None
    with contact_candidates.conversation(principal,"C321","1",thread_ts=one) as choices:
        assert choices.pick("1")["card"]["kind"]=="contact_selected"


@pytest.mark.parametrize("target", [{"url": "https://other.invalid"}, {"instance": "another"}])
def test_evolution_credential_stays_at_the_original_instance_until_a_replacement_is_entered(site, target):
    from services import chat_channels
    _, owner = site
    original = whatsapp()
    def save(**changes):
        return chat_channels.configure("whatsapp", changes, actor=owner)
    save(**original)
    equivalent = save(expected=1, url="https://gateway.invalid:443/")
    assert equivalent["generation"] == 1 and equivalent["api_key_set"]
    with pytest.raises(ValueError):
        save(expected=1, risk_acknowledged=True, **target)
    assert bot_control.control({"op":"handshake","api_version":2,"supported_channels":["whatsapp"]})["channels"]["whatsapp"]["url"] == original["url"]
    draft = save(expected=1, enabled=False, **target)
    assert not draft["api_key_set"]
    with pytest.raises(ValueError):
        save(expected=2, enabled=True, risk_acknowledged=True)
    save(expected=2, enabled=True, api_key="replacement-fixture", risk_acknowledged=True)
    wire = bot_control.control({"op":"handshake","api_version":2,"supported_channels":["whatsapp"]})["channels"]["whatsapp"]
    assert target.items() <= wire.items() and wire["api_key"] == "replacement-fixture"


@pytest.mark.parametrize('channel',['telegram','slack','whatsapp'])
@pytest.mark.parametrize('legacy',[False,True])
def test_connected_presence_never_replaces_authoritative_health(site,monkeypatch,channel,legacy):
    import json
    from services import chat_channels
    store,owner=site
    now=[100]
    monkeypatch.setattr(bot_control,'_now',lambda:now[0])
    if channel=='telegram':
        identity={'bot_id':'123456789'}
    elif channel=='slack':
        cfg=slack(); chat_channels.configure(channel,cfg,actor=owner)
        identity={k:cfg[k] for k in ('team_id','app_id','bot_user_id')}
    else:
        cfg=whatsapp(); chat_channels.configure(channel,cfg,actor=owner)
        identity={'origin':cfg['url'],'instance':cfg['instance'],'instance_id':'12345678-1234-4123-8123-123456789abc',
                  'mode':cfg['mode'],'sending_number':cfg['sending_number'],'evidence':'linked_device_open'}
    bot_control.control({'op':'handshake','api_version':2})
    bind(channel,1,**identity)
    event={'op':'health','api_version':2,'install_id':bot_control.public()['install_id'],'channel':channel,
           'generation':1,'state':'ready','last_error':None,'count':0,'license_state':'trial','days_remaining':30,'warn':False}
    bot_control.control(event)
    if legacy:
        table='bot_install' if channel=='telegram' else 'chat_channel_settings'
        where='id=1' if channel=='telegram' else "channel='"+channel+"'"
        with store.transaction() as db:
            health=json.loads(db.execute('SELECT health FROM '+table+' WHERE '+where).fetchone()[0])
            health.pop('_reported_at',None)
            db.execute('UPDATE '+table+' SET health=? WHERE '+where,(json.dumps(health),))
    now[0]=200
    bind(channel,1,**identity)
    view=bot_control.public()
    view=view if channel=='telegram' else view['channels'][channel]
    assert view['channel_state']=='offline' and view['last_seen_at']==100
    assert bot_control.home_progress()[1] is not True
    bot_control.control(event)
    view=bot_control.public()
    view=view if channel=='telegram' else view['channels'][channel]
    assert view['channel_state']=='ready' and view['last_seen_at']==200
    assert bot_control.home_progress()[1] is True


@pytest.mark.parametrize('channel',['telegram','slack','whatsapp'])
def test_my_chat_link_readiness_uses_health_observation_not_presence(site,monkeypatch,channel):
    import json
    store,owner=site
    now=[200]
    monkeypatch.setattr(chat_links,'_now',lambda:now[0])
    with store.transaction() as db:
        if channel!='telegram':
            db.execute('UPDATE chat_channel_settings SET enabled=1,generation=1 WHERE channel=?',(channel,))
            db.execute("INSERT INTO chat_installations VALUES(?,?,'synthetic-binding',1,1)",(channel,'synthetic-install'))
        db.execute('UPDATE bot_install SET api_version=2')
        table='bot_install' if channel=='telegram' else 'chat_channel_settings'
        where='id=1' if channel=='telegram' else "channel='"+channel+"'"
        health={'state':'ready','license_state':'trial','last_error':None,'_reported_at':100}
        db.execute('UPDATE '+table+' SET health=?,last_seen_at=200 WHERE '+where,(json.dumps(health),))
        assert chat_links._link_readiness(db,owner)[channel]=='not_ready'
        health['_reported_at']=200
        db.execute('UPDATE '+table+' SET health=? WHERE '+where,(json.dumps(health),))
        assert chat_links._link_readiness(db,owner)[channel]=='ready'
        health['_reported_at']=201
        db.execute('UPDATE '+table+' SET health=? WHERE '+where,(json.dumps(health),))
        assert chat_links._link_readiness(db,owner)[channel]=='not_ready'
