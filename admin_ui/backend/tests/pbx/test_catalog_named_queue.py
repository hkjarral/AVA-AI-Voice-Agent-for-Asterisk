"""Synthetic exact named queue reads through production entry points."""

import json
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog
from services.principal import Principal, get_principal

PERSON = Principal(
    "user", "invented", "Operator", frozenset({"config.read", "calls.read"}), False
)
QUEUE = """Sales_Test has 0 calls (max unlimited) in 'ringall' strategy (0s holdtime, 0s talktime), W:0, C:0, A:0, SL:0.0%, SL2:0.0% within 0s
   Members:
      Local/42@ava-test/n (ringinuse enabled) (Not in use) has taken no calls yet (login was 3 secs ago)
   No Callers

"""
DATA = {
    "observed_queues": 1,
    "queued_callers": 0,
    "observed_members": 1,
    "inventory_complete": False,
}


def test_resolve_request_keeps_exact_case_and_separate_argument():
    assert catalog.resolve_request("QUEUE SHOW Sales_Test") == ("queue", "Sales_Test")
    assert catalog.resolve_request("queue show sales_test") == ("queue", "sales_test")
    assert catalog.resolve_request("queue show") == ("queues", None)
    for text in [
        "queue show Sales_Test extra",
        "queue show Sales_Test; core stop now",
        "queue show Sales_Test\n",
        "queue show ../x",
        "queue show *",
        "queue show " + "x" * 65,
        "queue show rules",
    ]:
        with pytest.raises(catalog.Refused):
            catalog.resolve_request(text)


def test_named_helper_uses_fixed_command_argument_and_no_identifying_output(
    monkeypatch,
):
    seen = []

    def run(command, arg=None, **kw):
        seen.append((command, arg, kw))
        return QUEUE

    monkeypatch.setattr(ctl, "run", run)
    result = ops.dispatch(
        {"op": "catalog_read", "check": "queue", "queue": "Sales_Test"}
    )
    assert result == DATA
    assert seen == [
        (
            ctl.Command.MEMBER_QUEUE_SHOW,
            "Sales_Test",
            {"timeout_s": 3, "require_socket_identity": True},
        )
    ]
    assert all(
        x not in json.dumps(result) for x in ["Sales_Test", "Local/", "ava-test"]
    )


@pytest.mark.parametrize(
    "text",
    [
        QUEUE.replace("Sales_Test", "sales_test"),
        QUEUE + QUEUE,
        QUEUE.replace("has 0 calls", "has 1 calls"),
        QUEUE.replace("   No Callers", "   Callers:"),
        QUEUE.replace("   Members:", "Members:"),
        QUEUE + "private=secret\n",
        QUEUE.replace("ringall", "random"),
        QUEUE.replace("Not in use", "Undocumented"),
        QUEUE.replace("No Callers", "No Callers\x1b[2J"),
        "No such queue: Sales_Test.\n",
        "x" * 65537,
    ],
)
def test_wrong_queue_unreviewed_truncated_or_extra_evidence_refused(text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("queue", text, queue="Sales_Test")


@pytest.mark.parametrize(
    "req",
    [
        {"op": "catalog_read", "check": "queue"},
        {"op": "catalog_read", "check": "queue", "queue": "*"},
        {"op": "catalog_read", "check": "queue", "queue": "Sales_Test extra"},
        {
            "op": "catalog_read",
            "check": "queue",
            "queue": "Sales_Test",
            "command": "queue show",
        },
        {"op": "catalog_read", "check": "queues", "queue": "Sales_Test"},
    ],
)
def test_helper_rejects_unbound_shape_before_socket(req, monkeypatch):
    monkeypatch.setattr(ctl, "run", lambda *a, **kw: pytest.fail("no socket read"))
    with pytest.raises(ops.OperationError):
        ops.dispatch(req)


@pytest.mark.asyncio
async def test_mounted_api_and_assistant_dispatch_use_same_bound_read(
    monkeypatch, tmp_path
):
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool

    seen = []

    async def helper(req, **kw):
        seen.append(req)
        return {"ok": True, "result": ops.dispatch(req)}

    monkeypatch.setattr(ctl, "run", lambda command, arg=None, **kw: QUEUE)
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_local", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_probe_identity", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", helper)
    import auth
    from services import accounts, account_audit, pbx_catalog_settings as settings

    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = accounts.AccountStore()
    account = store.create("operator", "synthetic-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    assert (await pbx_catalog.read(PERSON, "queue", queue="Sales_Test"))[
        "reason"
    ] == "disabled"
    settings.configure(
        {"enabled": {**settings.defaults()["enabled"], "queues": True}},
        expected=1,
        actor=actor,
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        reply = await client.post(
            "/api/pbx/catalog/read", json={"command": "queue show Sales_Test"}
        )
        assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
        assert reply.json()["data"] == DATA
        app.dependency_overrides[get_principal] = lambda: Principal(
            "user", "x", "x", frozenset({"config.read"}), False
        )
        assert (
            await client.post(
                "/api/pbx/catalog/read", json={"command": "queue show Sales_Test"}
            )
        ).status_code == 403
    result = await call_tool(
        PERSON, "pbx_curated_read", {"command": "queue show Sales_Test"}
    )
    assert result["coverage"] == "known" and result["data"] == DATA
    assert seen == [{"op": "catalog_read", "check": "queue", "queue": "Sales_Test"}] * 2


@pytest.mark.asyncio
async def test_named_queue_requires_human_both_caps_and_switch_before_io(monkeypatch):
    from assistant.dispatcher import call_tool, ToolError

    monkeypatch.setattr(pbx_catalog, "_observe", lambda *a, **kw: pytest.fail("no I/O"))
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: False)
    assert (await pbx_catalog.read(PERSON, "queue", queue="Sales_Test"))[
        "reason"
    ] == "disabled"
    for kind, caps in [
        ("service", {"config.read", "calls.read"}),
        ("token", {"config.read", "calls.read"}),
        ("user", {"config.read"}),
        ("user", {"calls.read"}),
    ]:
        who = Principal(kind, "x", "x", frozenset(caps), False)
        with pytest.raises(ToolError):
            await call_tool(
                who, "pbx_curated_read", {"command": "queue show Sales_Test"}
            )


ACTIVE = """Sales_Test has 1 calls (max unlimited) in 'ringall' strategy (0s holdtime, 0s talktime), W:0, C:0, A:0, SL:0.0%, SL2:0.0% within 0s
   No Members
   Callers:\x20
      1. Local/s@invented-queue-00000000;2 (wait: 0:02, prio: 0)

"""


def test_native_recorded_active_and_idle_shapes_only_return_counts():
    active = catalog.parse("queue", ACTIVE, queue="Sales_Test")
    assert active == {**DATA, "queued_callers": 1, "observed_members": 0}
    assert pbx_catalog.validate("queue", active) == active
    idle = ACTIVE.replace("has 1 calls", "has 0 calls").replace(
        "   Callers: \n      1. Local/s@invented-queue-00000000;2 (wait: 0:02, prio: 0)",
        "   No Callers",
    )
    assert catalog.parse("queue", idle, queue="Sales_Test") == {
        **DATA,
        "observed_members": 0,
    }
    assert "Local" not in json.dumps(active)


@pytest.mark.parametrize(
    "text",
    [
        ACTIVE.replace("1. Local", "2. Local"),
        ACTIVE.replace("has 1 calls", "has 2 calls"),
        ACTIVE.replace("0:02", "0:62"),
        ACTIVE.replace("Local/", "PJSIP/"),
        ACTIVE.replace("   Callers: ", "   Callers:"),
        ACTIVE.replace("has 1 calls", "has 501 calls"),
        ACTIVE.replace("00000000", "nothex"),
        ACTIVE + "\n",
    ],
)
def test_active_partial_non_native_and_overflow_are_unknown(text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("queue", text, queue="Sales_Test")


def test_500_rows_are_bounded_and_duplicate_rows_or_501_refuse():
    text = ACTIVE.replace("has 1 calls", "has 500 calls").split("      1.")[0]
    text += (
        "".join(
            f"      {i}. Local/s@invented-queue-{i:08x};2 (wait: 0:02, prio: 0)\n"
            for i in range(1, 501)
        )
        + "\n"
    )
    assert catalog.parse("queue", text, queue="Sales_Test")["queued_callers"] == 500
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("queue", text.replace("00000002", "00000001"), queue="Sales_Test")
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(
            "queue", text.replace("has 500 calls", "has 501 calls"), queue="Sales_Test"
        )


@pytest.mark.asyncio
async def test_disable_during_named_read_hides_late_evidence(monkeypatch):
    states = iter([True, False])
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: next(states))

    async def observe(key, *, queue):
        assert key == "queue" and queue == "Sales_Test"
        return {"coverage": "known", "observed_at": 1, "data": DATA}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    assert (await pbx_catalog.read(PERSON, "queue", queue="Sales_Test"))[
        "reason"
    ] == "disabled"
