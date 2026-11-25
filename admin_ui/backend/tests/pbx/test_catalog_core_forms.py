"""Invented fixtures transcribed from cached tagged core CLI formatters."""

import json
import sqlite3
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings
from services.principal import Principal


@pytest.mark.parametrize(
    "key,command,text,data",
    [
        (
            "version",
            "core show version",
            "Asterisk 20.20.1 built by synthetic-builder @ synthetic-host on a synthetic-machine running synthetic-os on synthetic-date\n",
            {"version": "20.20.1"},
        ),
        (
            "uptime_seconds",
            "core show uptime seconds",
            "System uptime: 1234\nLast reload: 123\n",
            {"uptime_seconds": 1234, "reload_seconds": 123},
        ),
        (
            "calls",
            "core show calls",
            "2 active calls\n100 calls processed\n",
            {"active_calls": 2, "calls_processed": 100, "max_active_calls": None},
        ),
        (
            "calls_uptime",
            "core show calls uptime",
            "1 active call\n1 call processed\nSystem uptime: 1 year, 2 seconds\n",
            {
                "active_calls": 1,
                "calls_processed": 1,
                "max_active_calls": None,
                "uptime_seconds": 31536002,
            },
        ),
        (
            "calls_uptime_seconds",
            "core show calls uptime seconds",
            "2 of 10 max active calls (20.00% of capacity)\n100 calls processed\nSystem uptime: 1234\n",
            {
                "active_calls": 2,
                "calls_processed": 100,
                "max_active_calls": 10,
                "uptime_seconds": 1234,
            },
        ),
    ],
)
def test_new_closed_core_forms_are_typed_and_do_not_return_build_identity(
    key, command, text, data, monkeypatch
):
    assert catalog.resolve(command) == key
    assert catalog.parse(key, text) == data
    assert pbx_catalog.validate(key, data) == data
    assert all(
        private not in json.dumps(data)
        for private in (
            "synthetic-builder",
            "synthetic-host",
            "synthetic-machine",
            "synthetic-os",
            "synthetic-date",
        )
    )
    seen = []

    def run(selected, arg=None, **kwargs):
        seen.append((selected, arg, kwargs))
        return text

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "catalog_read", "check": key}) == data
    assert seen[0][0] is catalog.COMMANDS[key] and seen[0][1] is None
    assert (
        seen[0][2]["require_socket_identity"] is True and seen[0][2]["timeout_s"] == 3
    )


@pytest.mark.parametrize(
    "key,text",
    [
        ("version", "Asterisk synthetic-private-key\n"),
        ("version", "Asterisk 20.20.1\nsecret=synthetic\n"),
        ("version", "Asterisk 20.20.1 built " + "x" * 600),
        ("uptime_seconds", "System uptime: -1\nLast reload: 0\n"),
        ("uptime_seconds", "System uptime: 1\nLast reload: 2\n"),
        ("uptime_seconds", "System uptime: 1 seconds\nLast reload: 0 seconds\n"),
        ("uptime_seconds", "System uptime: 1\nLast reload: 0\nextra"),
        ("calls", "0 active calls\n0 calls processed\nSystem uptime: 2\n"),
        (
            "calls",
            "2 of 10 max active calls (90.00% of capacity)\n10 calls processed\n",
        ),
        ("calls", "2 of 0 max active calls (0.00% of capacity)\n10 calls processed\n"),
        ("calls_uptime_seconds", "0 active calls\n0 calls processed\n"),
        (
            "calls_uptime",
            "0 active calls\n0 calls processed\nSystem uptime: 1 week, 1 year\n",
        ),
        (
            "calls_uptime_seconds",
            "0 active calls\n0 calls processed\nSystem uptime: " + ("9" * 80),
        ),
    ],
)
def test_malformed_extra_identity_or_unbounded_core_outputs_fail_closed(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)


@pytest.mark.parametrize(
    "command",
    [
        "core show calls uptime milliseconds",
        "core show calls seconds",
        "core show calls uptime seconds extra",
        "core show version secret",
        "queue show sales",
        "core show version\x00module reload res_pjsip.so",
        "core show uptime seconds\ncore stop now",
    ],
)
def test_new_family_never_becomes_arbitrary_grammar_or_selector(command):
    with pytest.raises(catalog.Refused):
        catalog.resolve(command)


def test_new_version_group_is_off_and_both_previous_setting_generations_upgrade():
    assert pbx_catalog_settings.defaults()["enabled"]["version"] is False
    for old in (
        {"uptime": True, "channels": False, "pjsip_module": True},
        {
            "uptime": True,
            "channels": False,
            "pjsip_module": True,
            "queues": False,
            "endpoints": True,
            "contacts": False,
        },
    ):
        db = sqlite3.connect(":memory:")
        db.execute(
            "CREATE TABLE pbx_catalog_settings(id INTEGER PRIMARY KEY,document TEXT,version INTEGER)"
        )
        db.execute(
            "INSERT INTO pbx_catalog_settings VALUES(1,?,7)",
            (json.dumps({"enabled": old}),),
        )
        value = pbx_catalog_settings.read_in(db)
        assert value["version"] == 7 and value["enabled"]["version"] is False
        assert all(value["enabled"][k] == v for k, v in old.items())


@pytest.mark.asyncio
async def test_calls_variants_keep_calls_permission_and_each_form_respects_group_switch(
    monkeypatch,
):
    reader = Principal(
        "user", "invented", "Operator", frozenset({"config.read"}), False
    )
    monkeypatch.setattr(
        pbx_catalog, "_observe", AsyncMock(side_effect=AssertionError("no helper"))
    )
    for key in ("calls", "calls_uptime", "calls_uptime_seconds"):
        with pytest.raises(HTTPException) as error:
            await pbx_catalog.read(reader, key)
        assert error.value.status_code == 403
    monkeypatch.setattr(
        pbx_catalog_settings,
        "read",
        lambda: {"enabled": {k: False for k in pbx_catalog_settings.GROUPS}},
    )
    for key in ("version", "uptime_seconds"):
        assert (await pbx_catalog.read(reader, key))["reason"] == "disabled"
    assert pbx_catalog._observe.await_count == 0


def test_typed_tool_result_accepts_only_nonidentifying_core_projection():
    from assistant.tools.pbx_catalog import Result

    result = Result.model_validate(
        {
            "coverage": "known",
            "data": {
                "active_calls": 1,
                "calls_processed": 5,
                "max_active_calls": None,
                "uptime_seconds": 100,
            },
        }
    )
    assert result.data.active_calls == 1
    with pytest.raises(ValueError):
        Result.model_validate(
            {"coverage": "known", "data": {"version": "private-builder@host"}}
        )


def test_new_core_line_limits_are_enforced_before_trimming():
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("version", "Asterisk 20.20.1\n\n\n")
