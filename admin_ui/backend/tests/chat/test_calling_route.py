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


def known(*rows):
    """Registrations keyed like the helper: the hash of the trunk's own name."""
    return pbx_commands.RegistrationDirectory(observed_at=1.0, coverage="known", registrations=[
        {"registration_id": hashlib.sha256(raw.encode()).hexdigest()[:24], "status": status, "default_name": raw}
        for raw, status in rows])


ROUTE = calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_b", True, "3"), trunk("SIP/provider_a")))
TWO = calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_a", ident="3"), trunk("SIP/provider_b")))
NUMBER = "15555550123"


@pytest.mark.parametrize("observation,match,expected,message,routed", [
    (observed(("Provider a", "registered")), ROUTE,
     "ok", "Route found via outbound route primary, trunk SIP/provider_a.", "SIP/provider_a"),
    (known(("provider_a", "registered")), ROUTE,
     "ok", "Route found via outbound route primary, trunk SIP/provider_a. The trunk is registered.", "SIP/provider_a"),
    (known(("provider_a", "unregistered"), ("provider_b", "registered")), TWO,
     "ok", "Route found via outbound route primary, trunk SIP/provider_b. The trunk is registered.", "SIP/provider_b"),
    (known(("provider_a", "unregistered")), TWO,
     "ok", "Route found via outbound route primary, trunk SIP/provider_b.", "SIP/provider_b"),
    (known(("provider_a", "registered"), ("unrelated", "unregistered")), ROUTE,
     "ok", "Route found via outbound route primary, trunk SIP/provider_a. The trunk is registered.", "SIP/provider_a"),
    (known(("unrelated", "unregistered")), ROUTE,
     "ok", "Route found via outbound route primary, trunk SIP/provider_a.", "SIP/provider_a"),
    (observed(coverage="unknown", reason="disabled"), calling_route.Match(True, "outrt-1", None, (trunk("trunk 7 (PJSIP)", ident="7"),)),
     "ok", "Route found via outbound route outrt-1, trunk trunk 7 (PJSIP).", "trunk 7 (PJSIP)"),
    (known(("provider_a", "unregistered"), ("provider_b", "rejected")), TWO,
     "no_registered_trunk", "No working trunk for 15555550123: no trunk on outbound route primary is registered. "
     "Check the trunk in FreePBX, Connectivity → Trunks.", None),
    (observed(("Provider a", "registered")), calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_b", True),)),
     "no_route", "Outbound route primary matches this number, but every trunk on it is disabled. "
     "Enable a trunk or add one in FreePBX, Connectivity → Outbound Routes.", None),
    (observed(("Provider a", "registered")), calling_route.Match(False),
     "no_route", "No outbound route matches this number. Add one in FreePBX, Connectivity → Outbound Routes.", None),
    (observed(("Provider a", "registered")), calling_route.Match(False, custom=True),
     "unknown", "A custom dialplan rule handles this number before the outbound routes; place a test call to check it.", None),
    (observed(("Main line", "unregistered"), ("Backup", "rejected")), None,
     "unknown", "AVA could not read the outbound routes from the PBX, and no registered trunk was found. "
     "If calls use a registered trunk, check it in FreePBX, Connectivity → Trunks, then test again.", None),
    (observed(("Main line", "registered")), None,
     "unknown", "AVA could not read the outbound routes from the PBX. Try again shortly.", None),
    (observed(coverage="unknown", reason="busy"), None,
     "unknown", "AVA could not read the outbound routes from the PBX. Try again shortly.", None),
    (observed(coverage="unknown", reason="disabled"), None,
     "unknown", "Trunk checks are off. Turn on Check outgoing trunks in AVA Bot → Alerts, then test the route again.", None),
])
def test_each_verdict(observation, match, expected, message, routed):
    verdict, trunks, route, text = calling_route.verdict(NUMBER, observation, match)
    assert (verdict, text, route.trunk) == (expected, message, routed)
    assert all(row.state in {"registered", "unregistered"} for row in trunks)


def test_plus_number_is_not_tested():
    verdict, _, route, text = calling_route.verdict("+445550100", observed(("Main line", "registered")), None)
    assert (verdict, route.matched) == ("unknown", None)
    assert text == ("AVA can test routes for numbers dialled without a leading +. "
                    "This number is dialled as entered; place a test call to check it.")


GOOD = {"matched": True, "custom": False, "context": "outrt-1", "name": "primary", "trunks": [trunk("SIP/provider_a")]}


@pytest.mark.parametrize("result", [
    None, {**GOOD, "trunks": []}, {**GOOD, "matched": "yes"}, {**GOOD, "raw": "x"},
    {**GOOD, "context": "from-internal"}, {**GOOD, "context": None}, {**GOOD, "name": "x" * 65},
    {**GOOD, "name": "bad\nname"}, {**GOOD, "trunks": [trunk("SIP/provider_a", ident="5a")]},
    {**GOOD, "trunks": [trunk("SIP/a\x00b")]}, {**GOOD, "custom": True},
    {"matched": False, "custom": False, "context": "outrt-1", "name": None, "trunks": []},
])
def test_untyped_helper_evidence_is_unknown(result):
    assert calling_route._evidence(result) is None


def test_typed_helper_evidence_is_accepted():
    assert calling_route._evidence(GOOD) == calling_route.Match(True, "outrt-1", "primary", (trunk("SIP/provider_a"),))
    assert calling_route._evidence({"matched": False, "custom": True, "context": None, "name": None, "trunks": []}).custom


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
    actor = Principal("user", "admin", "Operator", frozenset({"config.approve", "config.read"}), True)
    app = FastAPI()
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: actor
    client = TestClient(app)
    answer = client.post("/api/chat/bot/calling/route-test", json={"number": "+1 555 555 0123"})
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    assert answer.json()["verdict"] == "unknown"
    assert client.post("/api/chat/bot/calling/route-test", json={"number": "SIP/7"}).status_code == 422
    assert client.post("/api/chat/bot/calling/route-test", json={"number": "7", "trunk": "x"}).status_code == 422
    for denied in (Principal("token", "token", "Token", actor.capabilities, True),
                   Principal("user", "admin", "Operator", frozenset({"config.approve"}), True),
                   Principal("user", "viewer", "Viewer", frozenset({"config.read"}), False)):
        app.dependency_overrides[get_principal] = lambda: denied
        assert client.post("/api/chat/bot/calling/route-test", json={"number": "7"}).status_code == 403


@pytest.mark.asyncio
async def test_route_match_uses_the_read_only_socket_lane(monkeypatch):
    from services import pbx_launcher
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    monkeypatch.setattr(pbx_commands, "_local", AsyncMock(return_value=True))
    monkeypatch.setattr(pbx_commands, "_probe_identity", AsyncMock(return_value=pbx_launcher.HostIds(1000, 1000)))
    helper = AsyncMock(return_value={"ok": True, "result": GOOD})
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


@pytest.mark.asyncio
async def test_plus_number_reads_no_route(monkeypatch):
    monkeypatch.setattr(pbx_commands, "_read_enabled", AsyncMock(return_value=observed(("Main line", "registered"))))
    match = AsyncMock()
    monkeypatch.setattr(calling_route, "_match", match)
    assert (await calling_route.check("+44 555 0100")).verdict == "unknown"
    match.assert_not_awaited()


def test_a_long_trunk_label_still_reads_the_route():
    label = "SIP/" + "a" * 77
    assert len(label) == 81
    evidence = {"matched": True, "custom": False, "context": "outrt-1", "name": "primary",
                "trunks": [{"id": "5", "name": label, "disabled": False}]}
    assert calling_route._evidence(evidence) is not None
