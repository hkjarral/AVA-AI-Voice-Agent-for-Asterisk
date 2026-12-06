"""Selected-call live transcript proxy: grants, validation, mapping, limits, allowlist."""
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api import live_transcript
from services.principal import Principal, get_principal
from services.route_policy import enforce

REFERENCE = "0123456789abcdef"
CONTENT = Principal("user", "fixture-content", "Content", frozenset({"calls.read", "calls.content"}), False)
READER = Principal("user", "fixture-reader", "Reader", frozenset({"calls.read"}), False)


def engine_body(**changes):
    body = {
        "reference": REFERENCE, "state": "live", "agent_slug": "front_desk",
        "effective_route": {"kind": "provider", "provider_instance": "desk", "provider_kind": "openai_realtime",
                            "pipeline_name": None, "components": {}, "mode": "full_agent", "local_components": []},
        "started_at": "2026-11-28T10:00:00Z", "observed_at": "2026-11-28T10:03:00Z",
        "capability": "finals", "history_stored": True, "history_record_id": None,
        "cursor": 2, "reset": False, "truncated": False,
        "messages": [
            {"id": 1, "seq": 1, "rev": 0, "role": "ava", "text": "Hello, how can I help?", "at": "2026-11-28T10:00:01Z",
             "final": True, "corrected": False, "interrupted": False},
            {"id": 2, "seq": 2, "rev": 0, "role": "caller", "text": "I need to move my visit.", "at": "2026-11-28T10:00:04Z",
             "final": True, "corrected": False, "interrupted": False},
        ],
    }
    body.update(changes)
    return body


@pytest.fixture
def client(monkeypatch):
    live_transcript._watchers.clear()
    live_transcript._requests.clear()
    calls = []

    async def fetch(reference, after):
        calls.append((reference, after))
        return client.engine

    monkeypatch.setattr(live_transcript, "_fetch", fetch)
    app = FastAPI()
    app.include_router(live_transcript.router, prefix="/api", dependencies=[Depends(enforce)])
    client = TestClient(app)
    client.principal = CONTENT
    app.dependency_overrides[get_principal] = lambda: client.principal
    client.engine = (200, engine_body())
    client.calls = calls
    return client


def test_content_grant_required(client):
    client.principal = READER
    assert client.get(f"/api/calls/live/{REFERENCE}").status_code == 403
    assert client.calls == []
    client.principal = CONTENT
    response = client.get(f"/api/calls/live/{REFERENCE}?after=0")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert client.calls == [(REFERENCE, 0)]


@pytest.mark.parametrize("path", ["/api/calls/live/0123456789ABCDEF", "/api/calls/live/0123", "/api/calls/live/" + "g" * 16,
                                  f"/api/calls/live/{REFERENCE}?after=-1", f"/api/calls/live/{REFERENCE}?after=abc"])
def test_reference_and_after_are_validated(client, path):
    assert client.get(path).status_code == 422
    assert client.calls == []


def test_engine_404_and_unreachable_map_to_states(client):
    client.engine = (404, {"state": "expired"})
    response = client.get(f"/api/calls/live/{REFERENCE}")
    assert (response.status_code, response.json()) == (404, {"state": "expired"})
    assert response.headers["cache-control"] == "no-store"
    client.engine = None
    response = client.get(f"/api/calls/live/{REFERENCE}")
    assert (response.status_code, response.json()) == (503, {"state": "unavailable"})
    client.engine = (200, engine_body(reference="fedcba9876543210"))
    assert client.get(f"/api/calls/live/{REFERENCE}").status_code == 503


def test_allowlist_strips_unknown_fields_and_sanitises(client):
    body = engine_body(caller_number="555-0142", call_id="private-channel", capability="everything",
                       history_record_id="bad id with spaces", agent_slug="https://example.invalid")
    body["effective_route"]["provider_instance"] = "sk-private-key-value"
    body["messages"].append({"id": 3, "seq": 3, "rev": 0, "role": "tool", "text": "lookup", "at": "2026-11-28T10:00:05Z"})
    body["messages"].append({"id": 4, "seq": 4, "rev": 1, "role": "ava", "text": "Sure‮ thing\x07 <b>now</b>",
                             "at": "2026-11-28T10:00:06Z", "final": True, "corrected": True, "interrupted": "yes",
                             "extra": "private"})
    client.engine = (200, body)
    data = client.get(f"/api/calls/live/{REFERENCE}").json()
    assert set(data) == {"reference", "state", "agent_slug", "effective_route", "started_at", "observed_at", "capability",
                         "history_stored", "history_record_id", "cursor", "reset", "truncated", "messages"}
    assert (data["capability"], data["history_record_id"], data["agent_slug"]) == ("none", None, None)
    assert data["effective_route"]["kind"] == "unresolved"
    assert [m["role"] for m in data["messages"]] == ["ava", "caller", "ava"]
    last = data["messages"][-1]
    assert last["text"] == "Sure thing <b>now</b>"  # plain text kept; the client renders it as text
    assert (last["corrected"], last["interrupted"]) == (True, False) and "extra" not in last
    assert "555-0142" not in str(data) and "private" not in str(data)


def test_ended_record_id_passes(client):
    client.engine = (200, engine_body(state="ended", history_record_id="3f2a9c1e-0000-4000-8000-000000000001"))
    data = client.get(f"/api/calls/live/{REFERENCE}").json()
    assert (data["state"], data["history_record_id"]) == ("ended", "3f2a9c1e-0000-4000-8000-000000000001")


def test_requests_per_principal_are_limited(client, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(live_transcript.time, "monotonic", lambda: now[0])
    codes = [client.get(f"/api/calls/live/{REFERENCE}").status_code for _ in range(5)]
    assert codes == [200, 200, 200, 200, 429]
    response = client.get(f"/api/calls/live/{REFERENCE}")
    assert response.headers["retry-after"] == "1" and len(client.calls) == 4
    now[0] += 1.0
    assert client.get(f"/api/calls/live/{REFERENCE}").status_code == 200


def test_watchers_per_reference_are_limited(client, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(live_transcript.time, "monotonic", lambda: now[0])
    for number in range(8):
        client.principal = Principal("user", f"watcher-{number}", "Watcher", CONTENT.capabilities, False)
        assert client.get(f"/api/calls/live/{REFERENCE}").status_code == 200
    client.principal = Principal("user", "watcher-9", "Watcher", CONTENT.capabilities, False)
    response = client.get(f"/api/calls/live/{REFERENCE}")
    assert (response.status_code, response.headers["retry-after"]) == (429, "1")
    client.engine = (200, engine_body(reference="fedcba9876543210"))
    assert client.get("/api/calls/live/fedcba9876543210").status_code == 200  # other calls unaffected
    client.engine = (200, engine_body())
    now[0] += live_transcript.WATCHER_IDLE_SECONDS + 1
    assert client.get(f"/api/calls/live/{REFERENCE}").status_code == 200


@pytest.mark.asyncio
async def test_fetch_uses_token_timeout_and_skips_wrong_404(monkeypatch):
    import httpx
    from api import system
    seen = []

    def handler(request):
        seen.append((str(request.url), request.headers.get("authorization")))
        if request.url.host == "first.invalid":
            return httpx.Response(404, json={"detail": "Not Found"})
        return httpx.Response(200, json=engine_body())

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    monkeypatch.setattr(system, "_get_health_api_token", lambda: "fixture-token")
    monkeypatch.setattr(system, "_ai_engine_health_urls", lambda path, **_: [
        f"http://first.invalid{path}", f"http://second.invalid{path}"])
    status, body = await live_transcript._fetch(REFERENCE, 7)
    assert status == 200 and body["reference"] == REFERENCE
    assert seen[1] == (f"http://second.invalid/sessions/transcript?reference={REFERENCE}&after=7", "Bearer fixture-token")


@pytest.mark.asyncio
async def test_fetch_gives_up_after_the_engine_timeout(monkeypatch):
    import asyncio
    import httpx
    from api import system

    async def slow(request):
        await asyncio.sleep(5)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(slow), **kwargs))
    monkeypatch.setattr(system, "_get_health_api_token", lambda: "")
    monkeypatch.setattr(system, "_ai_engine_health_urls", lambda path, **_: [f"http://slow.invalid{path}"])
    monkeypatch.setattr(live_transcript, "ENGINE_TIMEOUT_SECONDS", 0.05)
    assert await live_transcript._fetch(REFERENCE, 0) is None


def test_nothing_is_logged(client, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    client.get(f"/api/calls/live/{REFERENCE}")
    assert "move my visit" not in caplog.text
