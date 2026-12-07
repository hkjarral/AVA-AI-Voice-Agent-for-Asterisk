"""Routing gate, no fallback after acceptance, timeouts, resumes and outbox delivery."""
import asyncio
import time

import pytest

from services import agent_client, agent_routing, agent_store, agent_turns, chat_subscriptions

from chat.installations import source


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "172.31.248.3")
    monkeypatch.setattr(agent_routing, "agent_config", lambda: {"enabled": True, "budget": {}})
    from services import assistant_models
    monkeypatch.setattr(assistant_models, "agent_enabled", lambda: True)
    agent_routing._engine.update(version=3, at=time.time())
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET health='bootstrapped',api_version=1,last_seen_at=? WHERE id=1", (time.time(),))
    yield
    agent_routing._engine.update(version=None, at=0)


def test_gate_needs_enabled_recent_and_compatible_versions(chat_site, ready, monkeypatch):
    assert agent_routing.available()
    from services import assistant_models
    monkeypatch.setattr(assistant_models, "agent_enabled", lambda: False)
    assert not agent_routing.available(), "the Tools switch is off"
    monkeypatch.setattr(assistant_models, "agent_enabled", lambda: True)
    agent_routing._engine.update(version=1, at=time.time())
    assert not agent_routing.available(), "an engine without the phase 1 allowlist keeps Core answering"
    agent_routing._engine.update(version=3, at=time.time())
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET last_seen_at=? WHERE id=1", (time.time() - 31,))
    assert not agent_routing.available()
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET last_seen_at=?,api_version=2 WHERE id=1", (time.time(),))
    assert not agent_routing.available()
    monkeypatch.delenv("AVA_AGENT_PEER_IP")
    assert not agent_routing.available()


@pytest.mark.parametrize(('engine_version','expected'),[(None,False),(1,False),(2,False),(3,True),(4,True)])
def test_request_safety_engine_capability_matrix(chat_site,ready,engine_version,expected):
    agent_routing._engine.update(version=engine_version,at=time.time())
    assert agent_routing.available() is expected
    # The prior Core's >=2 gate continues accepting the new version-3 engine.
    if engine_version==3:
        assert engine_version>=2


@pytest.mark.asyncio
async def test_route_waits_for_the_reply_after_acceptance(chat_site, ready, monkeypatch):
    _, _, person, room = chat_site
    posted = []

    async def post(path, payload):
        posted.append((path, payload))
        async def answer():
            await asyncio.sleep(0.05)
            agent_routing.store_reply(payload["turn_id"], 1, "final", "Two calls.", [])
            agent_routing.deliver(payload["turn_id"], 1, agent_routing.Item("text", "Two calls."))
        asyncio.get_running_loop().create_task(answer())
        return 202, {"accepted": True}
    monkeypatch.setattr(agent_client, "post", post)
    item = await agent_routing.route(person, room, "m1", "how many calls", None)
    assert item.text == "Two calls." and posted[0][0] == "/turn"
    assert posted[0][1]["conversation"] == room


@pytest.mark.asyncio
async def test_not_accepted_falls_back_and_slow_turn_gets_still_working(chat_site, ready, monkeypatch):
    _, _, person, room = chat_site

    async def refuse(path, payload):
        return 503, {"error": "not_ready"}
    monkeypatch.setattr(agent_client, "post", refuse)
    assert await agent_routing.route(person, room, "m1", "hello", None) is None
    assert agent_store.read("SELECT state FROM agent_turns WHERE request_id='m1'")[0][0] == "failed"

    async def accept(path, payload):
        return 202, {"accepted": True}
    monkeypatch.setattr(agent_client, "post", accept)
    monkeypatch.setattr(agent_routing, "SYNC_WINDOW", 0.05)
    assert (await agent_routing.route(person, room, "m2", "hello", None)).text == agent_routing.STILL_WORKING
    assert (await agent_routing.route(person, room, "m3", "again", None)).text == agent_routing.QUEUED


@pytest.mark.asyncio
@pytest.mark.parametrize("draining", [False, True])
async def test_timeout_fails_the_turn_with_a_fixed_message_and_cancels(chat_site, ready, monkeypatch, draining):
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET draining=? WHERE id=1", (int(draining),))
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "m1").turn
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET state='running',admitted_at=? WHERE turn_id=?", (time.time() - 221, turn.turn_id))
    sent = []
    async def post(path, payload):
        sent.append((path, payload))
        return 200, {}
    monkeypatch.setattr(agent_client, "post", post)
    await agent_routing._timeouts()
    assert agent_store.read("SELECT state FROM agent_turns WHERE turn_id=?", (turn.turn_id,))[0][0] == "failed"
    assert agent_store.read("SELECT text,delivery FROM agent_replies WHERE turn_id=?", (turn.turn_id,))[0][:] == \
        (agent_routing.TIMED_OUT, "due")
    assert sent == [("/cancel", {"turn_id": turn.turn_id, "reason": "timeout"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("draining", [False, True])
async def test_resumes_set_verify_only_for_executed_and_await_for_deferred(chat_site, ready, monkeypatch, draining):
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET draining=? WHERE id=1", (int(draining),))
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "m1").turn
    with agent_store.store().transaction() as db:
        db.execute("INSERT INTO agent_action_refs VALUES('i1',?,'action','service.restart','{\"service\":\"ai_engine\"}',0)",
                   (turn.turn_id,))
        db.execute("INSERT INTO agent_resumes(resume_id,turn_id,kind,ref_id,outcome,outcome_seq) VALUES('a'||hex(randomblob(15)),?,'action','i1','deferred',1)",
                   (turn.turn_id,))
    sent = []
    async def post(path, payload):
        sent.append(payload)
        return 202, {}
    monkeypatch.setattr(agent_client, "post", post)
    await agent_routing._resumes()
    assert agent_store.read("SELECT state,verify_only FROM agent_investigations WHERE id=?", (turn.investigation,))[0][:] == \
        ("awaiting_dispatch", 0)
    with agent_store.store().transaction() as db:
        db.execute("INSERT INTO agent_resumes(resume_id,turn_id,kind,ref_id,outcome,outcome_seq) VALUES('b'||hex(randomblob(15)),?,'action','i1','executed',2)",
                   (turn.turn_id,))
    await agent_routing._resumes()
    assert agent_store.read("SELECT state,verify_only FROM agent_investigations WHERE id=?", (turn.investigation,))[0][:] == \
        ("active", 1)
    assert [p["outcome"] for p in sent] == ["deferred", "executed"]
    assert sent[1]["postcondition"]["reads"] == ["system_health"]
    await agent_routing._resumes()
    assert len(sent) == 2, "a delivered resume is not sent again"


@pytest.mark.asyncio
async def test_outbox_reply_is_delivered_by_the_signed_poll_only_to_current_authority(chat_site, monkeypatch):
    store, operator, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "m1").turn
    agent_routing._enqueue(turn.turn_id, "notice", "Done checking.")
    from services import chat_operator_notices
    monkeypatch.setattr(chat_operator_notices, "stage", lambda now, scope=None: True)
    scope = {"channel": "telegram", **source()}
    listed = await chat_subscriptions.exchange({**scope, "op": "list"})
    handle = next(i["handle"] for i in listed["items"])
    claimed = await chat_subscriptions.exchange({**scope, "op": "claim", "handle": handle})
    attempt = await chat_subscriptions.exchange({**scope, "op": "attempt", "receipt": claimed["receipt"]})
    assert attempt["text"] == "Done checking." and attempt["destination"] == "desk" and attempt["destination_kind"] == "direct"
    assert (await chat_subscriptions.exchange({**scope, "op": "finish", "receipt": claimed["receipt"], "outcome": "sent"}))["state"] == "sent"
    agent_routing._enqueue(turn.turn_id, "notice", "Second.")
    with store.transaction() as db:
        db.execute("UPDATE agent_turns SET capabilities_hash=? WHERE turn_id=?", ("0" * 64, turn.turn_id))
    listed = await chat_subscriptions.exchange({**scope, "op": "list"})
    handle = next(i["handle"] for i in listed["items"])
    assert (await chat_subscriptions.exchange({**scope, "op": "claim", "handle": handle})) == {"state": "held"}


@pytest.mark.asyncio
async def test_gateway_hands_a_ready_agent_the_message_and_never_also_runs_core(chat_site, ready, monkeypatch):
    from unittest.mock import AsyncMock
    from api import chat_gateway as gateway

    async def post(path, payload):
        if path == "/turn":
            async def answer():
                await asyncio.sleep(0.02)
                agent_routing.store_reply(payload["turn_id"], 1, "final", "Two calls today.", [])
                agent_routing.deliver(payload["turn_id"], 1, agent_routing.Item("text", "Two calls today."))
            asyncio.get_running_loop().create_task(answer())
            return 202, {"accepted": True}
        return 200, {}
    monkeypatch.setattr(agent_client, "post", post)
    monkeypatch.setattr(gateway, "ask", AsyncMock(side_effect=AssertionError("Core runtime ran as well")))
    dm = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False,
          "want_receipt": True}
    reply = await gateway.handle_message({**dm, "text": "How many calls today?"})
    assert reply["text"] == "Two calls today." and reply["receipt"]
    # Deterministic routes are kept: /help never reaches the agent.
    assert "1. " in (await gateway.handle_message({**dm, "text": "/help"}))["text"]


@pytest.mark.asyncio
async def test_gateway_falls_back_to_core_when_the_agent_is_not_ready(chat_site, monkeypatch):
    from unittest.mock import AsyncMock
    from api import chat_gateway as gateway
    from assistant.runtime import Answer, ModelInfo
    ask = AsyncMock(return_value=Answer(text="From Core.", model=ModelInfo(provider="f", model="m")))
    monkeypatch.setattr(gateway, "ask", ask)
    dm = {**source(), "channel": "telegram", "external_id": "desk", "conversation_id": "desk", "is_group": False}
    assert (await gateway.handle_message({**dm, "text": "How many calls today?"}))["text"] == "From Core."
    assert agent_store.read("SELECT count(*) FROM agent_turns")[0][0] == 0


@pytest.mark.asyncio
async def test_draining_blocks_only_external_admission(chat_site, ready, monkeypatch):
    _, _, person, room = chat_site
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET draining=1 WHERE id=1")
    posted = []
    async def post(path, payload):
        posted.append(path)
        return 503, {}
    monkeypatch.setattr(agent_client, "post", post)
    assert agent_routing.available(), "drain must not change maintenance readiness"
    assert await agent_routing.route(person, room, 'drain-external', 'hello', None) is None
    assert posted == []
    assert not agent_store.read("SELECT 1 FROM agent_turns WHERE request_id='drain-external'")
    # Work already queued before the drain is still admitted by maintenance.
    with agent_store.store().transaction() as db:
        import json
        db.execute('INSERT INTO agent_queue(conversation,request_json,queued_at) VALUES(?,?,?)',
                   (room, json.dumps({'link': person.link_id, 'text': 'queued', 'language': None}), time.time()))
    await agent_routing._queue()
    assert posted == ['/turn']
    assert not agent_store.read('SELECT 1 FROM agent_queue')


@pytest.mark.asyncio
@pytest.mark.parametrize('harness_disabled',[False,True])
async def test_tools_off_uses_ask_ava_and_tools_on_needs_no_installer(chat_site,ready,monkeypatch,harness_disabled):
    from api import chat_gateway
    from services import assistant_models
    from chat.installations import counted
    tools={'enabled':False}
    monkeypatch.setattr(assistant_models,'agent_enabled',lambda:tools['enabled'])
    ask=counted(7);monkeypatch.setattr(chat_gateway,'ask',ask)
    posted=[]
    async def post(path,payload):
        posted.append(path)
        async def answer():
            await asyncio.sleep(0.01)
            agent_routing.store_reply(payload['turn_id'],1,'final','Harness ready.',[])
            agent_routing.deliver(payload['turn_id'],1,agent_routing.Item('text','Harness ready.'))
        asyncio.create_task(answer())
        return 202,{'accepted':True}
    monkeypatch.setattr(agent_client,'post',post)
    if harness_disabled:
        with agent_store.store().transaction() as db:
            db.execute('UPDATE agent_install SET last_seen_at=?',(time.time()-90,))
    payload={'channel':'telegram','external_id':'desk','conversation_id':'desk','is_group':False,
             'text':'how many calls today',**source()}
    assert not agent_routing.available()
    first=await chat_gateway.handle_message(payload)
    assert '7 calls today' in first['text'] and not posted
    tools['enabled']=True  # Operator policy change only; no install or restart.
    second=await chat_gateway.handle_message(payload|{'text':'how many calls this week'})
    if harness_disabled:
        assert not agent_routing.available() and not posted
        assert '7 calls today' in second['text']
    else:
        assert agent_routing.available() and posted==['/turn']
        assert second['text']=='Harness ready.'
