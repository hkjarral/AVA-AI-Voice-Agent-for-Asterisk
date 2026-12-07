"""The agent's action flows end to end at the Core level (AG1-H §H4).

A Telegram message enters through the signed chat ingress, Core routes it to the assistant container (a scripted
stand-in that calls the real signed agent gateway), the card is approved through the signed card decision, the
dispatch runs (inert restart fixtures), and the outcome reaches the agent as a resume. Every route is the real one,
with main.py's middleware order.
"""
import asyncio
import json
import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api import agent_gateway, mcp_server, phone_boundary
from services import agent_client, agent_revocation, agent_routing, agent_store, agent_turns, chat_links
from services import chat_action_dispatch as dispatch
from services import chat_service_restart as restart
from services.agent_boundary import AgentBoundary, AgentVerifier
from services.chat_boundary import ChatBoundary
from services.route_policy import enforce

from chat.installations import source
from chat.test_apply import acknowledge, people, signed, wire  # noqa: F401 - shared fixtures

from .signing import AgentKey
from .test_agent_routing import ready  # noqa: F401

PEER = "172.31.248.3"
BUDGET = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800, "idle_close_minutes": 30}
VERIFIED = "It ran and AVA confirmed the result. I read: the system health."


def _agent_gateway(tmp_path):
    key = AgentKey()
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(agent_gateway.router)
    app.state.agent_verifier = AgentVerifier(key.write(tmp_path / "agent.json"))
    app.add_middleware(mcp_server.MCPBoundary)
    app.add_middleware(phone_boundary.PhoneBoundary)
    app.add_middleware(ChatBoundary, peer_ip="172.31.248.2")
    app.add_middleware(AgentBoundary, verifier=app.state.agent_verifier, peer_ip=PEER)

    async def ingress(scope, receive, send):
        await app({**scope, "ava.socket_peer": tuple(scope["client"])}, receive, send)
    client = TestClient(ingress, client=(PEER, 1234))

    def post(name, payload):
        raw = json.dumps(payload).encode()
        path = f"/internal/agent/{name}"
        return client.post(path, content=raw, headers=key.headers(path, raw)).json()
    return post


class Agent:
    """A scripted assistant container: what it does on /turn, and every command Core sends it."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.turns, self.resumes, self.revokes = [], [], []
        self.on_turn = None
        self.seq = 0

    def env(self, turn, **extra):
        self.seq += 1
        return {"turn_id": turn["turn_id"], "investigation": turn["investigation"],
                "conversation_epoch": turn["conversation_epoch"], "seq": self.seq, **extra}

    def call(self, route, turn, **body):
        if route == "action":
            body.setdefault("declared_intent", "action:" + body["name"])
        return self.gateway(route, self.env(turn, **body))

    async def post(self, path, payload):
        if path == "/turn":
            self.turns.append(payload)
            if self.on_turn is not None:
                await asyncio.to_thread(self.on_turn, payload)
            return 202, {"accepted": True}
        if path == "/resume":
            self.resumes.append(payload)
            return 202, {"accepted": True}
        if path == "/revoke":
            self.revokes.append(payload)
            return 200, {"deleted": {"events": 1, "summaries": 0, "blobs": 0}}
        if path == "/cancel":
            return 200, {}
        return 404, None


@pytest.fixture
def flow(people, signed, ready, tmp_path, monkeypatch):
    from api import system
    store, (person, _, viewer) = people
    monkeypatch.setattr(agent_routing, "agent_config", lambda: {"enabled": True, "budget": BUDGET})
    monkeypatch.setattr(agent_client, "configured", lambda: True)
    agent = Agent(_agent_gateway(tmp_path))
    monkeypatch.setattr(agent_client, "post", agent.post)
    monkeypatch.setattr(agent_client, "resume", lambda payload: agent.post("/resume", payload))
    with store.transaction() as db:
        db.execute("INSERT INTO chat_action_switches VALUES('service.restart',1,1)")
    service = {"id": "prior", "started": "2026-11-24T10:00:00Z", "running": True, "healthy": True}
    counts = {"active_calls": 0}
    restarts = []
    monkeypatch.setattr(restart, "_container", lambda name: dict(service))
    monkeypatch.setattr(restart, "_calls", lambda: dict(counts))
    monkeypatch.setattr(restart, "_ready", lambda name, observed: observed["healthy"])

    def native(name, *, expected_identity, before_restart, on_refusal):
        before_restart()
        restarts.append(name)
        service["started"] = "2026-11-24T10:01:00Z"
        return {"status": "success"}
    monkeypatch.setattr(system, "_restart_via_sdk", native)
    clock = [int(time.time())]
    monkeypatch.setattr(dispatch, "_now", lambda: clock[0])
    return store, person, viewer, signed, agent, restarts, counts, clock


def _message(signed, person, text):
    identity = wire(person)
    response = signed("/internal/chat/message", {**identity, "text": text, "want_receipt": True}).json()
    if response.get("kind") == "text" and "stored" in response.get("text", ""):
        acknowledge(signed, identity, response)
        response = signed("/internal/chat/message", {**identity, "text": text, "want_receipt": True}).json()
    return response


def _shown(signed, person, response, native="901"):
    for kind in ("check_delivery", "delivered"):
        assert signed("/internal/chat/message", {**wire(person), "kind": kind, "receipt": response["receipt"],
                                                 "native_ref": native}).json()["accepted"]


def _confirm(signed, person, native="901"):
    return signed("/internal/chat/proposal-decision", {**wire(person), "native": native, "action": "confirm"}).json()


def _requests_restart(agent):
    def on_turn(turn):
        card = agent.call("action", turn, name="service.restart", inputs={"service": "admin_ui"})
        assert card["card"]["state"] == "prepared", card
    agent.on_turn = on_turn


def _turn(agent, index=-1):
    payload = agent.turns[index]
    return {k: payload[k] for k in ("turn_id", "investigation", "conversation_epoch")}


def _delivered(signed):
    """Agent replies the bot's signed poll hands out, in order (claim, attempt, finish)."""
    exchange = lambda **cmd: signed("/internal/chat/deliveries", {"channel": "telegram", **source(), **cmd}).json()
    texts = []
    for item in exchange(op="list")["items"]:
        claim = exchange(op="claim", handle=item["handle"])
        if "receipt" not in claim:
            continue
        message = exchange(op="attempt", receipt=claim["receipt"])
        texts.append(message.get("text") or json.dumps(message.get("card")))
        exchange(op="finish", receipt=claim["receipt"], outcome="sent")
    return texts


def _settle(clock):
    for _ in range(3):
        clock[0] += dispatch.RETRY_SECONDS
        dispatch.recover()


def test_flow_1_approve_runs_once_verifies_and_reports_cores_verdict(flow, monkeypatch):
    store, person, _, signed, agent, restarts, _, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "The admin page is stuck, restart it")
    assert card["kind"] == "card" and card["card"]["kind"] == "action_review"
    turn = _turn(agent)
    assert agent_store.read("SELECT state FROM agent_turns WHERE turn_id=?", (turn["turn_id"],))[0][0] == "awaiting"
    _shown(signed, person, card)
    _confirm(signed, person)
    _settle(clock)
    assert restarts == ["admin_ui"]
    asyncio.run(agent_routing._resumes())
    (resume,) = agent.resumes
    assert resume["outcome"] == "executed" and resume["postcondition"]["reads"] == ["system_health"]
    # Verification reads have Core's verdict attached.
    from assistant import dispatcher

    async def health(actor, name, args, **kw):
        return {"result": {"components": [{"name": "admin_ui", "state": "ready"}]}, "taint_added": False}
    monkeypatch.setattr(dispatcher, "call_tool_envelope", health)
    read = agent.call("tool", turn, name="system_health", arguments={})
    assert read["postcondition_result"] == {"ok": True, "observed": "verified"}
    assert agent.call("reply", turn, reply_seq=2, kind="final", text=VERIFIED)["turn_state"] == "finished"
    # The person sees Core's own result card and then the agent's verdict.
    result_card, answer = _delivered(signed)
    assert "Admin restart verified" in result_card and answer == VERIFIED
    # Approving the same card again changes nothing.
    _confirm(signed, person)
    _settle(clock)
    asyncio.run(agent_routing._resumes())
    assert restarts == ["admin_ui"] and len(agent.resumes) == 1


def test_flow_2_a_declined_card_reports_nothing_changed_and_the_topic_stays_open(flow):
    store, person, _, signed, agent, restarts, counts, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "Restart Admin please")
    _shown(signed, person, card)
    # Action cards carry no Decline button; Core declines at dispatch when it cannot read call activity.
    counts["reachable"] = False
    _confirm(signed, person)
    _settle(clock)
    asyncio.run(agent_routing._resumes())
    assert [r["outcome"] for r in agent.resumes] == ["denied"] and restarts == []
    turn = _turn(agent)
    agent.call("reply", turn, reply_seq=2, kind="final", text="The request was declined, so nothing changed.")
    investigation = agent_store.read("SELECT state FROM agent_investigations WHERE id=?", (turn["investigation"],))
    assert investigation[0][0] == "active"
    # The next message continues the same investigation.
    agent.on_turn = None
    _message(signed, person, "Why was it declined?")
    assert agent.turns[-1]["investigation"] == turn["investigation"]


def test_flow_3_an_unanswered_card_expires_and_a_new_request_mints_a_new_card(flow):
    store, person, _, signed, agent, restarts, _, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "Restart Admin")
    _shown(signed, person, card)
    first = _turn(agent)
    clock[0] += 601
    dispatch.recover()  # The lapsed draft is pruned; the agent hears it expired.
    asyncio.run(agent_routing._resumes())
    assert [r["outcome"] for r in agent.resumes] == ["expired"] and restarts == []
    agent.call("reply", first, reply_seq=2, kind="final", text="The approval expired, so nothing changed.")
    again = _message(signed, person, "Restart Admin")
    assert again["kind"] == "card" and len(agent.turns) == 2
    refs = agent_store.read("SELECT ref_id FROM agent_action_refs ORDER BY created")
    assert len({r[0] for r in refs}) == 2


def test_flow_4_undo_from_chat_points_to_the_change_card(flow, monkeypatch):
    store, person, _, signed, agent, _, _, _ = flow

    from services import chat_actions
    # A change this person approved from chat, with its result card (and Undo button) delivered.
    monkeypatch.setattr(chat_actions, "_undo_card", lambda *a, **k: True)

    def on_turn(turn):
        agent.result = agent.call("action", turn, name="proposal.undo", inputs={"id": "a" * 32})
    agent.on_turn = on_turn
    reply = _message(signed, person, "undo that")
    assert agent.result == {"error": "denied(undo_on_card)"}
    assert reply["text"] == "Press Undo on your original change card. It is available for ten minutes after the change."


def test_flow_5_a_late_card_shows_and_still_approves_without_blocking_owner_followup(flow, monkeypatch):
    store, person, _, signed, agent, restarts, _, clock = flow
    monkeypatch.setattr(agent_routing, "SYNC_WINDOW", 0.05)
    first = _message(signed, person, "Restart Admin")
    assert first["text"] == agent_routing.STILL_WORKING
    old = _turn(agent)
    assert agent.call("action", old, name="service.restart", inputs={"service":"admin_ui"})["card"]["state"] == "prepared"
    assert _delivered(signed) == [agent_routing.CARD_LATE]
    def followup(turn):
        context=agent.call("context",turn)
        assert context['turn']['pending_cards']
        agent.call('reply',turn,reply_seq=1,kind='final',text='The earlier card is still pending.')
    agent.on_turn=followup
    answer=_message(signed,person,"What is still pending?")
    assert answer['kind']=='card' and answer['card']['kind']=='action_review'
    assert agent.turns[-1]['turn_id']!=old['turn_id']
    _shown(signed,person,answer)
    _confirm(signed,person)
    _settle(clock)
    assert agent_store.read('SELECT count(*) FROM agent_queue')[0][0]==0
    assert restarts==['admin_ui']


def test_flow_6_a_deferred_outcome_keeps_the_turn_awaiting_across_an_agent_restart(flow):
    store, person, _, signed, agent, restarts, counts, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "Restart Admin")
    _shown(signed, person, card)
    counts["active_calls"] = 1
    _confirm(signed, person)
    asyncio.run(agent_routing._resumes())
    assert [r["outcome"] for r in agent.resumes] == ["deferred"]
    turn = _turn(agent)
    assert agent_store.read("SELECT state FROM agent_investigations WHERE id=?", (turn["investigation"],))[0][0] == \
        "awaiting_dispatch"
    # A restarted agent reconciles through /health: Core still holds the turn as awaiting.
    health = agent.gateway("health", {"turns": [{"turn_id": turn["turn_id"], "state": "awaiting"}]})
    assert health["turns"] == [{"turn_id": turn["turn_id"], "core_state": "awaiting"}]
    counts["active_calls"] = 0
    _settle(clock)
    asyncio.run(agent_routing._resumes())
    assert [r["outcome"] for r in agent.resumes] == ["deferred", "executed"] and restarts == ["admin_ui"]


def test_flow_7_an_admin_restart_mid_turn_delivers_the_answer_once(flow, monkeypatch):
    store, person, _, signed, agent, restarts, _, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "Restart Admin")
    _shown(signed, person, card)
    _confirm(signed, person)
    _settle(clock)
    # Admin restarts: no waiter, no process state; the agent's retries carry the same reply_seq.
    agent_routing._waiters.clear()
    asyncio.run(agent_routing._resumes())
    asyncio.run(agent_routing._resumes())
    turn = _turn(agent)
    for _ in range(2):
        assert agent.call("reply", turn, reply_seq=2, kind="final", text=VERIFIED)["ok"] is True
    result_card, answer = _delivered(signed)
    assert "Admin restart verified" in result_card and answer == VERIFIED and _delivered(signed) == []
    assert restarts == ["admin_ui"] and len(agent.resumes) == 1


def test_flow_8_a_relink_voids_the_card_purges_the_agent_and_refuses_its_reply(flow):
    store, person, _, signed, agent, restarts, _, clock = flow
    _requests_restart(agent)
    card = _message(signed, person, "Restart Admin")
    _shown(signed, person, card)
    turn = _turn(agent)
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET question='Restart Admin',late_card='[{}, {}]' WHERE turn_id=?",
                   (turn["turn_id"],))
    chat_links.remove_link(person.link_id)
    assert chat_links.redeem("telegram", person.external_id,
                             chat_links.issue(person.on_behalf_of.id, "telegram")["code"], **source())
    assert _confirm(signed, person) == {"kind": "text", "text": "This change is unavailable. Open AVA to review it."}
    _settle(clock)
    assert restarts == []
    row = agent_store.read("SELECT state,question,late_card FROM agent_turns WHERE turn_id=?", (turn["turn_id"],))[0]
    # A revoked conversation keeps no question text and no card proof.
    assert tuple(row) == ("revoked", None, None)
    asyncio.run(agent_revocation.send())
    assert agent.revokes and turn["investigation"] in agent.revokes[0]["investigations"]
    assert agent.gateway("reply", agent.env(turn, reply_seq=2, kind="final", text=VERIFIED)) == {"error": "stale_turn"}
    asyncio.run(agent_routing._resumes())
    assert agent.resumes == []
