from unittest.mock import AsyncMock
import pytest

from services import pbx_engine_probe as probe


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "detail,reachable,login,expected",
    [
        ("authenticated", True, True, "connected"),
        ("rejected", True, False, "rejected"),
        ("forbidden", True, False, "unavailable"),
        ("unavailable", False, False, "unavailable"),
        ("unexpected_response", True, False, "unavailable"),
    ],
)
async def test_saved_status_uses_only_completed_engine_evidence(
    monkeypatch, detail, reachable, login, expected
):
    from api import system

    saved = {
        "host": "localhost",
        "port": 8088,
        "scheme": "http",
        "username": "fixture",
        "password": "synthetic",
    }
    monkeypatch.setattr(
        system, "_ari_env_settings", lambda: {**saved, "ssl_verify": True}
    )
    forward = AsyncMock(
        return_value=dict(detail=detail, reachable=reachable, login=login)
    )
    monkeypatch.setattr(probe, "probe_candidate_ari", forward)
    assert await probe.probe_saved_ari() == expected
    forward.assert_awaited_once_with(**saved)


@pytest.mark.asyncio
async def test_only_loopback_engine_receives_signed_candidate_never_a_redirect(
    monkeypatch,
):
    from api import system
    from services import engine_pairing
    import httpx

    doc = {
        "host": "localhost",
        "port": 8088,
        "scheme": "http",
        "username": "fixture",
        "password": "synthetic",
    }
    hits = []

    def transport(request):
        hits.append((str(request.url), request.content))
        assert request.headers["X-Fixture-Signature"] == "signed"
        return httpx.Response(
            307, headers={"Location": "http://another.invalid/elsewhere"}
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(transport), **kw),
    )
    monkeypatch.setattr(
        engine_pairing,
        "signed_json_request",
        lambda method, url, body: (b"fixture", {"X-Fixture-Signature": "signed"}),
    )
    monkeypatch.setattr(
        system,
        "_ai_engine_health_urls",
        lambda path: ["https://another.invalid" + path, "http://127.0.0.1" + path],
    )
    assert (await probe.probe_candidate_ari(**doc)) == dict(
        reachable=False, login=False, detail="unavailable"
    )
    assert hits == [("http://127.0.0.1/pbx/ari-probe", b"fixture")]


@pytest.mark.asyncio
async def test_real_admin_signer_and_engine_verifier_with_synthetic_ari(
    tmp_path, monkeypatch
):
    import secrets
    from types import SimpleNamespace
    from aiohttp import BasicAuth, web
    from aiohttp.test_utils import TestServer
    from api import system
    from services import engine_pairing
    from src.core.admin_request_auth import AdminRequestVerifier, Refused
    from src.core.pbx_probe import ARIProbe

    state, trust = tmp_path / "state", tmp_path / "trust"
    state.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    verifier = AdminRequestVerifier(trust / "admin.pub")
    password = secrets.token_urlsafe(18)
    hits = []

    async def info(request):
        hits.append(request.path)
        if BasicAuth.decode(request.headers["Authorization"]).password != password:
            return web.Response(status=401)
        return web.json_response({"status": {"startup_time": "fixture"}})

    ari = web.Application()
    ari.router.add_get("/ari/asterisk/info", info)
    async with TestServer(ari, host="127.0.0.1") as server:
        current = {
            "host": "127.0.0.1",
            "port": server.port,
            "scheme": "http",
            "username": "fixture",
            "password": password,
        }
        engine = SimpleNamespace(
            config=SimpleNamespace(asterisk=SimpleNamespace(**current, ssl_verify=True))
        )

        async def signed(request):
            try:
                raw = await verifier.read(request)
            except Refused as err:
                return web.json_response({"error": err.code}, status=err.status)
            return await ARIProbe().handle(engine, request, raw)

        health = web.Application()
        health.router.add_post("/pbx/ari-probe", signed)
        async with TestServer(health, host="127.0.0.1") as local:
            monkeypatch.setattr(
                system,
                "_ai_engine_health_urls",
                lambda path: [str(local.make_url(path))],
            )
            monkeypatch.setattr(system, "_ari_env_settings", lambda: current)
            assert await probe.probe_saved_ari() == "connected"
            current["password"] = secrets.token_hex(12)
            assert await probe.probe_saved_ari() == "rejected"
            current["port"] = 1
            assert await probe.probe_saved_ari() == "unavailable"
    assert hits == ["/ari/asterisk/info"] * 2
