"""Invented fixtures retaining only reviewed Asterisk display layouts."""

import json
import pytest
from fastapi import HTTPException
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog
from services.principal import Principal

UPTIME = "System uptime: 1 week, 2 days, 3 hours, 4 minutes, 5 seconds\nLast reload: 2 hours, 1 second\n"
COUNTS = "3 active channels\n2 active calls\n100 calls processed\n"
MODULE = "Module                         Description                              Use Count  Status      Support Level\nres_pjsip.so                   Basic SIP resource                       2         Running              core\n1 modules loaded\n"
PERSON = Principal(
    "user", "invented", "Operator", frozenset({"config.read", "calls.read"}), False
)


@pytest.mark.parametrize(
    "key,text,result",
    [
        ("uptime", UPTIME, {"uptime_seconds": 788645, "reload_seconds": 7201}),
        (
            "channels",
            COUNTS,
            {"active_channels": 3, "active_calls": 2, "calls_processed": 100},
        ),
        ("pjsip_module", MODULE, {"state": "running", "use_count": 2}),
    ],
)
def test_reviewed(key, text, result):
    assert catalog.parse(key, text) == result
    assert catalog.resolve(catalog.COMMANDS[key].value) == key


@pytest.mark.parametrize(
    "command,reason",
    [
        ("core show channels concise", "unreviewed_form"),
        ("queue show rules", "unreviewed_form"),
        ("pjsip show endpoint 101", "unreviewed_form"),
        ("pjsip show contact hidden", "unreviewed_form"),
        ("module show like other.so", "unreviewed_form"),
        ("core show uptime seconds", "unreviewed_form"),
        ("pjsip show auths", "sensitive_output"),
        ("ari show users", "sensitive_output"),
        ("database show", "sensitive_output"),
        ("dialplan show", "sensitive_output"),
        ("core stop now", "mutating_operation"),
        ("module reload res_pjsip.so", "mutating_operation"),
        ("core show uptime; quit", "invalid_input"),
        ("core show uptime\n", "invalid_input"),
    ],
)
def test_refusal(command, reason):
    with pytest.raises(catalog.Refused) as e:
        catalog.resolve(command)
    assert str(e.value) == reason


@pytest.mark.parametrize(
    "key,text",
    [
        ("uptime", UPTIME + "secret=canary\n"),
        ("uptime", UPTIME.replace("2 days", "2 days, 1 day")),
        ("channels", COUNTS.replace("3 active channels", "1 active channels")),
        ("channels", COUNTS + "secret=canary"),
        ("channels", "9" * 100 + " active channels\n"),
        ("pjsip_module", MODULE.replace("Running", "Unknown")),
        ("pjsip_module", MODULE.replace("1 modules", "2 modules")),
        ("pjsip_module", MODULE + "password=canary\n"),
        ("channels", "x" * 65537),
    ],
)
def test_bad_evidence(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)


@pytest.mark.parametrize(
    "req",
    [
        {"op": "catalog_read", "check": "unknown"},
        {"op": "catalog_read", "check": "uptime", "command": "secret"},
        {"op": "catalog_read", "check": []},
    ],
)
def test_helper_bad_shape(req, monkeypatch):
    monkeypatch.setattr(ctl, "run", lambda *a, **kw: pytest.fail("no I/O"))
    with pytest.raises(ops.OperationError):
        ops.dispatch(req)


def test_fixed_command(monkeypatch):
    calls = []

    def run(command, arg=None, **kwargs):
        calls.append((command, arg, kwargs["timeout_s"]))
        return COUNTS

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "catalog_read", "check": "channels"}) == {
        "active_channels": 3,
        "active_calls": 2,
        "calls_processed": 100,
    }
    assert calls == [(ctl.Command.CHANNELS, None, 3)]


@pytest.mark.asyncio
async def test_disabled_and_roles(monkeypatch):
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: False)
    monkeypatch.setattr(pbx_catalog, "_observe", lambda key: pytest.fail("no I/O"))
    assert (await pbx_catalog.read(PERSON, "uptime"))["reason"] == "disabled"
    for kind, caps in [
        ("service", {"config.read"}),
        ("token", {"config.read"}),
        ("user", set()),
        ("user", {"config.read"}),
    ]:
        who = Principal(kind, "x", "x", frozenset(caps), False)
        with pytest.raises(HTTPException):
            await pbx_catalog.read(who, "channels")


@pytest.mark.asyncio
async def test_disable_during_read(monkeypatch):
    states = iter([True, False])
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: next(states))

    async def observe(key):
        return {"coverage": "known", "observed_at": 1, "data": {}}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    assert (await pbx_catalog.read(PERSON, "channels"))["reason"] == "disabled"


@pytest.mark.asyncio
async def test_timeout_unknown(monkeypatch):
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: True)

    async def local():
        return True

    async def identity(paths):
        return object()

    async def fail(*a, **kw):
        raise TimeoutError("private credential")

    monkeypatch.setattr(pbx_catalog.pbx_commands, "_local", local)
    monkeypatch.setattr(pbx_catalog.pbx_commands, "_probe_identity", identity)
    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", fail)
    result = await pbx_catalog.read(PERSON, "uptime")
    assert result["coverage"] == "unknown" and result["data"] is None
    assert "private" not in json.dumps(result)


@pytest.mark.asyncio
async def test_tool_service_and_group_refused_before_io(monkeypatch):
    from assistant.tools.pbx_catalog import curated_read, Read
    from assistant.dispatcher import ToolError

    monkeypatch.setattr(pbx_catalog, "read", lambda *a: pytest.fail("no I/O"))
    service = Principal(
        "service", "assistant", "service", frozenset({"config.read"}), False
    )
    with pytest.raises(ToolError):
        await curated_read(service, Read(command="core show uptime"))


@pytest.mark.asyncio
async def test_tool_does_not_echo_refused_command():
    from assistant.tools.pbx_catalog import curated_read, Read

    result = await curated_read(PERSON, Read(command="pjsip show auths"))
    assert result["reason"] == "sensitive_output" and "auths" not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("persisted,legacy", [(True, "false"), (False, "true")])
async def test_registration_persisted_switch_overrides_environment(
    monkeypatch, persisted, legacy
):
    from assistant.tools import pbx
    from services import pbx_commands

    monkeypatch.setenv("AAVA_PBX_REGISTRATION_READ_ENABLED", legacy)
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: persisted)
    assert (await pbx._registration_reader(PERSON)) is (PERSON if persisted else None)


@pytest.mark.asyncio
async def test_current_direct_binding_rechecked_after_read(monkeypatch):
    from assistant.tools.pbx_catalog import curated_read, Read
    from services.chat_authority import ChatPrincipal
    from services import chat_authority
    from assistant.dispatcher import ToolError

    current = iter([True, False])
    monkeypatch.setattr(chat_authority, "current", lambda _: next(current))

    async def read(*args):
        return {
            "coverage": "known",
            "observed_at": 1,
            "data": {"uptime_seconds": 1, "reload_seconds": 1},
            "reason": None,
        }

    monkeypatch.setattr(pbx_catalog, "read", read)
    principal = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="direct",
    )
    with pytest.raises(ToolError):
        await curated_read(principal, Read(command="core show uptime"))


@pytest.mark.asyncio
async def test_groups_never_cross_helper_boundary(monkeypatch):
    from assistant.tools.pbx_catalog import curated_read, Read
    from services.chat_authority import ChatPrincipal
    from assistant.dispatcher import ToolError

    monkeypatch.setattr(pbx_catalog, "read", lambda *args: pytest.fail("no I/O"))
    for audience in ("counts", "call_content"):
        principal = ChatPrincipal(
            "service",
            "gateway",
            "gateway",
            PERSON.capabilities,
            False,
            PERSON,
            audience=audience,
        )
        with pytest.raises(ToolError):
            await curated_read(principal, Read(command="core show uptime"))


def test_discovery_excludes_unbound_service_and_groups():
    from assistant.registry import tool_schemas
    from services.chat_authority import ChatPrincipal

    service = Principal("service", "assistant", "assistant", PERSON.capabilities, False)
    group = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="counts",
    )
    for who in (service, group):
        assert "pbx_curated_read" not in {
            row["function"]["name"] for row in tool_schemas(who)
        }
    assert "pbx_curated_read" in {
        row["function"]["name"] for row in tool_schemas(PERSON)
    }


@pytest.mark.parametrize(
    "command", [ctl.Command.UPTIME, ctl.Command.CHANNELS, ctl.Command.PJSIP_MODULE]
)
def test_catalog_rechecks_socket_owner_before_connect(command, monkeypatch):
    from types import SimpleNamespace
    import stat

    monkeypatch.setattr(
        ctl,
        "lstat",
        lambda _: SimpleNamespace(st_mode=stat.S_IFSOCK, st_uid=0, st_gid=0),
    )
    monkeypatch.setattr(ctl.socket, "socket", lambda *a: pytest.fail("no socket"))
    with pytest.raises(PermissionError):
        ctl.run(command, require_socket_identity=True)


@pytest.mark.asyncio
async def test_cancelled_reader_does_not_queue_second_helper(monkeypatch):
    import asyncio

    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: True)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def observe(key):
        entered.set()
        await release.wait()
        return {"coverage": "known", "observed_at": 1, "data": {}}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    reader = asyncio.create_task(pbx_catalog.read(PERSON, "uptime"))
    await entered.wait()
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert (await pbx_catalog.read(PERSON, "uptime"))["reason"] == "busy"
    release.set()
    await pbx_catalog._pending
