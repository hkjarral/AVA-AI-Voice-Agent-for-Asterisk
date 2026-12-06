"""Exercise the real canonical verifier with local generated keys and in-memory receivers."""

import asyncio
import json
import pytest
from src.core import phone_pairing as phone
from api.phone_boundary import PhoneBoundary
from src.core.admin_request_auth import AdminRequestVerifier


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    trust = tmp_path / "trust"
    trust.mkdir()
    monkeypatch.setattr(phone, "PRIVATE_DIR", private)
    monkeypatch.setattr(phone, "PUBLIC_KEY", trust / "engine-phone.pub")
    assert phone.ensure_phone_pairing() == "paired"
    calls = []

    async def downstream(scope, receive, send):
        calls.append("ordinary auth")
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    def verify(call_id, caller_extension, digits):
        calls.append(("verify", call_id, caller_extension, digits))
        return {"granted": True, "grant": "g" * 43, "reason": "ok", "engine": "fixture"}

    def revoke(call_id, grant):
        calls.append(("revoke", call_id, grant))
        return {"ok": True}

    async def execute(name, *, call_id, grant, arguments):
        calls.append(("tool", name, call_id, grant, arguments))
        return {"ok": True}

    from fastapi import FastAPI, Depends
    from api.phone_boundary import router
    from services.route_policy import enforce

    api = FastAPI(dependencies=[Depends(enforce)])
    api.include_router(router)

    async def route(scope, receive, send):
        if scope["path"].startswith("/internal/call-ava/"):
            return await api(scope, receive, send)
        return await downstream(scope, receive, send)

    return (
        PhoneBoundary(
            route, verifier=AdminRequestVerifier(phone.PUBLIC_KEY), verify=verify, execute=execute, revoke=revoke
        ),
        calls,
    )


async def exchange(
    app,
    path,
    body,
    headers,
    *,
    peer="127.0.0.1",
    raw_path=None,
    method="POST",
    query=b"",
    host="127.0.0.1:3003",
    readable=True
):
    reads = []
    sent = []

    async def receive():
        assert readable, "unverified body was read"
        reads.append(1)
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        sent.append(msg)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "scheme": "http",
        "path": path,
        "raw_path": raw_path or path.encode(),
        "query_string": query,
        "method": method,
        "client": ("127.0.0.1", 9),
        "ava.socket_peer": (peer, 9) if peer else None,
        "headers": [
            (b"host", host.encode()),
            *[(k.lower().encode(), v.encode()) for k, v in headers.items()],
        ],
    }
    await app(scope, receive, send)
    return sent[0]["status"], sent[-1].get("body", b""), reads


def sign(path, payload):
    return phone.signed_phone_json("POST", "http://127.0.0.1:3003" + path, payload)


@pytest.mark.asyncio
async def test_signed_admission_and_grant_scoped_forwarding(boundary):
    app, calls = boundary
    path = "/internal/call-ava/verify"
    p = {"call_id": "test:1", "caller_extension": "", "digits": "009876"}
    raw, headers = sign(path, p)
    assert (await exchange(app, path, raw, headers, peer="::ffff:127.0.0.1"))[0] == 200
    assert (await exchange(app, path, raw, headers, readable=False))[0] == 401
    tool = "/internal/call-ava/tools/system_health"
    raw, headers = sign(tool, {"call_id": "c", "grant": "g" * 43, "arguments": {}})
    assert (await exchange(app, tool, raw, headers))[0] == 200
    revoke = "/internal/call-ava/revoke"
    raw, headers = sign(revoke, {"call_id":"c","grant":"g"*43,"arguments":{}})
    assert (await exchange(app, revoke, raw, headers))[0] == 422
    raw, headers = sign(revoke, {"call_id":"c","grant":"g"*43})
    assert (await exchange(app, revoke, raw, headers))[0] == 200
    assert calls == [
        ("verify", "test:1", "", "009876"),
        ("tool", "system_health", "c", "g" * 43, {}),
        ("revoke", "c", "g"*43),
    ]


@pytest.mark.asyncio
async def test_bad_identity_or_target_never_reads_body_or_uses_general_authority(boundary):
    app, calls = boundary
    path = "/internal/call-ava/verify"
    raw, headers = sign(path, {"call_id": "test", "caller_extension": "100", "digits": "123"})
    for opts in [
        {"peer": "192.0.2.7"},
        {"peer": "::ffff:192.0.2.7"},
        {"peer": None},
        {"query": b"x=1"},
        {"host": "example.invalid"},
        {"raw_path": b"/internal/call-ava/%76erify"},
    ]:
        assert (await exchange(app, path, raw, headers, readable=False, **opts))[0] in {
            400,
            401,
            403,
            404,
        }
    assert (
        await exchange(app, path, raw, {**headers, "X-AVA-Signature": "0" * 128}, readable=False)
    )[0] == 401
    for other in [
        "/api/v1/health",
        "/api/v1/mcp",
        "/api/assistant/chat",
        "/api/assistant/proposals/1/approve",
        "/internal/tools/system_health",
    ]:
        assert (await exchange(app, other, raw, headers, readable=False))[0] == 403
    assert calls == []


@pytest.mark.asyncio
async def test_authenticated_invalid_digest_or_schema_cannot_dispatch_or_echo_values(boundary):
    app, calls = boundary
    path = "/internal/call-ava/verify"
    invalid = {
        "call_id": "fixed",
        "caller_extension": "42",
        "digits": "129912",
        "unexpected": "private-canary",
    }
    raw, headers = sign(path, invalid)
    status, reply, _ = await exchange(app, path, raw, headers)
    assert status == 422 and b"private-canary" not in reply and b"129912" not in reply
    raw, headers = sign(path, {"call_id": "fixed", "caller_extension": "42", "digits": "129912"})
    assert (await exchange(app, path, raw + b" ", headers))[0] == 401
    assert calls == []


@pytest.mark.asyncio
async def test_real_authority_rechecks_rotation_and_startup(boundary):
    app, calls = boundary
    path = "/internal/call-ava/verify"
    payload = {"call_id": "a", "caller_extension": "", "digits": ""}
    raw, headers = sign(path, payload)
    app.verifier = AdminRequestVerifier(phone.PUBLIC_KEY)
    assert (await exchange(app, path, raw, headers, readable=False))[0] == 401
    raw, headers = sign(path, payload)
    assert phone.repair_phone_pairing() == "paired"
    assert (await exchange(app, path, raw, headers, readable=False))[0] == 401
    raw, headers = sign(path, payload)
    assert (await exchange(app, path, raw, headers))[0] == 200
    assert calls == [("verify", "a", "", "")]


@pytest.mark.asyncio
async def test_disallowed_tool_refusal_is_generic_and_signed_body_is_bounded(boundary):
    from assistant.dispatcher import ToolError
    from src.core.admin_request_auth import MAX_BODY

    app, calls = boundary
    names = []

    async def refuse(name, **payload):
        names.append(name)
        raise ToolError("forbidden")

    app.execute = refuse
    path = "/internal/call-ava/tools/unapproved"
    raw, headers = sign(path, {"call_id": "call", "grant": "g" * 43, "arguments": {}})
    assert (
        await exchange(
            app, path, raw, {**headers, "Content-Length": str(MAX_BODY + 1)}, readable=False
        )
    )[0] == 413
    assert (await exchange(app, path, b" " * (MAX_BODY + 1), headers))[0] == 413
    status, body, _ = await exchange(app, path, raw, headers)
    assert status == 403 and json.loads(body) == {"error": "forbidden"} and names == ["unapproved"]


@pytest.mark.asyncio
async def test_signed_phone_work_backpressure_recovers(boundary):
    app, _ = boundary
    path = "/internal/call-ava/tools/system_health"
    wait = asyncio.Event()
    entered = asyncio.Event()
    count = 0

    async def execute(name, **body):
        nonlocal count
        count += 1
        entered.set()
        await wait.wait()
        return {"status": "unknown"}

    app.execute = execute

    async def request():
        raw, headers = sign(path, {"call_id": "test", "grant": "g" * 43, "arguments": {}})
        return await exchange(app, path, raw, headers)

    pending = []
    try:
        for _ in range(8):
            entered.clear()
            pending.append(asyncio.create_task(request()))
            await asyncio.wait_for(entered.wait(), 2)
        status, reason, _ = await request()
        assert status == 429 and json.loads(reason) == {"error": "busy"} and count == 8
    finally:
        wait.set()
        responses = await asyncio.gather(*pending)
    assert all(status == 200 for status, _, _ in responses)
    assert (await request())[0] == 200
