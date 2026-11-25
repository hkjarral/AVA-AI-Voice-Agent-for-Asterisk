"""Bounded module grammar/projection, synthetic normal entry points only."""

import json
import sqlite3
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings as settings
from services.principal import Principal, get_principal

HEADER = "Module                         Description                              Use Count  Status      Support Level\n"
ROW = "chan_pjsip.so                  PJSIP Channel Driver                     0          Running              core\n"
PRESENT = HEADER + ROW + "1 modules loaded"
ABSENT = HEADER + "0 modules loaded"
ALL = (
    HEADER
    + ROW
    + "app_queue.so                   Synthetic queue description              2          Not Running          core\n2 modules loaded"
)
PERSON = Principal("user", "invented", "Operator", frozenset({"config.read"}), False)


def test_fixed_module_grammar_and_legacy_scope():
    assert catalog.resolve_request("module show") == ("modules", None)
    assert catalog.resolve_request("MODULE SHOW LIKE chan_Test-2.so") == (
        "module",
        "chan_Test-2.so",
    )
    assert catalog.resolve_request("module show like res_pjsip.so") == (
        "pjsip_module",
        None,
    )
    assert catalog.GROUP_FOR["module"] == "modules"
    assert catalog.GROUP_FOR["pjsip_module"] == "pjsip_module"
    for value in [
        "module show like chan",
        "module show like ../chan.so",
        "module show like chan.so extra",
        "module show like *.so",
        "module show like chan.so; core stop now",
        "module show like chan.so\n",
        "module show chan.so",
        "module show like chan.so/x",
        "module show like \u0441han.so",
    ]:
        with pytest.raises(catalog.Refused):
            catalog.resolve_request(value)


def test_modules_count_and_exact_target_without_raw_values():
    assert catalog.parse("modules", ALL) == {
        "observed_modules": 2,
        "running_modules": 1,
        "not_running_modules": 1,
    }
    assert catalog.parse("module", PRESENT, module="chan_pjsip.so") == {
        "state": "running",
        "use_count": 0,
    }
    assert catalog.parse("module", ABSENT, module="chan_missing.so") == {
        "state": "not_loaded",
        "use_count": 0,
    }
    assert "chan_" not in json.dumps(
        catalog.parse("module", PRESENT, module="chan_pjsip.so")
    )
    for text in [
        ALL,
        PRESENT.replace("chan_pjsip.so", "prefix_chan_pjsip.so"),
        PRESENT.replace("1 modules loaded", "2 modules loaded"),
        PRESENT + PRESENT,
        PRESENT.replace("0          Running", "999999999999          Running"),
        PRESENT.replace("Running", "Unknown"),
        PRESENT + "\nprivate secret",
        PRESENT.replace("PJSIP", "PJSIP\x1b[31m"),
        PRESENT.replace("chan_pjsip.so", "CHAN_PJSIP.so"),
    ]:
        with pytest.raises(ctl.UnrecognisedOutput):
            catalog.parse("module", text, module="chan_pjsip.so")
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("modules", HEADER + ROW * 501 + "501 modules loaded")


def test_helper_binds_only_exact_argument(monkeypatch):
    seen = []

    def run(command, arg=None, **kwargs):
        seen.append((command, arg, kwargs))
        return PRESENT

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch(
        {"op": "catalog_read", "check": "module", "module": "chan_pjsip.so"}
    ) == {"state": "running", "use_count": 0}
    assert seen == [
        (
            ctl.Command.MODULE_EXACT,
            "chan_pjsip.so",
            {"timeout_s": 3, "require_socket_identity": True},
        )
    ]
    for req in [
        {"op": "catalog_read", "check": "module"},
        {"op": "catalog_read", "check": "module", "module": "x.so extra"},
        {"op": "catalog_read", "check": "modules", "module": "x.so"},
        {
            "op": "catalog_read",
            "check": "module",
            "module": "x.so",
            "command": "module reload",
        },
    ]:
        with pytest.raises(ops.OperationError):
            ops.dispatch(req)


@pytest.mark.parametrize(
    "family",
    [
        settings.LEGACY_GROUPS,
        settings.PREVIOUS_GROUPS,
        settings.VERSION_GROUPS,
        settings.MEDIA_GROUPS,
    ],
)
def test_all_existing_switch_maps_preserve_values_and_new_group_off(family):
    db = sqlite3.connect(":memory:")
    settings.create_tables(db)
    old = {key: index % 2 == 0 for index, key in enumerate(family)}
    db.execute(
        "UPDATE pbx_catalog_settings SET document=?,version=7",
        (json.dumps({"enabled": old}),),
    )
    migrated = settings.read_in(db)
    assert migrated["version"] == 7 and migrated["enabled"]["modules"] is False
    assert all(migrated["enabled"][key] == value for key, value in old.items())


@pytest.mark.asyncio
async def test_ordinary_direct_assistant_and_mounted_api_bound_read(monkeypatch):
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool, ToolError
    from assistant.tools import pbx_catalog as tool

    seen = []

    async def helper(req, **kwargs):
        seen.append(req)
        return {"ok": True, "result": ops.dispatch(req)}

    monkeypatch.setattr(
        ctl, "run", lambda command, arg=None, **kw: PRESENT if arg else ALL
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_local", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_probe_identity", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", helper)
    monkeypatch.setattr(
        pbx_catalog, "enabled", lambda key: catalog.GROUP_FOR[key] == "modules"
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/api/pbx/catalog/read", json={"command": "module show like chan_pjsip.so"}
        )
        assert (
            response.status_code == 200
            and response.headers["cache-control"] == "no-store"
        )
        assert response.json()["data"] == {"state": "running", "use_count": 0}
    result = await call_tool(
        PERSON, "pbx_curated_read", {"command": "module show like chan_pjsip.so"}
    )
    assert result["data"] == {"state": "running", "use_count": 0}
    assert (
        seen
        == [{"op": "catalog_read", "check": "module", "module": "chan_pjsip.so"}] * 2
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        aggregate = await client.post(
            "/api/pbx/catalog/read", json={"command": "module show"}
        )
        assert aggregate.json()["data"] == {
            "observed_modules": 2,
            "running_modules": 1,
            "not_running_modules": 1,
        }
    aggregate = await call_tool(PERSON, "pbx_curated_read", {"command": "module show"})
    assert aggregate["data"]["observed_modules"] == 2
    assert seen[-2:] == [{"op": "catalog_read", "check": "modules"}] * 2
    assert (await pbx_catalog.read(PERSON, "pjsip_module"))["reason"] == "disabled"
    for kind in ["token", "service"]:
        with pytest.raises(ToolError):
            await call_tool(
                Principal(kind, "x", "x", PERSON.capabilities, False),
                "pbx_curated_read",
                {"command": "module show"},
            )


def test_helper_and_service_result_validation_fail_closed():
    for value in ["module show like RES_PJSIP.SO", "module show like chan_Test.SO"]:
        with pytest.raises(catalog.Refused):
            catalog.resolve_request(value)
    for key, data in [
        (
            "modules",
            {"observed_modules": 2, "running_modules": 2, "not_running_modules": 1},
        ),
        (
            "modules",
            {"observed_modules": 501, "running_modules": 501, "not_running_modules": 0},
        ),
        ("module", {"state": "not_loaded", "use_count": 1}),
        ("module", {"state": "running", "use_count": True}),
    ]:
        with pytest.raises(ValueError):
            pbx_catalog.validate(key, data)


@pytest.mark.asyncio
async def test_existing_pjsip_permission_never_authorizes_broad_module_read(
    monkeypatch,
):
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: key == "pjsip_module")
    monkeypatch.setattr(
        pbx_catalog,
        "_observe",
        lambda *a, **kw: pytest.fail("no I/O for disabled broader scope"),
    )
    assert (await pbx_catalog.read(PERSON, "modules"))["reason"] == "disabled"
    assert (await pbx_catalog.read(PERSON, "module", module="chan_pjsip.so"))[
        "reason"
    ] == "disabled"


@pytest.mark.asyncio
async def test_bound_current_direct_chat_and_no_group_or_revoked_grants(monkeypatch):
    from dataclasses import replace
    from services.chat_authority import ChatPrincipal
    from services import chat_authority
    from assistant.dispatcher import call_tool, ToolError

    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="direct",
    )
    monkeypatch.setattr(chat_authority, "current", lambda _: True)
    read = AsyncMock(
        return_value={
            "coverage": "known",
            "observed_at": 1,
            "data": {"state": "running", "use_count": 0},
            "reason": None,
        }
    )
    monkeypatch.setattr(pbx_catalog, "read", read)
    assert (
        await call_tool(
            actor, "pbx_curated_read", {"command": "module show like chan_pjsip.so"}
        )
    )["data"] == {"state": "running", "use_count": 0}
    read.assert_awaited_once_with(PERSON, "module", module="chan_pjsip.so")
    for who in [
        replace(actor, audience="counts"),
        replace(actor, capabilities=frozenset()),
    ]:
        with pytest.raises(ToolError):
            await call_tool(who, "pbx_curated_read", {"command": "module show"})
    monkeypatch.setattr(chat_authority, "current", lambda _: False)
    with pytest.raises(ToolError):
        await call_tool(actor, "pbx_curated_read", {"command": "module show"})
