"""Invented trunk names; never contacts a PBX."""
import hashlib
from unittest.mock import AsyncMock

import pytest

from services import calling_route, pbx_commands


def observed(*rows, coverage="known", reason=None):
    if coverage == "unknown":
        return pbx_commands.RegistrationObservation(observed_at=1.0, coverage="unknown", reason=reason)
    return pbx_commands.RegistrationDirectory(observed_at=1.0, coverage="known", registrations=[
        {"registration_id": f"{index:024x}", "status": status, "default_name": name}
        for index, (name, status) in enumerate(rows)])


def trunk(name, disabled=False, ident="5"):
    return {"id": ident, "name": name, "disabled": disabled}


ROUTE = calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_b", True, "3"), trunk("SIP/provider_a")))


@pytest.mark.parametrize("observation,match,expected,message", [
    (observed(("Provider a", "registered")), ROUTE,
     "ok", "Route found via outbound route primary, trunk SIP/provider_a."),
    (pbx_commands.RegistrationDirectory(observed_at=1.0, coverage="known", registrations=[
        {"registration_id": hashlib.sha256(b"provider_a").hexdigest()[:24], "status": "registered", "default_name": "Provider a"}]),
     ROUTE, "ok", "Route found via outbound route primary, trunk SIP/provider_a. The trunk is registered."),
    (observed(coverage="unknown", reason="disabled"), calling_route.Match(True, "outrt-1", None, (trunk("trunk 7 (PJSIP)", ident="7"),)),
     "ok", "Route found via outbound route outrt-1, trunk trunk 7 (PJSIP)."),
    (observed(("Provider a", "registered")), calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_b", True),)),
     "no_route", "Outbound route primary matches this number, but every trunk on it is disabled. "
     "Enable a trunk or add one in FreePBX, Connectivity → Outbound Routes."),
    (observed(("Provider a", "registered")), calling_route.Match(False),
     "no_route", "No outbound route matches this number. Add one in FreePBX, Connectivity → Outbound Routes."),
    (observed(("Main line", "unregistered"), ("Backup", "rejected")), ROUTE,
     "no_registered_trunk", "No working trunk for 15555550123: no trunk is registered. Check the trunk in FreePBX, Connectivity → Trunks."),
    (observed(("Main line", "registered"), ("Backup", "stopped")), None,
     "unknown", "Registered trunks: Main line · route matching is not available on this PBX."),
    (observed(), None,
     "unknown", "Registered trunks: none reported · route matching is not available on this PBX."),
    (observed(coverage="unknown", reason="disabled"), None,
     "unknown", "Trunk checks are off. Turn on Check outgoing trunks in AVA Bot → Alerts, then test the route again."),
    (observed(coverage="unknown", reason="busy"), None,
     "unknown", "AVA could not read the trunk status from the PBX. Try again shortly."),
])
def test_each_verdict(observation, match, expected, message):
    verdict, trunks, route, text = calling_route.verdict("15555550123", observation, match)
    assert (verdict, text) == (expected, message)
    assert all(row.state in {"registered", "unregistered"} for row in trunks)
    if expected == "ok":
        assert route.matched is True and route.context == "outrt-1" and route.trunk == match.trunks[-1]["name"]


@pytest.mark.parametrize("result", [
    None, {"matched": True, "context": "outrt-1", "name": "primary", "trunks": []},
    {"matched": "yes", "context": None, "name": None, "trunks": []},
    {"matched": False, "context": None, "name": None, "trunks": [], "raw": "x"},
])
def test_untyped_helper_evidence_is_unknown(result):
    assert calling_route._evidence(result) is None


@pytest.mark.asyncio
async def test_check_without_route_evidence_never_claims_a_route(monkeypatch):
    read = AsyncMock(return_value=observed(("Main line", "registered"), ("Backup", "unregistered")))
    monkeypatch.setattr(pbx_commands, "_read_enabled", read)
    monkeypatch.setattr(calling_route, "_match", AsyncMock(return_value=None))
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
    monkeypatch.setattr(calling_route, "_match", AsyncMock(return_value=None))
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


@pytest.mark.asyncio
async def test_route_match_uses_the_read_only_socket_lane(monkeypatch):
    from services import pbx_launcher
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    monkeypatch.setattr(pbx_commands, "_local", AsyncMock(return_value=True))
    monkeypatch.setattr(pbx_commands, "_probe_identity", AsyncMock(return_value=pbx_launcher.HostIds(1000, 1000)))
    helper = AsyncMock(return_value={"ok": True, "result": {"matched": True, "context": "outrt-1", "name": "primary",
                                                             "trunks": [trunk("SIP/provider_a")]}})
    monkeypatch.setattr(pbx_launcher, "run_helper", helper)
    monkeypatch.setattr(pbx_commands, "_read_enabled", AsyncMock(return_value=observed(coverage="unknown", reason="busy")))
    result = await calling_route.check("555-555-0123")
    request, = helper.await_args.args
    assert request == {"op": "route_match", "number": "15555550123"}
    assert helper.await_args.kwargs["read_only"] is True and helper.await_args.kwargs["paths"].config is None
    assert result.verdict == "ok" and result.route.trunk == "SIP/provider_a"


@pytest.mark.asyncio
async def test_route_match_respects_the_trunk_check_switch(monkeypatch):
    from services import pbx_launcher
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: False)
    helper = AsyncMock()
    monkeypatch.setattr(pbx_launcher, "run_helper", helper)
    assert await calling_route._match("15555550123") is None
    helper.assert_not_awaited()
