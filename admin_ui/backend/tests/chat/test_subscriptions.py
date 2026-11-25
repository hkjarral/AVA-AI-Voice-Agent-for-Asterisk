from datetime import datetime, timezone
import pytest

from services import chat_links
from services.accounts import AccountStore
from .installations import activate, source


@pytest.fixture
def reports(tmp_path, monkeypatch):
    import auth
    from services import chat_subscriptions as reports
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    owner = store.create("report-owner", "synthetic-password", "viewer", ())
    assert chat_links.redeem("telegram","123",chat_links.issue(owner.id,"telegram")["code"],**source())
    link = chat_links.list_links(owner.id)[0]["id"]
    clock = [int(datetime(2026,11,19,12,tzinfo=timezone.utc).timestamp())]
    monkeypatch.setattr(reports, "_now", lambda: clock[0])
    async def counts(principal, occurrence):
        assert principal.has("calls.read")
        return "3 calls · 2 answered · 1 failed."
    monkeypatch.setattr(reports, "_report_text", counts)
    spec = reports.ReportInput(link_id=link, weekdays=[0,1,2,3,4], local_time="18:00")
    handle = reports.subscribe(owner.id, spec)["handle"]
    clock[0] += 4*86400+7*3600
    async def post(op, **fields):
        return await reports.exchange({"channel":"telegram",**source(),"op":op,**fields})
    return reports, owner.id, link, handle, clock, post


@pytest.mark.asyncio
async def test_latest_missed_report_is_sent_once_without_persisting_report_text(reports):
    service, owner, _, handle, clock, post = reports
    listing = await post("list")
    assert listing == {"items":[{"handle":handle,"state":"due"}]}
    leased = await post("claim",handle=handle)
    assert leased["destination"] == "123" and leased["text"].startswith("3 calls")
    with pytest.raises(service.Conflict):
        await post("claim",handle=handle)
    fresh = await post("attempt",receipt=leased["receipt"])
    assert fresh["text"] == leased["text"]
    assert await post("finish",receipt=leased["receipt"],outcome="sent") == {"state":"sent"}
    assert await post("finish",receipt=leased["receipt"],outcome="sent") == {"state":"sent"}
    assert await post("list") == {"items":[]}
    row = service.mine(owner)[0]
    assert row["state"] == "sent"
    day = datetime.fromtimestamp(row["last_occurrence"], timezone.utc)
    assert (day.weekday(), day.hour) == (0,18)
    assert "3 calls" not in repr(row)


@pytest.mark.asyncio
async def test_crash_before_attempt_retries_but_after_attempt_is_uncertain(reports):
    service, owner, _, handle, clock, post = reports
    first = await post("claim", handle=handle)
    clock[0] += service.LEASE + 1
    assert (await post("list"))["items"][0]["state"] == "due"
    second = await post("claim", handle=handle)
    assert second["receipt"] != first["receipt"]
    await post("attempt",receipt=second["receipt"])
    clock[0] += service.LEASE + 1
    assert await post("list") == {"items":[]}
    assert service.mine(owner)[0]["state"] == "uncertain"
    service.send_now(owner, handle)
    assert (await post("list"))["items"][0]["state"] == "due"


@pytest.mark.asyncio
async def test_newly_revoked_grant_never_returns_content_at_attempt(reports):
    service, owner, link, handle, _, post = reports
    lease = await post("claim", handle=handle)
    chat_links.remove_link(link,owner=owner)
    assert await post("attempt",receipt=lease["receipt"]) == {"state":"held"}
    assert service.mine(owner)[0]["state"] == "held"


@pytest.mark.asyncio
async def test_another_account_cannot_manage_a_subscription_or_choose_its_recipient(reports):
    from pydantic import ValidationError
    service, _, _, handle, _, post = reports
    assert not service.mine("another")
    with pytest.raises(service.Conflict):
        service.send_now("another", handle)
    with pytest.raises(ValidationError):
        await post("claim", handle=handle, destination="unrelated")


@pytest.mark.parametrize(("zone","weekdays","at","now","expected"), [
    ("America/New_York",[6],"01:30","2026-11-01T06:45Z","2026-11-01T05:30Z"),
    ("America/New_York",[6],"02:30","2026-03-08T08:00Z","2026-03-08T07:30Z"),
    ("Australia/Lord_Howe",[6],"02:10","2026-10-03T17:00Z","2026-10-03T15:40Z"),
])
def test_latest_wall_clock_occurrence(zone, weekdays, at, now, expected):
    from services.chat_subscriptions import latest
    stamp = int(datetime.fromisoformat(now).timestamp())
    assert latest(stamp, stamp-10*86400, zone, weekdays, at) == int(datetime.fromisoformat(expected).timestamp())


def test_edit_pause_and_delete_are_owned_and_versioned(reports):
    service, owner, link, handle, _, _ = reports
    change = service.ReportChange(version=1, paused=True)
    assert service.edit(owner,handle,change)["version"] == 2
    with pytest.raises(service.Conflict):
        service.edit(owner,handle,change)
    with pytest.raises(service.Conflict):
        service.send_now(owner,handle)
    with pytest.raises(service.Conflict):
        service.cancel("stranger", handle, 2)
    service.cancel(owner,handle,2)
    assert not service.mine(owner)


def test_subscription_owner_routes_are_mounted_and_the_bot_only_gets_the_signed_exchange(reports):
    from main import app
    from fastapi.routing import iter_route_contexts
    from tools.list_routes import methods_for
    from services.chat_boundary import PATHS
    from services.route_policy import AUTHENTICATED,CHAT_SIGNED
    routes = {(r.path, m): r for r in iter_route_contexts(app.routes) for m in methods_for(r)}
    assert "/internal/chat/deliveries" in PATHS
    assert routes["/internal/chat/deliveries","POST"].endpoint.__ava_policy__ == CHAT_SIGNED
    for method, suffix in (("GET",""),("POST",""),("PUT","/{handle}"),("DELETE","/{handle}"),("POST","/{handle}/send")):
        assert routes["/api/chat/me/reports"+suffix, method].endpoint.__ava_policy__ == AUTHENTICATED


@pytest.fixture
def cloud(reports):
    service, owner, _, _, clock, _ = reports
    store = AccountStore()
    with store.transaction() as db:
        db.execute("UPDATE chat_channel_settings SET settings=?,enabled=1,generation=1 WHERE channel='whatsapp'",
                   ('{"mode":"WHATSAPP-BUSINESS"}',))
        db.execute("INSERT INTO chat_installations VALUES('whatsapp','fixture-cloud',lower(hex(randomblob(16))),1,1)")
    key = chat_links.issue(owner,"whatsapp")["code"]
    peer = "1234567@s.whatsapp.net"
    assert chat_links.redeem("whatsapp",peer,key,**source("whatsapp"))
    link = next(l for l in chat_links.list_links(owner) if l["channel"]=="whatsapp")
    sub = service.subscribe(owner,service.ReportInput(link_id=link["id"], weekdays=[0],local_time="10:00"))
    service.send_now(owner,sub["handle"])
    async def post(op, **fields):
        return await service.exchange({"channel":"whatsapp",**source("whatsapp"),"op":op,**fields})
    return service,peer,sub["handle"],clock,post


@pytest.mark.asyncio
async def test_cloud_holds_until_authentic_customer_message_within_24_hours(cloud):
    service, peer, handle, clock, post = cloud
    assert await post("claim",handle=handle) == {"state":"held"}
    service.observe_customer(peer,clock[0]-86400,**source("whatsapp"))
    assert await post("list") == {"items":[]}
    service.observe_customer(peer,clock[0],**source("whatsapp"))
    lease = await post("claim",handle=handle)
    assert lease["mode"]=="text" and lease["text"].startswith("3 calls")
    clock[0] += service.LEASE - 1
    assert (await post("attempt",receipt=lease["receipt"]))["mode"]=="text"


@pytest.mark.asyncio
async def test_static_cloud_notice_never_receives_report_and_actual_report_waits_for_reply(cloud):
    import json
    service, peer, handle, clock, post = cloud
    with AccountStore().transaction() as db:
        db.execute("UPDATE chat_channel_settings SET settings=? WHERE channel='whatsapp'", (json.dumps({
            "mode":"WHATSAPP-BUSINESS","template_name":"report_notice","template_language":"en_US",
            "template_layout":"report_notice_no_parameters"}),))
    first = await post("claim",handle=handle)
    assert "text" not in first and first["template"] == {"name":"report_notice","language":"en_US"}
    attempted = await post("attempt",receipt=first["receipt"])
    assert attempted == first
    assert await post("finish",receipt=first["receipt"],outcome="sent") == {"state":"sent"}
    clock[0] += 600
    assert await post("list") == {"items":[]}
    service.observe_customer(peer,clock[0],**source("whatsapp"))
    final = await post("claim",handle=handle)
    assert final["mode"]=="text" and final["receipt"] != first["receipt"]
    await post("attempt",receipt=final["receipt"])
    await post("finish",receipt=final["receipt"],outcome="sent")
    assert not (await post("list"))["items"]
    with AccountStore().transaction() as db:
        assert db.execute("SELECT template_verified FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()[0]==1


def test_link_metadata_exposes_only_report_settings(reports):
    _, owner, _, _, _, _ = reports
    linked, = chat_links.list_links(owner)
    assert linked["report"] == {"timezone":"UTC","proactive":True,"mode":None,"template_verified":False}


@pytest.mark.asyncio
async def test_window_expires_between_claim_and_attempt(cloud):
    service, peer, handle, clock, post = cloud
    service.observe_customer(peer,clock[0]-86400+2,**source("whatsapp"))
    first = await post("claim",handle=handle)
    assert first["mode"]=="text"
    clock[0] += 2
    assert await post("attempt",receipt=first["receipt"]) == {"state":"held"}


def test_stale_or_future_customer_evidence_cannot_open_the_window(cloud):
    service, peer, _, clock, _ = cloud
    origin = source("whatsapp")
    service.observe_customer(peer,clock[0]+3600,**origin)
    service.observe_customer(peer,clock[0],**{**origin,"generation":origin["generation"]+1})
    with AccountStore().transaction() as db:
        assert db.execute("SELECT last_customer_at FROM chat_links WHERE external_id=?",(peer,)).fetchone()[0] is None
