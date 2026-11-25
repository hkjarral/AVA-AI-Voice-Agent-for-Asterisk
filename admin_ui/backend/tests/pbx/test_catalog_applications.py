import json, sqlite3
from pathlib import Path
import pytest
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings as settings

RAW = (
    "    -= Registered Asterisk Applications =-\n"
    + "".join(
        "  " + f"{name:>20}" + ": Invented help text. \n"
        for name in ["AudioSocket", "Stasis"]
    )
    + "    -= 2 Applications Registered =-\n"
)


def test_native_listing_and_exact_lookup():
    assert catalog.resolve_request("core show applications") == ("applications", None)
    assert catalog.resolve_request("core show application Stasis") == (
        "application",
        "Stasis",
    )
    assert catalog.parse("applications", RAW) == {
        "registered_applications": 2,
        "inventory_complete": True,
    }
    assert catalog.parse("application", RAW, application="Stasis") == {
        "state": "registered"
    }
    assert catalog.parse("application", RAW, application="AudioSocket") == {
        "state": "registered"
    }
    assert catalog.parse("application", RAW, application="Queue") == {
        "state": "not_registered"
    }
    assert catalog.parse("application", RAW, application="SyntheticAbsent") == {
        "state": "not_registered"
    }
    assert "Stasis" not in json.dumps(
        catalog.parse("application", RAW, application="Stasis")
    )


@pytest.mark.parametrize(
    "text",
    [
        "core show application",
        "core show application Stas",
        "core show application ../Stasis",
        "core show application Stasis Queue",
        "core show applications like Stasis",
        "core show application Stasis;core stop now",
    ],
)
def test_unreviewed_grammar(text):
    if text.endswith(" Stas"):  # exact absence is allowed, never a substring result
        assert catalog.parse("application", RAW, application="Stas") == {
            "state": "not_registered"
        }
    else:
        with pytest.raises(catalog.Refused):
            catalog.resolve_request(text)


@pytest.mark.parametrize(
    "bad",
    [
        RAW.replace("2 Applications", "3 Applications"),
        RAW + "extra\n",
        RAW.replace("Stasis:", "Stasi\x1bs:"),
        RAW.replace("    -= Registered Asterisk Applications =-", "bad"),
    ],
)
def test_malformed_unknown(bad):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("applications", bad)


def test_case_mismatch_and_duplicate_refused():
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("application", RAW, application="stasis")
    line = next(x for x in RAW.splitlines(True) if "Stasis:" in x)
    bad = RAW.replace(
        "    -= 2 Applications Registered =-",
        line + "    -= 3 Applications Registered =-",
    )
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("applications", bad)


def test_group_migration_preserves_previous_flags():
    for groups in [
        settings.LEGACY_GROUPS,
        settings.PREVIOUS_GROUPS,
        settings.VERSION_GROUPS,
        settings.MEDIA_GROUPS,
        settings.MODULE_GROUPS,
        tuple(k for k in settings.GROUPS if k != "applications"),
    ]:
        db = sqlite3.connect(":memory:")
        settings.create_tables(db)
        flags = {g: i % 2 == 0 for i, g in enumerate(groups)}
        db.execute(
            "UPDATE pbx_catalog_settings SET document=?",
            (json.dumps({"enabled": flags}),),
        )
        result = settings.read_in(db)["enabled"]
        assert result["applications"] is False
        assert all(result[k] == v for k, v in flags.items())


@pytest.mark.asyncio
async def test_normal_api_tool_scope_and_disabled(monkeypatch, tmp_path):
    import httpx
    from fastapi import FastAPI, HTTPException
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool, ToolError
    from services.principal import Principal, get_principal
    from services.chat_authority import ChatPrincipal
    from services import chat_authority

    actor = Principal("user", "fixture", "Operator", frozenset({"config.read"}), True)
    calls = []

    async def observe(key, **kw):
        calls.append((key, kw))
        return {
            "coverage": "known",
            "observed_at": 1.0,
            "reason": None,
            "data": catalog.parse(key, RAW, **kw),
        }

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: False)
    assert (
        await call_tool(
            actor, "pbx_curated_read", {"command": "core show application Stasis"}
        )
    )["reason"] == "disabled"
    assert not calls
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: True)
    result = await call_tool(
        actor, "pbx_curated_read", {"command": "core show application Stasis"}
    )
    assert result["data"] == {"state": "registered"}
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: actor
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://fixture"
    ) as client:
        response = await client.post(
            "/api/pbx/catalog/read", json={"command": "core show application Queue"}
        )
    assert response.status_code == 200 and response.json()["data"] == {
        "state": "not_registered"
    }
    assert response.headers["cache-control"] == "no-store"
    assert calls == [
        ("application", {"application": "Stasis"}),
        ("application", {"application": "Queue"}),
    ]
    direct = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        actor.capabilities,
        False,
        actor,
        audience="direct",
    )
    for principal in [
        Principal("service", "s", "s", actor.capabilities, False),
        Principal("token", "t", "t", actor.capabilities, False),
        ChatPrincipal(
            "service",
            "gateway",
            "gateway",
            actor.capabilities,
            False,
            actor,
            audience="counts",
        ),
    ]:
        with pytest.raises(ToolError):
            await call_tool(
                principal, "pbx_curated_read", {"command": "core show applications"}
            )
    states = iter([True, False])
    monkeypatch.setattr(chat_authority, "current", lambda actor: next(states))
    with pytest.raises(ToolError):
        await call_tool(
            direct, "pbx_curated_read", {"command": "core show application Stasis"}
        )


@pytest.mark.asyncio
async def test_operator_exact_selector_provenance():
    from assistant.runtime import _missing_display_target

    assert await _missing_display_target(
        {"command": "core show application Stasis"}, "Is AudioSocket registered?", None
    )
    assert await _missing_display_target(
        {"command": "core show application Stasis"}, "Is stasis registered?", None
    )
    assert not await _missing_display_target(
        {"command": "core show application Stasis"}, "Is Stasis registered?", None
    )


@pytest.mark.parametrize(
    "selector", ["../Stasis", "Stasis Queue", "Stasis;stop", "", None]
)
def test_helper_rejects_bad_operands_before_execution(selector):
    with pytest.raises(ops.OperationError):
        ops._validate(
            {"op": "catalog_read", "check": "application", "application": selector}
        )


def test_capacity_bounds_and_validation():
    def listing(count):
        return (
            "    -= Registered Asterisk Applications =-\n"
            + "".join(
                "  " + f'{"Synthetic"+str(i):>20}' + ": Invented.\n"
                for i in range(count)
            )
            + f"    -= {count} Applications Registered =-\n"
        )

    assert catalog.parse("applications", listing(500))["registered_applications"] == 500
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("applications", listing(501))
    for bad in [
        {"registered_applications": True, "inventory_complete": True},
        {"registered_applications": 501, "inventory_complete": True},
        {"state": "registered", "help": "private"},
        {"state": "working"},
    ]:
        with pytest.raises(ValueError):
            pbx_catalog.validate(
                "applications" if "registered_applications" in bad else "application",
                bad,
            )
    assert (
        catalog.COMMANDS["application"]
        is catalog.COMMANDS["applications"]
        is ctl.Command.APPLICATIONS
    )
    with pytest.raises(ValueError):
        ctl.run(ctl.Command.APPLICATIONS, "Stasis")
