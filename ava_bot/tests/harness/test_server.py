# SPDX-License-Identifier: Elastic-2.0
"""Core-signed HTTP endpoints (contract §D) end to end over a real socket."""

import json
import secrets

import pytest

from ava_bot.harness.main import parse_listen
from ava_bot.tests.harness.conftest import CoreSigner, answer, tool_call

TURN = {"turn_id": "t1", "investigation": "inv1", "conversation": "conv1", "conversation_epoch": 1,
        "text": "How many calls today?", "attachments": [], "reply_language": "en"}


async def test_turn_before_bootstrap_is_not_ready(cold):
    client = await cold.client()
    response = await cold.post(client, "/turn", TURN)
    assert response.status == 503 and await response.json() == {"error": "not_ready"}
    assert cold.store.turn("t1") is None


async def test_turn_accepted_persisted_and_run(harness):
    harness.fake.completions = [answer("Twelve.")]
    client = await harness.client()
    response = await harness.post(client, "/turn", TURN)
    assert response.status == 202 and await response.json() == {"accepted": True}
    assert harness.store.turn("t1") is not None
    await harness.settle()
    assert harness.fake.replies()[-1]["text"] == "Twelve."


async def test_turn_is_idempotent_on_turn_id(harness):
    harness.fake.completions = [answer("Once.")]
    client = await harness.client()
    for _ in range(3):
        response = await harness.post(client, "/turn", TURN)
        assert response.status == 202
    await harness.settle()
    assert len(harness.fake.bodies("complete")) == 1
    assert [e["kind"] for e in harness.events()].count("user") == 1


async def test_turn_id_reused_for_other_investigation_conflicts(harness):
    harness.fake.completions = [answer("x")]
    client = await harness.client()
    await harness.post(client, "/turn", TURN)
    response = await harness.post(client, "/turn", {**TURN, "investigation": "inv2"})
    assert response.status == 409


@pytest.mark.parametrize("change", [
    {"turn_id": "bad id"}, {"conversation_epoch": -1}, {"conversation_epoch": "1"}, {"text": 5}, {"investigation": ""},
])
async def test_bad_turn_body_rejected(harness, change):
    client = await harness.client()
    response = await harness.post(client, "/turn", {**TURN, **change})
    assert response.status == 400


async def test_unsigned_request_rejected(harness):
    client = await harness.client()
    response = await client.post("/turn", data=json.dumps(TURN), headers={"Content-Type": "application/json"})
    assert response.status == 401 and await response.json() == {"error": "unauthorized"}


async def test_wrong_key_rejected(harness, tmp_path):
    client = await harness.client()
    other = tmp_path / "elsewhere"
    other.mkdir()
    stranger = CoreSigner(other)
    raw = json.dumps(TURN).encode()
    response = await client.post("/turn", data=raw, headers=stranger.headers("/turn", raw))
    assert response.status == 401


async def test_replayed_request_rejected(harness):
    client = await harness.client()
    raw = json.dumps({}).encode()
    headers = harness.signer.headers("/health", raw)
    assert (await client.post("/health", data=raw, headers=headers)).status == 200
    assert (await client.post("/health", data=raw, headers=headers)).status == 401


async def test_skewed_request_rejected(harness):
    client = await harness.client()
    response = await harness.post(client, "/health", {}, timestamp="1000000000.000000000")
    assert response.status == 401


async def test_query_string_rejected(harness):
    client = await harness.client()
    raw = b"{}"
    response = await client.post("/health?conversation=x", data=raw, headers=harness.signer.headers("/health", raw))
    assert response.status == 400


async def test_get_and_unknown_paths_rejected(harness):
    client = await harness.client()
    assert (await client.get("/health")).status == 405
    response = await harness.post(client, "/internal/agent/tool", {})
    assert response.status == 404


async def test_oversize_body_rejected(harness):
    client = await harness.client()
    raw = json.dumps({**TURN, "text": "x" * 140000}).encode()
    response = await client.post("/turn", data=raw, headers=harness.signer.headers("/turn", raw[:10]))
    assert response.status in (401, 413)


async def test_health_reports_status_version_and_live_turns(harness):
    harness.store.accept_turn("t9", "inv9", {}, {"text": "x"})
    client = await harness.client()
    response = await harness.post(client, "/health", {})
    body = await response.json()
    assert body == {"status": "bootstrapped", "agent_api_version": 1, "build": "source",
                    "turns": [{"turn_id": "t9", "state": "accepted"}]}


async def test_health_before_bootstrap_says_starting(cold):
    client = await cold.client()
    body = await (await cold.post(client, "/health", {})).json()
    assert body["status"] == "starting"


async def test_revoke_deletes_and_counts(harness):
    harness.fake.tool_handler = lambda n, a: {"result": {"rows": ["x" * 100] * 100}}
    harness.fake.completions = [answer("", [tool_call("list_calls", {}, "c1")]), answer("ok")]
    await harness.turn()
    harness.store.add_summary("inv1", "t1", 2, {"text": "s"})
    harness.store.accept_turn("t2", "other", {}, {"text": "keep me"})
    client = await harness.client()
    response = await harness.post(client, "/revoke", {"investigations": ["inv1"], "purge": []})
    body = await response.json()
    assert response.status == 200
    assert body["deleted"]["summaries"] == 1 and body["deleted"]["blobs"] == 1 and body["deleted"]["events"] >= 5
    assert harness.store.events("inv1") == [] and len(harness.store.events("other")) == 1


async def test_revoke_purge_list_and_unknown_ids(harness):
    harness.store.accept_turn("t1", "inv1", {}, {"text": "x"})
    client = await harness.client()
    body = await (await harness.post(client, "/revoke", {"investigations": [], "purge": ["inv1", "nope"]})).json()
    assert body == {"deleted": {"events": 1, "summaries": 0, "blobs": 0}}


async def test_revoke_cancels_running_turn(harness):
    import asyncio
    harness.store.accept_turn("t5", "inv5", {"conversation_epoch": 1}, {"text": "x"})
    harness.store.set_state("t5", "running")
    started = asyncio.Event()

    async def forever(turn_id):
        started.set()
        await asyncio.Event().wait()
    task = harness.agent._spawn("t5", forever)
    await started.wait()
    client = await harness.client()
    response = await harness.post(client, "/revoke", {"investigations": ["inv5"], "purge": []})
    assert response.status == 200
    assert task.cancelled()
    assert harness.store.turn("t5") is None


async def test_cancel_stops_turn(harness):
    client = await harness.client()
    harness.store.accept_turn("t7", "inv7", {}, {"text": "x"})
    body = await (await harness.post(client, "/cancel", {"turn_id": "t7", "reason": "timeout"})).json()
    assert body == {"ok": True, "known": True}
    assert harness.store.turn("t7")["state"] == "cancelled"
    body = await (await harness.post(client, "/cancel", {"turn_id": "zz", "reason": ""})).json()
    assert body["known"] is False


async def test_resume_endpoint(harness):
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart"}, "c1")])]
    await harness.turn()
    client = await harness.client()
    body = {"resume_id": "r1", "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
            "outcome": "denied", "outcome_seq": 1, "observe": None, "postcondition": None}
    response = await harness.post(client, "/resume", body)
    assert response.status == 202 and (await response.json())["accepted"] is True
    await harness.settle()
    again = await harness.post(client, "/resume", body)
    assert again.status == 202 and (await again.json())["duplicate"] is True
    unknown = await harness.post(client, "/resume", {**body, "turn_id": "nope", "resume_id": "r9"})
    assert unknown.status == 404


async def test_resume_rejects_unknown_outcome(harness):
    client = await harness.client()
    body = {"resume_id": "r1", "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
            "outcome": "ok", "outcome_seq": 1}
    assert (await harness.post(client, "/resume", body)).status == 400


@pytest.mark.parametrize("value,expected", [
    (None, ("172.31.248.2", 3010)), ("10.0.0.5:4000", ("10.0.0.5", 4000)),
])
def test_listen_parsing(value, expected):
    assert parse_listen(value) == expected


@pytest.mark.parametrize("value", ["0.0.0.0:3010", "example:3010", "10.0.0.1", "10.0.0.1:0", "10.0.0.1:70000"])
def test_listen_refuses_bad_values(value):
    with pytest.raises(ValueError):
        parse_listen(value)


async def test_nonces_are_random_per_request(harness):
    client = await harness.client()
    for _ in range(3):
        assert (await harness.post(client, "/health", {}, nonce=secrets.token_hex(16))).status == 200


async def test_revoke_clears_awaiting_turn_and_later_resume_is_unknown(harness):
    harness.fake.completions = [answer("", [tool_call("request_action", {"name": "service.restart"}, "c1")])]
    await harness.turn()
    client = await harness.client()
    await harness.post(client, "/revoke", {"investigations": ["inv1"], "purge": []})
    assert harness.store.turn("t1") is None
    body = {"resume_id": "r1", "turn_id": "t1", "investigation": "inv1", "kind": "action", "ref_id": "a1",
            "outcome": "executed", "outcome_seq": 1}
    assert (await harness.post(client, "/resume", body)).status == 404
    health = await (await harness.post(client, "/health", {})).json()
    assert health["turns"] == []


def test_package_listener_ignores_stale_legacy_address(monkeypatch):
    from ava_bot.harness.main import package_listen, parse_listen
    monkeypatch.setenv("AVA_CHAT_BOT_PEER_IP", "10.44.0.2")
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "172.31.248.3")
    monkeypatch.setenv("AVA_AGENT_LISTEN", "172.31.248.3:3010")
    assert parse_listen(package_listen()) == ("10.44.0.2", 3010)
