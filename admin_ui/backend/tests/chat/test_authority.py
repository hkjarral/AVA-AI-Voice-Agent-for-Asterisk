from .installations import activate, source
from unittest.mock import AsyncMock

import pytest
from services import chat_links
from services.accounts import AccountStore


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    operator = store.create("frontdesk", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram","desk",chat_links.issue(operator.id,"telegram")["code"], **source())
    return store, operator


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["health", "How many calls today?"])
async def test_unlinked_or_disallowed_group_never_dispatches(site, monkeypatch, text):
    from api import chat_gateway as gateway
    ask = AsyncMock()
    monkeypatch.setattr(gateway,"ask",ask)
    tool = AsyncMock()
    monkeypatch.setattr(gateway.dispatcher,"call_tool",tool)
    dm = {**source(), "channel":"telegram", "external_id":"unknown", "conversation_id":"unknown", "is_group":False, "text":text}
    assert (await gateway.handle_message(dm))["kind"] == "text"
    group = {**dm,"external_id":"desk","conversation_id":"team","is_group":True,"group_id":"team"}
    # A group AVA was never allowed into stays quiet; only a direct chat gets the link refusal.
    assert await gateway.handle_message(group) == gateway.SILENT
    assert (await gateway.handle_message(dm))["text"] == gateway.UNLINKED
    ask.assert_not_awaited()
    tool.assert_not_awaited()


@pytest.mark.asyncio
async def test_group_audience_schema_and_runtime_are_both_count_only(site, monkeypatch):
    from assistant import dispatcher, registry
    from services import chat_authority as authority
    store, account = site
    chat_links.allow_group("telegram","team",owner=account.id)
    principal = authority.resolve("telegram","desk","team", **source())
    assert principal.on_behalf_of.id == account.id
    assert {x["function"]["name"] for x in registry.tool_schemas(principal)} == {"system_health","call_stats","list_active_calls","pbx_trunk_status","pbx_extension_status","pbx_live_calls","pbx_diagnose"}
    with pytest.raises(dispatcher.ToolError):
        await dispatcher.call_tool(principal,"get_call",{"call_id":"fixture"})
    from api import system
    monkeypatch.setattr(system,"_fetch_ai_engine_sessions_stats",AsyncMock(return_value={"active_calls":2, "sessions":[{"call_id":"private-id"}]}))
    assert await dispatcher.call_tool(principal,"list_active_calls",{}) == {"available": True,"active_calls":2}
    store.create("second-admin", "fixture-password", "admin", ())
    store.set_disabled(account.id,True)
    with pytest.raises(dispatcher.ToolError):
        await dispatcher.call_tool(principal,"list_active_calls",{})


@pytest.mark.asyncio
async def test_group_removal_during_completion_discards_reply(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant.runtime import Answer
    _, account = site
    chat_links.allow_group("telegram","team",owner=account.id,audience="call_content")
    async def answer(principal, question):
        chat_links.remove_group("telegram","team")
        return Answer(text="sensitive fixture response")
    monkeypatch.setattr(gateway,"ask",answer)
    data={**source(), "channel":"telegram","external_id":"desk","conversation_id":"team","is_group":True,"group_id":"team","text":"summary"}
    assert "sensitive fixture" not in str(await gateway.handle_message(data))


def test_channel_and_account_quotas_are_atomic_and_expire(site, monkeypatch):
    from services import chat_authority as authority
    _, account = site
    now=[10000.]
    monkeypatch.setattr(authority,"_now",lambda:now[0])
    monkeypatch.setattr(authority,"PER_ACCOUNT",1)
    monkeypatch.setattr(authority,"PER_CHANNEL",2)
    # The account limit spans channels; the channel limit spans accounts.
    assert authority.admit(account.id,"telegram")
    assert not authority.admit(account.id,"slack")
    assert authority.admit("second","telegram")
    assert not authority.admit("third","telegram")
    now[0]+=601
    assert authority.admit(account.id,"telegram")


@pytest.mark.asyncio
async def test_grants_are_intersected_for_call_content_and_identity_is_never_a_direct_admin(site):
    from assistant import registry
    from services import chat_authority as authority
    store, admin = site
    viewer = store.create("observer", "fixture-password", "viewer", ())
    assert chat_links.redeem("telegram","observer",chat_links.issue(viewer.id,"telegram")["code"], **source())
    chat_links.allow_group("telegram","team",owner=admin.id,audience="call_content")
    admin_group = authority.resolve("telegram","desk","team", **source())
    viewer_group = authority.resolve("telegram","observer","team", **source())
    assert admin_group.capabilities == {"calls.read", "calls.content"}
    assert admin_group.has("calls.content") and not viewer_group.has("calls.content")
    assert "get_call_logs" not in {s["function"]["name"] for s in registry.tool_schemas(admin_group)}
    assert not registry.direct_admin(admin_group) and not registry.direct_admin(viewer_group)
    assert "get_call_logs" not in {s["function"]["name"] for s in registry.tool_schemas(viewer_group)}


@pytest.mark.parametrize("group_id,is_group", [("team",False),(None,True),("another",True)])
@pytest.mark.asyncio
async def test_invalid_destination_is_rejected_before_dispatch(site,monkeypatch,group_id,is_group):
    from api import chat_gateway as gateway
    from fastapi import HTTPException
    fake = AsyncMock()
    monkeypatch.setattr(gateway,"ask",fake)
    with pytest.raises(HTTPException) as refused:
        await gateway.handle_message({**source(), "channel":"telegram","external_id":"desk","conversation_id":"team",
                                     "group_id":group_id,"is_group":is_group,"text":"summary"})
    assert refused.value.status_code == 422
    fake.assert_not_awaited()


def test_prior_link_store_gains_usage_limits_without_losing_links(site):
    store, actor = site
    with store.transaction() as db:
        db.execute("DROP TABLE chat_request_usage")
        db.execute("DELETE FROM schema_migrations WHERE version=14")
        db.execute("PRAGMA user_version=13")
    from services import chat_authority
    assert chat_authority.admit(actor.id,"telegram")
    assert chat_links.resolve_account("telegram","desk") == actor.id


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["completed", "unlinked", "withheld", "rate_limited", "unavailable", "model_off"])
async def test_each_chat_delivery_records_one_safe_outcome(site, monkeypatch, outcome):
    from api import chat_gateway as gateway
    from assistant.runtime import Answer
    from services import assistant_actions, chat_authority

    _, operator = site
    assistant_actions.set_capture(True, expected=False, actor=operator.id)
    question = "What does the dashboard show?"
    payload = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk",
               "is_group": False, "text": question}

    async def respond(principal, text):
        if outcome == "withheld":
            chat_links.remove_link(principal.link_id, owner=operator.id)
        if outcome == "unavailable":
            raise gateway.ToolError("forbidden")
        if outcome == "model_off":
            return Answer(text=gateway.ASK_DISABLED)
        return Answer(text="A private reply.", model={"provider":"fixture", "model":"local"})

    if outcome == "unlinked":
        payload["external_id"] = payload["conversation_id"] = "unknown"
    if outcome == "rate_limited":
        monkeypatch.setattr(chat_authority, "admit", lambda *_: False)
    monkeypatch.setattr(gateway, "ask", respond)
    response = await gateway.handle_message(payload)
    if outcome == "model_off":
        assert response["text"] == gateway.MODEL_HELP
    assert ("A private reply." in response["text"]) == (outcome == "completed")
    with site[0].transaction() as db:
        rows = db.execute("SELECT account_id,channel,kind,result,message_text FROM assistant_actions").fetchall()
        if outcome == "unlinked":
            assert not rows
            counter = db.execute("SELECT requests FROM chat_unlinked_counts").fetchall()
            assert [r[0] for r in counter] == [1]
            return
    assert [tuple(row) for row in rows] == [
        (operator.id, "telegram", "message", "unavailable" if outcome == "model_off" else outcome,
         question if outcome == "completed" else None)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("value,text", [(0, "0 calls today."), (1, "1 call today."), (12, "12 calls today.")])
async def test_today_uses_scoped_aggregate_without_model(site, monkeypatch, value, text):
    from api import chat_gateway as gateway
    from assistant import dispatcher

    ask = AsyncMock()
    aggregate = AsyncMock(return_value={"total": value, "fixture_private": "never display"})
    monkeypatch.setattr(gateway, "ask", ask)
    monkeypatch.setattr(dispatcher, "call_tool", aggregate)
    payload = {**source(), "channel":"telegram", "external_id":"desk", "conversation_id":"desk",
               "is_group":False, "text":"  How many calls today?  "}
    assert (await gateway.handle_message(payload))["text"] == text
    principal, tool, arguments = aggregate.await_args.args
    assert principal.on_behalf_of.id == site[1].id
    assert (tool, arguments) == ("call_stats", {"period":"today"})
    ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_counts_from_revoked_group_are_withheld(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant import dispatcher

    chat_links.allow_group("telegram", "team", owner=site[1].id)

    async def aggregate(principal, tool, args):
        assert principal.audience == "counts"
        chat_links.remove_group("telegram", "team")
        return {"total": 987}

    monkeypatch.setattr(dispatcher, "call_tool", aggregate)
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("unexpected model call")))
    payload = {**source(), "channel":"telegram", "external_id":"desk", "conversation_id":"team", "group_id":"team",
               "is_group":True, "text":"How many calls today?"}
    assert await gateway.handle_message(payload) == gateway.SILENT


@pytest.mark.asyncio
async def test_gateway_only_sends_code_built_contact_choices_to_the_same_human(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant.runtime import Answer
    from services import contact_candidates

    async def respond(principal, question):
        lookup = contact_candidates.for_principal(principal)
        assert lookup and lookup.accepts("Desk")
        public = lookup.publish([("Desk Fixture", "+12025550145", "2026-01-01", "call_history")], "Desk", 5)
        assert "Fixture" not in str(public) and "0145" not in str(public)
        return Answer(text="Model-selected alternate destination")

    fake = AsyncMock(side_effect=respond)
    monkeypatch.setattr(gateway, "ask", fake)
    data = {**source(), "channel":"telegram", "external_id":"desk", "conversation_id":"desk", "is_group":False, "text":"Find Desk"}
    presented = await gateway.handle_message(data)
    assert presented["card"]["kind"] == "contact_candidates"
    assert "Desk Fixture" in str(presented["card"]["fields"])
    assert "alternate destination" not in str(presented)
    selected = await gateway.handle_message({**data,"text":"1"})
    assert selected["card"]["kind"] == "contact_selected"
    second = site[0].create("second-card-user", "fixture-password", "admin", ())
    assert chat_links.redeem("telegram","other",chat_links.issue(second.id,"telegram")["code"], **source())
    handle = presented["card"]["buttons"][0]["item_id"]
    stranger = {**data, "external_id":"other", "conversation_id":"other", "text":"pick " + handle}
    denied = await gateway.handle_message(stranger)
    assert denied["text"] == "That card is for another chat or has expired. Repeat your request to get a new one."
    fake.assert_awaited_once()


@pytest.mark.asyncio
async def test_acknowledged_linked_reply_updates_only_its_own_operator_once(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant import dispatcher
    from services import bot_control
    monkeypatch.setattr(dispatcher,'call_tool',AsyncMock(return_value={'total':2}))
    payload = {**source(), 'channel':'telegram','external_id':'desk','conversation_id':'desk','is_group':False}
    reply = await gateway.handle_message({**payload,'text':'How many calls today?','want_receipt':True})
    receipt = reply['receipt']
    ack = {**payload,'kind':'delivered','receipt':receipt}
    assert bot_control.public()['exchange_count'] == 0
    with site[0].transaction() as db:
        db.execute("INSERT INTO bot_exchange_daily VALUES(?,?,5)", (source()['installation_binding'], '2000-01-01'))
    assert (await gateway.handle_message({**ack,'conversation_id':'other'})) == {'accepted':False}
    assert (await gateway.handle_message({**ack,'kind':'check_delivery'})) == {'accepted':True}
    assert (await gateway.handle_message(ack)) == {'accepted':True}
    assert (await gateway.handle_message(ack)) == {'accepted':False}
    assert bot_control.public()['exchange_count'] == 1
    assert bot_control.summary()['replies_delivered_today'] == 1
    with site[0].transaction() as db:
        # Delivery prunes days before the current UTC day.
        assert db.execute("SELECT count(*) FROM bot_exchange_daily WHERE day<'2001-01-01'").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_group_count_reply_does_not_complete_private_setup_exchange(site, monkeypatch):
    from api import chat_gateway as gateway
    from assistant import dispatcher
    from services import bot_control
    _, owner = site
    chat_links.allow_group('telegram','team',owner=owner.id)
    monkeypatch.setattr(dispatcher,'call_tool',AsyncMock(return_value={'total':2}))
    for group in (True,False):
        payload = {**source(), 'channel':'telegram','external_id':'desk','conversation_id':'team' if group else 'desk','is_group':group}
        if group:
            payload['group_id']='team'
        reply = await gateway.handle_message({**payload,'text':'How many calls today?','want_receipt':True})
        assert (await gateway.handle_message({**payload,'kind':'check_delivery','receipt':reply['receipt']}))['accepted']
        assert (await gateway.handle_message({**payload,'kind':'delivered','receipt':reply['receipt']}))['accepted']
        stats = bot_control.public(owner.id)
        assert stats['my_test_exchange_count'] == (0 if group else 1)
        assert stats['my_exchange_count'] == (1 if group else 2)


@pytest.mark.asyncio
async def test_viewer_gets_the_missing_permission_on_an_explicit_contact_lookup(site, monkeypatch):
    from api import chat_gateway as gateway

    viewer = site[0].create("lookup-viewer", "fixture-password", "viewer", ())
    assert chat_links.redeem("telegram","viewer",chat_links.issue(viewer.id,"telegram")["code"], **source())
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("unexpected model call")))
    data = {**source(), "channel":"telegram", "external_id":"viewer", "conversation_id":"viewer",
            "is_group":False, "text":"Find contact Example"}
    assert "call content permission" in (await gateway.handle_message(data))["text"]


def test_unlinked_count_is_bounded_by_channel_and_latest_day(site):
    from services import assistant_actions as actions
    from datetime import date

    installed = source()
    for day in (date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 2)):
        actions.count_unlinked("telegram", **installed, day=day)
    actions.count_unlinked("telegram", **{**installed, "installation_binding":"foreign"})
    with site[0].transaction() as db:
        rows = db.execute("SELECT day,requests FROM chat_unlinked_counts").fetchall()
        assert [tuple(row) for row in rows] == [("2026-01-02",2)]
        assert not db.execute("SELECT 1 FROM assistant_actions").fetchone()


@pytest.mark.asyncio
@pytest.mark.parametrize("question,tool,result,expected", [
    ("How many calls today ?", "call_stats", {"total": 3}, "3 calls today."),
    ("Calls today?", "call_stats", {"total": 4}, "4 calls today."),
    ("How many calls did we get today?", "call_stats", {"total": 0}, "0 calls today."),
    ("Live calls", "list_active_calls", {"available": True, "active_calls": 1, "sessions": ["private"]}, "1 active call."),
    ("System status", "system_health", {"state": "degraded", "alerts": ["private"]}, "System status is degraded."),
])
async def test_fixed_questions_use_only_scoped_summary(site, monkeypatch, question, tool, result, expected):
    from api import chat_gateway as gateway
    aggregate = AsyncMock(return_value=result)
    monkeypatch.setattr(gateway.dispatcher, "call_tool", aggregate)
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("fixed question reached model")))
    payload = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk",
               "is_group": False, "text": question}
    response = await gateway.handle_message(payload)
    assert expected in response["text"]
    assert "private" not in response["text"]
    assert aggregate.await_args.args[1] == tool


@pytest.mark.asyncio
@pytest.mark.parametrize("code, expected", [("unavailable", "cannot read its call history"), ("forbidden", "permission")])
async def test_fixed_count_error_explains_next_step(site, monkeypatch, code, expected):
    from api import chat_gateway as gateway
    monkeypatch.setattr(gateway.dispatcher, "call_tool", AsyncMock(side_effect=gateway.ToolError(code)))
    payload = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk",
               "is_group": False, "text": "How many calls today?", "want_receipt": True}
    reply = await gateway.handle_message(payload)
    assert expected in reply["text"]
    assert "receipt" not in reply


@pytest.mark.asyncio
async def test_hello_lists_available_fixed_questions_without_model(site, monkeypatch):
    from api import chat_gateway as gateway
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("greeting reached model")))
    payload = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk",
               "is_group": False, "text": "Hello", "want_receipt": True}
    response = await gateway.handle_message(payload)
    assert response["text"].startswith("Hi ") and "I’m AVA" in response["text"]
    assert "privacy to see what I keep" in response["text"]
    assert response["text"].endswith("What would you like to know first? Calls, trunks, settings, anything in your own words.")
    assert "1. " not in response["text"]
    assert "receipt" in response


@pytest.mark.asyncio
@pytest.mark.parametrize('name',['pbx_trunk_status','pbx_extension_status','pbx_live_calls','pbx_diagnose'])
async def test_pbx_group_tools_recheck_real_link_and_return_only_health(site,monkeypatch,name):
    from assistant import dispatcher
    from services import chat_authority as authority
    from services.pbx_state import PBXStateClient,PBXState
    store,account=site
    chat_links.allow_group('telegram','team',owner=account.id)
    principal=authority.resolve('telegram','desk','team',**source())
    read=AsyncMock(return_value=PBXState(coverage={'state':'unknown','since':900.0}))
    monkeypatch.setattr(PBXStateClient,'read',read)
    args={'subject':'pbx'} if name=='pbx_diagnose' else {}
    assert await dispatcher.call_tool(principal,name,args)=={'state':'unknown'}
    chat_links.remove_group('telegram','team')
    with pytest.raises(dispatcher.ToolError,match='forbidden'):await dispatcher.call_tool(principal,name,args)
    read.assert_awaited_once()
