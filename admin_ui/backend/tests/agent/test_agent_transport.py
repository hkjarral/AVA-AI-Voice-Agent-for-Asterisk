"""AGENT_SIGNED admits only the agent's key, fixed POST paths and a bounded signed body."""
import json
import os
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from services.agent_boundary import PATHS, AgentBoundary, AgentVerifier, verified_agent_body
from services.principal import get_principal
from services.route_policy import AGENT_SIGNED, CHAT_SIGNED, enforce, permits, policy
from src.core.admin_request_auth import signature_input

from .signing import AgentKey

PEER = "172.31.248.3"


@pytest.fixture
def site(tmp_path):
    key = AgentKey()
    path = key.write(tmp_path / "agent.pub")
    now = [time.time()]
    verifier = AgentVerifier(path, clock=lambda: now[0])
    app = FastAPI(dependencies=[Depends(enforce)])

    @app.post("/internal/agent/context")
    @app.post("/internal/agent/tool")
    @policy(AGENT_SIGNED)
    def handle(request: Request, principal=Depends(get_principal)):
        return {"identity": principal.id, "grants": sorted(principal.capabilities), "payload": verified_agent_body(request)}

    @app.post("/internal/chat/message")
    @policy(CHAT_SIGNED)
    def chat(request: Request):
        return {"chat": True}

    app.add_middleware(AgentBoundary, verifier=verifier, peer_ip=PEER)

    async def ingress(scope, receive, send):
        await app({**scope, "ava.socket_peer": tuple(scope["client"])}, receive, send)
    return (lambda peer=PEER: TestClient(ingress, client=(peer, 1234))), key, path, now


def body(**extra):
    return json.dumps({"turn_id": "t" * 32, "investigation": "i" * 32, "conversation_epoch": 1, "seq": 1, **extra}).encode()


def test_signed_agent_request_yields_only_the_agent_service_identity(site):
    client, key, _, _ = site
    raw = body()
    response = client().post("/internal/agent/context", content=raw, headers=key.headers("/internal/agent/context", raw))
    assert response.status_code == 200
    assert response.json() == {"identity": "agent", "grants": [], "payload": json.loads(raw)}


def test_replay_query_string_wrong_path_and_wrong_peer_are_refused(site):
    client, key, _, _ = site
    raw = body()
    headers = key.headers("/internal/agent/context", raw)
    assert client().post("/internal/agent/context", content=raw, headers=headers).status_code == 200
    assert client().post("/internal/agent/context", content=raw, headers=headers).status_code == 401
    fresh = key.headers("/internal/agent/context", raw)
    assert client().post("/internal/agent/context?conversation=x", content=raw, headers=fresh).status_code == 401
    # A signature for one path is not valid for another.
    other = key.headers("/internal/agent/context", raw)
    assert client().post("/internal/agent/tool", content=raw, headers=other).status_code == 401
    assert client("172.31.248.2").post("/internal/agent/context", content=raw,
                                       headers=key.headers("/internal/agent/context", raw)).status_code == 403
    assert client().get("/internal/agent/context").status_code in {401, 405}


def test_wrong_key_wrong_key_id_and_mixed_credentials_are_refused(site):
    client, key, _, _ = site
    raw = body()
    stranger = AgentKey()
    assert client().post("/internal/agent/context", content=raw,
                         headers=stranger.headers("/internal/agent/context", raw, kid=key.kid)).status_code == 401
    assert client().post("/internal/agent/context", content=raw,
                         headers=key.headers("/internal/agent/context", raw, kid=stranger.kid)).status_code == 401
    headers = key.headers("/internal/agent/context", raw)
    del headers["X-AVA-Key-Id"]
    assert client().post("/internal/agent/context", content=raw, headers=headers).status_code == 401
    for extra in ({"Authorization": "Bearer x"}, {"Cookie": "session=x"}, {"X-AVA-On-Behalf-Of": "someone"}):
        assert client().post("/internal/agent/context", content=raw,
                             headers={**key.headers("/internal/agent/context", raw), **extra}).status_code == 403


def test_skew_body_cap_and_missing_key(site):
    client, key, path, now = site
    raw = body()
    old = f"{now[0] - 61:.9f}"
    assert client().post("/internal/agent/context", content=raw,
                         headers=key.headers("/internal/agent/context", raw, timestamp=old)).status_code == 401
    within = f"{now[0] + 50:.9f}"
    assert client().post("/internal/agent/context", content=raw,
                         headers=key.headers("/internal/agent/context", raw, timestamp=within)).status_code == 200
    big = body(pad="x" * (128 * 1024))
    assert client().post("/internal/agent/context", content=big,
                         headers=key.headers("/internal/agent/context", big)).status_code == 413
    path.unlink()
    assert client().post("/internal/agent/context", content=raw,
                         headers=key.headers("/internal/agent/context", raw)).status_code == 503


def test_nonce_cache_outlives_the_skew_window(site):
    client, key, _, now = site
    raw = body()
    headers = key.headers("/internal/agent/context", raw)
    assert client().post("/internal/agent/context", content=raw, headers=headers).status_code == 200
    # Still refused as a replay well after the 30 s chat window.
    now[0] += 45
    assert client().post("/internal/agent/context", content=raw, headers=headers).status_code == 401


def test_agent_and_chat_scopes_do_not_cross(site):
    from services.principal import Principal
    agent = Principal("service", "agent", "agent", frozenset(), False)
    chat = Principal("service", "chat", "chat", frozenset(), False)
    assert permits(AGENT_SIGNED, agent, "/internal/agent/tool")
    assert not permits(AGENT_SIGNED, chat, "/internal/agent/tool")
    assert not permits(CHAT_SIGNED, agent, "/internal/chat/message")
    assert not permits(AGENT_SIGNED, agent, "/internal/chat/message")
    assert PATHS == {f"/internal/agent/{name}" for name in
                     ("bootstrap", "health", "context", "complete", "tool", "action", "reply", "ack")}


def test_command_key_signs_core_to_agent_posts_with_rotation_overlap(tmp_path, monkeypatch):
    from services import agent_command_key as keys
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir(mode=0o700)
    monkeypatch.setattr(keys, "TRUST_DIR", tmp_path / "trust")
    raw = b'{"turn_id":"x"}'
    headers = keys.sign("POST", "/turn", raw)
    private = tmp_path / "state" / keys.KEY_NAME
    assert oct(os.stat(private).st_mode & 0o777) == "0o600"
    first = headers["X-AVA-Key-Id"]
    public = (tmp_path / "trust" / f"{first}.pub").read_bytes()
    assert len(public) == 32 and private.read_bytes() not in public
    Ed25519PublicKey.from_public_bytes(public).verify(bytes.fromhex(headers["X-AVA-Signature"]), signature_input(
        "POST", "/turn", raw, headers["X-AVA-Timestamp"], headers["X-AVA-Nonce"]))
    with pytest.raises(ValueError):
        keys.sign("POST", "/internal/agent/tool", raw)
    with pytest.raises(ValueError):
        keys.sign("GET", "/health", raw)
    second = keys.rotate()
    assert second != first
    assert keys.sign("POST", "/health", b"{}")["X-AVA-Key-Id"] == second
    assert {p.name for p in (tmp_path / "trust").glob("*.pub")} == {f"{first}.pub", f"{second}.pub"}
    clock = time.time() + keys.OVERLAP_SECONDS + 1
    monkeypatch.setattr(keys, "_now", lambda: clock)
    keys.sign("POST", "/health", b"{}")
    assert {p.name for p in (tmp_path / "trust").glob("*.pub")} == {f"{second}.pub"}


def test_command_key_requires_admin_state(monkeypatch, tmp_path):
    from services import agent_command_key as keys
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR", raising=False)
    monkeypatch.setattr(keys, "TRUST_DIR", tmp_path / "trust")
    with pytest.raises(keys.KeyUnavailable):
        keys.sign("POST", "/turn", b"{}")
