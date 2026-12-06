"""Signed agent endpoints: envelope checks, admission, budgets, idempotent replies (contract §C)."""
import hashlib
import json
import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api import agent_gateway, mcp_server, phone_boundary
from services import agent_routing, agent_store, agent_turns
from services.agent_boundary import AgentBoundary, AgentVerifier
from services.chat_boundary import ChatBoundary
from services.route_policy import enforce

from .signing import AgentKey

PEER = "172.31.248.3"


@pytest.fixture
def agent(chat_site, tmp_path, monkeypatch):
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "172.31.248.2")
    key = AgentKey()
    path = key.write(tmp_path / "agent.json")
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(agent_gateway.router)
    app.state.agent_verifier = AgentVerifier(path)
    # The same middleware order as main.py: the inner boundaries must pass agent-signed requests on.
    app.add_middleware(mcp_server.MCPBoundary)
    app.add_middleware(phone_boundary.PhoneBoundary)
    app.add_middleware(ChatBoundary, peer_ip="172.31.248.2")
    app.add_middleware(AgentBoundary, verifier=app.state.agent_verifier, peer_ip=PEER)

    async def ingress(scope, receive, send):
        await app({**scope, "ava.socket_peer": tuple(scope["client"])}, receive, send)
    client = TestClient(ingress, client=(PEER, 1234))

    def post(name, payload, peer=PEER):
        raw = json.dumps(payload).encode()
        path = f"/internal/agent/{name}"
        return TestClient(ingress, client=(peer, 1234)).post(path, content=raw, headers=key.headers(path, raw))
    _, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, "r1").turn
    return post, turn, person, key


def env(turn, seq=1, **extra):
    return {"turn_id": turn.turn_id, "investigation": turn.investigation,
            "conversation_epoch": turn.conversation_epoch, "seq": seq, **extra}


def test_bootstrap_checks_the_key_and_returns_revocations(agent):
    post, turn, _, key = agent
    bad = post("bootstrap", {"agent_pubkey_fingerprint": "0" * 64, "agent_api_version": 1, "build": "x"})
    assert bad.status_code == 403
    good = post("bootstrap", {"agent_pubkey_fingerprint": hashlib.sha256(key.raw).hexdigest(),
                              "agent_api_version": 1, "build": "x"})
    assert good.status_code == 200
    data = good.json()
    assert data["core_api_version"] == 1 and data["revoked"] == [] and "entitlement" in data
    assert agent_store.read("SELECT health,api_version FROM agent_install")[0][:] == ("bootstrapped", 1)
    health = post("health", {"turns": [{"turn_id": turn.turn_id, "state": "running"}]}).json()
    assert health["turns"] == [{"turn_id": turn.turn_id, "core_state": "admitted"}]


def test_every_envelope_mismatch_is_stale(agent):
    post, turn, _, _ = agent
    for payload in (env(turn, turn_id="f" * 32), env(turn, investigation="e" * 32),
                    env(turn, conversation_epoch=turn.conversation_epoch + 1)):
        assert post("context", payload).status_code == 409
    assert post("context", {"turn_id": turn.turn_id}).status_code == 400


def test_context_carries_fresh_authority_turn_tools_and_limits(agent, monkeypatch):
    post, turn, _, _ = agent
    from services import agent_brief
    async def brief(actor):
        return {"untrusted_deployment_brief": {"version": "x"}}
    monkeypatch.setattr(agent_brief, "build", brief)
    data = post("context", env(turn)).json()
    assert set(data) >= {"rules", "character", "reply_language", "business_profile", "deployment_brief", "authority",
                         "turn", "entitlement", "model", "tools"}
    assert data["model"] == {"context_tokens": 32768, "max_messages": 64, "max_bytes": 131072}
    assert data["turn"]["budgets_remaining"]["rounds"] == 6 and data["turn"]["verify_only"] is False
    names = [t["function"]["name"] for t in data["tools"]]
    assert names == sorted(names) and "call_stats" in names
    assert "service.restart" not in {a["name"] for a in data["authority"]["actions_available"]}
    assert "service.restart" in {a["name"] for a in data["authority"]["actions_off"]}
    assert "Introduce yourself only in the first reply" in data["rules"]


def test_tool_goes_through_call_tool_with_the_turn_and_sets_taint(agent, monkeypatch):
    post, turn, _, _ = agent
    from assistant import dispatcher
    seen = []
    async def call_tool(actor, name, args, *, turn=None):
        seen.append((name, turn.turn_id))
        return {"candidates": []}
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    data = post("tool", env(turn, name="find_contact", arguments={"name": "x"})).json()
    assert data["taint_added"] is True and seen == [("find_contact", turn.turn_id)]
    assert agent_store.read("SELECT taint FROM agent_investigations WHERE id=?", (turn.investigation,))[0][0] == 1
    assert agent_store.read("SELECT count(*) FROM agent_audit WHERE turn_id=?", (turn.turn_id,))[0][0] == 1


def test_tool_denials_and_per_turn_cap(agent, monkeypatch):
    post, turn, _, _ = agent
    assert post("tool", env(turn, name="no_such_tool", arguments={})).json()["error"] == "unknown_tool"
    from assistant import dispatcher
    async def call_tool(actor, name, args, *, turn=None):
        raise dispatcher.Denied("verify_only")
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    assert post("tool", env(turn, name="call_stats", arguments={})).json() == {"error": "denied(verify_only)"}
    for _ in range(10):
        post("tool", env(turn, name="call_stats", arguments={}))
    assert post("tool", env(turn, name="call_stats", arguments={})).json()["error"].startswith("denied(budget")


def test_complete_forwards_through_the_engine_path_and_counts_rounds(agent, monkeypatch):
    post, turn, _, _ = agent
    from assistant import runtime
    import assistant.settings as settings
    monkeypatch.setattr(settings, "settings", lambda **_: {"enabled": True, "provider": "fixture"})
    wires = []
    async def complete(wire):
        wires.append(wire)
        return {"provider": "fixture", "model": "m", "message": {"role": "assistant", "content": "hi",
                "tool_calls": [{"id": "c1", "name": "call_stats", "arguments": {}}]}}
    monkeypatch.setattr(runtime, "_complete", complete)
    data = post("complete", env(turn, messages=[{"role": "user", "content": "hi"}], tools=[])).json()
    assert data["content"] == "hi" and data["tool_calls"][0]["name"] == "call_stats"
    assert wires[0]["max_tokens"] == 1200 and wires[0]["provider"] == "fixture"
    for _ in range(5):
        post("complete", env(turn, messages=[], tools=[]))
    assert post("complete", env(turn, messages=[], tools=[])).json()["error"].startswith("budget")
    too_many = post("complete", env(turn, messages=[{"role": "user", "content": "x"}] * 65, tools=[]))
    assert too_many.status_code == 400


@pytest.mark.asyncio
async def test_reply_is_idempotent_and_reaches_a_waiting_message(agent):
    import asyncio
    post, turn, _, _ = agent
    waiter = asyncio.get_running_loop().create_future()
    agent_routing._waiters[turn.turn_id] = waiter
    try:
        first = await asyncio.to_thread(post, "reply", env(turn, reply_seq=1, kind="final", text="Three calls today."))
        assert first.json() == {"ok": True, "turn_state": "finished"}
        assert waiter.result().text == "Three calls today."
        again = await asyncio.to_thread(post, "reply", env(turn, reply_seq=1, kind="final", text="Three calls today."))
        assert again.json() == {"ok": True, "turn_state": "finished"}
    finally:
        agent_routing._waiters.pop(turn.turn_id, None)
    rows = agent_store.read("SELECT delivery FROM agent_replies WHERE turn_id=?", (turn.turn_id,))
    assert [r[0] for r in rows] == ["sync"]


def test_late_reply_goes_to_the_delivery_outbox(agent):
    post, turn, _, _ = agent
    post("reply", env(turn, reply_seq=1, kind="interim", text="Checking the trunk."))
    assert agent_store.read("SELECT delivery FROM agent_replies WHERE turn_id=?", (turn.turn_id,))[0][0] == "due"
    assert agent_store.read("SELECT state FROM agent_turns WHERE turn_id=?", (turn.turn_id,))[0][0] == "admitted"


def test_action_denied_when_switched_off(agent):
    post, turn, _, _ = agent
    data = post("action", env(turn, name="service.restart", inputs={"service": "ai_engine"}, declared_intent="action:service.restart")).json()
    from services.agent_response_words import refusal_sentence
    assert data == {"error": "denied(disabled)","answer_text":refusal_sentence("disabled"),"terminal":True}
    assert post("action", env(turn, name="service.restart", inputs={"service": "nope"})).json() == {"error": "denied(bad_args)"}


def test_close_and_open_rebinds_the_turn(agent):
    post, turn, _, _ = agent
    data = post("investigation", env(turn, action="close_and_open", reason="new_subject")).json()
    assert data["conversation_epoch"] == turn.conversation_epoch and data["investigation"] != turn.investigation
    assert agent_store.read("SELECT state FROM agent_investigations WHERE id=?", (turn.investigation,))[0][0] == "closed"
    assert post("context", env(turn)).status_code == 409
    moved = env(turn, investigation=data["investigation"])
    assert post("ack", {**moved, "resume_id": "a" * 32}).json() == {"ok": True}
    assert post("investigation", env(turn, investigation=data["investigation"], action="other", reason="user")).status_code == 400


def test_agent_path_offers_and_runs_agent_tools_while_ask_does_not(agent, monkeypatch):
    from assistant import dispatcher, registry
    post, turn, person, _ = agent
    from services import agent_brief
    async def brief(actor):
        return {}
    monkeypatch.setattr(agent_brief, "build", brief)
    names = {t["function"]["name"] for t in post("context", env(turn)).json()["tools"]}
    assert registry.AGENT_TOOLS <= names
    assert registry.AGENT_TOOLS.isdisjoint({t["function"]["name"] for t in registry.tool_schemas(person)})
    seen = []
    async def call_tool(actor, name, args, *, turn=None):
        seen.append((name, turn.turn_id))
        return {"rows": []}
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    assert post("tool", env(turn, name="discover", arguments={})).json()["result"] == {"rows": []}
    assert seen == [("discover", turn.turn_id)]


def test_only_accepted_bootstrap_and_heartbeat_pin_the_verified_socket_peer(agent, monkeypatch):
    from services import agent_client
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "172.31.248.2")
    monkeypatch.setenv("AVA_AGENT_PEER_IP", PEER)
    monkeypatch.setattr(agent_client, "_pinned", None)
    post, turn, _, key = agent
    # Invalid fingerprints, invalid bodies and unrelated signed requests never pin.
    assert post("bootstrap", {"agent_pubkey_fingerprint": "0" * 64,
                             "agent_api_version": 1, "build": "x"}, "172.31.248.2").status_code == 403
    assert post("health", {"turns": "invalid"}, "172.31.248.2").status_code == 400
    assert agent_client._pinned is None
    fingerprint = hashlib.sha256(key.raw).hexdigest()
    assert post("bootstrap", {"agent_pubkey_fingerprint": fingerprint,
                             "agent_api_version": 1, "build": "x"}, "172.31.248.2").status_code == 200
    assert agent_client.base_url() == "http://172.31.248.2:3010"
    # Even if the legacy listener still responds to probes, rollback waits for
    # the old harness's own accepted request, then re-pins without Core restart.
    assert post("health", {"turns": []}, PEER).status_code == 200
    assert agent_client.base_url() == "http://172.31.248.3:3010"
