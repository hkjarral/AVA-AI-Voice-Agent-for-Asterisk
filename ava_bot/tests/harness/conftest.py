# SPDX-License-Identifier: Elastic-2.0
"""Fake Core (in-process HTTP) that verifies the agent's signatures, plus a Core signer."""

import asyncio
import hashlib
import json
import os
import secrets

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
import pytest

from ava_bot.harness.agent import Agent
from ava_bot.harness.core_client import CoreClient
from ava_bot.harness.server import TurnBody, make_app
from ava_bot.harness.signing import (
    AGENT_PATHS, AgentKey, RequestVerifier, TrustStore, key_document, key_id, now_timestamp, parse_keys, wire,
)
from ava_bot.harness.store import Store

ENVELOPE = ("turn_id", "investigation", "conversation_epoch", "seq")


def _fn(name, params=None):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": params or {"type": "object", "properties": {}}}}


CORE_TOOLS = [_fn(n) for n in ("discover", "ava_read", "query_calls", "search_logs", "query_metrics",
                               "system_health", "list_calls", "propose_setting_change")] + [_fn("request_action")]


def context_block(turn_id="t1", investigation="inv1", **overrides):
    block = {
        "tools": CORE_TOOLS,
        "rules": "Be accurate.",
        "character": "You are AVA.",
        "reply_language": "en",
        "business_profile": {"name": "Example"},
        "deployment_brief": "version 8.0",
        "authority": {"role": "admin", "audience": "direct", "capabilities_hash": "h",
                      "actions_available": [{"name": "service.restart", "title": "Restart a service"}], "actions_off": []},
        "turn": {"turn_id": turn_id, "investigation": investigation, "conversation_epoch": 1,
                 "budgets_remaining": {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800},
                 "verify_only": False, "pending_card": None, "resume_cursor": None},
        "entitlement": {"state": "trial", "days_left": 20, "expiring": False},
        "model": {"context_tokens": 32000, "max_messages": 64, "max_bytes": 131072},
    }
    block.update(overrides)
    return block


class FakeCore:
    def __init__(self, public_dir):
        self.public_dir = public_dir
        self.requests = []
        self.delivered = []
        self.progress = []
        self.nonces = set()
        self.completions = []
        self.tool_handler = lambda name, args: {"result": {"ok": True, "name": name}, "sensitive": False, "taint_added": False}
        self.action_handler = lambda name, inputs: {"card": {"kind": "action", "ref_id": "a1", "state": "prepared"}}
        self.context = context_block()
        self.context_handler = None
        self.stale_paths = set()
        self.unavailable_paths = set()
        self.reply_failures = 0
        self.reply_status = 200
        self.core_states = {}
        self.bootstrap_result = {"agent_id": "agent-1", "core_api_version": 1, "revoked": [], "purge": [],
                                 "entitlement": {"state": "trial", "days_left": 20, "expiring": False}}
        self.signature_failures = 0
        self.switches = 0
        self.investigation_result = None

    def bodies(self, name):
        return [b for p, b, _ in self.requests if p == "/internal/agent/" + name]

    def replies(self):
        """Replies Core accepted (failed delivery attempts are in `bodies("reply")`)."""
        return self.delivered

    def _verify(self, request, raw):
        (pub,) = parse_keys((self.public_dir / "agent.json").read_bytes()).values()
        h = request.headers
        assert request.method == "POST" and request.path in AGENT_PATHS and not request.query_string
        assert h["Content-Type"] == "application/json"
        assert h["X-AVA-Key-Id"] == key_id(pub)
        assert h["Accept-Encoding"] == "identity"
        assert len(raw) <= 131072
        assert h["X-AVA-Nonce"] not in self.nonces
        self.nonces.add(h["X-AVA-Nonce"])
        Ed25519PublicKey.from_public_bytes(pub).verify(
            bytes.fromhex(h["X-AVA-Signature"]),
            wire("POST", request.path, raw, h["X-AVA-Timestamp"], h["X-AVA-Nonce"]),
        )

    async def handle(self, request):
        raw = await request.read()
        try:
            self._verify(request, raw)
        except (AssertionError, InvalidSignature, KeyError):
            self.signature_failures += 1
            return web.json_response({"error": "unauthorized"}, status=401)
        body = json.loads(raw)
        name = request.path.rsplit("/", 1)[1]
        self.requests.append((request.path, body, dict(request.headers)))
        if name not in ("bootstrap", "health"):
            assert all(k in body for k in ENVELOPE), body
        if name in self.unavailable_paths:
            return web.json_response({"error": "busy"}, status=503)
        if name in self.stale_paths:
            return web.json_response({"error": "stale_turn"}, status=409)
        if name == "bootstrap":
            return web.json_response(self.bootstrap_result)
        if name == "health":
            turns = [{"turn_id": t["turn_id"], "core_state": self.core_states.get(t["turn_id"], "running")} for t in body["turns"]]
            return web.json_response({"turns": turns, "entitlement": self.bootstrap_result["entitlement"]})
        if name == "context":
            ctx = self.context_handler(body) if self.context_handler else self.context
            return web.json_response(ctx)
        if name == "complete":
            if not self.completions:
                return web.json_response({"content": "Nothing more to add.", "tool_calls": [], "usage": {}})
            item = self.completions.pop(0)
            item = item(body) if callable(item) else item
            if asyncio.iscoroutine(item):
                item = await item
            return web.json_response(item)
        if name == "tool":
            result = self.tool_handler(body["name"], body["arguments"])
            if isinstance(result, tuple):
                return web.json_response(result[1], status=result[0])
            return web.json_response(result)
        if name == "action":
            return web.json_response(self.action_handler(body["name"], body["inputs"]))
        if name == "reply" and body["kind"] == "progress":
            self.progress.append(body)
            return web.json_response({"ok": True, "turn_state": "running"})
        if name == "reply":
            if self.reply_failures:
                self.reply_failures -= 1
                return web.json_response({"error": "busy"}, status=503)
            if self.reply_status != 200:
                return web.json_response({}, status=self.reply_status)
            if not any(d["reply_seq"] == body["reply_seq"] and d["turn_id"] == body["turn_id"] for d in self.delivered):
                self.delivered.append(body)
            return web.json_response({"ok": True, "turn_state": "finished" if body["kind"] == "final" else "running"})
        if name == "investigation":
            if body.get("action") != "close_and_open":
                return web.json_response({"error": "bad_request"}, status=400)
            self.switches += 1
            return web.json_response(self.investigation_result or
                                     {"investigation": f"{body['investigation']}-n{self.switches}",
                                      "conversation_epoch": body["conversation_epoch"]})
        if name == "ack":
            return web.json_response({"ok": True})
        return web.json_response({"error": "unknown"}, status=404)


def make_dirs(tmp_path):
    state, public, trust = tmp_path / "state", tmp_path / "public", tmp_path / "trust"
    state.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    trust.mkdir(mode=0o755)
    os.chmod(state, 0o700)
    os.chmod(public, 0o755)
    return state, public, trust


def write_trust(trust, signers):
    """Write `keys.json` atomically: signers are (CoreSigner, not_after or None)."""
    entries = [key_document(s.public, 1_700_000_000, not_after)["keys"][0] for s, not_after in signers]
    tmp = trust / ".keys.json.tmp"
    tmp.write_text(json.dumps({"keys": entries}))
    os.chmod(tmp, 0o644)
    os.replace(tmp, trust / "keys.json")
    return trust / "keys.json"


class CoreSigner:
    """Core's agent-command key: publishes its public key to the trust dir and signs requests."""

    def __init__(self, trust, *, publish=True):
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.path = write_trust(trust, [(self, None)]) if publish else None

    def headers(self, path, raw, *, timestamp=None, nonce=None, method="POST"):
        timestamp = timestamp or now_timestamp()
        nonce = nonce or secrets.token_hex(16)
        return {
            "Content-Type": "application/json",
            "X-AVA-Signature": self.key.sign(wire(method, path, raw, timestamp, nonce)).hex(),
            "X-AVA-Key-Id": key_id(self.public),
            "X-AVA-Timestamp": timestamp,
            "X-AVA-Nonce": nonce,
        }


class Harness:
    def __init__(self, tmp_path):
        self.state, self.public, self.trust = make_dirs(tmp_path)
        self.key = AgentKey(state=self.state, public=self.public)
        self.key.ensure()
        self.fake = FakeCore(self.public)
        self.store = Store(self.state / "agent.db")
        self.signer = CoreSigner(self.trust)
        self._servers = []

    async def start(self):
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.fake.handle)
        self.core_server = TestServer(app, host="127.0.0.1")
        await self.core_server.start_server()
        self.core = CoreClient(self.key, origin=f"http://127.0.0.1:{self.core_server.port}")
        self.agent = Agent(self.key, self.store, self.core)
        return self

    async def client(self):
        verifier = RequestVerifier(TrustStore(self.trust))
        server = TestServer(make_app(self.agent, verifier), host="127.0.0.1")
        client = TestClient(server)
        await client.start_server()
        self._servers.append(client)
        return client

    async def post(self, client, path, body, **kw):
        raw = json.dumps(body).encode()
        return await client.post(path, data=raw, headers=self.signer.headers(path, raw, **kw))

    async def turn(self, text="How are calls today?", turn_id="t1", investigation="inv1", epoch=1):
        body = TurnBody(turn_id=turn_id, investigation=investigation, conversation="conv1",
                        conversation_epoch=epoch, text=text)
        accepted = await self.agent.accept_turn(body)
        await self.settle()
        return accepted

    async def settle(self):
        for _ in range(50):
            tasks = list(self.agent.tasks.values())
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    def events(self, investigation="inv1"):
        return self.store.events(investigation)

    async def close(self):
        await self.settle()
        for client in self._servers:
            await client.close()
        await self.core.close()
        await self.core_server.close()
        self.store.close()


@pytest.fixture
async def harness(tmp_path):
    h = await Harness(tmp_path).start()
    await h.agent.bootstrap()
    yield h
    await h.close()


@pytest.fixture
async def cold(tmp_path):
    """A harness whose agent has not bootstrapped yet."""
    h = await Harness(tmp_path).start()
    yield h
    await h.close()


def tool_call(name, args=None, call_id=None):
    return {"id": call_id or "c_" + secrets.token_hex(4), "name": name, "arguments": args or {}}


def answer(text="Done reading.", calls=None, usage=None):
    return {"content": text, "tool_calls": calls or [], "usage": usage or {"prompt_tokens": 100}}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(autouse=True)
def private_test_mount(tmp_path, monkeypatch):
    """Unit tests model a persistent private mount without requiring mount privileges."""
    from ava_bot.harness import signing
    monkeypatch.setattr(signing, "PRIVATE_MOUNT", tmp_path)
    monkeypatch.setattr(signing, "_mounts", lambda: [(tmp_path, ["rw"], "ext4")])
