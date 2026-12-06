import json
from unittest.mock import Mock
from aiohttp import web
import pytest
from src.core.call_ava import PhoneClient


@pytest.mark.asyncio
async def test_phone_client_uses_private_signed_body_and_never_replays_a_redirect(monkeypatch):
    from src.core import phone_pairing

    hits = []

    async def receive(request):
        payload = await request.json()
        assert request.headers.get("X-Test-Signature") == "fixture"
        hits.append((request.path, set(payload)))
        if request.path.endswith("system_health"):
            raise web.HTTPTemporaryRedirect("/unexpected")
        return web.json_response({"granted": False, "reason": "disabled"})

    app = web.Application()
    app.router.add_post("/{path:.*}", receive)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        origin = "http://127.0.0.1:" + str(site._server.sockets[0].getsockname()[1])

        def sign(method, url, payload):
            assert phone_pairing.phone_destination(method, url).startswith("/internal/call-ava/")
            return json.dumps(payload).encode(), {"X-Test-Signature": "fixture"}

        signing = Mock(side_effect=sign)
        monkeypatch.setattr(phone_pairing, "signed_phone_json", signing)
        c = PhoneClient(origin)
        assert not (await c.verify("fixture", "synthetic", ""))["granted"]
        with pytest.raises(RuntimeError, match="phone_admin_unavailable"):
            await c.tool("system_health", "fixture", "fixture-grant", {})
        with pytest.raises(ValueError, match="phone_tool_refused"):
            await c.tool("propose_settings", "fixture", "fixture-grant", {})
        await c.revoke("fixture", "fixture-grant")
        assert signing.call_count == 3
        assert hits == [
            ("/internal/call-ava/verify", {"call_id", "caller_extension", "digits"}),
            ("/internal/call-ava/tools/system_health", {"call_id", "grant", "arguments"}),
            ("/internal/call-ava/revoke", {"call_id", "grant"}),
        ]
    finally:
        await runner.cleanup()
