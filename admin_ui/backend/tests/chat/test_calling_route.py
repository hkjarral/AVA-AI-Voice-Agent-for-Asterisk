"""Invented trunk names; never contacts a PBX."""
from unittest.mock import AsyncMock

import pytest

from services import calling_route, pbx_commands


def observed(*rows, coverage="known", reason=None):
    if coverage == "unknown":
        return pbx_commands.RegistrationObservation(observed_at=1.0, coverage="unknown", reason=reason)
    return pbx_commands.RegistrationDirectory(observed_at=1.0, coverage="known", registrations=[
        {"registration_id": f"{index:024x}", "status": status, "default_name": name}
        for index, (name, status) in enumerate(rows)])


@pytest.mark.parametrize("observation,route,expected,message", [
    (observed(("Main line", "registered")), calling_route.Route(matched=True, context="outrt-1", trunk="Main line"),
     "ok", "Route found via trunk Main line (registered)."),
    (observed(("Main line", "registered")), calling_route.Route(matched=False),
     "no_route", "No working trunk for 15555550123: fix the outbound route in FreePBX, Connectivity → Outbound Routes."),
    (observed(("Main line", "unregistered"), ("Backup", "rejected")), calling_route.Route(matched=True, context="outrt-1"),
     "no_registered_trunk", "No working trunk for 15555550123: no trunk is registered. Check the trunk in FreePBX, Connectivity → Trunks."),
    (observed(("Main line", "registered"), ("Backup", "stopped")), calling_route.Route(),
     "unknown", "Registered trunks: Main line · route matching is not available on this PBX."),
    (observed(), calling_route.Route(),
     "unknown", "Registered trunks: none reported · route matching is not available on this PBX."),
    (observed(coverage="unknown", reason="disabled"), calling_route.Route(),
     "unknown", "Trunk checks are off. Turn on Check outgoing trunks in AVA Bot → Alerts, then test the route again."),
    (observed(coverage="unknown", reason="busy"), calling_route.Route(),
     "unknown", "AVA could not read the trunk status from the PBX. Try again shortly."),
])
def test_each_verdict(observation, route, expected, message):
    verdict, trunks, text = calling_route.verdict("15555550123", observation, route)
    assert (verdict, text) == (expected, message)
    assert all(trunk.state in {"registered", "unregistered"} for trunk in trunks)


@pytest.mark.asyncio
async def test_check_uses_the_named_registration_read_and_never_claims_a_route(monkeypatch):
    read = AsyncMock(return_value=observed(("Main line", "registered"), ("Backup", "unregistered")))
    monkeypatch.setattr(pbx_commands, "_read_enabled", read)
    result = (await calling_route.check("(555) 555-0123")).model_dump()
    read.assert_awaited_once_with(monitoring=False, identities=True)
    assert set(result) == {"checked_at", "trunks", "route", "verdict", "message"}
    assert type(result["checked_at"]) is int
    assert result["trunks"] == [{"name": "Main line", "state": "registered"}, {"name": "Backup", "state": "unregistered"}]
    assert result["route"] == {"matched": None, "context": None, "trunk": None}
    assert result["verdict"] == "unknown"


def test_route_test_endpoint_contract_and_session_only_authority(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.chat_calling import router
    from services.principal import Principal, get_principal
    monkeypatch.setattr(pbx_commands, "_read_enabled", AsyncMock(return_value=observed(("Main line", "unregistered"))))
    actor = Principal("user", "admin", "Operator", frozenset({"config.approve"}), True)
    app = FastAPI()
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: actor
    client = TestClient(app)
    answer = client.post("/api/chat/bot/calling/route-test", json={"number": "+1 555 555 0123"})
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    assert answer.json()["verdict"] == "no_registered_trunk"
    assert client.post("/api/chat/bot/calling/route-test", json={"number": "SIP/7"}).status_code == 422
    assert client.post("/api/chat/bot/calling/route-test", json={"number": "7", "trunk": "x"}).status_code == 422
    for denied in (Principal("token", "token", "Token", actor.capabilities, True),
                   Principal("user", "viewer", "Viewer", frozenset({"config.read"}), False)):
        app.dependency_overrides[get_principal] = lambda: denied
        assert client.post("/api/chat/bot/calling/route-test", json={"number": "7"}).status_code == 403
