"""Only the signed Admin can test a candidate login at the configured ARI origin."""

import asyncio
import json
import logging
import secrets
from types import SimpleNamespace
from unittest.mock import Mock

from aiohttp import BasicAuth, ClientSession, web
from aiohttp.test_utils import TestServer as LocalServer
import pytest

from src.core import pbx_probe


def candidate(port=8088):
    return dict(
        scheme="http",
        host="127.0.0.1",
        port=port,
        username="fixture",
        password=secrets.token_hex(12),
    )


def engine_for(doc):
    return SimpleNamespace(
        config=SimpleNamespace(
            asterisk=SimpleNamespace(
                host=doc["host"],
                port=doc["port"],
                scheme=doc["scheme"],
                ssl_verify=True,
            )
        ),
        ari_client=Mock(spec_set=[]),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,content,detail,login",
    [
        (200, {"status": {"startup_time": "fixture"}}, "authenticated", True),
        (200, {"welcome": "fixture"}, "unexpected_response", False),
        (401, {}, "rejected", False),
        (403, {}, "forbidden", False),
        (503, {}, "unexpected_response", False),
        (302, {}, "unexpected_response", False),
    ],
)
async def test_real_ari_http_result_and_no_private_feedback(
    status, content, detail, login, caplog
):
    caplog.set_level(logging.DEBUG)
    hits = []

    async def info(request):
        hits.append(request.path)
        auth = BasicAuth.decode(request.headers["Authorization"])
        assert auth.login == doc["username"] and auth.password == doc["password"]
        return web.json_response(
            content,
            status=status,
            headers={"Location": "/other"} if status == 302 else {},
        )

    app = web.Application()
    app.router.add_get("/ari/asterisk/info", info)
    async with LocalServer(app, host="127.0.0.1") as server:
        doc = candidate(server.port)
        response = await pbx_probe.ARIProbe().handle(
            engine_for(doc), None, json.dumps(doc).encode()
        )
    assert hits == ["/ari/asterisk/info"]
    assert response.status == 200 and json.loads(response.text) == {
        "reachable": True,
        "login": login,
        "detail": detail,
    }
    assert doc["password"] not in caplog.text + response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change,expected",
    [
        ({"host": "another.invalid"}, 403),
        ({"port": 9999}, 403),
        ({"scheme": "https"}, 403),
        ({"port": True}, 400),
        ({"host": "a/b"}, 400),
        ({"password": ""}, 400),
        ({"ssl_verify": False}, 400),
        ({"host": "[127.0.0.1]"}, 400),
    ],
)
async def test_only_configured_origin_and_closed_candidate_schema(
    monkeypatch, change, expected
):
    doc = candidate()
    opened = Mock(side_effect=AssertionError("no HTTP session expected"))
    monkeypatch.setattr(pbx_probe.aiohttp, "ClientSession", opened)
    response = await pbx_probe.ARIProbe().handle(
        engine_for(doc), None, json.dumps(dict(doc, **change)).encode()
    )
    assert response.status == expected
    assert doc["password"] not in response.text
    opened.assert_not_called()


@pytest.mark.asyncio
async def test_timeout_budget_yields_and_removes_private_exception_text(
    monkeypatch, caplog
):
    doc = candidate()
    tick = []

    class Stalled:
        def __init__(self, *, timeout, trust_env, **kwargs):
            assert timeout.total == 5 and trust_env is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def get(self, *args, **kwargs):
            assert kwargs["allow_redirects"] is False
            return self.Wait()

        class Wait:
            async def __aenter__(self):
                await asyncio.sleep(0.015)
                raise TimeoutError(doc["password"])

            async def __aexit__(self, *args):
                pass

    monkeypatch.setattr(pbx_probe.aiohttp, "ClientSession", Stalled)
    asyncio.get_running_loop().call_soon(tick.append, True)
    result = await pbx_probe.ARIProbe().handle(
        engine_for(doc), None, json.dumps(doc).encode()
    )
    assert tick and json.loads(result.text) == {
        "reachable": False,
        "login": False,
        "detail": "unavailable",
    }
    assert doc["password"] not in result.text + caplog.text


@pytest.mark.asyncio
async def test_real_signed_engine_route_refuses_unsigned_before_contact_and_accepts_signed(
    tmp_path, monkeypatch
):
    from src.engine import Engine
    from src.core.admin_request_auth import AdminRequestVerifier
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from src.core.admin_request_auth import signature_input, signed_timestamp
    import hashlib

    private = Ed25519PrivateKey.generate()
    key = tmp_path / "admin.pub"
    key.write_bytes(
        private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    )
    key.chmod(0o644)
    observations = []

    async def info(request):
        observations.append(request.path)
        return web.json_response({"status": {"startup_time": "fixture"}})

    ari = web.Application()
    ari.router.add_get("/ari/asterisk/info", info)
    async with LocalServer(ari, host="127.0.0.1") as server:
        doc = candidate(server.port)
        engine = Engine.__new__(Engine)
        engine.config = engine_for(doc).config
        engine._admin_request_verifier = AdminRequestVerifier(key)
        monkeypatch.setenv("HEALTH_BIND_HOST", "127.0.0.1")
        monkeypatch.setenv("HEALTH_BIND_PORT", "0")
        await engine._start_health_server()
        path = "/pbx/ari-probe"
        url = f"http://127.0.0.1:{engine._health_runner.addresses[0][1]}{path}"
        try:
            async with ClientSession() as client:
                raw = json.dumps(doc).encode()
                async with client.post(url, data=raw) as resp:
                    assert resp.status == 401 and observations == []
                nonce, stamp = secrets.token_hex(16), signed_timestamp()
                sig = private.sign(
                    signature_input("POST", path, raw, stamp, nonce)
                ).hex()
                headers = {
                    "X-AVA-Nonce": nonce,
                    "X-AVA-Timestamp": stamp,
                    "X-AVA-Content-SHA256": hashlib.sha256(raw).hexdigest(),
                    "X-AVA-Signature": sig,
                }
                async with client.post(url, data=raw, headers=headers) as resp:
                    assert resp.status == 200 and (await resp.json())["login"] is True
        finally:
            await engine._health_runner.cleanup()
    assert observations == ["/ari/asterisk/info"]


@pytest.mark.asyncio
async def test_closed_fixture_listener_reports_unreachable():
    server = LocalServer(web.Application(), host="127.0.0.1")
    await server.start_server()
    doc = candidate(server.port)
    await server.close()
    response = await pbx_probe.ARIProbe().handle(
        engine_for(doc), None, json.dumps(doc).encode()
    )
    assert json.loads(response.text) == {
        "reachable": False,
        "login": False,
        "detail": "unavailable",
    }


@pytest.mark.asyncio
async def test_bounds_incoming_and_upstream_documents():
    async def oversized(request):
        assert request.query.get("only") == "status"
        return web.json_response(
            {"status": {"startup_time": "one"}, "padding": "x" * 17000}
        )

    app = web.Application()
    app.router.add_get("/ari/asterisk/info", oversized)
    async with LocalServer(app, host="127.0.0.1") as server:
        doc = candidate(server.port)
        runtime = engine_for(doc)
        result = await pbx_probe.ARIProbe().handle(runtime, None, b" " * 16385)
        assert result.status == 413
        result = await pbx_probe.ARIProbe().handle(
            runtime, None, json.dumps(doc).encode()
        )
        assert json.loads(result.text) == {
            "reachable": True,
            "login": False,
            "detail": "unexpected_response",
        }
