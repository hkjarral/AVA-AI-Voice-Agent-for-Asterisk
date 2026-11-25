"""Synthetic names and counters, observed native20.20.1 taskprocessor layout."""

import json
import sqlite3
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings as settings
from services.principal import Principal, get_principal

HEADER = "Processor                                                               Processed   In Queue  Max Depth  Low water High water Low time(us) High time(us)"


def row(name="private-processor", values=(12, 2, 9, 450, 500, 0, 0)):
    return f"{name:<70} " + " ".join(f"{v:10d}" for v in values)


def listing(rows=None):
    rows = [row()] if rows is None else rows
    return (
        "\n"
        + HEADER
        + "\n"
        + "\n".join(rows)
        + "\n\n"
        + str(len(rows))
        + " taskprocessors"
    )


ALERTS = "\nSubsystem                         Alert Count\n\n0 subsystems"
DATA = {
    "reported_taskprocessors": 1,
    "queued_tasks": 2,
    "nonempty_queues": 1,
    "largest_current_queue": 2,
    "historical_max_depth": 9,
    "processed_tasks": 12,
}
PERSON = Principal("user", "invented", "Operator", frozenset({"config.read"}), False)


@pytest.mark.parametrize(
    "key,command,text,data",
    [
        ("taskprocessors", "core show taskprocessors", listing(), DATA),
        (
            "taskprocessor_alerts",
            "core show taskprocessor alerted subsystems",
            ALERTS,
            {"reported_alerted_subsystems": 0},
        ),
    ],
)
def test_closed_fixed_read_and_distinct_typed_counts(
    key, command, text, data, monkeypatch
):
    assert catalog.resolve_request(command) == (key, None)
    assert catalog.parse(key, text) == data and pbx_catalog.validate(key, data) == data
    seen = []

    def run(command, arg=None, **kw):
        seen.append((command, arg, kw))
        return text

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "catalog_read", "check": key}) == data
    assert seen == [
        (catalog.COMMANDS[key], None, {"timeout_s": 3, "require_socket_identity": True})
    ]
    assert "private" not in json.dumps(data)


@pytest.mark.parametrize(
    "text",
    [
        listing().replace("1 taskprocessors", "2 taskprocessors"),
        listing().rsplit("\n", 1)[0],
        listing([row(), row()]),
        listing().replace("Processor", "Other", 1),
        listing() + "\nextra",
        listing([row(values=(1, 10, 9, 450, 500, 0, 0))]),
        listing([row(values=(1, 0, 1, 501, 500, 0, 0))]),
        listing([row(values=(2**53, 0, 0, 450, 500, 0, 0))]),
        listing([row(values=(-1, 0, 0, 450, 500, 0, 0))]),
        listing([row(name="bad\x1b[2J")]),
        listing([]),
        "x" * 131073,
    ],
)
def test_malformed_missing_overflow_duplicate_or_unreviewed_rows_unknown(text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("taskprocessors", text)


@pytest.mark.parametrize(
    "text",
    [
        ALERTS.replace("0 subsystems", "1 subsystems"),
        ALERTS.replace("\n\n0", "\nfixture 1\n\n1"),
        ALERTS + "\nextra",
        "",
        "0 subsystems",
    ],
)
def test_positive_alert_shapes_are_withheld_not_relabelled_zero(text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("taskprocessor_alerts", text)


@pytest.mark.parametrize(
    "command",
    [
        "core show taskprocessor name fixture",
        "core show taskprocessors like fixture",
        "core show taskprocessors extra",
        "core show taskprocessor alerted subsystems extra",
        "core show taskprocessors; core stop now",
    ],
)
def test_no_freeform_selector_or_write(command):
    with pytest.raises(catalog.Refused):
        catalog.resolve_request(command)


def test_capacity_and_numeric_projection_validation():
    text = listing([row(name="private-" + str(i)) for i in range(500)])
    assert catalog.parse("taskprocessors", text) == {
        **DATA,
        "reported_taskprocessors": 500,
        "queued_tasks": 1000,
        "nonempty_queues": 500,
        "processed_tasks": 6000,
    }
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(
            "taskprocessors", listing([row(name="p" + str(i)) for i in range(501)])
        )
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(
            "taskprocessors",
            listing(
                [
                    row(name="a", values=(2**53 - 1, 0, 0, 450, 500, 0, 0)),
                    row(name="b", values=(1, 0, 0, 450, 500, 0, 0)),
                ]
            ),
        )
    for bad in [
        {**DATA, "queued_tasks": True},
        {**DATA, "largest_current_queue": 10},
        {**DATA, "raw_name": "private"},
        {"reported_alerted_subsystems": 1},
    ]:
        with pytest.raises(ValueError):
            pbx_catalog.validate(
                (
                    "taskprocessor_alerts"
                    if "reported_alerted_subsystems" in bad
                    else "taskprocessors"
                ),
                bad,
            )


def test_migration_preserves_all_prior_group_generations_and_defaults_off():
    assert settings.defaults()["enabled"]["workload"] is False
    for groups in [
        settings.LEGACY_GROUPS,
        settings.PREVIOUS_GROUPS,
        settings.VERSION_GROUPS,
        settings.MEDIA_GROUPS,
        tuple(k for k in settings.GROUPS if k not in {"workload", "applications"}),
    ]:
        db = sqlite3.connect(":memory:")
        settings.create_tables(db)
        flags = {k: i % 2 == 0 for i, k in enumerate(groups)}
        db.execute(
            "UPDATE pbx_catalog_settings SET document=?",
            (json.dumps({"enabled": flags}),),
        )
        current = settings.read_in(db)["enabled"]
        assert current["workload"] is False
        assert all(current[k] == v for k, v in flags.items())
    assert (
        catalog.GROUP_FOR["taskprocessors"]
        == catalog.GROUP_FOR["taskprocessor_alerts"]
        == "workload"
    )


@pytest.mark.asyncio
async def test_real_mounted_api_and_assistant_use_persisted_group(
    monkeypatch, tmp_path
):
    import auth
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool, ToolError
    from services import accounts, account_audit

    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = accounts.AccountStore()
    account = store.create("operator", "synthetic-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    seen = []

    def run(command, arg=None, **kw):
        return (
            ALERTS if command is catalog.COMMANDS["taskprocessor_alerts"] else listing()
        )

    async def helper(req, **kw):
        seen.append(req)
        try:
            return {"ok": True, "result": ops.dispatch(req)}
        except ops.OperationError as error:
            return {"ok": False, "error": str(error)}

    monkeypatch.setattr(ctl, "run", run)
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_local", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_probe_identity", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", helper)
    assert (await pbx_catalog.read(PERSON, "taskprocessors"))["reason"] == "disabled"
    settings.configure(
        {"enabled": {**settings.defaults()["enabled"], "workload": True}},
        expected=1,
        actor=actor,
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/api/pbx/catalog/read", json={"command": "core show taskprocessors"}
        )
        assert response.status_code == 200 and response.json()["data"] == DATA
        assert response.headers["cache-control"] == "no-store"
    result = await call_tool(
        PERSON,
        "pbx_curated_read",
        {"command": "core show taskprocessor alerted subsystems"},
    )
    assert result["data"] == {
        "reported_alerted_subsystems": 0
    } and "private" not in json.dumps(result)
    for kind, caps in [
        ("service", {"config.read"}),
        ("token", {"config.read"}),
        ("user", set()),
    ]:
        with pytest.raises(ToolError):
            await call_tool(
                Principal(kind, "x", "x", frozenset(caps), False),
                "pbx_curated_read",
                {"command": "core show taskprocessors"},
            )
    monkeypatch.setattr(
        ctl, "run", lambda *a, **kw: ALERTS.replace("0 subsystems", "1 subsystems")
    )
    result = await call_tool(
        PERSON,
        "pbx_curated_read",
        {"command": "core show taskprocessor alerted subsystems"},
    )
    assert (
        result["coverage"] == "unknown"
        and result["data"] is None
        and result["reason"] == "invalid_evidence"
    )
    assert len(seen) == 3


@pytest.mark.asyncio
async def test_switch_withdrawal_hides_results(monkeypatch):
    flags = iter([True, False])
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: next(flags))

    async def observe(key):
        return {"coverage": "known", "observed_at": 1, "data": DATA}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    assert (await pbx_catalog.read(PERSON, "taskprocessors"))["reason"] == "disabled"


@pytest.mark.parametrize(
    "key,command,text,data",
    [
        ("taskprocessors", "core show taskprocessors", listing() + "\n\n", DATA),
        (
            "taskprocessor_alerts",
            "core show taskprocessor alerted subsystems",
            ALERTS + "\n\n",
            {"reported_alerted_subsystems": 0},
        ),
    ],
)
def test_real_helper_stdin_to_owned_synthetic_socket(key, command, text, data):
    import os, socket, subprocess, sys, tempfile
    from pathlib import Path
    from concurrent.futures import ThreadPoolExecutor

    assert os.geteuid() != 0 and os.getegid() != 0
    with tempfile.TemporaryDirectory(
        prefix="avatask-", dir="/tmp"
    ) as folder, socket.socket(
        socket.AF_UNIX, socket.SOCK_STREAM
    ) as server, ThreadPoolExecutor(
        1
    ) as pool:
        path = str(Path(folder) / "ctl")
        server.bind(path)
        os.chown(path, os.geteuid(), os.getegid())
        server.listen(1)
        server.settimeout(3)

        def peer():
            with server.accept()[0] as client:
                client.sendall(b"synthetic/1/20.20.1\n")
                frame = client.recv(512)
                client.sendall(text.encode())
                return frame

        future = pool.submit(peer)
        code = "import sys;from pbx_helper import ctl;ctl.SOCKET_PATH=sys.argv[1];from pbx_helper.__main__ import main;sys.exit(main())"
        reply = subprocess.run(
            [sys.executable, "-c", code, path],
            input=json.dumps({"op": "catalog_read", "check": key}),
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert reply.returncode == 0 and json.loads(reply.stdout) == {
            "ok": True,
            "result": data,
        }
        assert (
            future.result(timeout=3) == ("cli quit after " + command).encode() + b"\0"
        )
        assert "private-processor" not in reply.stdout


@pytest.mark.parametrize(
    "key,text,data",
    [
        ("taskprocessors", listing() + "\n\n", DATA),
        ("taskprocessor_alerts", ALERTS + "\n\n", {"reported_alerted_subsystems": 0}),
    ],
)
def test_native_control_socket_double_lf_terminator(key, text, data):
    # Real Asterisk20.20.1 socket bytes end in two LF; the -rx client removes
    # one. Normalized CLI fixtures previously missed that final blank line.
    assert catalog.parse(key, text) == data
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text + "\n")
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text + "extra\n")


def test_native_wire_terminator_does_not_reduce_500_row_capacity():
    text = listing([row(name="fixture-" + str(i)) for i in range(500)]) + "\n\n"
    assert catalog.parse("taskprocessors", text)["reported_taskprocessors"] == 500
